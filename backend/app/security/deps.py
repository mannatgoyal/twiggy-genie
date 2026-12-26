"""FastAPI authentication dependency resolving the authenticated User."""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db import get_db
from app.errors import AppError
from app.models.users import User
from app.security.tokens import decode_access_token


def extract_bearer_or_cookie_token(request: Request) -> str:
    """Extract JWT from Authorization: Bearer header or configured HttpOnly cookie."""
    auth_header = request.headers.get("Authorization")
    if auth_header is not None:
        parts = auth_header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AppError(
                code="TOKEN_INVALID",
                message="Authorization header must use Bearer <token> format.",
                status_code=401,
            )
        return parts[1].strip()

    settings = get_settings()
    cookie_token = request.cookies.get(settings.auth_cookie_name)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()

    raise AppError(
        code="AUTHENTICATION_REQUIRED",
        message="Authentication token is required.",
        status_code=401,
    )


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """Validate JWT and return the persisted authenticated User row."""
    token = extract_bearer_or_cookie_token(request)
    user_id = decode_access_token(token)
    user = db.scalar(
        select(User)
        .options(selectinload(User.allergens))
        .where(User.id == user_id)
    )
    if user is None:
        raise AppError(
            code="TOKEN_INVALID",
            message="Authenticated user does not exist.",
            status_code=401,
        )
    return user
