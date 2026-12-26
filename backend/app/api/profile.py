"""Authenticated user profile endpoints (/api/v1/me)."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.users import User
from app.schemas.auth import ProfileUpdateRequest
from app.security.deps import get_current_user
from app.services import auth as auth_service

router = APIRouter(prefix="/api/v1/me", tags=["profile"])


@router.get("")
def get_me(current_user: User = Depends(get_current_user)) -> dict:
    return {"ok": True, "data": auth_service.serialize_user(current_user)}


@router.patch("")
def update_me(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    updated = auth_service.update_profile(
        db,
        current_user,
        full_name=payload.full_name,
        diet=payload.diet,
        city=payload.city,
        budget_default=payload.budget_default,
        clear_budget_default=payload.clear_budget_default,
        allergens=payload.allergens,
    )
    return {"ok": True, "data": updated}
