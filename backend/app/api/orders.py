"""Authenticated order preview, placement, tracking, and cancellation endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.users import User
from app.schemas.commerce import CancelOrderRequest, PlaceOrderRequest, PreviewOrderRequest
from app.security.deps import get_current_user
from app.services import orders as order_service

router = APIRouter(prefix="/api/v1/orders", tags=["orders"])


@router.post("/preview")
def preview_order(
    payload: PreviewOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = order_service.preview_order(
        db,
        current_user,
        address_id=payload.address_id,
    )
    return {"ok": True, "data": data}


@router.post("", status_code=201)
def place_order(
    payload: PlaceOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = order_service.confirm_and_place_order(
        db,
        current_user,
        confirmation_id=payload.confirmation_id,
        high_value_confirmed=payload.high_value_confirmed,
        payment_method=payload.payment_method,
    )
    return {"ok": True, "data": data}


@router.get("")
def list_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": order_service.list_orders(db, current_user)}


@router.get("/{order_ref}")
def track_order(
    order_ref: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": order_service.track_order(db, current_user, order_ref)}


@router.post("/{order_ref}/cancel")
def cancel_order(
    order_ref: str,
    payload: CancelOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = order_service.cancel_order(
        db,
        current_user,
        order_ref,
        reason=payload.reason,
    )
    return {"ok": True, "data": data}
