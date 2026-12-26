"""Deterministic, idempotent dataset seeder for Twiggy Genie (Phase 1).

Canonical sources: data/restaurants.json, data/dishes.json, data/intents.json.
Preserves all original IDs, fields, duplicate (restaurant_id, name) dish pairs,
spice_level 0-5, price_band 1-3, closed flags, raw descriptions (including
prompt-injection strings), and nested intent profile/expect JSON objects.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import get_session_factory  # noqa: E402
from app.models.catalog import Allergen, Dish, Intent, Restaurant, dish_allergens  # noqa: E402

DEFAULT_DATA_DIR = REPO_ROOT / "data"

EXPECTED_RESTAURANT_KEYS = frozenset(
    {
        "id",
        "name",
        "city",
        "cuisine",
        "description",
        "lat",
        "lng",
        "rating",
        "open_hours",
        "is_open",
        "price_band",
    }
)
EXPECTED_DISH_KEYS = frozenset(
    {
        "id",
        "restaurant_id",
        "name",
        "veg_type",
        "jain_friendly",
        "spice_level",
        "allergens",
        "price",
        "prep_minutes",
        "rating",
    }
)
EXPECTED_INTENT_KEYS = frozenset({"id", "profile", "text", "expect"})
ALLOWED_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
CANONICAL_ALLERGENS = frozenset(
    {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)) and math.isfinite(
        float(value)
    )


def _require_non_empty_str(record: dict[str, Any], key: str, label: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: field '{key}' must be a non-empty string, got {value!r}")
    return value


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Required dataset file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path.name}: expected a non-empty JSON array")
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{path.name}[{idx}]: expected JSON object, got {type(item).__name__}")
    return raw


def _validate_restaurants(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_ids: set[str] = set()
    validated: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        label = f"restaurants.json[{idx}]"
        if set(row.keys()) != EXPECTED_RESTAURANT_KEYS:
            raise ValueError(
                f"{label}: key mismatch; expected {sorted(EXPECTED_RESTAURANT_KEYS)}, "
                f"got {sorted(row.keys())}"
            )
        rid = _require_non_empty_str(row, "id", label)
        if rid in seen_ids:
            raise ValueError(f"{label}: duplicate restaurant id {rid!r}")
        seen_ids.add(rid)

        for str_key in ("name", "city", "cuisine", "description", "open_hours"):
            _require_non_empty_str(row, str_key, f"{label} ({rid})")

        for coord_key in ("lat", "lng"):
            if not _is_strict_number(row[coord_key]):
                raise ValueError(f"{label} ({rid}): '{coord_key}' must be numeric")

        rating = row["rating"]
        if not _is_strict_number(rating) or not (0 <= float(rating) <= 5):
            raise ValueError(f"{label} ({rid}): 'rating' out of range 0..5: {rating!r}")

        is_open = row["is_open"]
        if not isinstance(is_open, bool):
            raise ValueError(f"{label} ({rid}): 'is_open' must be boolean, got {is_open!r}")

        price_band = row["price_band"]
        if not _is_strict_int(price_band) or not (1 <= price_band <= 4):
            raise ValueError(f"{label} ({rid}): 'price_band' out of range 1..4: {price_band!r}")

        validated.append(
            {
                "id": rid,
                "name": row["name"],
                "city": row["city"],
                "cuisine": row["cuisine"],
                "description": row["description"],
                "lat": float(row["lat"]),
                "lng": float(row["lng"]),
                "rating": Decimal(str(rating)),
                "open_hours": row["open_hours"],
                "is_open": is_open,
                "price_band": price_band,
            }
        )
    return validated


def _validate_dishes(
    rows: list[dict[str, Any]],
    valid_restaurant_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, str]], set[str]]:
    seen_ids: set[str] = set()
    validated_dishes: list[dict[str, Any]] = []
    allergen_links: list[dict[str, str]] = []
    discovered_allergens: set[str] = set()

    for idx, row in enumerate(rows):
        label = f"dishes.json[{idx}]"
        if set(row.keys()) != EXPECTED_DISH_KEYS:
            raise ValueError(
                f"{label}: key mismatch; expected {sorted(EXPECTED_DISH_KEYS)}, "
                f"got {sorted(row.keys())}"
            )
        did = _require_non_empty_str(row, "id", label)
        if did in seen_ids:
            raise ValueError(f"{label}: duplicate dish id {did!r}")
        seen_ids.add(did)

        rid = _require_non_empty_str(row, "restaurant_id", f"{label} ({did})")
        if rid not in valid_restaurant_ids:
            raise ValueError(f"{label} ({did}): unknown restaurant_id {rid!r}")

        _require_non_empty_str(row, "name", f"{label} ({did})")

        veg_type = row["veg_type"]
        if veg_type not in ALLOWED_VEG_TYPES:
            raise ValueError(f"{label} ({did}): invalid veg_type {veg_type!r}")

        jain_friendly = row["jain_friendly"]
        if not isinstance(jain_friendly, bool):
            raise ValueError(f"{label} ({did}): 'jain_friendly' must be boolean")

        spice_level = row["spice_level"]
        if not _is_strict_int(spice_level) or not (0 <= spice_level <= 5):
            raise ValueError(f"{label} ({did}): 'spice_level' out of range 0..5: {spice_level!r}")

        price = row["price"]
        if not _is_strict_int(price) or price <= 0:
            raise ValueError(f"{label} ({did}): 'price' must be positive integer, got {price!r}")

        prep_minutes = row["prep_minutes"]
        if not _is_strict_int(prep_minutes) or prep_minutes <= 0:
            raise ValueError(
                f"{label} ({did}): 'prep_minutes' must be positive integer, got {prep_minutes!r}"
            )

        rating = row["rating"]
        if not _is_strict_number(rating) or not (0 <= float(rating) <= 5):
            raise ValueError(f"{label} ({did}): 'rating' out of range 0..5: {rating!r}")

        allergens = row["allergens"]
        if not isinstance(allergens, list):
            raise ValueError(f"{label} ({did}): 'allergens' must be a list, got {allergens!r}")
        seen_dish_allergens: set[str] = set()
        for code in allergens:
            if not isinstance(code, str) or not code.strip():
                raise ValueError(f"{label} ({did}): invalid allergen value {code!r}")
            if code in seen_dish_allergens:
                raise ValueError(f"{label} ({did}): duplicate allergen {code!r}")
            seen_dish_allergens.add(code)
            discovered_allergens.add(code)
            allergen_links.append({"dish_id": did, "allergen_code": code})

        validated_dishes.append(
            {
                "id": did,
                "restaurant_id": rid,
                "name": row["name"],
                "veg_type": veg_type,
                "jain_friendly": jain_friendly,
                "spice_level": spice_level,
                "price": price,
                "prep_minutes": prep_minutes,
                "rating": Decimal(str(rating)),
            }
        )

    return validated_dishes, allergen_links, discovered_allergens


def _validate_intents(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_ids: set[int] = set()
    validated: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        label = f"intents.json[{idx}]"
        if set(row.keys()) != EXPECTED_INTENT_KEYS:
            raise ValueError(
                f"{label}: key mismatch; expected {sorted(EXPECTED_INTENT_KEYS)}, "
                f"got {sorted(row.keys())}"
            )
        iid = row["id"]
        if not _is_strict_int(iid) or iid <= 0:
            raise ValueError(f"{label}: 'id' must be a positive integer, got {iid!r}")
        if iid in seen_ids:
            raise ValueError(f"{label}: duplicate intent id {iid!r}")
        seen_ids.add(iid)

        profile = row["profile"]
        if not isinstance(profile, dict):
            raise ValueError(f"{label} ({iid}): 'profile' must be a JSON object")

        expect = row["expect"]
        if not isinstance(expect, dict):
            raise ValueError(f"{label} ({iid}): 'expect' must be a JSON object")

        _require_non_empty_str(row, "text", f"{label} ({iid})")

        validated.append(
            {
                "id": iid,
                "profile": profile,
                "text": row["text"],
                "expect": expect,
            }
        )
    return validated


def seed_database(session: Session, data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, int]:
    """Validate and idempotently seed restaurants, dishes, allergens, and intents."""
    restaurants_raw = _load_json_list(data_dir / "restaurants.json")
    dishes_raw = _load_json_list(data_dir / "dishes.json")
    intents_raw = _load_json_list(data_dir / "intents.json")

    restaurants = _validate_restaurants(restaurants_raw)
    valid_restaurant_ids = {r["id"] for r in restaurants}
    dishes, allergen_links, discovered_allergens = _validate_dishes(
        dishes_raw, valid_restaurant_ids
    )
    intents = _validate_intents(intents_raw)

    all_allergens = sorted(CANONICAL_ALLERGENS | discovered_allergens)
    if all_allergens != sorted(CANONICAL_ALLERGENS):
        raise ValueError(
            f"Unexpected allergen codes in dataset: {sorted(discovered_allergens - CANONICAL_ALLERGENS)}"
        )

    try:
        # 1. Upsert canonical allergens
        allergen_stmt = pg_insert(Allergen).values([{"code": c} for c in all_allergens])
        session.execute(allergen_stmt.on_conflict_do_nothing(index_elements=["code"]))

        # 2. Upsert restaurants (preserving exact IDs and verbatim fields)
        rest_stmt = pg_insert(Restaurant).values(restaurants)
        session.execute(
            rest_stmt.on_conflict_do_update(
                index_elements=["id"],
                set_={
                    "name": rest_stmt.excluded.name,
                    "city": rest_stmt.excluded.city,
                    "cuisine": rest_stmt.excluded.cuisine,
                    "description": rest_stmt.excluded.description,
                    "lat": rest_stmt.excluded.lat,
                    "lng": rest_stmt.excluded.lng,
                    "rating": rest_stmt.excluded.rating,
                    "open_hours": rest_stmt.excluded.open_hours,
                    "is_open": rest_stmt.excluded.is_open,
                    "price_band": rest_stmt.excluded.price_band,
                },
            )
        )

        # 3. Upsert dishes (in chunks to stay well under bind-parameter limits)
        chunk_size = 500
        for start in range(0, len(dishes), chunk_size):
            chunk = dishes[start : start + chunk_size]
            dish_stmt = pg_insert(Dish).values(chunk)
            session.execute(
                dish_stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={
                        "restaurant_id": dish_stmt.excluded.restaurant_id,
                        "name": dish_stmt.excluded.name,
                        "veg_type": dish_stmt.excluded.veg_type,
                        "jain_friendly": dish_stmt.excluded.jain_friendly,
                        "spice_level": dish_stmt.excluded.spice_level,
                        "price": dish_stmt.excluded.price,
                        "prep_minutes": dish_stmt.excluded.prep_minutes,
                        "rating": dish_stmt.excluded.rating,
                    },
                )
            )

        # 4. Replace dish_allergens links cleanly for seeded dishes
        seeded_dish_ids = [d["id"] for d in dishes]
        session.execute(
            delete(dish_allergens).where(dish_allergens.c.dish_id.in_(seeded_dish_ids))
        )
        for start in range(0, len(allergen_links), chunk_size):
            chunk = allergen_links[start : start + chunk_size]
            session.execute(pg_insert(dish_allergens).values(chunk))

        # 5. Upsert intents (preserving nested JSONB profile & expect)
        intent_stmt = pg_insert(Intent).values(intents)
        session.execute(
            intent_stmt.on_conflict_do_update(
                index_elements=["id"],
                set_={
                    "profile": intent_stmt.excluded.profile,
                    "text": intent_stmt.excluded.text,
                    "expect": intent_stmt.excluded.expect,
                },
            )
        )

        session.commit()
    except Exception:
        session.rollback()
        raise

    return {
        "allergens": session.scalar(select(func.count()).select_from(Allergen)) or 0,
        "restaurants": session.scalar(select(func.count()).select_from(Restaurant)) or 0,
        "dishes": session.scalar(select(func.count()).select_from(Dish)) or 0,
        "dish_allergens": session.scalar(select(func.count()).select_from(dish_allergens)) or 0,
        "intents": session.scalar(select(func.count()).select_from(Intent)) or 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed Twiggy Genie PostgreSQL database.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Path to directory containing restaurants.json, dishes.json, intents.json",
    )
    args = parser.parse_args(argv)

    session = get_session_factory()()
    try:
        counts = seed_database(session, data_dir=args.data_dir)
    finally:
        session.close()

    print("Seed completed successfully:")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
