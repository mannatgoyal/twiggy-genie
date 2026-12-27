"""Authenticated chat and conversation REST endpoints (/api/v1/chat*, /conversations*)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from app.agent.context import create_conversation, get_owned_conversation
from app.agent.llm_provider import LLMProvider, build_llm_provider
from app.agent.mcp_bridge import HTTPMCPBridge
from app.agent.orchestrator import (
    HighValueWarningDelivery,
    chunk_response_text,
    get_conversation_detail,
    handle_chat_turn,
    handle_ui_confirm,
    list_conversations,
    persist_delivered_high_value_warning,
)
from app.config import get_settings
from app.db import get_db
from app.errors import AppError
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


def _format_sse_event(event_id: int, event_type: str, data: dict[str, Any]) -> bytes:
    payload = json.dumps(data, ensure_ascii=False)
    return f"id: {event_id}\nevent: {event_type}\ndata: {payload}\n\n".encode("utf-8")


class _WarningTrackingSSEResponse(Response):
    """Stream real-time SSE frames and commit HV warnings strictly before HTTP EOF.

    Ordering guarantee (under pure-ASGI middleware):
    1. Send `message_complete` via ASGI `send(..., more_body=True)`.
       If the client disconnected earlier or `send()` raises, warning is NOT persisted.
    2. Only after `message_complete` send completes without error and without disconnect,
       commit `high_value_warned_preview_id` synchronously in PostgreSQL.
    3. Send the closing empty chunk (`more_body=False`) to end the HTTP response.
       Any client reading to stream EOF observes the warning marker already committed.
    """

    media_type = "text/event-stream"

    def __init__(
        self,
        *,
        db: Session,
        user: User,
        bearer_jwt: str,
        message: str,
        mcp_bridge: HTTPMCPBridge,
        llm_provider: LLMProvider,
        owns_provider: bool,
        conversation_id: uuid.UUID | None,
    ) -> None:
        super().__init__(
            content=b"",
            status_code=200,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        self._db = db
        self._user = user
        self._bearer_jwt = bearer_jwt
        self._message = message
        self._mcp_bridge = mcp_bridge
        self._llm_provider = llm_provider
        self._owns_provider = owns_provider
        self._conversation_id = conversation_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 1. Start SSE HTTP response headers (never include Content-Length: 0 from Response.__init__).
        raw_headers = [
            (k, v)
            for k, v in self.raw_headers
            if k.lower() != b"content-length"
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": raw_headers,
            }
        )

        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        disconnected = False
        send_failed = False
        terminal_sent = False
        message_complete_delivered = False
        deferred_hv_warning: HighValueWarningDelivery | None = None
        conv_id_seen: str | None = str(self._conversation_id) if self._conversation_id else None
        seq = 0

        async def _send_frame(event_type: str, payload: dict[str, Any], *, is_terminal: bool = False) -> bool:
            nonlocal seq, send_failed, terminal_sent
            if disconnected or send_failed or terminal_sent:
                return False
            seq += 1
            frame = _format_sse_event(seq, event_type, payload)
            # For message_complete with a deferred HV warning, keep the response open
            # (`more_body=True`) until PostgreSQL commits the warning marker, then send
            # the closing empty chunk (`more_body=False`) so EOF guarantees persistence.
            hold_open = is_terminal and event_type == "message_complete" and deferred_hv_warning is not None
            try:
                await send(
                    {
                        "type": "http.response.body",
                        "body": frame,
                        "more_body": (not is_terminal) or hold_open,
                    }
                )
            except Exception:
                send_failed = True
                return False
            if is_terminal:
                terminal_sent = True
            return True

        async def _watch_disconnect() -> None:
            nonlocal disconnected
            while True:
                msg = await receive()
                if msg.get("type") == "http.disconnect":
                    disconnected = True
                    await queue.put(None)
                    return

        async def _on_event(event_type: str, payload: dict[str, Any]) -> None:
            nonlocal conv_id_seen
            if event_type == "message_start" and payload.get("conversation_id"):
                conv_id_seen = str(payload["conversation_id"])
            await queue.put((event_type, payload))

        async def _produce() -> None:
            nonlocal deferred_hv_warning
            try:
                output = await handle_chat_turn(
                    self._db,
                    self._user,
                    bearer_jwt=self._bearer_jwt,
                    message=self._message,
                    mcp_bridge=self._mcp_bridge,
                    llm_provider=self._llm_provider,
                    conversation_id=self._conversation_id,
                    on_event=_on_event,
                )
                deferred_hv_warning = output.deferred_hv_warning
                for chunk_seq, delta in enumerate(chunk_response_text(output.response_text)):
                    await queue.put(("text_delta", {"delta": delta, "seq": chunk_seq}))
                await queue.put(
                    (
                        "message_complete",
                        {
                            "conversation_id": output.conversation_id,
                            "message_id": output.assistant_message_id,
                            "user_message_id": output.user_message_id,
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
                    )
                )
            except asyncio.CancelledError:
                raise
            except AppError as exc:
                await queue.put(
                    (
                        "error",
                        {
                            "code": exc.code,
                            "message": exc.message,
                            "retryable": exc.status_code >= 500,
                            "conversation_id": conv_id_seen,
                        },
                    )
                )
            except Exception:
                await queue.put(
                    (
                        "error",
                        {
                            "code": "INTERNAL_ERROR",
                            "message": "An unexpected error occurred. Please try again.",
                            "retryable": False,
                            "conversation_id": conv_id_seen,
                        },
                    )
                )
            finally:
                await queue.put(None)

        watch_task = asyncio.create_task(_watch_disconnect())
        producer_task = asyncio.create_task(_produce())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event_type, payload = item
                is_terminal = event_type in ("message_complete", "error")
                ok = await _send_frame(event_type, payload, is_terminal=is_terminal)
                if not ok:
                    if not producer_task.done():
                        producer_task.cancel()
                    break
                if is_terminal:
                    if (
                        event_type == "message_complete"
                        and not disconnected
                        and not send_failed
                    ):
                        message_complete_delivered = True
                    break

            # Ensure producer completes/cancels cleanly before releasing provider/DB.
            if not producer_task.done():
                producer_task.cancel()
            try:
                await producer_task
            except (asyncio.CancelledError, Exception):
                pass
        finally:
            watch_task.cancel()
            try:
                await watch_task
            except (asyncio.CancelledError, Exception):
                pass
            if self._owns_provider:
                await self._llm_provider.aclose()

        # Commit high-value warning strictly AFTER message_complete ASGI send succeeded
        # and strictly BEFORE closing the HTTP response body (`more_body=False`).
        if deferred_hv_warning is not None and terminal_sent:
            try:
                if message_complete_delivered and not disconnected and not send_failed:
                    persist_delivered_high_value_warning(deferred_hv_warning)
            finally:
                try:
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b"",
                            "more_body": False,
                        }
                    )
                except Exception:
                    pass


@router.post("/chat/stream")
async def chat_turn_stream(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    # Validate conversation ownership BEFORE opening the SSE stream so foreign IDs return HTTP 404.
    if payload.conversation_id is not None:
        get_owned_conversation(db, current_user, payload.conversation_id)

    bearer_jwt = extract_bearer_or_cookie_token(request)
    mcp_bridge = HTTPMCPBridge(_resolve_mcp_url(request))
    provider_override = getattr(request.app.state, "llm_provider", None)
    owns_provider = provider_override is None
    llm_provider = provider_override or build_llm_provider()

    return _WarningTrackingSSEResponse(
        db=db,
        user=current_user,
        bearer_jwt=bearer_jwt,
        message=payload.message,
        mcp_bridge=mcp_bridge,
        llm_provider=llm_provider,
        owns_provider=owns_provider,
        conversation_id=payload.conversation_id,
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
