"""Deterministic cart business logic with preview invalidation and safety guards."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.errors import AppError
from app.models.catalog import Dish, Restaurant
from app.models.commerce import Cart, CartItem, OrderPreview
from app.models.users import User
from app.services.pricing import compute_pricing, validate_dish_safety

MIN_QUANTITY = 1
MAX_QUANTITY = 50


def invalidate_pending_previews(db: Session, cart_id: uuid.UUID) -> int:
    """Invalidate all unconsumed, non-invalidated order previews for a cart."""
    now = datetime.now(UTC)
    result = db.execute(
        update(OrderPreview)
        .where(
            OrderPreview.cart_id == cart_id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.invalidated_at.is_(None),
        )
        .values(invalidated_at=now)
    )
    return int(result.rowcount or 0)


def get_or_create_cart(db: Session, user: User, *, for_update: bool = False) -> Cart:
    stmt = select(Cart).where(Cart.user_id == user.id)
    if for_update:
        stmt = stmt.with_for_update()
    cart = db.scalar(stmt)
    if cart is None:
        cart = Cart(user_id=user.id)
        db.add(cart)
        db.flush()
    return cart


def _load_cart_view(db: Session, user: User, cart: Cart) -> dict[str, Any]:
    settings = get_settings()
    cart_items = db.scalars(
        select(CartItem)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id.asc())
    ).all()

    restaurant: Restaurant | None = None
    if cart.restaurant_id is not None:
        restaurant = db.scalar(
            select(Restaurant).where(Restaurant.id == cart.restaurant_id)
        )

    dish_ids = [ci.dish_id for ci in cart_items]
    dishes_by_id: dict[str, Dish] = {}
    if dish_ids:
        dishes = db.scalars(
            select(Dish)
            .options(selectinload(Dish.allergens))
            .where(Dish.id.in_(dish_ids))
        ).all()
        dishes_by_id = {d.id: d for d in dishes}

    items_out: list[dict[str, Any]] = []
    line_pairs: list[tuple[int, int]] = []
    for ci in cart_items:
        dish = dishes_by_id[ci.dish_id]
        line_total = dish.price * ci.quantity
        line_pairs.append((dish.price, ci.quantity))
        items_out.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "spice_level": dish.spice_level,
                "allergens": sorted(a.code for a in dish.allergens),
                "unit_price": dish.price,
                "prep_minutes": dish.prep_minutes,
                "quantity": ci.quantity,
                "line_total": line_total,
            }
        )

    pricing = compute_pricing(line_pairs)
    return {
        "cart_id": str(cart.id),
        "restaurant_id": restaurant.id if restaurant else None,
        "restaurant_name": restaurant.name if restaurant else None,
        "is_open": restaurant.is_open if restaurant else None,
        "items": items_out,
        "item_count": sum(ci.quantity for ci in cart_items),
        "subtotal": pricing["subtotal"],
        "estimated_delivery_fee": pricing["delivery_fee"],
        "estimated_tax": pricing["tax"],
        "estimated_total": pricing["total_amount"],
        "requires_high_value_confirm": pricing["total_amount"] > settings.high_value_threshold_inr,
    }


def view_cart(db: Session, user: User) -> dict[str, Any]:
    cart = get_or_create_cart(db, user)
    db.commit()
    return _load_cart_view(db, user, cart)


def add_to_cart(
    db: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    clear_if_different_restaurant: bool = False,
) -> dict[str, Any]:
    if mode not in ("add", "set"):
        raise AppError(
            code="INVALID_CART_MODE",
            message="Cart mode must be 'add' or 'set'.",
            status_code=400,
        )
    if not (MIN_QUANTITY <= quantity <= MAX_QUANTITY):
        raise AppError(
            code="INVALID_QUANTITY",
            message=f"Quantity must be between {MIN_QUANTITY} and {MAX_QUANTITY}.",
            status_code=400,
        )

    dish = db.scalar(
        select(Dish)
        .options(selectinload(Dish.allergens))
        .where(Dish.id == dish_id.strip())
    )
    if dish is None:
        raise AppError(
            code="DISH_NOT_FOUND",
            message=f"Dish {dish_id!r} was not found.",
            status_code=404,
        )

    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == dish.restaurant_id))
    if restaurant is None:
        raise AppError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant {dish.restaurant_id!r} was not found.",
            status_code=404,
        )
    if not restaurant.is_open:
        raise AppError(
            code="RESTAURANT_CLOSED",
            message=f"Restaurant '{restaurant.name}' ({restaurant.id}) is currently closed.",
            status_code=409,
            details={"restaurant_id": restaurant.id},
        )
    if restaurant.city.lower() != user.city.lower():
        raise AppError(
            code="CITY_MISMATCH",
            message=(
                f"Restaurant '{restaurant.name}' is in {restaurant.city}, "
                f"which does not match your city ({user.city})."
            ),
            status_code=409,
            details={"restaurant_city": restaurant.city, "user_city": user.city},
        )

    user_allergens = {a.code for a in user.allergens}
    dish_allergen_codes = {a.code for a in dish.allergens}
    validate_dish_safety(
        dish_id=dish.id,
        dish_name=dish.name,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        dish_allergen_codes=dish_allergen_codes,
        required_diet=user.diet,
        excluded_allergens=user_allergens,
    )

    cart = get_or_create_cart(db, user, for_update=True)

    if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
        if not clear_if_different_restaurant:
            raise AppError(
                code="CART_RESTAURANT_MISMATCH",
                message=(
                    f"Your cart currently contains items from {cart.restaurant_id}. "
                    "Clear your cart or set clear_if_different_restaurant=true to switch restaurants."
                ),
                status_code=409,
                details={
                    "current_restaurant_id": cart.restaurant_id,
                    "requested_restaurant_id": restaurant.id,
                },
            )
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = restaurant.id
    elif cart.restaurant_id is None:
        cart.restaurant_id = restaurant.id

    existing = db.scalar(
        select(CartItem)
        .where(CartItem.cart_id == cart.id, CartItem.dish_id == dish.id)
        .with_for_update()
    )

    if existing is None:
        new_qty = quantity
        db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty))
    else:
        new_qty = existing.quantity + quantity if mode == "add" else quantity
        if new_qty > MAX_QUANTITY:
            raise AppError(
                code="INVALID_QUANTITY",
                message=f"Total quantity for dish {dish.id} cannot exceed {MAX_QUANTITY}.",
                status_code=400,
                details={"current_quantity": existing.quantity, "max_quantity": MAX_QUANTITY},
            )
        existing.quantity = new_qty

    invalidate_pending_previews(db, cart.id)
    db.commit()
    return _load_cart_view(db, user, cart)


def update_cart_item(
    db: Session,
    user: User,
    dish_id: str,
    *,
    quantity: int,
) -> dict[str, Any]:
    if quantity == 0:
        return remove_cart_item(db, user, dish_id)
    if not (MIN_QUANTITY <= quantity <= MAX_QUANTITY):
        raise AppError(
            code="INVALID_QUANTITY",
            message=f"Quantity must be between {MIN_QUANTITY} and {MAX_QUANTITY} (or 0 to remove).",
            status_code=400,
        )

    cart = get_or_create_cart(db, user, for_update=True)
    item = db.scalar(
        select(CartItem)
        .where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id.strip())
        .with_for_update()
    )
    if item is None:
        raise AppError(
            code="CART_ITEM_NOT_FOUND",
            message=f"Dish {dish_id!r} is not in your cart.",
            status_code=404,
        )

    item.quantity = quantity
    invalidate_pending_previews(db, cart.id)
    db.commit()
    return _load_cart_view(db, user, cart)


def remove_cart_item(db: Session, user: User, dish_id: str) -> dict[str, Any]:
    cart = get_or_create_cart(db, user, for_update=True)
    item = db.scalar(
        select(CartItem)
        .where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id.strip())
        .with_for_update()
    )
    if item is None:
        raise AppError(
            code="CART_ITEM_NOT_FOUND",
            message=f"Dish {dish_id!r} is not in your cart.",
            status_code=404,
        )

    db.delete(item)
    db.flush()

    remaining = db.scalars(
        select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
    ).first()
    if remaining is None:
        cart.restaurant_id = None

    invalidate_pending_previews(db, cart.id)
    db.commit()
    return _load_cart_view(db, user, cart)


def clear_cart(db: Session, user: User) -> dict[str, Any]:
    cart = get_or_create_cart(db, user, for_update=True)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    invalidate_pending_previews(db, cart.id)
    db.commit()
    return _load_cart_view(db, user, cart)
