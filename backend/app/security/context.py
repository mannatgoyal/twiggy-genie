"""Request-scoped authenticated user context (reused by MCP auth in Phase 5)."""

import uuid
from contextvars import ContextVar, Token

_current_user_id: ContextVar[uuid.UUID | None] = ContextVar(
    "current_user_id",
    default=None,
)


def set_current_user_id(user_id: uuid.UUID) -> Token[uuid.UUID | None]:
    return _current_user_id.set(user_id)


def reset_current_user_id(token: Token[uuid.UUID | None]) -> None:
    _current_user_id.reset(token)


def get_context_user_id() -> uuid.UUID | None:
    return _current_user_id.get()
