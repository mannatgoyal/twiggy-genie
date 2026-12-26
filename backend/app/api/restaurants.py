"""Authenticated restaurant search and menu endpoints (/api/v1/restaurants)."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.users import User
from app.security.deps import get_current_user
from app.services import catalog as catalog_service

router = APIRouter(prefix="/api/v1/restaurants", tags=["catalog"])


@router.get("")
def search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    open_only: bool = True,
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_price_band: int | None = Query(default=None, ge=1, le=4),
    diet: Literal["veg", "egg", "nonveg", "jain"] | None = None,
    exclude_allergen: list[str] | None = Query(default=None),
    max_price: int | None = Query(default=None, gt=0),
    max_prep_minutes: int | None = Query(default=None, gt=0),
    max_eta_minutes: int | None = Query(default=None, gt=0, le=300),
    limit: int = Query(default=10, ge=1, le=30),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = catalog_service.search_restaurants(
        db,
        current_user,
        city=city,
        cuisine=cuisine,
        query=query,
        open_only=open_only,
        min_rating=min_rating,
        max_price_band=max_price_band,
        diet=diet,
        exclude_allergens=exclude_allergen,
        max_price=max_price,
        max_prep_minutes=max_prep_minutes,
        max_eta_minutes=max_eta_minutes,
        limit=limit,
    )
    return {"ok": True, "data": data}


@router.get("/{restaurant_id}/menu")
def get_menu(
    restaurant_id: str,
    query: str | None = None,
    veg_type: Literal["veg", "egg", "nonveg"] | None = None,
    jain_only: bool = False,
    exclude_allergen: list[str] | None = Query(default=None),
    max_price: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_prep_minutes: int | None = Query(default=None, gt=0),
    sort_by: Literal["rating", "price", "prep_minutes"] = "rating",
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    data = catalog_service.get_menu(
        db,
        current_user,
        restaurant_id,
        query=query,
        veg_type=veg_type,
        jain_only=jain_only,
        exclude_allergens=exclude_allergen,
        max_price=max_price,
        min_spice=min_spice,
        max_spice=max_spice,
        max_prep_minutes=max_prep_minutes,
        sort_by=sort_by,
    )
    return {"ok": True, "data": data}
