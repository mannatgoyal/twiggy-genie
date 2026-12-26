"""Authenticated chat and conversation REST endpoints (/api/v1/chat*, /conversations*)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from app.agent.context import create_conversation
from app.agent.llm_provider import build_llm_provider
from app.agent.mcp_bridge import HTTPMCPBridge
from app.agent.orchestrator import (
    HighValueWarningDelivery,
    get_conversation_detail,
    handle_chat_turn,
    handle_ui_confirm,
    list_conversations,
    persist_delivered_high_value_warning,
)
from app.config import get_settings
from app.db import get_db
from app.models.users import User
from app.schemas.chat import ChatConfirmRequest, ChatRequest, ConversationCreateRequest
from app.security.deps import extract_bearer_or_cookie_token, get_current_user

router = APIRouter(prefix="/api/v1", tags=["chat"])


class _WarningTrackingJSONResponse(JSONResponse):
    """Persist high-value warning ONLY after ASGI sends the complete HTTP response."""

    def __init__(
        self,
        content: dict,
        *,
        status_code: int = 200,
        deferred_hv_warning: HighValueWarningDelivery | None = None,
    ) -> None:
        super().__init__(content=content, status_code=status_code)
        self._deferred_hv_warning = deferred_hv_warning

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        body_sent = False

        async def _tracking_send(message: dict) -> None:
            nonlocal body_sent
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False):
                body_sent = True

        await super().__call__(scope, receive, _tracking_send)
        if body_sent and self._deferred_hv_warning is not None:
            persist_delivered_high_value_warning(self._deferred_hv_warning)


def _resolve_mcp_url(request: Request) -> str:
    override = getattr(request.app.state, "mcp_url", None)
    if isinstance(override, str) and override.strip():
        return override.strip()
    settings = get_settings()
    if settings.mcp_internal_url.strip():
        return settings.mcp_internal_url.strip()
    return f"http://{settings.app_host}:{settings.app_port}/mcp"


@router.post("/chat")
async def chat_turn(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JSONResponse:
    bearer_jwt = extract_bearer_or_cookie_token(request)
    mcp_bridge = HTTPMCPBridge(_resolve_mcp_url(request))

    provider_override = getattr(request.app.state, "llm_provider", None)
    owns_provider = provider_override is None
    llm_provider = provider_override or build_llm_provider()
    try:
        output = await handle_chat_turn(
            db,
            current_user,
            bearer_jwt=bearer_jwt,
            message=payload.message,
            mcp_bridge=mcp_bridge,
            llm_provider=llm_provider,
            conversation_id=payload.conversation_id,
        )
    finally:
        if owns_provider:
            await llm_provider.aclose()

    return _WarningTrackingJSONResponse(
        content={
            "ok": True,
            "data": {
                "conversation_id": output.conversation_id,
                "response": output.response_text,
                "action_kind": output.action_kind,
                "reason_code": output.reason_code,
                "extracted_intent": output.extracted_intent,
                "mcp_calls": output.mcp_calls,
                "pending_confirmation": output.pending_confirmation,
                "order": output.order,
                "requires_confirmation": output.requires_confirmation,
                "requires_high_value_confirm": output.requires_high_value_confirm,
            },
        },
        deferred_hv_warning=output.deferred_hv_warning,
    )


@router.post("/chat/confirm", status_code=201)
async def chat_confirm(
    payload: ChatConfirmRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    bearer_jwt = extract_bearer_or_cookie_token(request)
    mcp_bridge = HTTPMCPBridge(_resolve_mcp_url(request))
    order_data = await handle_ui_confirm(
        db,
        current_user,
        bearer_jwt=bearer_jwt,
        mcp_bridge=mcp_bridge,
        confirmation_id=payload.confirmation_id,
        high_value_confirmed=payload.high_value_confirmed,
        payment_method=payload.payment_method,
        conversation_id=payload.conversation_id,
    )
    return {"ok": True, "data": order_data}


@router.get("/conversations")
def get_conversations(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": list_conversations(db, current_user)}


@router.post("/conversations", status_code=201)
def new_conversation(
    payload: ConversationCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    conv = create_conversation(db, current_user, title=payload.title)
    return {
        "ok": True,
        "data": {
            "id": str(conv.id),
            "title": conv.title,
            "created_at": conv.created_at.isoformat() if conv.created_at else None,
        },
    }


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": get_conversation_detail(db, current_user, conversation_id)}
