"""Strict Bearer-JWT ASGI middleware protecting the /mcp endpoint.

Unlike browser UI endpoints, /mcp NEVER falls back to cookies: every HTTP
request must carry a valid, unexpired `Authorization: Bearer <jwt>` whose
subject resolves to an existing User row in PostgreSQL.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from starlette.types import Receive, Scope, Send

from app.db import get_session_factory
from app.errors import AppError
from app.models.users import User
from app.security.context import reset_current_user_id, set_current_user_id
from app.security.tokens import decode_access_token


async def _send_json_error(send: Send, exc: AppError) -> None:
    body = json.dumps(exc.to_payload()).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": exc.status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"www-authenticate", b"Bearer"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _extract_bearer_token(scope: Scope) -> str:
    raw_headers: list[tuple[bytes, bytes]] = scope.get("headers") or []
    auth_values = [
        value.decode("latin-1")
        for key, value in raw_headers
        if key.lower() == b"authorization"
    ]
    if not auth_values:
        raise AppError(
            code="AUTHENTICATION_REQUIRED",
            message="Authorization: Bearer <jwt> header is required for /mcp.",
            status_code=401,
        )
    if len(auth_values) > 1:
        raise AppError(
            code="TOKEN_INVALID",
            message="Multiple Authorization headers are not allowed.",
            status_code=401,
        )
    parts = auth_values[0].split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError(
            code="TOKEN_INVALID",
            message="Authorization header must use Bearer <token> format.",
            status_code=401,
        )
    return parts[1].strip()


class MCPBearerAuthASGIApp:
    """ASGI wrapper validating Bearer JWT and setting request-scoped user ContextVar."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        try:
            token = _extract_bearer_token(scope)
            user_id = decode_access_token(token)
            session = get_session_factory()()
            try:
                exists = session.scalar(select(User.id).where(User.id == user_id))
            finally:
                session.close()
            if exists is None:
                raise AppError(
                    code="TOKEN_INVALID",
                    message="Authenticated user does not exist.",
                    status_code=401,
                )
        except AppError as exc:
            await _send_json_error(send, exc)
            return

        ctx_token = set_current_user_id(user_id)
        try:
            await self._app(scope, receive, send)
        finally:
            reset_current_user_id(ctx_token)
