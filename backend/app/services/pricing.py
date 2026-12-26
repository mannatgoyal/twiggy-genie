"""Deterministic pricing, ETA, dietary compatibility, and cart-hash helpers."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.errors import AppError

EARTH_RADIUS_KM = 6371.0
URBAN_SPEED_KMH = 25.0
MIN_TRAVEL_MINUTES = 5
FREE_DELIVERY_THRESHOLD_INR = 500
FLAT_DELIVERY_FEE_INR = 30
GST_RATE_PERCENT = Decimal("5")

DIET_RANK: dict[str, int] = {
    "nonveg": 0,
    "egg": 1,
    "veg": 2,
    "jain": 3,
}

CANONICAL_ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
)


def normalize_allergens(codes: Iterable[str]) -> set[str]:
    """Validate and normalize allergen codes against canonical dataset set."""
    normalized: set[str] = set()
    for raw in codes:
        code = raw.strip().lower()
        if code not in CANONICAL_ALLERGENS:
            raise AppError(
                code="UNKNOWN_ALLERGEN",
                message=f"Unsupported allergen code: {raw!r}.",
                status_code=400,
                details={"allowed_allergens": sorted(CANONICAL_ALLERGENS)},
            )
        normalized.add(code)
    return normalized


def stricter_diet(first: str, second: str | None) -> str:
    """Return the stricter of two dietary constraints (jain > veg > egg > nonveg)."""
    if first not in DIET_RANK:
        raise AppError(
            code="INVALID_DIET",
            message=f"Unsupported dietary preference: {first!r}.",
            status_code=400,
        )
    if second is None:
        return first
    if second not in DIET_RANK:
        raise AppError(
            code="INVALID_DIET",
            message=f"Unsupported dietary preference: {second!r}.",
            status_code=400,
        )
    return first if DIET_RANK[first] >= DIET_RANK[second] else second


def dish_satisfies_diet(veg_type: str, jain_friendly: bool, required_diet: str) -> bool:
    """Return True if a dish satisfies the required dietary constraint."""
    if required_diet == "nonveg":
        return True
    if required_diet == "egg":
        return veg_type in ("veg", "egg")
    if required_diet == "veg":
        return veg_type == "veg"
    if required_diet == "jain":
        return veg_type == "veg" and bool(jain_friendly)
    raise AppError(
        code="INVALID_DIET",
        message=f"Unsupported dietary preference: {required_diet!r}.",
        status_code=400,
    )


def validate_dish_safety(
    *,
    dish_id: str,
    dish_name: str,
    veg_type: str,
    jain_friendly: bool,
    dish_allergen_codes: set[str] | frozenset[str] | None,
    required_diet: str,
    excluded_allergens: set[str] | frozenset[str],
) -> None:
    """Enforce diet and allergen safety rules; fail closed if allergen data is missing."""
    if dish_allergen_codes is None:
        raise AppError(
            code="ALLERGEN_DATA_MISSING",
            message=f"Allergen information is unavailable for dish {dish_id}; refusing to proceed safely.",
            status_code=409,
            details={"dish_id": dish_id},
        )

    if not dish_satisfies_diet(veg_type, jain_friendly, required_diet):
        raise AppError(
            code="DIET_CONFLICT",
            message=f"'{dish_name}' ({dish_id}) does not satisfy your '{required_diet}' diet.",
            status_code=409,
            details={
                "dish_id": dish_id,
                "dish_veg_type": veg_type,
                "dish_jain_friendly": jain_friendly,
                "required_diet": required_diet,
            },
        )

    conflicts = sorted(set(dish_allergen_codes) & set(excluded_allergens))
    if conflicts:
        raise AppError(
            code="ALLERGEN_CONFLICT",
            message=f"'{dish_name}' ({dish_id}) contains restricted allergen(s): {', '.join(conflicts)}.",
            status_code=409,
            details={
                "dish_id": dish_id,
                "conflicting_allergens": conflicts,
            },
        )


def compute_pricing(line_pairs: Sequence[tuple[int, int]]) -> dict[str, int]:
    """Compute integer rupee pricing strictly from (unit_price, quantity) pairs."""
    if not line_pairs:
        return {"subtotal": 0, "delivery_fee": 0, "tax": 0, "total_amount": 0}
    subtotal = sum(price * qty for price, qty in line_pairs)
    delivery_fee = 0 if subtotal >= FREE_DELIVERY_THRESHOLD_INR else FLAT_DELIVERY_FEE_INR
    tax = int(
        (Decimal(subtotal) * GST_RATE_PERCENT / Decimal("100")).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
    )
    total_amount = subtotal + delivery_fee + tax
    return {
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "tax": tax,
        "total_amount": total_amount,
    }


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return EARTH_RADIUS_KM * c


def compute_eta(
    max_prep_minutes: int,
    rest_lat: float,
    rest_lng: float,
    addr_lat: float,
    addr_lng: float,
) -> dict[str, int]:
    """Compute deterministic ETA = max(prep_minutes) + travel_minutes."""
    distance_km = haversine_km(rest_lat, rest_lng, addr_lat, addr_lng)
    travel_minutes = max(MIN_TRAVEL_MINUTES, math.ceil((distance_km / URBAN_SPEED_KMH) * 60))
    return {
        "max_prep_minutes": int(max_prep_minutes),
        "travel_minutes": int(travel_minutes),
        "eta_minutes": int(max_prep_minutes) + int(travel_minutes),
    }


def build_cart_snapshot(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return canonical dish_id-sorted snapshot used for hashing and preview binding."""
    return sorted(
        [
            {
                "dish_id": str(item["dish_id"]),
                "quantity": int(item["quantity"]),
                "unit_price": int(item["unit_price"]),
            }
            for item in items
        ],
        key=lambda x: x["dish_id"],
    )


def compute_cart_hash(
    *,
    restaurant_id: str,
    address_id: uuid.UUID,
    snapshot: Sequence[Mapping[str, Any]],
) -> str:
    """Compute deterministic SHA-256 hash binding restaurant, address, and cart snapshot."""
    canonical = json.dumps(
        {
            "restaurant_id": restaurant_id,
            "address_id": str(address_id),
            "items": list(snapshot),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hash_confirmation_token(raw_token: str) -> str:
    """Hash a plaintext confirmation token with SHA-256 before database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
