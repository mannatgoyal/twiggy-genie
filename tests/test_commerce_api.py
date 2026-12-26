"""Commerce REST API tests: cart modes, conflicts, pricing, order lifecycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.db import get_session_factory
from app.models.commerce import Order


@pytest.mark.integration
def test_cart_add_set_remove_clear_and_restaurant_conflict(api_client: TestClient, make_user):
    u = make_user(city="Bengaluru", diet="nonveg")

    # mode="add" increments quantity
    r1 = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 2, "mode": "add"},
    )
    assert r1.status_code == 200
    assert r1.json()["data"]["items"][0]["quantity"] == 2

    r2 = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert r2.status_code == 200
    assert r2.json()["data"]["items"][0]["quantity"] == 3

    # mode="set" sets exact quantity (used by "make it three" / "make it two")
    r3 = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 2, "mode": "set"},
    )
    assert r3.status_code == 200
    assert r3.json()["data"]["items"][0]["quantity"] == 2
    assert r3.json()["data"]["subtotal"] == 343 * 2

    # Quantity limits enforced
    assert (
        api_client.post(
            "/api/v1/cart/items",
            headers=u["headers"],
            json={"dish_id": "D0001", "quantity": 51, "mode": "set"},
        ).status_code
        == 422
    )
    # Client-supplied price rejected by extra="forbid"
    assert (
        api_client.post(
            "/api/v1/cart/items",
            headers=u["headers"],
            json={"dish_id": "D0001", "quantity": 1, "price": 1},
        ).status_code
        == 422
    )

    # Mixing items from a different open Bengaluru restaurant blocked
    bengaluru_open = api_client.get(
        "/api/v1/restaurants",
        headers=u["headers"],
        params={"open_only": True, "limit": 10},
    ).json()["data"]["restaurants"]
    other_rest_id = next(r["id"] for r in bengaluru_open if r["id"] != "R001")
    other_dish = api_client.get(
        f"/api/v1/restaurants/{other_rest_id}/menu", headers=u["headers"]
    ).json()["data"]["dishes"][0]["id"]
    mismatch = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": other_dish, "quantity": 1},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "CART_RESTAURANT_MISMATCH"

    # Explicit switch clears previous cart
    switched = api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": other_dish, "quantity": 1, "clear_if_different_restaurant": True},
    )
    assert switched.status_code == 200
    assert switched.json()["data"]["restaurant_id"] == other_rest_id
    assert len(switched.json()["data"]["items"]) == 1

    # Setting quantity=0 via PATCH removes item and resets restaurant_id
    cleared = api_client.patch(
        f"/api/v1/cart/items/{other_dish}",
        headers=u["headers"],
        json={"quantity": 0},
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["items"] == []
    assert cleared.json()["data"]["restaurant_id"] is None


@pytest.mark.integration
def test_order_lifecycle_tracking_and_cancellation_rules(api_client: TestClient, make_user):
    u = make_user(city="Bengaluru", diet="nonveg")
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    assert prev["subtotal"] == 343
    assert prev["delivery_fee"] == 30
    assert prev["tax"] == round(343 * 0.05)
    assert prev["total_amount"] == 343 + 30 + round(343 * 0.05)

    placed = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev["confirmation_id"]},
    )
    assert placed.status_code == 201
    order = placed.json()["data"]
    assert order["status"] == "PLACED"
    assert order["total_amount"] == prev["total_amount"]

    # Cart cleared after placement
    assert api_client.get("/api/v1/cart", headers=u["headers"]).json()["data"]["items"] == []

    # Track by both UUID and order_code
    t1 = api_client.get(f"/api/v1/orders/{order['order_id']}", headers=u["headers"])
    t2 = api_client.get(f"/api/v1/orders/{order['order_code']}", headers=u["headers"])
    assert t1.status_code == 200 and t2.status_code == 200
    assert t1.json()["data"]["order_code"] == order["order_code"]

    # Cancel allowed while PLACED
    cancelled = api_client.post(
        f"/api/v1/orders/{order['order_id']}/cancel",
        headers=u["headers"],
        json={"reason": "Changed mind"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["data"]["status"] == "CANCELLED"

    # Re-cancelling is rejected
    again = api_client.post(
        f"/api/v1/orders/{order['order_id']}/cancel",
        headers=u["headers"],
        json={"reason": "Again"},
    )
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "ORDER_NOT_CANCELLABLE"

    # Order progressed to OUT_FOR_DELIVERY/DELIVERED cannot be cancelled
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    prev2 = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    order2 = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev2["confirmation_id"]},
    ).json()["data"]

    session = get_session_factory()()
    try:
        session.execute(
            update(Order)
            .where(Order.id == order2["order_id"])
            .values(placed_at=datetime.now(UTC) - timedelta(minutes=60))
        )
        session.commit()
    finally:
        session.close()

    late_cancel = api_client.post(
        f"/api/v1/orders/{order2['order_id']}/cancel",
        headers=u["headers"],
        json={},
    )
    assert late_cancel.status_code == 409
    assert late_cancel.json()["error"]["code"] == "ORDER_NOT_CANCELLABLE"
