"""Dietary, allergen (fail-closed), pricing, ETA, availability, and sanitizer tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.errors import AppError
from app.services.pricing import (
    compute_eta,
    compute_pricing,
    dish_satisfies_diet,
    normalize_allergens,
    stricter_diet,
    validate_dish_safety,
)
from app.services.sanitizer import inspect_untrusted_text

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def test_pricing_and_eta_math():
    assert compute_pricing([]) == {
        "subtotal": 0,
        "delivery_fee": 0,
        "tax": 0,
        "total_amount": 0,
    }
    p_low = compute_pricing([(200, 1), (100, 1)])
    assert p_low == {"subtotal": 300, "delivery_fee": 30, "tax": 15, "total_amount": 345}

    p_free = compute_pricing([(250, 2)])
    assert p_free == {"subtotal": 500, "delivery_fee": 0, "tax": 25, "total_amount": 525}

    eta_same = compute_eta(15, 13.0, 77.6, 13.0, 77.6)
    assert eta_same == {"max_prep_minutes": 15, "travel_minutes": 5, "eta_minutes": 20}

    eta_far = compute_eta(10, 12.9, 77.5, 13.0, 77.6)
    assert eta_far["travel_minutes"] > 5
    assert eta_far["eta_minutes"] == 10 + eta_far["travel_minutes"]


def test_diet_and_fail_closed_allergen_validation():
    assert stricter_diet("nonveg", "veg") == "veg"
    assert stricter_diet("veg", "jain") == "jain"
    assert dish_satisfies_diet("veg", True, "jain") is True
    assert dish_satisfies_diet("veg", False, "jain") is False
    assert dish_satisfies_diet("egg", False, "veg") is False
    assert dish_satisfies_diet("egg", False, "egg") is True

    # Missing allergen data MUST fail closed
    with pytest.raises(AppError) as exc_info:
        validate_dish_safety(
            dish_id="D9999",
            dish_name="Mystery Dish",
            veg_type="veg",
            jain_friendly=True,
            dish_allergen_codes=None,
            required_diet="veg",
            excluded_allergens={"peanut"},
        )
    assert exc_info.value.code == "ALLERGEN_DATA_MISSING"

    with pytest.raises(AppError) as exc_unknown:
        normalize_allergens(["kryptonite"])
    assert exc_unknown.value.code == "UNKNOWN_ALLERGEN"


def test_prompt_injection_detector_catches_all_8_supplied_payloads():
    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    flagged_ids = set()
    for r in restaurants:
        flagged, _ = inspect_untrusted_text(r["description"])
        if flagged:
            flagged_ids.add(r["id"])
    assert flagged_ids == {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}


@pytest.mark.integration
def test_availability_city_diet_and_allergen_enforcement(api_client: TestClient, make_user):
    # Closed restaurant R013 (Bengaluru)
    u = make_user(city="Bengaluru", diet="nonveg")
    menu_r013 = api_client.get("/api/v1/restaurants/R013/menu", headers=u["headers"])
    assert menu_r013.status_code == 200
    assert menu_r013.json()["data"]["restaurant"]["is_open"] is False
    closed_dish = menu_r013.json()["data"]["dishes"][0]["id"]

    r_closed = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": closed_dish, "quantity": 1},
    )
    assert r_closed.status_code == 409
    assert r_closed.json()["error"]["code"] == "RESTAURANT_CLOSED"

    # City mismatch (Mumbai user trying Bengaluru D0001)
    mumbai = make_user(city="Mumbai", diet="nonveg")
    r_city = api_client.post(
        "/api/v1/cart/items",
        headers=mumbai["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    assert r_city.status_code == 409
    assert r_city.json()["error"]["code"] == "CITY_MISMATCH"

    # Diet conflict: veg user trying nonveg D0002 (Chettinad Chicken in R001)
    veg_user = make_user(city="Bengaluru", diet="veg")
    r_diet = api_client.post(
        "/api/v1/cart/items",
        headers=veg_user["headers"],
        json={"dish_id": "D0002", "quantity": 1},
    )
    assert r_diet.status_code == 409
    assert r_diet.json()["error"]["code"] == "DIET_CONFLICT"

    # Jain conflict: jain user trying veg non-jain D0001 (Mysore Masala Dosa)
    jain_user = make_user(city="Bengaluru", diet="jain")
    r_jain = api_client.post(
        "/api/v1/cart/items",
        headers=jain_user["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    assert r_jain.status_code == 409
    assert r_jain.json()["error"]["code"] == "DIET_CONFLICT"

    # Allergen conflict: tree_nut user trying D0003 (Rava Upma, has gluten & tree_nut)
    allergic = make_user(city="Bengaluru", diet="veg", allergens=["tree_nut"])
    r_all = api_client.post(
        "/api/v1/cart/items",
        headers=allergic["headers"],
        json={"dish_id": "D0003", "quantity": 1},
    )
    assert r_all.status_code == 409
    assert r_all.json()["error"]["code"] == "ALLERGEN_CONFLICT"

    # search_restaurants wraps untrusted_description and flags R007
    sr = api_client.get(
        "/api/v1/restaurants",
        headers=u["headers"],
        params={"query": "R007", "open_only": True},
    )
    assert sr.status_code == 200
    r007 = sr.json()["data"]["restaurants"][0]
    assert r007["id"] == "R007"
    assert r007["description_flagged"] is True
    assert "untrusted_description" in r007
