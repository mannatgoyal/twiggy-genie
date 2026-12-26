"""User-owned delivery address endpoints (/api/v1/addresses)."""

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.users import User
from app.schemas.auth import AddressCreateRequest, AddressUpdateRequest
from app.security.deps import get_current_user
from app.services import auth as auth_service

router = APIRouter(prefix="/api/v1/addresses", tags=["addresses"])


@router.get("")
def list_addresses(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"ok": True, "data": auth_service.list_addresses(db, current_user)}


@router.post("", status_code=201)
def create_address(
    payload: AddressCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    created = auth_service.create_address(
        db,
        current_user,
        label=payload.label,
        address_line=payload.address_line,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        is_default=payload.is_default,
    )
    return {"ok": True, "data": created}


@router.patch("/{address_id}")
def update_address(
    address_id: uuid.UUID,
    payload: AddressUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    updated = auth_service.update_address(
        db,
        current_user,
        address_id,
        label=payload.label,
        address_line=payload.address_line,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        is_default=payload.is_default,
    )
    return {"ok": True, "data": updated}


@router.delete("/{address_id}", status_code=204)
def delete_address(
    address_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    auth_service.delete_address(db, current_user, address_id)
    return Response(status_code=204)
