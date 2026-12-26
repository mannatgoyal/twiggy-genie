"""FastAPI application entrypoint for Twiggy Genie (Phase 0)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import addresses, auth, cart, orders, profile, restaurants
from app.config import get_settings
from app.db import check_database_connection, dispose_engine
from app.errors import AppError


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and clean database pool shutdown."""
    try:
        yield
    finally:
        dispose_engine()


def create_app() -> FastAPI:
    """Create and configure the FastAPI instance."""
    settings = get_settings()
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

    return app


app = create_app()
