"""Shared confirmation ledger and transaction-safe order lifecycle service.

Both REST/UI confirmation (by confirmation_id) and explicit second-turn chat
text confirmation (by authenticated user's active pending preview) execute the
exact same atomic `_redeem_locked_preview` core under SELECT ... FOR UPDATE.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.errors import AppError
from app.models.catalog import Dish, Restaurant
from app.models.commerce import Cart, CartItem, Order, OrderItem, OrderPreview, OrderStatusEvent
from app.models.users import User, UserAddress
from app.services.pricing import (
    build_cart_snapshot,
    compute_cart_hash,
    compute_eta,
    compute_pricing,
    hash_confirmation_token,
    validate_dish_safety,
)

LIFECYCLE_STATUSES = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
_STATUS_RANK: dict[str, int] = {
    "PLACED": 0,
    "ACCEPTED": 1,
    "PREPARING": 2,
    "OUT_FOR_DELIVERY": 3,
    "DELIVERED": 4,
    "CANCELLED": 5,
}
CANCELLABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})


def _generate_order_code() -> str:
    return f"TWG-{secrets.token_hex(4).upper()}"


def _resolve_address(
    db: Session,
    user: User,
    address_id: uuid.UUID | None,
) -> UserAddress:
    if address_id is not None:
        addr = db.scalar(
            select(UserAddress).where(
                UserAddress.id == address_id,
                UserAddress.user_id == user.id,
            )
        )
        if addr is None:
            raise AppError(
                code="ADDRESS_NOT_FOUND",
                message="Delivery address not found.",
                status_code=404,
            )
        return addr

    addr = db.scalar(
        select(UserAddress)
        .where(UserAddress.user_id == user.id)
        .order_by(UserAddress.is_default.desc(), UserAddress.created_at.asc())
        .limit(1)
    )
    if addr is None:
        raise AppError(
            code="ADDRESS_REQUIRED",
            message="Please add a delivery address before previewing an order.",
            status_code=400,
        )
    return addr


def _validate_and_price_cart(
    db: Session,
    user: User,
    cart: Cart,
    addr: UserAddress,
) -> dict[str, Any]:
    cart_items = db.scalars(
        select(CartItem)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id.asc())
    ).all()
    if not cart_items or cart.restaurant_id is None:
        raise AppError(
            code="EMPTY_CART",
            message="Your cart is empty.",
            status_code=400,
        )

    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    if restaurant is None:
        raise AppError(
            code="RESTAURANT_NOT_FOUND",
            message="Restaurant no longer exists.",
            status_code=404,
        )
    if not restaurant.is_open:
        raise AppError(
            code="RESTAURANT_CLOSED",
            message=f"Restaurant '{restaurant.name}' ({restaurant.id}) is currently closed.",
            status_code=409,
        )
    if addr.city.lower() != restaurant.city.lower():
        raise AppError(
            code="ADDRESS_CITY_MISMATCH",
            message=(
                f"Delivery address city ({addr.city}) does not match "
                f"restaurant city ({restaurant.city})."
            ),
            status_code=409,
        )

    dish_ids = [ci.dish_id for ci in cart_items]
    dishes = db.scalars(
        select(Dish)
        .options(selectinload(Dish.allergens))
        .where(Dish.id.in_(dish_ids))
    ).all()
    dishes_by_id = {d.id: d for d in dishes}
    user_allergens = {a.code for a in user.allergens}

    detailed_items: list[dict[str, Any]] = []
    line_pairs: list[tuple[int, int]] = []
    max_prep = 0

    for ci in cart_items:
        dish = dishes_by_id.get(ci.dish_id)
        if dish is None:
            raise AppError(
                code="DISH_NOT_FOUND",
                message=f"Dish {ci.dish_id} is no longer available.",
                status_code=409,
            )
        if dish.restaurant_id != restaurant.id:
            raise AppError(
                code="CART_RESTAURANT_MISMATCH",
                message="Cart contains dishes from multiple restaurants.",
                status_code=409,
            )
        dish_allergens = {a.code for a in dish.allergens}
        validate_dish_safety(
            dish_id=dish.id,
            dish_name=dish.name,
            veg_type=dish.veg_type,
            jain_friendly=dish.jain_friendly,
            dish_allergen_codes=dish_allergens,
            required_diet=user.diet,
            excluded_allergens=user_allergens,
        )
        max_prep = max(max_prep, dish.prep_minutes)
        line_pairs.append((dish.price, ci.quantity))
        detailed_items.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "unit_price": dish.price,
                "quantity": ci.quantity,
                "line_total": dish.price * ci.quantity,
                "prep_minutes": dish.prep_minutes,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "allergens": sorted(dish_allergens),
            }
        )

    pricing = compute_pricing(line_pairs)
    eta = compute_eta(max_prep, restaurant.lat, restaurant.lng, addr.lat, addr.lng)
    snapshot = build_cart_snapshot(detailed_items)
    cart_hash = compute_cart_hash(
        restaurant_id=restaurant.id,
        address_id=addr.id,
        snapshot=snapshot,
    )

    return {
        "restaurant": restaurant,
        "address": addr,
        "items": detailed_items,
        "snapshot": snapshot,
        "cart_hash": cart_hash,
        **pricing,
        **eta,
    }


def preview_order(
    db: Session,
    user: User,
    *,
    address_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Validate cart and issue a hashed, expiring, single-use confirmation token."""
    settings = get_settings()
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
    if cart is None:
        raise AppError(code="EMPTY_CART", message="Your cart is empty.", status_code=400)

    addr = _resolve_address(db, user, address_id)
    validated = _validate_and_price_cart(db, user, cart, addr)

    raw_token = f"cnf_{secrets.token_urlsafe(24)}"
    token_hash = hash_confirmation_token(raw_token)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=settings.confirmation_ttl_seconds)
    requires_high_value = validated["total_amount"] > settings.high_value_threshold_inr

    # Ensure at most one active pending preview exists for this cart at a time.
    db.execute(
        update(OrderPreview)
        .where(
            OrderPreview.cart_id == cart.id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.invalidated_at.is_(None),
        )
        .values(invalidated_at=now)
    )

    preview = OrderPreview(
        token_hash=token_hash,
        user_id=user.id,
        cart_id=cart.id,
        restaurant_id=validated["restaurant"].id,
        address_id=addr.id,
        cart_snapshot=validated["snapshot"],
        cart_hash=validated["cart_hash"],
        subtotal=validated["subtotal"],
        delivery_fee=validated["delivery_fee"],
        tax=validated["tax"],
        total_amount=validated["total_amount"],
        max_prep_minutes=validated["max_prep_minutes"],
        travel_minutes=validated["travel_minutes"],
        eta_minutes=validated["eta_minutes"],
        requires_high_value_confirm=requires_high_value,
        expires_at=expires_at,
    )
    db.add(preview)
    db.commit()

    warnings: list[str] = []
    if requires_high_value:
        warnings.append(
            f"Order total ₹{validated['total_amount']} exceeds "
            f"₹{settings.high_value_threshold_inr}. Explicit high-value confirmation is required."
        )
    if user.budget_default is not None and validated["total_amount"] > user.budget_default:
        warnings.append(
            f"Order total ₹{validated['total_amount']} exceeds your default budget of ₹{user.budget_default}."
        )

    rest: Restaurant = validated["restaurant"]
    return {
        "preview_id": str(preview.id),
        "confirmation_id": raw_token,
        "expires_at": expires_at.isoformat(),
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
        },
        "address": {
            "id": str(addr.id),
            "label": addr.label,
            "address_line": addr.address_line,
            "city": addr.city,
        },
        "items": validated["items"],
        "subtotal": validated["subtotal"],
        "delivery_fee": validated["delivery_fee"],
        "tax": validated["tax"],
        "total_amount": validated["total_amount"],
        "max_prep_minutes": validated["max_prep_minutes"],
        "travel_minutes": validated["travel_minutes"],
        "eta_minutes": validated["eta_minutes"],
        "requires_high_value_confirm": requires_high_value,
        "warnings": warnings,
    }


def _redeem_locked_preview(
    db: Session,
    preview: OrderPreview,
    user: User,
    *,
    high_value_confirmed: bool,
    payment_method: str,
) -> dict[str, Any]:
    """Atomically validate and consume an already FOR-UPDATE-locked OrderPreview."""
    now = datetime.now(UTC)

    if preview.consumed_at is not None:
        raise AppError(
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation token has already been used.",
            status_code=409,
        )
    if preview.invalidated_at is not None:
        raise AppError(
            code="CONFIRMATION_INVALIDATED",
            message="Your cart changed after this preview was created. Please preview again.",
            status_code=409,
        )
    if preview.expires_at <= now:
        raise AppError(
            code="CONFIRMATION_EXPIRED",
            message="This confirmation token has expired. Please preview your order again.",
            status_code=409,
        )

    # Lock cart row before re-validating hash, prices, and safety rules
    cart = db.scalar(
        select(Cart)
        .where(Cart.id == preview.cart_id, Cart.user_id == user.id)
        .with_for_update()
    )
    if cart is None:
        raise AppError(code="EMPTY_CART", message="Your cart is empty.", status_code=400)

    addr = _resolve_address(db, user, preview.address_id)
    validated = _validate_and_price_cart(db, user, cart, addr)

    if validated["cart_hash"] != preview.cart_hash:
        raise AppError(
            code="CART_MODIFIED_AFTER_PREVIEW",
            message="Cart contents, prices, or address changed after preview. Please preview again.",
            status_code=409,
        )
    if (
        validated["total_amount"] != preview.total_amount
        or validated["subtotal"] != preview.subtotal
    ):
        raise AppError(
            code="PRICE_CHANGED_AFTER_PREVIEW",
            message="Dish pricing changed after preview. Please preview your order again.",
            status_code=409,
        )

    if preview.requires_high_value_confirm and not high_value_confirmed:
        # Leave preview unconsumed so user can explicitly confirm on next turn/click
        raise AppError(
            code="HIGH_VALUE_CONFIRMATION_REQUIRED",
            message=(
                f"Orders above ₹{get_settings().high_value_threshold_inr} require "
                f"explicit high-value confirmation (total: ₹{preview.total_amount})."
            ),
            status_code=409,
            details={"total_amount": preview.total_amount},
        )

    existing_order = db.scalar(
        select(Order.id).where(Order.preview_id == preview.id)
    )
    if existing_order is not None:
        raise AppError(
            code="CONFIRMATION_ALREADY_USED",
            message="An order has already been created from this preview.",
            status_code=409,
        )

    rest: Restaurant = validated["restaurant"]
    order = Order(
        order_code=_generate_order_code(),
        user_id=user.id,
        restaurant_id=rest.id,
        address_id=addr.id,
        delivery_address_snapshot={
            "id": str(addr.id),
            "label": addr.label,
            "address_line": addr.address_line,
            "city": addr.city,
            "lat": addr.lat,
            "lng": addr.lng,
        },
        status="PLACED",
        subtotal=validated["subtotal"],
        delivery_fee=validated["delivery_fee"],
        tax=validated["tax"],
        total_amount=validated["total_amount"],
        eta_minutes=validated["eta_minutes"],
        payment_method=payment_method,
        preview_id=preview.id,
    )
    db.add(order)
    db.flush()

    for item in validated["items"]:
        db.add(
            OrderItem(
                order_id=order.id,
                dish_id=item["dish_id"],
                dish_name_snapshot=item["name"],
                unit_price=item["unit_price"],
                quantity=item["quantity"],
                line_total=item["line_total"],
            )
        )

    db.add(
        OrderStatusEvent(
            order_id=order.id,
            status="PLACED",
            note="Order placed.",
            created_at=order.placed_at,
        )
    )

    preview.consumed_at = now
    preview.consumed_order_id = order.id

    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None

    db.commit()
    db.refresh(order)

    return _serialize_order(db, order, rest)


def confirm_and_place_order(
    db: Session,
    user: User,
    *,
    confirmation_id: str,
    high_value_confirmed: bool = False,
    payment_method: str = "COD",
) -> dict[str, Any]:
    """Shared confirmation service entry point using an explicit confirmation_id token."""
    raw = confirmation_id.strip()
    if not raw:
        raise AppError(
            code="CONFIRMATION_INVALID",
            message="Confirmation token is required.",
            status_code=400,
        )
    token_hash = hash_confirmation_token(raw)
    try:
        preview = db.scalar(
            select(OrderPreview)
            .where(
                OrderPreview.token_hash == token_hash,
                OrderPreview.user_id == user.id,
            )
            .with_for_update()
        )
        if preview is None:
            raise AppError(
                code="CONFIRMATION_INVALID",
                message="Invalid confirmation token.",
                status_code=404,
            )
        return _redeem_locked_preview(
            db,
            preview,
            user,
            high_value_confirmed=high_value_confirmed,
            payment_method=payment_method,
        )
    except Exception:
        db.rollback()
        raise


def confirm_pending_preview_for_user(
    db: Session,
    user: User,
    *,
    expected_preview_id: uuid.UUID | None = None,
    high_value_confirmed: bool = False,
    payment_method: str = "COD",
) -> dict[str, Any]:
    """Shared confirmation service entry point for explicit second-turn chat confirmation.

    Only succeeds when the authenticated user has an active, unconsumed,
    non-invalidated, unexpired preview. When `expected_preview_id` is provided
    (e.g., from a conversation's persisted context), prevents cross-conversation
    confirmation of a different preview.
    """
    try:
        if expected_preview_id is not None:
            preview = db.scalar(
                select(OrderPreview)
                .where(
                    OrderPreview.id == expected_preview_id,
                    OrderPreview.user_id == user.id,
                )
                .with_for_update()
            )
            if preview is None:
                raise AppError(
                    code="NO_PENDING_PREVIEW",
                    message="No matching pending order preview exists for this conversation.",
                    status_code=409,
                )
        else:
            preview = db.scalar(
                select(OrderPreview)
                .where(
                    OrderPreview.user_id == user.id,
                    OrderPreview.consumed_at.is_(None),
                    OrderPreview.invalidated_at.is_(None),
                )
                .order_by(OrderPreview.created_at.desc())
                .limit(1)
                .with_for_update()
            )
            if preview is None:
                raise AppError(
                    code="NO_PENDING_PREVIEW",
                    message="No valid pending order preview exists. Please preview your order first.",
                    status_code=409,
                )
        return _redeem_locked_preview(
            db,
            preview,
            user,
            high_value_confirmed=high_value_confirmed,
            payment_method=payment_method,
        )
    except Exception:
        db.rollback()
        raise


def _lifecycle_milestones(order: Order) -> list[tuple[str, datetime, str]]:
    """Return deterministic (status, milestone_timestamp, note) tuples after PLACED."""
    placed_at = order.placed_at
    accepted_at = placed_at + timedelta(minutes=1)
    preparing_at = placed_at + timedelta(minutes=3)
    out_offset = max(3, min(order.eta_minutes, max(5, order.eta_minutes - 10)))
    out_at = placed_at + timedelta(minutes=out_offset)
    if out_at <= preparing_at:
        out_at = preparing_at
    delivered_at = placed_at + timedelta(minutes=order.eta_minutes)
    if delivered_at < out_at:
        delivered_at = out_at
    return [
        ("ACCEPTED", accepted_at, "Order accepted by restaurant."),
        ("PREPARING", preparing_at, "Kitchen started preparing your order."),
        ("OUT_FOR_DELIVERY", out_at, "Order picked up and out for delivery."),
        ("DELIVERED", delivered_at, "Order delivered."),
    ]


def _advance_locked_order(db: Session, order: Order, *, now: datetime | None = None) -> bool:
    """Persist any elapsed deterministic lifecycle transitions on a FOR UPDATE locked Order.

    Idempotent and concurrency-safe: backed by row lock AND
    `UNIQUE(order_id, status)` via `ON CONFLICT DO NOTHING`.
    Returns True if `order.status` or `order_status_events` changed.
    """
    if order.status in {"CANCELLED", "DELIVERED"}:
        return False

    ref_now = now or datetime.now(UTC)
    existing_statuses = set(
        db.scalars(
            select(OrderStatusEvent.status).where(OrderStatusEvent.order_id == order.id)
        ).all()
    )

    changed = False
    latest_status = order.status
    latest_rank = _STATUS_RANK.get(latest_status, 0)

    for status, milestone_ts, note in _lifecycle_milestones(order):
        if ref_now < milestone_ts:
            continue
        target_rank = _STATUS_RANK[status]
        if status not in existing_statuses:
            stmt = (
                pg_insert(OrderStatusEvent)
                .values(
                    id=uuid.uuid4(),
                    order_id=order.id,
                    status=status,
                    note=note,
                    created_at=milestone_ts,
                )
                .on_conflict_do_nothing(
                    index_elements=["order_id", "status"],
                )
            )
            res = db.execute(stmt)
            if (res.rowcount or 0) > 0:
                changed = True
            existing_statuses.add(status)
        if target_rank > latest_rank:
            latest_status = status
            latest_rank = target_rank

    if latest_status != order.status:
        order.status = latest_status
        changed = True

    return changed


def _serialize_order(db: Session, order: Order, restaurant: Restaurant | None = None) -> dict[str, Any]:
    db.expire_all()
    loaded = db.scalar(
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.status_events))
        .where(Order.id == order.id)
    )
    assert loaded is not None
    if restaurant is None:
        restaurant = db.scalar(select(Restaurant).where(Restaurant.id == loaded.restaurant_id))

    ordered_events = sorted(
        loaded.status_events,
        key=lambda ev: (
            ev.created_at if ev.created_at is not None else datetime.min.replace(tzinfo=UTC),
            _STATUS_RANK.get(ev.status, 99),
        ),
    )
    events = [
        {
            "status": ev.status,
            "note": ev.note,
            "timestamp": ev.created_at.isoformat() if ev.created_at else None,
        }
        for ev in ordered_events
    ]
    return {
        "order_id": str(loaded.id),
        "order_code": loaded.order_code,
        "status": loaded.status,
        "restaurant": {
            "id": loaded.restaurant_id,
            "name": restaurant.name if restaurant else None,
            "city": restaurant.city if restaurant else None,
        },
        "delivery_address": loaded.delivery_address_snapshot,
        "items": [
            {
                "dish_id": it.dish_id,
                "name": it.dish_name_snapshot,
                "unit_price": it.unit_price,
                "quantity": it.quantity,
                "line_total": it.line_total,
            }
            for it in loaded.items
        ],
        "subtotal": loaded.subtotal,
        "delivery_fee": loaded.delivery_fee,
        "tax": loaded.tax,
        "total_amount": loaded.total_amount,
        "eta_minutes": loaded.eta_minutes,
        "payment_method": loaded.payment_method,
        "cancelled_reason": loaded.cancelled_reason,
        "placed_at": loaded.placed_at.isoformat() if loaded.placed_at else None,
        "timeline": events,
    }


def _find_owned_order(db: Session, user: User, order_ref: str, *, for_update: bool = False) -> Order:
    ref = order_ref.strip()
    conditions = [Order.order_code == ref]
    try:
        ref_uuid = uuid.UUID(ref)
        conditions.append(Order.id == ref_uuid)
    except ValueError:
        pass

    stmt = select(Order).where(Order.user_id == user.id, or_(*conditions))
    if for_update:
        stmt = stmt.with_for_update()
    order = db.scalar(stmt)
    if order is None:
        raise AppError(
            code="ORDER_NOT_FOUND",
            message="Order not found.",
            status_code=404,
        )
    return order


def list_orders(db: Session, user: User) -> list[dict[str, Any]]:
    order_ids = list(
        db.scalars(
            select(Order.id)
            .where(Order.user_id == user.id)
            .order_by(Order.placed_at.desc())
        ).all()
    )
    results: list[dict[str, Any]] = []
    for oid in order_ids:
        locked = db.scalar(
            select(Order).where(Order.id == oid, Order.user_id == user.id).with_for_update()
        )
        if locked is None:
            continue
        _advance_locked_order(db, locked)
        db.commit()
        results.append(_serialize_order(db, locked))
    return results


def track_order(db: Session, user: User, order_ref: str) -> dict[str, Any]:
    order = _find_owned_order(db, user, order_ref, for_update=True)
    _advance_locked_order(db, order)
    db.commit()
    return _serialize_order(db, order)


def cancel_order(
    db: Session,
    user: User,
    order_ref: str,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    order = _find_owned_order(db, user, order_ref, for_update=True)
    _advance_locked_order(db, order)

    if order.status not in CANCELLABLE_STATUSES:
        db.commit()
        raise AppError(
            code="ORDER_NOT_CANCELLABLE",
            message=f"Orders in status '{order.status}' cannot be cancelled.",
            status_code=409,
            details={"current_status": order.status},
        )

    clean_reason = reason.strip() if reason else "Cancelled by user."
    cancel_ts = datetime.now(UTC)
    if order.placed_at and cancel_ts < order.placed_at:
        cancel_ts = order.placed_at
    order.status = "CANCELLED"
    order.cancelled_reason = clean_reason
    db.execute(
        pg_insert(OrderStatusEvent)
        .values(
            id=uuid.uuid4(),
            order_id=order.id,
            status="CANCELLED",
            note=clean_reason,
            created_at=cancel_ts,
        )
        .on_conflict_do_nothing(index_elements=["order_id", "status"])
    )
    db.commit()
    return _serialize_order(db, order)
