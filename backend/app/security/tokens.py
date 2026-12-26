"""JWT access token issuance and strict signature/expiry verification."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
from jwt import ExpiredSignatureError, InvalidTokenError

from app.config import get_settings
from app.errors import AppError


def create_access_token(
    user_id: uuid.UUID,
    *,
    expires_delta: timedelta | None = None,
) -> tuple[str, int]:
    """Issue a signed JWT access token and return (token, expires_in_seconds)."""
    settings = get_settings()
    secret = settings.require_jwt_secret()
    now = datetime.now(UTC)
    delta = (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.jwt_access_token_expire_minutes)
    )
    expires_at = now + delta
    payload = {
        "sub": str(user_id),
        "typ": "access",
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, secret, algorithm=settings.jwt_algorithm)
    return token, max(0, int(delta.total_seconds()))


def decode_access_token(token: str) -> uuid.UUID:
    """Validate signature, expiry, token type, and subject UUID."""
    settings = get_settings()
    secret = settings.require_jwt_secret()
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat", "typ"]},
        )
    except ExpiredSignatureError as exc:
        raise AppError(
            code="TOKEN_EXPIRED",
            message="Authentication token has expired.",
            status_code=401,
        ) from exc
    except InvalidTokenError as exc:
        raise AppError(
            code="TOKEN_INVALID",
            message="Authentication token is invalid.",
            status_code=401,
        ) from exc

    if payload.get("typ") != "access":
        raise AppError(
            code="TOKEN_INVALID",
            message="Authentication token type is invalid.",
            status_code=401,
        )

    raw_sub = payload.get("sub")
    if not isinstance(raw_sub, str):
        raise AppError(
            code="TOKEN_INVALID",
            message="Authentication token subject is invalid.",
            status_code=401,
        )

    try:
        return uuid.UUID(raw_sub)
    except ValueError as exc:
        raise AppError(
            code="TOKEN_INVALID",
            message="Authentication token subject is not a valid user ID.",
            status_code=401,
        ) from exc
