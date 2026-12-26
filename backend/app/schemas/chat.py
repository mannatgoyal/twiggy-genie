"""Chat and conversation REST DTOs (extra fields forbidden; no user_id inputs)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=1000)
    conversation_id: uuid.UUID | None = None


class ChatConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(pattern=r"^cnf_[A-Za-z0-9_-]{16,128}$")
    conversation_id: uuid.UUID | None = None
    high_value_confirmed: bool = False
    payment_method: Literal["COD"] = "COD"


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=120)
