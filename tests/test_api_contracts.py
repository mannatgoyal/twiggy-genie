"""Phase A API contract tests locking backend response shapes consumed by the SPA.

Prevents drift between backend services (`cart.py`, `orders.py`) and
frontend runtime validators/types (`frontend/src/types.ts`, `frontend/src/api/client.ts`).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

CART_TOP_KEYS = {
    "cart_id",
    "restaurant_id",
    "restaurant_name",
    "is_open",
    "items",
    "item_count",
    "subtotal",
    "estimated_delivery_fee",
    "estimated_tax",
    "estimated_total",
    "requires_high_value_confirm",
}
CART_ITEM_KEYS = {
    "dish_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "unit_price",
    "prep_minutes",
    "quantity",
    "line_total",
}
PREVIEW_TOP_KEYS = {
    "preview_id",
    "confirmation_id",
    "expires_at",
    "restaurant",
    "address",
    "items",
    "subtotal",
    "delivery_fee",
    "tax",
    "total_amount",
    "max_prep_minutes",
    "travel_minutes",
    "eta_minutes",
    "requires_high_value_confirm",
    "warnings",
}
ORDER_TOP_KEYS = {
    "order_id",
    "order_code",
    "status",
    "restaurant",
    "delivery_address",
    "items",
    "subtotal",
    "delivery_fee",
    "tax",
    "total_amount",
    "eta_minutes",
    "payment_method",
    "cancelled_reason",
    "placed_at",
    "timeline",
}


@pytest.mark.integration
def test_cart_preview_and_order_contracts_match_frontend_types(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="nonveg")

    # Empty cart contract
    empty_cart = api_client.get("/api/v1/cart", headers=u["headers"]).json()["data"]
    assert CART_TOP_KEYS.issubset(empty_cart.keys())
    assert empty_cart["restaurant_id"] is None
    assert empty_cart["restaurant_name"] is None
    assert empty_cart["is_open"] is None
    assert "restaurant" not in empty_cart
    assert "delivery_fee" not in empty_cart
    assert "total_amount" not in empty_cart

    # Populated cart contract
    cart = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 2, "mode": "set"},
    ).json()["data"]
    assert CART_TOP_KEYS.issubset(cart.keys())
    assert isinstance(cart["restaurant_id"], str)
    assert isinstance(cart["restaurant_name"], str)
    assert isinstance(cart["is_open"], bool)
    assert isinstance(cart["estimated_delivery_fee"], int)
    assert isinstance(cart["estimated_tax"], int)
    assert isinstance(cart["estimated_total"], int)
    assert len(cart["items"]) == 1
    assert CART_ITEM_KEYS.issubset(cart["items"][0].keys())

    # Order preview contract
    preview = api_client.post(
        "/api/v1/orders/preview",
        headers=u["headers"],
        json={},
    ).json()["data"]
    assert PREVIEW_TOP_KEYS.issubset(preview.keys())
    assert {"id", "name", "city", "cuisine"} == set(preview["restaurant"].keys())
    assert {"id", "label", "address_line", "city"} == set(preview["address"].keys())
    assert isinstance(preview["warnings"], list)
    assert "restaurant_id" not in preview
    assert "restaurant_name" not in preview
    assert "address_id" not in preview
    assert len(preview["items"]) == 1
    assert {"dish_id", "name", "unit_price", "quantity", "line_total"}.issubset(
        preview["items"][0].keys()
    )

    # Order summary contract (place, list, track, cancel)
    placed = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": preview["confirmation_id"], "high_value_confirmed": False},
    ).json()["data"]
    for obj in (
        placed,
        api_client.get("/api/v1/orders", headers=u["headers"]).json()["data"][0],
        api_client.get(f"/api/v1/orders/{placed['order_id']}", headers=u["headers"]).json()["data"],
        api_client.post(
            f"/api/v1/orders/{placed['order_id']}/cancel",
            headers=u["headers"],
            json={"reason": "Contract test"},
        ).json()["data"],
    ):
        assert ORDER_TOP_KEYS.issubset(obj.keys())
        assert {"id", "name", "city"} == set(obj["restaurant"].keys())
        assert "restaurant_id" not in obj
        assert "restaurant_name" not in obj
        assert "events" not in obj
        assert len(obj["items"]) == 1
        assert {"dish_id", "name", "unit_price", "quantity", "line_total"} == set(
            obj["items"][0].keys()
        )
        assert isinstance(obj["timeline"], list) and len(obj["timeline"]) >= 1
        assert {"status", "note", "timestamp"} == set(obj["timeline"][0].keys())
