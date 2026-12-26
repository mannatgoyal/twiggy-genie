"""Authenticated cart endpoints (/api/v1/cart)."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.users import User
from app.schemas.commerce import (
    AddToCartRequest,
    SwapCartItemRequest,
    UpdateCartItemRequest,
)
from app.security.deps import get_current_user
from app.services import cart as cart_service

router = APIRouter(prefix="/api/v1/cart", tags=["cart"])


@router.get("")
def view_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": cart_service.view_cart(db, current_user)}


@router.post("/items")
def add_to_cart(
    payload: AddToCartRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = cart_service.add_to_cart(
        db,
        current_user,
        dish_id=payload.dish_id,
        quantity=payload.quantity,
        mode=payload.mode,
        clear_if_different_restaurant=payload.clear_if_different_restaurant,
    )
    return {"ok": True, "data": data}


@router.patch("/items/{dish_id}")
def update_cart_item(
    dish_id: str,
    payload: UpdateCartItemRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = cart_service.update_cart_item(
        db,
        current_user,
        dish_id,
        quantity=payload.quantity,
    )
    return {"ok": True, "data": data}


@router.delete("/items/{dish_id}")
def remove_cart_item(
    dish_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = cart_service.remove_cart_item(db, current_user, dish_id)
    return {"ok": True, "data": data}


@router.delete("")
def clear_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": cart_service.clear_cart(db, current_user)}


@router.post("/swap")
def swap_cart_item(
    payload: SwapCartItemRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = cart_service.swap_cart_item(
        db,
        current_user,
        old_dish_id=payload.old_dish_id,
        new_dish_id=payload.new_dish_id,
        replacement_query=payload.replacement_query,
        less_spicy=payload.less_spicy,
        max_spice=payload.max_spice,
    )
    return {"ok": True, "data": data}
