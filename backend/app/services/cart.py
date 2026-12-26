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


def swap_cart_item(
    db: Session,
    user: User,
    *,
    old_dish_id: str,
    new_dish_id: str | None = None,
    replacement_query: str | None = None,
    less_spicy: bool = False,
    max_spice: int | None = None,
) -> dict[str, Any]:
    """Atomically replace an existing cart item with an eligible menu dish.

    Enforces open restaurant, user city, diet/allergens (fail closed), and
    lower-spice / max-spice constraints. Never mutates cart or previews if
    no replacement qualifies or if multiple equally suitable replacements tie.
    """
    if max_spice is not None and not (0 <= max_spice <= 5):
        raise AppError(
            code="INVALID_SPICE_LEVEL",
            message="max_spice must be between 0 and 5.",
            status_code=400,
        )

    cart = get_or_create_cart(db, user, for_update=True)
    old_item = db.scalar(
        select(CartItem)
        .where(CartItem.cart_id == cart.id, CartItem.dish_id == old_dish_id.strip())
        .with_for_update()
    )
    if old_item is None:
        raise AppError(
            code="CART_ITEM_NOT_FOUND",
            message=f"Dish {old_dish_id!r} is not currently in your cart.",
            status_code=404,
        )

    old_dish = db.scalar(
        select(Dish)
        .options(selectinload(Dish.allergens))
        .where(Dish.id == old_item.dish_id)
    )
    if old_dish is None:
        raise AppError(
            code="DISH_NOT_FOUND",
            message=f"Dish {old_item.dish_id!r} was not found.",
            status_code=404,
        )

    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == old_dish.restaurant_id))
    if restaurant is None:
        raise AppError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant {old_dish.restaurant_id!r} was not found.",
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

    if new_dish_id is not None:
        target_id = new_dish_id.strip()
        if target_id == old_dish.id:
            raise AppError(
                code="INVALID_SWAP_TARGET",
                message="Replacement dish must be different from the dish being replaced.",
                status_code=400,
            )
        target_dish = db.scalar(
            select(Dish)
            .options(selectinload(Dish.allergens))
            .where(Dish.id == target_id)
        )
        if target_dish is None:
            raise AppError(
                code="DISH_NOT_FOUND",
                message=f"Dish {target_id!r} was not found.",
                status_code=404,
            )
        if target_dish.restaurant_id != restaurant.id:
            raise AppError(
                code="CART_RESTAURANT_MISMATCH",
                message=(
                    f"Replacement dish {target_dish.id} belongs to {target_dish.restaurant_id}, "
                    f"not your cart restaurant {restaurant.id}."
                ),
                status_code=409,
                details={
                    "current_restaurant_id": restaurant.id,
                    "requested_restaurant_id": target_dish.restaurant_id,
                },
            )
        target_allergens = {a.code for a in target_dish.allergens}
        validate_dish_safety(
            dish_id=target_dish.id,
            dish_name=target_dish.name,
            veg_type=target_dish.veg_type,
            jain_friendly=target_dish.jain_friendly,
            dish_allergen_codes=target_allergens,
            required_diet=user.diet,
            excluded_allergens=user_allergens,
        )
        if less_spicy and target_dish.spice_level >= old_dish.spice_level:
            raise AppError(
                code="SWAP_NOT_LESS_SPICY",
                message=(
                    f"'{target_dish.name}' ({target_dish.id}, spice {target_dish.spice_level}/5) "
                    f"is not less spicy than '{old_dish.name}' ({old_dish.id}, spice {old_dish.spice_level}/5)."
                ),
                status_code=409,
            )
        if max_spice is not None and target_dish.spice_level > max_spice:
            raise AppError(
                code="SWAP_SPICE_EXCEEDED",
                message=(
                    f"'{target_dish.name}' ({target_dish.id}) has spice {target_dish.spice_level}/5, "
                    f"above max_spice {max_spice}/5."
                ),
                status_code=409,
            )
        chosen = target_dish
    else:
        # Discover eligible replacements strictly from the authoritative menu.
        menu_dishes = db.scalars(
            select(Dish)
            .options(selectinload(Dish.allergens))
            .where(Dish.restaurant_id == restaurant.id, Dish.id != old_dish.id)
        ).all()
        query_norm = replacement_query.strip().lower() if replacement_query else None
        eligible: list[Dish] = []
        for candidate in menu_dishes:
            if query_norm and query_norm not in candidate.name.lower():
                continue
            if less_spicy and candidate.spice_level >= old_dish.spice_level:
                continue
            if max_spice is not None and candidate.spice_level > max_spice:
                continue
            try:
                validate_dish_safety(
                    dish_id=candidate.id,
                    dish_name=candidate.name,
                    veg_type=candidate.veg_type,
                    jain_friendly=candidate.jain_friendly,
                    dish_allergen_codes={a.code for a in candidate.allergens},
                    required_diet=user.diet,
                    excluded_allergens=user_allergens,
                )
            except AppError:
                continue
            eligible.append(candidate)

        if not eligible:
            reason = (
                f"less spicy than '{old_dish.name}' ({old_dish.id}, spice {old_dish.spice_level}/5)"
                if less_spicy
                else "matching your request"
            )
            raise AppError(
                code="NO_SWAP_REPLACEMENT",
                message=(
                    f"No eligible safe replacement found on {restaurant.name}'s ({restaurant.id}) "
                    f"menu {reason}."
                ),
                status_code=409,
                details={"old_dish_id": old_dish.id, "restaurant_id": restaurant.id},
            )

        # Rank by rating DESC, then spice ASC (when less spicy requested), then closest price.
        eligible.sort(
            key=lambda d: (
                -round(float(d.rating), 1),
                d.spice_level if less_spicy else 0,
                abs(d.price - old_dish.price),
                d.id,
            )
        )
        top = eligible[0]
        top_key = (
            round(float(top.rating), 1),
            top.spice_level if less_spicy else 0,
        )
        tied = [
            d
            for d in eligible
            if (round(float(d.rating), 1), d.spice_level if less_spicy else 0) == top_key
        ]
        if len(tied) > 1:
            candidates_out = [
                {
                    "dish_id": d.id,
                    "name": d.name,
                    "price": d.price,
                    "spice_level": d.spice_level,
                    "rating": float(d.rating),
                }
                for d in tied[:5]
            ]
            raise AppError(
                code="AMBIGUOUS_SWAP_REPLACEMENT",
                message=(
                    f"Found {len(tied)} equally suitable replacement dishes for "
                    f"'{old_dish.name}' ({old_dish.id}). Please specify which dish ID to swap in."
                ),
                status_code=409,
                details={"old_dish_id": old_dish.id, "candidates": candidates_out},
            )
        chosen = top

    old_qty = old_item.quantity
    existing_target = db.scalar(
        select(CartItem)
        .where(CartItem.cart_id == cart.id, CartItem.dish_id == chosen.id)
        .with_for_update()
    )
    if existing_target is not None:
        combined_qty = existing_target.quantity + old_qty
        if combined_qty > MAX_QUANTITY:
            raise AppError(
                code="INVALID_QUANTITY",
                message=f"Swapping would exceed maximum quantity ({MAX_QUANTITY}) for {chosen.id}.",
                status_code=400,
                details={"current_quantity": existing_target.quantity, "max_quantity": MAX_QUANTITY},
            )
        db.delete(old_item)
        existing_target.quantity = combined_qty
    else:
        db.delete(old_item)
        db.flush()
        db.add(CartItem(cart_id=cart.id, dish_id=chosen.id, quantity=old_qty))

    invalidated_count = invalidate_pending_previews(db, cart.id)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "cart": _load_cart_view(db, user, cart),
        "swapped_from": {
            "dish_id": old_dish.id,
            "name": old_dish.name,
            "spice_level": old_dish.spice_level,
            "price": old_dish.price,
        },
        "swapped_to": {
            "dish_id": chosen.id,
            "name": chosen.name,
            "spice_level": chosen.spice_level,
            "price": chosen.price,
            "rating": float(chosen.rating),
        },
        "quantity": old_qty,
        "invalidated_previews": invalidated_count,
    }
