"""FastAPI application entrypoint for Twiggy Genie (Phase 0)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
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
        """Manage MCP Streamable HTTP session manager and DB pool shutdown."""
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

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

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

    return app


app = create_app()
