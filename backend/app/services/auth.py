"""User registration, authentication, profile, and address management services."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.errors import AppError
from app.models.catalog import Allergen
from app.models.commerce import Cart, OrderPreview
from app.models.users import User, UserAddress
from app.security.passwords import hash_password, verify_password
from app.security.tokens import create_access_token
from app.services.pricing import normalize_allergens

ALLOWED_DIETS: frozenset[str] = frozenset({"veg", "egg", "nonveg", "jain"})


def serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "diet": user.diet,
        "city": user.city,
        "budget_default": user.budget_default,
        "allergens": sorted(a.code for a in user.allergens),
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
    }


def serialize_address(addr: UserAddress) -> dict[str, Any]:
    return {
        "id": str(addr.id),
        "label": addr.label,
        "address_line": addr.address_line,
        "city": addr.city,
        "lat": addr.lat,
        "lng": addr.lng,
        "is_default": addr.is_default,
        "created_at": addr.created_at.isoformat() if addr.created_at else None,
    }


def _load_validated_allergen_rows(db: Session, codes: set[str]) -> list[Allergen]:
    if not codes:
        return []
    rows = db.scalars(select(Allergen).where(Allergen.code.in_(sorted(codes)))).all()
    found = {r.code for r in rows}
    missing = sorted(codes - found)
    if missing:
        raise AppError(
            code="UNKNOWN_ALLERGEN",
            message=f"Allergen(s) not registered in database: {', '.join(missing)}.",
            status_code=400,
        )
    return list(rows)


def register_user(
    db: Session,
    *,
    email: str,
    password: str,
    full_name: str,
    diet: str = "veg",
    city: str,
    budget_default: int | None = None,
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    normalized_email = email.strip().lower()
    if diet not in ALLOWED_DIETS:
        raise AppError("INVALID_DIET", f"Unsupported diet: {diet!r}.", status_code=400)
    if budget_default is not None and budget_default <= 0:
        raise AppError("INVALID_BUDGET", "budget_default must be positive.", status_code=400)

    existing = db.scalar(select(User.id).where(User.email == normalized_email))
    if existing is not None:
        raise AppError(
            code="EMAIL_ALREADY_REGISTERED",
            message="An account with this email already exists.",
            status_code=409,
        )

    allergen_codes = normalize_allergens(allergens or [])
    allergen_rows = _load_validated_allergen_rows(db, allergen_codes)

    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        full_name=full_name.strip(),
        diet=diet,
        city=city.strip(),
        budget_default=budget_default,
        allergens=allergen_rows,
    )
    db.add(user)
    try:
        db.flush()
        db.add(Cart(user_id=user.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            code="EMAIL_ALREADY_REGISTERED",
            message="An account with this email already exists.",
            status_code=409,
        ) from exc

    db.refresh(user)
    user = db.scalar(
        select(User).options(selectinload(User.allergens)).where(User.id == user.id)
    )
    assert user is not None
    access_token, expires_in = create_access_token(user.id)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": serialize_user(user),
    }


def authenticate_user(db: Session, *, email: str, password: str) -> dict[str, Any]:
    normalized_email = email.strip().lower()
    user = db.scalar(
        select(User).options(selectinload(User.allergens)).where(User.email == normalized_email)
    )
    if user is None or not verify_password(password, user.password_hash):
        raise AppError(
            code="INVALID_CREDENTIALS",
            message="Invalid email or password.",
            status_code=401,
        )

    access_token, expires_in = create_access_token(user.id)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": serialize_user(user),
    }


def update_profile(
    db: Session,
    user: User,
    *,
    full_name: str | None = None,
    diet: str | None = None,
    city: str | None = None,
    budget_default: int | None = None,
    clear_budget_default: bool = False,
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    if full_name is not None:
        user.full_name = full_name.strip()
    if diet is not None:
        if diet not in ALLOWED_DIETS:
            raise AppError("INVALID_DIET", f"Unsupported diet: {diet!r}.", status_code=400)
        user.diet = diet
    if city is not None:
        user.city = city.strip()
    if clear_budget_default:
        user.budget_default = None
    elif budget_default is not None:
        if budget_default <= 0:
            raise AppError("INVALID_BUDGET", "budget_default must be positive.", status_code=400)
        user.budget_default = budget_default

    if allergens is not None:
        allergen_codes = normalize_allergens(allergens)
        user.allergens = _load_validated_allergen_rows(db, allergen_codes)

    db.commit()
    refreshed = db.scalar(
        select(User)
        .options(selectinload(User.allergens))
        .execution_options(populate_existing=True)
        .where(User.id == user.id)
    )
    assert refreshed is not None
    return serialize_user(refreshed)


def list_addresses(db: Session, user: User) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(UserAddress)
        .where(UserAddress.user_id == user.id)
        .order_by(UserAddress.is_default.desc(), UserAddress.created_at.asc())
    ).all()
    return [serialize_address(r) for r in rows]


def _get_owned_address(db: Session, user: User, address_id: uuid.UUID) -> UserAddress:
    addr = db.scalar(
        select(UserAddress).where(
            UserAddress.id == address_id,
            UserAddress.user_id == user.id,
        )
    )
    if addr is None:
        raise AppError(
            code="ADDRESS_NOT_FOUND",
            message="Address not found.",
            status_code=404,
        )
    return addr


def create_address(
    db: Session,
    user: User,
    *,
    label: str,
    address_line: str,
    city: str,
    lat: float,
    lng: float,
    is_default: bool = False,
) -> dict[str, Any]:
    existing_count = db.scalar(
        select(func.count()).select_from(UserAddress).where(UserAddress.user_id == user.id)
    ) or 0
    should_be_default = is_default or existing_count == 0

    if should_be_default:
        db.execute(
            update(UserAddress)
            .where(UserAddress.user_id == user.id, UserAddress.is_default.is_(True))
            .values(is_default=False)
        )

    addr = UserAddress(
        user_id=user.id,
        label=label.strip(),
        address_line=address_line.strip(),
        city=city.strip(),
        lat=lat,
        lng=lng,
        is_default=should_be_default,
    )
    db.add(addr)
    db.commit()
    db.refresh(addr)
    return serialize_address(addr)


def update_address(
    db: Session,
    user: User,
    address_id: uuid.UUID,
    *,
    label: str | None = None,
    address_line: str | None = None,
    city: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    is_default: bool | None = None,
) -> dict[str, Any]:
    addr = _get_owned_address(db, user, address_id)
    if label is not None:
        addr.label = label.strip()
    if address_line is not None:
        addr.address_line = address_line.strip()
    if city is not None:
        addr.city = city.strip()
    if lat is not None:
        addr.lat = lat
    if lng is not None:
        addr.lng = lng
    if is_default is True:
        db.execute(
            update(UserAddress)
            .where(
                UserAddress.user_id == user.id,
                UserAddress.id != addr.id,
                UserAddress.is_default.is_(True),
            )
            .values(is_default=False)
        )
        addr.is_default = True
    elif is_default is False:
        addr.is_default = False

    db.commit()
    db.refresh(addr)
    return serialize_address(addr)


def delete_address(db: Session, user: User, address_id: uuid.UUID) -> None:
    addr = _get_owned_address(db, user, address_id)
    now = datetime.now(UTC)

    active_preview_id = db.scalar(
        select(OrderPreview.id).where(
            OrderPreview.address_id == addr.id,
            OrderPreview.user_id == user.id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.invalidated_at.is_(None),
            OrderPreview.expires_at > now,
        ).limit(1)
    )
    if active_preview_id is not None:
        raise AppError(
            code="ADDRESS_IN_USE_BY_PREVIEW",
            message="Cannot delete an address referenced by an active order preview.",
            status_code=409,
        )

    historical_preview_id = db.scalar(
        select(OrderPreview.id).where(OrderPreview.address_id == addr.id).limit(1)
    )
    if historical_preview_id is not None:
        raise AppError(
            code="ADDRESS_REFERENCED_BY_HISTORY",
            message="Cannot delete an address linked to historical order previews.",
            status_code=409,
        )

    was_default = addr.is_default
    db.delete(addr)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            code="ADDRESS_IN_USE",
            message="Address cannot be deleted because it is referenced by existing records.",
            status_code=409,
        ) from exc

    if was_default:
        replacement = db.scalar(
            select(UserAddress)
            .where(UserAddress.user_id == user.id)
            .order_by(UserAddress.created_at.asc())
            .limit(1)
        )
        if replacement is not None:
            replacement.is_default = True

    db.commit()
