"""Typed conversation-context persistence and authoritative DB snapshot models.

Authoritative user profile data (`UserProfileSnapshot`), cart state (`CartSnapshot`),
and live DB reconciliation (`reconcile_conversation_context`) come exclusively from
PostgreSQL — persisted context is never trusted over live database state.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models.catalog import Dish, Restaurant
from app.models.commerce import Order, OrderPreview
from app.models.conversations import Conversation
from app.models.users import User


class UserProfileSnapshot(BaseModel):
    """Immutable authoritative user profile loaded from PostgreSQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: uuid.UUID
    city: str
    diet: str
    allergens: frozenset[str] = Field(default_factory=frozenset)
    budget_default: int | None = None

    @classmethod
    def from_user_model(cls, user: User) -> UserProfileSnapshot:
        return cls(
            user_id=user.id,
            city=user.city,
            diet=user.diet,
            allergens=frozenset(a.code for a in user.allergens),
            budget_default=user.budget_default,
        )


class CartItemSnapshot(BaseModel):
    """Live cart line item snapshot loaded from PostgreSQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dish_id: str
    name: str
    quantity: int = Field(ge=1, le=50)
    unit_price: int = Field(gt=0)


class CartSnapshot(BaseModel):
    """Live user cart snapshot loaded from PostgreSQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    restaurant_id: str | None = None
    items: tuple[CartItemSnapshot, ...] = ()

    @property
    def item_count(self) -> int:
        return sum(i.quantity for i in self.items)

    @property
    def distinct_dish_count(self) -> int:
        return len(self.items)

    @property
    def subtotal(self) -> int:
        return sum(i.unit_price * i.quantity for i in self.items)

    @classmethod
    def from_cart_view(cls, cart_view: dict[str, Any]) -> CartSnapshot:
        raw_items = cart_view.get("items") or []
        return cls(
            restaurant_id=cart_view.get("restaurant_id"),
            items=tuple(
                CartItemSnapshot(
                    dish_id=str(it["dish_id"]),
                    name=str(it["name"]),
                    quantity=int(it["quantity"]),
                    unit_price=int(it["unit_price"]),
                )
                for it in raw_items
            ),
        )


class ConversationContext(BaseModel):
    """Structured routing state stored in `conversations.context` JSONB.

    Intentionally forbids untrusted merchant descriptions, raw confirmation
    tokens, JWTs, or user_id overrides.
    """

    model_config = ConfigDict(extra="forbid")

    selected_restaurant_id: str | None = None
    last_listed_restaurant_ids: list[str] = Field(default_factory=list)
    last_listed_dish_ids: list[str] = Field(default_factory=list)
    last_referenced_dish_id: str | None = None
    last_order_id: str | None = None
    last_order_code: str | None = None
    pending_preview_id: str | None = None
    # Bound to the exact preview UUID for which the warning + actual total was shown.
    high_value_warned_preview_id: str | None = None
    pending_clarification: str | None = None

    def to_storage_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def to_prompt_context(self, cart: CartSnapshot) -> dict[str, Any]:
        """Return compact conversational-only summary safe for Phase 3 extractor.

        Never includes authoritative profile defaults (city, diet, allergens) or
        raw confirmation tokens.
        """
        return {
            "selected_restaurant_id": self.selected_restaurant_id,
            "cart_item_count": cart.item_count,
            "cart_items": [
                {"name": item.name, "qty": item.quantity} for item in cart.items[:5]
            ],
            "has_pending_preview": bool(self.pending_preview_id),
            "last_order_code": self.last_order_code,
        }


def clear_preview_context(context: ConversationContext) -> ConversationContext:
    """Clear pending preview and its bound high-value warning (e.g. cart mutation/expiry)."""
    return context.model_copy(
        update={
            "pending_preview_id": None,
            "high_value_warned_preview_id": None,
        }
    )


def record_order_placed_context(
    context: ConversationContext,
    *,
    order_id: str,
    order_code: str,
) -> ConversationContext:
    """Clear preview/high-value warning state and record the placed order reference."""
    return context.model_copy(
        update={
            "pending_preview_id": None,
            "high_value_warned_preview_id": None,
            "last_order_id": order_id,
            "last_order_code": order_code,
            "pending_clarification": None,
        }
    )


def clear_context_on_cancel(context: ConversationContext) -> ConversationContext:
    """Clear any stale preview/warning state when an order is cancelled."""
    return clear_preview_context(context)


def record_high_value_warning_delivered(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
    context: ConversationContext,
    *,
    preview_id: str,
    delivered_message: str,
) -> ConversationContext:
    """Persist `high_value_warned_preview_id` ONLY after warning delivery.

    Phase 6 orchestration contract:
    1. Router emits `HIGH_VALUE_CONFIRMATION_REQUIRED` with `context_updates={}`
       so callers can never accidentally persist the warning before sending it.
    2. Only AFTER the response containing the exact `₹{preview.total_amount}`
       warning has been sent/recorded for the user may Phase 6 call this helper.
    3. Fails closed if the preview is missing/foreign/expired/invalidated/consumed,
       not high-value, or if `delivered_message` omits the actual `₹{total}` amount.
    """
    try:
        preview_uuid = uuid.UUID(preview_id)
    except ValueError as exc:
        raise AppError(
            code="NO_PENDING_PREVIEW",
            message="Invalid preview identifier for high-value warning.",
            status_code=400,
        ) from exc

    now = datetime.now(UTC)
    preview = db.scalar(
        select(OrderPreview).where(
            OrderPreview.id == preview_uuid,
            OrderPreview.user_id == user.id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.invalidated_at.is_(None),
            OrderPreview.expires_at > now,
        )
    )
    if preview is None:
        raise AppError(
            code="NO_PENDING_PREVIEW",
            message="Cannot record high-value warning for an inactive or foreign preview.",
            status_code=409,
        )
    if not preview.requires_high_value_confirm:
        raise AppError(
            code="HIGH_VALUE_WARNING_NOT_APPLICABLE",
            message="Preview does not require high-value confirmation.",
            status_code=409,
        )
    expected_total_token = f"₹{preview.total_amount}"
    if expected_total_token not in delivered_message:
        raise AppError(
            code="HIGH_VALUE_WARNING_MISSING_TOTAL",
            message=(
                f"Cannot record high-value warning delivery without the actual total "
                f"({expected_total_token}) in the delivered message."
            ),
            status_code=400,
        )

    updated = context.model_copy(
        update={
            "pending_preview_id": str(preview.id),
            "high_value_warned_preview_id": str(preview.id),
        }
    )
    return save_conversation_context(db, user, conversation_id, updated)


def reconcile_conversation_context(
    db: Session,
    user: User,
    context: ConversationContext,
) -> ConversationContext:
    """Revalidate all persisted references against live PostgreSQL state.

    Clears closed/cross-city/missing restaurants, missing/cross-city/foreign-scoped
    dishes, expired/invalidated/consumed/foreign previews, orphaned high-value
    warning bindings, and foreign/missing order references.
    """
    user_city_lower = user.city.strip().lower()
    now = datetime.now(UTC)

    # 1. Revalidate selected restaurant (must exist, match user city, and be open).
    selected_rest_id = context.selected_restaurant_id
    if selected_rest_id:
        rest = db.scalar(select(Restaurant).where(Restaurant.id == selected_rest_id))
        if (
            rest is None
            or rest.city.strip().lower() != user_city_lower
            or not rest.is_open
        ):
            selected_rest_id = None

    # 2. Revalidate listed restaurant IDs (exist & match user city).
    valid_listed_rests: list[str] = []
    if context.last_listed_restaurant_ids:
        rows = db.scalars(
            select(Restaurant).where(Restaurant.id.in_(context.last_listed_restaurant_ids))
        ).all()
        valid_set = {
            r.id for r in rows if r.city.strip().lower() == user_city_lower
        }
        valid_listed_rests = [
            rid for rid in context.last_listed_restaurant_ids if rid in valid_set
        ]

    # 3. Revalidate last referenced dish ID (exists, restaurant in user city,
    #    and matches selected_restaurant_id when one is active).
    last_dish_id = context.last_referenced_dish_id
    if last_dish_id:
        dish_row = db.execute(
            select(Dish.id, Dish.restaurant_id, Restaurant.city)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Dish.id == last_dish_id)
        ).first()
        if (
            dish_row is None
            or dish_row.city.strip().lower() != user_city_lower
            or (selected_rest_id is not None and dish_row.restaurant_id != selected_rest_id)
        ):
            last_dish_id = None

    # 4. Revalidate listed dish IDs (exist & restaurant in user city).
    valid_listed_dishes: list[str] = []
    if context.last_listed_dish_ids:
        rows = db.execute(
            select(Dish.id, Restaurant.city)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Dish.id.in_(context.last_listed_dish_ids))
        ).all()
        valid_dish_set = {
            r.id for r in rows if r.city.strip().lower() == user_city_lower
        }
        valid_listed_dishes = [
            did for did in context.last_listed_dish_ids if did in valid_dish_set
        ]

    # 5. Revalidate pending_preview_id (must be owned by user, active, unexpired).
    valid_preview_id: str | None = None
    if context.pending_preview_id:
        try:
            preview_uuid = uuid.UUID(context.pending_preview_id)
        except ValueError:
            preview_uuid = None
        if preview_uuid is not None:
            active_preview = db.scalar(
                select(OrderPreview.id).where(
                    OrderPreview.id == preview_uuid,
                    OrderPreview.user_id == user.id,
                    OrderPreview.consumed_at.is_(None),
                    OrderPreview.invalidated_at.is_(None),
                    OrderPreview.expires_at > now,
                )
            )
            if active_preview is not None:
                valid_preview_id = str(active_preview)

    # 6. High-value warning acknowledgement is ONLY valid for the exact active preview.
    valid_hv_warned_id = (
        context.high_value_warned_preview_id
        if valid_preview_id is not None
        and context.high_value_warned_preview_id == valid_preview_id
        else None
    )

    # 7. Revalidate last_order_id and last_order_code (must belong to authenticated user).
    valid_order_id = context.last_order_id
    valid_order_code = context.last_order_code
    if valid_order_id:
        try:
            order_uuid = uuid.UUID(valid_order_id)
        except ValueError:
            order_uuid = None
        if order_uuid is None:
            valid_order_id = None
        else:
            owned = db.scalar(
                select(Order.id).where(Order.id == order_uuid, Order.user_id == user.id)
            )
            if owned is None:
                valid_order_id = None
    if valid_order_code:
        owned_code = db.scalar(
            select(Order.id).where(
                Order.order_code == valid_order_code,
                Order.user_id == user.id,
            )
        )
        if owned_code is None:
            valid_order_code = None

    return ConversationContext(
        selected_restaurant_id=selected_rest_id,
        last_listed_restaurant_ids=valid_listed_rests,
        last_listed_dish_ids=valid_listed_dishes,
        last_referenced_dish_id=last_dish_id,
        last_order_id=valid_order_id,
        last_order_code=valid_order_code,
        pending_preview_id=valid_preview_id,
        high_value_warned_preview_id=valid_hv_warned_id,
        pending_clarification=context.pending_clarification,
    )


def get_owned_conversation(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
) -> Conversation:
    """Load a conversation strictly scoped to the authenticated user."""
    conv = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
        )
    )
    if conv is None:
        raise AppError(
            code="CONVERSATION_NOT_FOUND",
            message="Conversation not found.",
            status_code=404,
        )
    return conv


def create_conversation(
    db: Session,
    user: User,
    *,
    title: str | None = None,
) -> Conversation:
    """Create a new empty conversation owned by the authenticated user."""
    conv = Conversation(
        user_id=user.id,
        title=title.strip() if title else None,
        context=ConversationContext().to_storage_dict(),
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return conv


def load_conversation_context(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
    *,
    reconcile: bool = True,
) -> ConversationContext:
    """Load and validate persisted routing context, reconciling with live PostgreSQL state."""
    conv = get_owned_conversation(db, user, conversation_id)
    raw = conv.context or {}
    # Filter to known keys so legacy/unexpected keys cannot crash or pollute context.
    allowed = {k: v for k, v in raw.items() if k in ConversationContext.model_fields}
    ctx = ConversationContext.model_validate(allowed)
    if reconcile:
        ctx = reconcile_conversation_context(db, user, ctx)
    return ctx


def save_conversation_context(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
    context: ConversationContext,
) -> ConversationContext:
    """Validate and persist updated routing context for an owned conversation."""
    conv = get_owned_conversation(db, user, conversation_id)
    validated = ConversationContext.model_validate(context.model_dump())
    conv.context = validated.to_storage_dict()
    db.commit()
    db.refresh(conv)
    return validated
