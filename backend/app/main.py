"""FastAPI application entrypoint for Twiggy Genie (Phase 0)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app.api import addresses, auth, cart, chat, orders, profile, restaurants
from app.config import get_settings
from app.db import check_database_connection, dispose_engine
from app.errors import AppError
from app.mcp_server.server import create_mcp_server


def create_app(
    *,
    mcp_url: str | None = None,
    llm_provider: object | None = None,
) -> FastAPI:
    """Create and configure the FastAPI instance with mounted /mcp server."""
    settings = get_settings()
    mcp_server, mcp_asgi_app = create_mcp_server()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Manage production checks, MCP session manager, and DB pool shutdown."""
        settings.validate_production_safety()
        async with mcp_server.session_manager.run():
            try:
                yield
            finally:
                dispose_engine()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )

    cors_origins = settings.parse_cors_origins()
    if cors_origins:
        allow_creds = "*" not in cors_origins
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=allow_creds,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    def _extract_request_origin(request: Request) -> str | None:
        origin = request.headers.get("origin")
        if origin and origin.strip():
            return origin.strip().rstrip("/")
        referer = request.headers.get("referer")
        if referer and referer.strip():
            parts = urlsplit(referer.strip())
            if parts.scheme and parts.netloc:
                return f"{parts.scheme}://{parts.netloc}"
        return None

    @app.middleware("http")
    async def csrf_and_security_headers_middleware(request: Request, call_next):
        # CSRF protection for cookie-authenticated state-changing REST requests.
        # Bearer-authenticated requests take strict precedence and bypass cookie CSRF.
        # `/mcp` already rejects cookie auth strictly with 401.
        is_credential_endpoint = request.url.path in {
            "/api/v1/auth/register",
            "/api/v1/auth/login",
        }
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and request.url.path != "/mcp"
            and not request.url.path.startswith("/mcp/")
            and request.headers.get("authorization") is None
            and request.cookies.get(settings.auth_cookie_name)
        ):
            req_origin = _extract_request_origin(request)
            allowed = {o.rstrip("/") for o in settings.parse_cors_origins()}
            host = request.headers.get("host")
            if host:
                allowed.add(f"{request.url.scheme}://{host}")
            # On public credential endpoints (/login, /register), reject untrusted Origin/Referer
            # when present, while allowing cookie-jar API clients without Origin.
            # On all cookie-authenticated endpoints, require a trusted Origin or Referer.
            origin_invalid = (
                (req_origin is not None and req_origin not in allowed)
                if is_credential_endpoint
                else (not req_origin or req_origin not in allowed)
            )
            if origin_invalid:
                return JSONResponse(
                    status_code=403,
                    content={
                        "ok": False,
                        "error": {
                            "code": "CSRF_ORIGIN_DENIED",
                            "message": "Untrusted or missing Origin for cookie-authenticated request.",
                            "details": {},
                        },
                    },
                    headers={
                        "X-Content-Type-Options": "nosniff",
                        "X-Frame-Options": "DENY",
                        "Referrer-Policy": "strict-origin-when-cross-origin",
                    },
                )

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        headers: dict[str, str] = {}
        if exc.status_code == 429 and "retry_after_seconds" in exc.details:
            headers["Retry-After"] = str(exc.details["retry_after_seconds"])
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload(), headers=headers)

    @app.get("/health", tags=["system"])
    def health_check() -> JSONResponse:
        """Report application and PostgreSQL connectivity status."""
        db_ok, error_type = check_database_connection()
        if db_ok:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "ok",
                    "database": "ok",
                    "environment": settings.app_env,
                },
            )

        return JSONResponse(
            status_code=503,
            content={
                "status": "degraded",
                "database": "unreachable",
                "error": error_type,
                "environment": settings.app_env,
            },
        )

    app.include_router(auth.router)
    app.include_router(profile.router)
    app.include_router(addresses.router)
    app.include_router(restaurants.router)
    app.include_router(cart.router)
    app.include_router(orders.router)
    app.include_router(chat.router)
    if mcp_url is not None:
        app.state.mcp_url = mcp_url
    if llm_provider is not None:
        app.state.llm_provider = llm_provider
    app.router.routes.append(
        Route("/mcp", endpoint=mcp_asgi_app, methods=["GET", "POST", "DELETE"])
    )

    frontend_dist = settings.resolve_frontend_dist()
    index_html = frontend_dist / "index.html"
    assets_dir = frontend_dist / "assets"
    if index_html.is_file():
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        def serve_spa_root() -> FileResponse:
            return FileResponse(str(index_html))

        @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
        def serve_spa_fallback(full_path: str) -> Response:
            if (
                full_path.startswith("api/")
                or full_path == "mcp"
                or full_path.startswith("mcp/")
                or full_path == "health"
            ):
                return JSONResponse(
                    status_code=404,
                    content={"ok": False, "error": {"code": "NOT_FOUND", "message": "Not found."}},
                )
            candidate = (frontend_dist / full_path).resolve()
            if (
                candidate.is_file()
                and frontend_dist.resolve() in candidate.parents
            ):
                return FileResponse(str(candidate))
            return FileResponse(str(index_html))

    return app


app = create_app()
