"""End-to-end Phase 6 chat orchestrator connecting extraction, routing, MCP, and responses.

Request lifecycle:
1. Validate user-owned conversation (or create one).
2. Reconcile persisted `ConversationContext` against live PostgreSQL state.
3. Fetch live cart snapshot via authenticated MCP `view_cart`.
4. Run Phase 3 `extract_intent(...)` (conversational context only; zero profile defaults or secrets).
5. Look up active owned `OrderPreview` metadata (never exposing raw token hash).
6. Run Phase 4 deterministic `route_intent(...)`.
7. Execute planned MCP calls through `HTTPMCPBridge` OR execute second-turn
   `confirm_pending_preview_for_user(...)` via Phase 2's shared confirmation service.
8. Render deterministic grounded response text (never exposing raw `cnf_...` tokens).
9. Persist user + assistant messages (redacted traces) and updated context safely.
   - IMPORTANT: `high_value_warned_preview_id` is NEVER persisted during step 9.
     It is persisted solely by `record_high_value_warning_delivered(...)` AFTER the
     HTTP response containing the actual `₹{total}` warning is sent to the user.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.context import (
    CartSnapshot,
    ConversationContext,
    UserProfileSnapshot,
    clear_context_on_cancel,
    clear_preview_context,
    create_conversation,
    get_owned_conversation,
    load_conversation_context,
    record_high_value_warning_delivered,
    record_order_placed_context,
    save_conversation_context,
)
from app.agent.dispatcher import dispatch_decision
from app.agent.extractor import extract_intent
from app.agent.llm_provider import LLMProvider
from app.agent.mcp_bridge import HTTPMCPBridge
from app.agent.response_generator import generate_response_text, render_order
from app.agent.router import RoutingDecision, route_intent
from app.config import get_settings
from app.db import get_session_factory
from app.errors import AppError
from app.models.commerce import OrderPreview
from app.models.conversations import Conversation, Message
from app.models.users import User
from app.services import orders as order_service


logger = logging.getLogger(__name__)
EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]

_SENSITIVE_KEYS = frozenset(
    {
        "confirmation_id",
        "token_hash",
        "access_token",
        "jwt",
        "bearer_token",
        "authorization",
        "password",
    }
)


def _redact_sensitive_fields(obj: Any) -> Any:
    """Recursively strip plaintext confirmation tokens and secrets before emission/persistence."""
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if k.lower() in _SENSITIVE_KEYS else _redact_sensitive_fields(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_sensitive_fields(item) for item in obj]
    return obj


def _summarize_tool_result(tool_name: str, env: dict[str, Any]) -> str:
    """Produce a concise, non-sensitive summary string for live tool_result events."""
    if not env.get("ok"):
        err = env.get("error") or {}
        code = str(err.get("code") or "TOOL_ERROR")
        return f"Failed ({code})"
    data = env.get("data") or {}
    if tool_name == "search_restaurants":
        return f"Found {len(data.get('restaurants') or [])} restaurant(s)"
    if tool_name == "get_menu":
        return f"Loaded {len(data.get('dishes') or [])} dish(es)"
    if tool_name == "add_to_cart":
        return f"Cart updated ({data.get('item_count', 0)} item(s))"
    if tool_name == "swap_cart_item":
        return "Cart item swapped"
    if tool_name == "view_cart":
        return f"Cart loaded ({data.get('item_count', 0)} item(s))"
    if tool_name == "preview_order":
        return f"Preview ready (₹{data.get('total_amount')})"
    if tool_name == "place_order":
        return f"Order placed ({data.get('order_code')})"
    if tool_name == "track_order":
        return f"Order status: {data.get('status')}"
    if tool_name == "cancel_order":
        return f"Order cancelled ({data.get('order_code')})"
    return "Completed"


def chunk_response_text(text: str, max_chars: int = 40) -> list[str]:
    """Split deterministic response text into small readable chunks preserving exact text."""
    if not text:
        return []
    tokens = re.findall(r"\S+\s*|\s+", text)
    chunks: list[str] = []
    buf = ""
    for tok in tokens:
        if buf and len(buf) + len(tok) > max_chars:
            chunks.append(buf)
            buf = tok
        else:
            buf += tok
    if buf:
        chunks.append(buf)
    return chunks


async def _emit(on_event: EventCallback | None, event_type: str, payload: dict[str, Any]) -> None:
    if on_event is not None:
        await on_event(event_type, payload)


def _get_active_preview_metadata(
    db: Session,
    user: User,
    preview_id_str: str | None,
) -> tuple[str | None, int | None, bool]:
    if not preview_id_str:
        return None, None, False
    try:
        preview_uuid = uuid.UUID(preview_id_str)
    except ValueError:
        return None, None, False
    now = datetime.now(UTC)
    row = db.scalar(
        select(OrderPreview).where(
            OrderPreview.id == preview_uuid,
            OrderPreview.user_id == user.id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.invalidated_at.is_(None),
            OrderPreview.expires_at > now,
        )
    )
    if row is None:
        return None, None, False
    return str(row.id), row.total_amount, bool(row.requires_high_value_confirm)


@dataclass(frozen=True)
class HighValueWarningDelivery:
    """Deferred callback descriptor executed ONLY after HTTP response delivery."""

    user_id: uuid.UUID
    conversation_id: uuid.UUID
    preview_id: str
    delivered_message: str


@dataclass(frozen=True)
class ChatTurnOutput:
    """Structured result returned by `/api/v1/chat` and `/api/v1/chat/stream`."""

    conversation_id: str
    response_text: str
    action_kind: str
    reason_code: str
    extracted_intent: dict[str, Any]
    mcp_calls: list[dict[str, Any]]
    pending_confirmation: dict[str, Any] | None
    order: dict[str, Any] | None
    requires_confirmation: bool
    requires_high_value_confirm: bool
    deferred_hv_warning: HighValueWarningDelivery | None = None
    user_message_id: str | None = None
    assistant_message_id: str | None = None


def persist_delivered_high_value_warning(delivery: HighValueWarningDelivery) -> None:
    """Execute post-response persistence of high_value_warned_preview_id."""
    session = get_session_factory()()
    try:
        user = session.scalar(select(User).where(User.id == delivery.user_id))
        if user is None:
            return
        ctx = load_conversation_context(session, user, delivery.conversation_id)
        record_high_value_warning_delivered(
            session,
            user,
            delivery.conversation_id,
            ctx,
            preview_id=delivery.preview_id,
            delivered_message=delivery.delivered_message,
        )
    except AppError as exc:
        session.rollback()
        logger.warning(
            "high_value_warning_persistence_rejected",
            extra={
                "conversation_id": str(delivery.conversation_id),
                "preview_id": delivery.preview_id,
                "user_id": str(delivery.user_id),
                "error_code": exc.code,
            },
        )
    except SQLAlchemyError as exc:
        session.rollback()
        logger.warning(
            "high_value_warning_persistence_db_error",
            extra={
                "conversation_id": str(delivery.conversation_id),
                "preview_id": delivery.preview_id,
                "user_id": str(delivery.user_id),
                "error_type": type(exc).__name__,
            },
        )
    finally:
        session.close()


def _apply_tool_context_updates(
    ctx: ConversationContext,
    user: User,
    tool_results: list[dict[str, Any]],
) -> ConversationContext:
    """Update conversation context strictly from successful MCP tool outputs."""
    updated = ctx
    for tr in tool_results:
        env = tr["response"]
        if not env.get("ok"):
            continue
        tool_name = tr["tool_name"]
        data = env.get("data") or {}
        if tool_name == "search_restaurants":
            rests = data.get("restaurants") or []
            updated = updated.model_copy(
                update={
                    "last_listed_restaurant_ids": [r["id"] for r in rests if "id" in r],
                }
            )
        elif tool_name == "get_menu":
            rest = data.get("restaurant") or {}
            dishes = data.get("dishes") or []
            updates: dict[str, Any] = {
                "last_listed_dish_ids": [d["id"] for d in dishes if "id" in d],
            }
            if (
                rest.get("id")
                and rest.get("is_open") is True
                and str(rest.get("city", "")).lower() == user.city.lower()
            ):
                updates["selected_restaurant_id"] = rest["id"]
            updated = updated.model_copy(update=updates)
        elif tool_name == "add_to_cart":
            updated = clear_preview_context(updated)
            dish_id = (tr.get("arguments") or {}).get("dish_id")
            if dish_id:
                updated = updated.model_copy(update={"last_referenced_dish_id": dish_id})
        elif tool_name == "swap_cart_item":
            updated = clear_preview_context(updated)
            swapped_to = data.get("swapped_to") or {}
            if swapped_to.get("dish_id"):
                updated = updated.model_copy(
                    update={"last_referenced_dish_id": swapped_to["dish_id"]}
                )
        elif tool_name == "preview_order":
            if data.get("preview_id"):
                updated = updated.model_copy(
                    update={
                        "pending_preview_id": str(data["preview_id"]),
                        # New preview ALWAYS clears any prior high-value warning binding.
                        "high_value_warned_preview_id": None,
                    }
                )
        elif tool_name == "track_order":
            if data.get("order_id"):
                updated = updated.model_copy(
                    update={
                        "last_order_id": str(data["order_id"]),
                        "last_order_code": data.get("order_code"),
                    }
                )
        elif tool_name == "cancel_order":
            updated = clear_context_on_cancel(updated)
    return updated


async def handle_chat_turn(
    db: Session,
    user: User,
    *,
    bearer_jwt: str,
    message: str,
    mcp_bridge: HTTPMCPBridge,
    llm_provider: LLMProvider,
    conversation_id: uuid.UUID | None = None,
    on_event: EventCallback | None = None,
) -> ChatTurnOutput:
    """Execute one complete conversational turn over real `/mcp` and PostgreSQL."""
    settings = get_settings()
    user_msg_id = uuid.uuid4()
    assistant_msg_id = uuid.uuid4()

    if conversation_id is not None:
        conv = get_owned_conversation(db, user, conversation_id)
    else:
        title = message.strip()[:60] or "New conversation"
        conv = create_conversation(db, user, title=title)

    await _emit(
        on_event,
        "message_start",
        {
            "conversation_id": str(conv.id),
            "user_message_id": str(user_msg_id),
            "assistant_message_id": str(assistant_msg_id),
            "timestamp": datetime.now(UTC).isoformat(),
        },
    )

    # 1. Reconcile context against live PostgreSQL state.
    ctx = load_conversation_context(db, user, conv.id, reconcile=True)

    # 2. Fetch live cart snapshot via authenticated MCP `view_cart`.
    await _emit(
        on_event,
        "status",
        {"stage": "loading_cart", "label": "Checking your cart…"},
    )
    cart_env = await mcp_bridge.execute_tool("view_cart", {}, bearer_jwt=bearer_jwt)
    if not cart_env.get("ok"):
        err = cart_env.get("error") or {}
        raise AppError(
            code=str(err.get("code") or "MCP_CART_ERROR"),
            message=str(err.get("message") or "Could not load cart via MCP."),
            status_code=502,
        )
    cart_snapshot = CartSnapshot.from_cart_view(cart_env["data"])

    # 3. Extract explicit utterance intent (zero profile defaults, zero tokens).
    await _emit(
        on_event,
        "status",
        {"stage": "extracting_intent", "label": "Understanding your request…"},
    )
    extraction = await extract_intent(
        llm_provider,
        message,
        compact_context=ctx.to_prompt_context(cart_snapshot),
        max_tokens=settings.llm_max_tokens,
        temperature=settings.llm_temperature,
    )

    # 4. Look up authoritative active preview metadata for this conversation.
    active_preview_id, active_preview_total, active_preview_hv = (
        _get_active_preview_metadata(db, user, ctx.pending_preview_id)
    )

    # 5. Deterministic Phase 4 routing.
    await _emit(
        on_event,
        "status",
        {"stage": "routing", "label": "Validating safety rules and route…"},
    )
    profile_snapshot = UserProfileSnapshot.from_user_model(user)
    decision: RoutingDecision = route_intent(
        extraction,
        profile=profile_snapshot,
        context=ctx,
        cart=cart_snapshot,
        raw_user_message=message,
        active_preview_id=active_preview_id,
        active_preview_total=active_preview_total,
        active_preview_requires_high_value=active_preview_hv,
    )

    # 6. Execute either shared second-turn confirmation OR validated MCP calls.
    tool_results: list[dict[str, Any]] = []
    order_result: dict[str, Any] | None = None
    pending_confirmation_card: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    next_ctx = ctx

    if decision.action_kind == "confirm_order" and decision.pending_confirmation is not None:
        await _emit(
            on_event,
            "status",
            {"stage": "confirming", "label": "Confirming your pending order…"},
        )
        pc = decision.pending_confirmation
        try:
            order_result = order_service.confirm_pending_preview_for_user(
                db,
                user,
                expected_preview_id=uuid.UUID(pc.expected_preview_id),
                high_value_confirmed=pc.high_value_confirmed,
                payment_method=pc.payment_method,
            )
            next_ctx = record_order_placed_context(
                next_ctx,
                order_id=order_result["order_id"],
                order_code=order_result["order_code"],
            )
        except AppError as exc:
            error_code = exc.code
            error_message = exc.message
    elif decision.tool_calls:
        await _emit(
            on_event,
            "status",
            {
                "stage": "executing_tools",
                "label": f"Running {len(decision.tool_calls)} MCP tool(s)…",
            },
        )

        async def _on_tool_start(
            call_index: int,
            tool_name: str,
            safe_args: dict[str, Any],
            read_only: bool,
        ) -> None:
            await _emit(
                on_event,
                "tool_start",
                {
                    "call_index": call_index,
                    "tool_name": tool_name,
                    "arguments": _redact_sensitive_fields(safe_args),
                    "read_only": read_only,
                },
            )

        async def _on_tool_result(
            call_index: int,
            tool_name: str,
            env: dict[str, Any],
            read_only: bool,
        ) -> None:
            err = env.get("error") or {}
            await _emit(
                on_event,
                "tool_result",
                {
                    "call_index": call_index,
                    "tool_name": tool_name,
                    "ok": bool(env.get("ok")),
                    "error_code": str(err.get("code")) if not env.get("ok") and err.get("code") else None,
                    "read_only": read_only,
                    "summary": _summarize_tool_result(tool_name, env),
                },
            )

        dispatched = await dispatch_decision(
            decision,
            mcp_bridge,
            bearer_jwt=bearer_jwt,
            on_tool_start=_on_tool_start if on_event is not None else None,
            on_tool_result=_on_tool_result if on_event is not None else None,
        )
        tool_results = dispatched.tool_results
        if dispatched.ok:
            next_ctx = _apply_tool_context_updates(next_ctx, user, tool_results)
            for tr in tool_results:
                if tr["tool_name"] == "preview_order" and tr["response"].get("ok"):
                    pending_confirmation_card = tr["response"]["data"]
                elif tr["tool_name"] == "track_order" and tr["response"].get("ok"):
                    order_result = None  # already rendered from tool_results
        else:
            error_code = dispatched.error_code
            error_message = dispatched.error_message

    # 7. Apply non-sensitive router context updates (never auto-persists HV warning).
    if decision.context_updates and error_code is None:
        allowed_updates = {
            k: v
            for k, v in decision.context_updates.items()
            if k in ConversationContext.model_fields and k != "high_value_warned_preview_id"
        }
        if allowed_updates:
            next_ctx = next_ctx.model_copy(update=allowed_updates)

    # 8. Deterministic grounded response text (zero leaked tokens or internals).
    response_text = generate_response_text(
        decision,
        tool_results,
        order_result=order_result,
        error_code=error_code,
        error_message=error_message,
    )

    # 9. Defer high-value warning persistence strictly until AFTER response delivery!
    deferred_hv: HighValueWarningDelivery | None = None
    hv_preview_for_delivery: str | None = None
    if (
        decision.reason_code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        and active_preview_id is not None
        and active_preview_total is not None
        and f"₹{active_preview_total}" in response_text
    ):
        hv_preview_for_delivery = active_preview_id
    elif (
        pending_confirmation_card is not None
        and pending_confirmation_card.get("requires_high_value_confirm")
        and pending_confirmation_card.get("preview_id")
        and f"₹{pending_confirmation_card['total_amount']}" in response_text
    ):
        hv_preview_for_delivery = str(pending_confirmation_card["preview_id"])

    if hv_preview_for_delivery is not None:
        deferred_hv = HighValueWarningDelivery(
            user_id=user.id,
            conversation_id=conv.id,
            preview_id=hv_preview_for_delivery,
            delivered_message=response_text,
        )

    redacted_mcp_calls = _redact_sensitive_fields(tool_results)
    extracted_dict = extraction.result.model_dump(mode="json")

    # Persist messages + updated context cleanly in one transaction.
    await _emit(
        on_event,
        "status",
        {"stage": "persisting", "label": "Saving conversation…"},
    )
    user_msg = Message(
        id=user_msg_id,
        conversation_id=conv.id,
        role="user",
        content=message.strip(),
        extracted_intent=extracted_dict,
    )
    assistant_msg = Message(
        id=assistant_msg_id,
        conversation_id=conv.id,
        role="assistant",
        content=response_text,
        mcp_calls=redacted_mcp_calls or None,
        metadata_={
            "action_kind": decision.action_kind,
            "reason_code": decision.reason_code,
            "extraction_ok": extraction.ok,
            "extraction_attempts": extraction.attempts,
            "extraction_error": extraction.error_code,
        },
    )
    conv_row = get_owned_conversation(db, user, conv.id)
    conv_row.context = ConversationContext.model_validate(next_ctx.model_dump()).to_storage_dict()
    db.add(user_msg)
    db.add(assistant_msg)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    return ChatTurnOutput(
        conversation_id=str(conv.id),
        response_text=response_text,
        action_kind=decision.action_kind,
        reason_code=decision.reason_code,
        extracted_intent=extracted_dict,
        mcp_calls=redacted_mcp_calls,
        pending_confirmation=pending_confirmation_card,
        order=order_result,
        requires_confirmation=bool(
            decision.requires_confirmation or pending_confirmation_card is not None
        ),
        requires_high_value_confirm=bool(
            decision.requires_high_value_confirm
            or (pending_confirmation_card or {}).get("requires_high_value_confirm", False)
        ),
        deferred_hv_warning=deferred_hv,
        user_message_id=str(user_msg_id),
        assistant_message_id=str(assistant_msg_id),
    )


async def handle_ui_confirm(
    db: Session,
    user: User,
    *,
    bearer_jwt: str,
    mcp_bridge: HTTPMCPBridge,
    confirmation_id: str,
    high_value_confirmed: bool = False,
    payment_method: str = "COD",
    conversation_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Explicit UI confirmation redeeming `confirmation_id` through real MCP `place_order`."""
    conv: Conversation | None = None
    if conversation_id is not None:
        conv = get_owned_conversation(db, user, conversation_id)

    env = await mcp_bridge.execute_tool(
        "place_order",
        {
            "confirmation_id": confirmation_id,
            "high_value_confirmed": high_value_confirmed,
            "payment_method": payment_method,
        },
        bearer_jwt=bearer_jwt,
    )
    if not env.get("ok"):
        err = env.get("error") or {}
        raise AppError(
            code=str(err.get("code") or "ORDER_CONFIRMATION_FAILED"),
            message=str(err.get("message") or "Order confirmation failed."),
            status_code=409,
            details=err.get("details") or {},
        )

    order_data = env["data"]
    if conv is not None:
        ctx = load_conversation_context(db, user, conv.id, reconcile=True)
        updated_ctx = record_order_placed_context(
            ctx,
            order_id=order_data["order_id"],
            order_code=order_data["order_code"],
        )
        text = render_order(order_data, heading="Order placed")
        conv.context = updated_ctx.to_storage_dict()
        db.add(
            Message(
                conversation_id=conv.id,
                role="assistant",
                content=text,
                mcp_calls=[
                    {
                        "tool_name": "place_order",
                        "arguments": _redact_sensitive_fields(
                            {
                                "confirmation_id": confirmation_id,
                                "high_value_confirmed": high_value_confirmed,
                                "payment_method": payment_method,
                            }
                        ),
                        "read_only": False,
                        "response": {"ok": True, "data": {"order_code": order_data["order_code"]}},
                    }
                ],
                metadata_={"action_kind": "confirm_order", "reason_code": "UI_CONFIRM_ORDER"},
            )
        )
        try:
            db.commit()
        except SQLAlchemyError:
            # MCP `place_order` already committed authoritatively in PostgreSQL.
            # Roll back only the chat-history write so the caller still receives
            # the real placed order; `reconcile_conversation_context` clears stale
            # preview/warning state on the next turn.
            db.rollback()
            order_data = {
                **order_data,
                "history_sync_warning": (
                    "Order was placed successfully, but conversation history could not be updated. "
                    "Context will reconcile automatically on your next message."
                ),
            }

    return order_data


def list_conversations(db: Session, user: User) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
    ).all()
    return [
        {
            "id": str(c.id),
            "title": c.title,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        }
        for c in rows
    ]


def get_conversation_detail(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
) -> dict[str, Any]:
    conv = get_owned_conversation(db, user, conversation_id)
    reconciled = load_conversation_context(db, user, conv.id, reconcile=True)
    msgs = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv.id)
        .order_by(Message.created_at.asc())
    ).all()
    return {
        "id": str(conv.id),
        "title": conv.title,
        "context": reconciled.to_storage_dict(),
        "messages": [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "extracted_intent": m.extracted_intent,
                "mcp_calls": m.mcp_calls,
                "metadata": m.metadata_,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
    }
