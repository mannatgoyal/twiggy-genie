"""Confirmation token security, high-value gate, concurrency, and rollback tests."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.db import get_session_factory
from app.errors import AppError
from app.models.commerce import Cart, CartItem, Order, OrderPreview
from app.models.users import User
from app.services.orders import confirm_and_place_order, confirm_pending_preview_for_user
from sqlalchemy.orm import selectinload


@pytest.mark.integration
def test_confirmation_token_hashed_expiry_invalidation_and_single_use(
    api_client: TestClient, make_user
):
    u = make_user(city="Bengaluru", diet="nonveg")
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    raw_token = prev["confirmation_id"]

    # Token is stored ONLY as SHA-256 hash, never plaintext
    session = get_session_factory()()
    try:
        row = session.scalar(select(OrderPreview).where(OrderPreview.user_id == u["id"]))
        assert row is not None
        assert row.token_hash != raw_token
        assert len(row.token_hash) == 64
        assert raw_token not in str(row.cart_snapshot)
    finally:
        session.close()

    # Cart mutation invalidates pending preview
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 2, "mode": "set"},
    )
    inv = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": raw_token},
    )
    assert inv.status_code == 409
    assert inv.json()["error"]["code"] == "CONFIRMATION_INVALIDATED"

    # Expired token rejected
    prev2 = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    session = get_session_factory()()
    try:
        session.execute(
            update(OrderPreview)
            .where(OrderPreview.id == prev2["preview_id"])
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        session.commit()
    finally:
        session.close()
    exp = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev2["confirmation_id"]},
    )
    assert exp.status_code == 409
    assert exp.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    # Valid preview succeeds once and cannot be replayed
    prev3 = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    ok = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev3["confirmation_id"]},
    )
    assert ok.status_code == 201
    replay = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev3["confirmation_id"]},
    )
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"


@pytest.mark.integration
def test_high_value_gate_and_shared_text_confirmation_service(
    api_client: TestClient, make_user
):
    u = make_user(city="Bengaluru", diet="nonveg")

    # No pending preview -> shared second-turn confirmation fails closed
    session = get_session_factory()()
    try:
        user_obj = session.scalar(
            select(User).options(selectinload(User.allergens)).where(User.id == u["id"])
        )
        assert user_obj is not None
        with pytest.raises(AppError) as exc_none:
            confirm_pending_preview_for_user(session, user_obj)
        assert exc_none.value.code == "NO_PENDING_PREVIEW"
    finally:
        session.close()

    # 7 * ₹343 = ₹2,401 -> exceeds ₹2,000 high-value threshold
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 7, "mode": "set"},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    assert prev["total_amount"] > 2000
    assert prev["requires_high_value_confirm"] is True

    # Without high_value_confirmed=True -> rejected WITHOUT consuming preview
    blocked = api_client.post(
        "/api/v1/orders",
        headers=u["headers"],
        json={"confirmation_id": prev["confirmation_id"], "high_value_confirmed": False},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"

    # Shared second-turn confirmation entrypoint enforces the same gate, then succeeds when confirmed
    session = get_session_factory()()
    try:
        user_obj = session.scalar(
            select(User).options(selectinload(User.allergens)).where(User.id == u["id"])
        )
        assert user_obj is not None
        with pytest.raises(AppError) as exc_hv:
            confirm_pending_preview_for_user(session, user_obj, high_value_confirmed=False)
        assert exc_hv.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"

        # Mismatched expected_preview_id (e.g., from another conversation) fails closed
        with pytest.raises(AppError) as exc_mismatch:
            confirm_pending_preview_for_user(
                session,
                user_obj,
                expected_preview_id=uuid.UUID("00000000-0000-0000-0000-000000000000"),
                high_value_confirmed=True,
            )
        assert exc_mismatch.value.code == "NO_PENDING_PREVIEW"

        placed = confirm_pending_preview_for_user(
            session,
            user_obj,
            expected_preview_id=uuid.UUID(prev["preview_id"]),
            high_value_confirmed=True,
        )
        assert placed["status"] == "PLACED"
        assert placed["total_amount"] == prev["total_amount"]
    finally:
        session.close()


@pytest.mark.integration
def test_concurrent_double_submit_creates_exactly_one_order(
    api_client: TestClient, make_user
):
    u = make_user(city="Bengaluru", diet="nonveg")
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    conf_id = prev["confirmation_id"]

    def _attempt(_i: int) -> str:
        s = get_session_factory()()
        try:
            user_obj = s.scalar(
                select(User).options(selectinload(User.allergens)).where(User.id == u["id"])
            )
            assert user_obj is not None
            confirm_and_place_order(s, user_obj, confirmation_id=conf_id)
            return "PLACED"
        except AppError as exc:
            return exc.code
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_attempt, range(4)))

    assert results.count("PLACED") == 1
    assert results.count("CONFIRMATION_ALREADY_USED") == 3

    session = get_session_factory()()
    try:
        order_count = session.scalar(
            select(func.count()).select_from(Order).where(Order.user_id == u["id"])
        )
        assert order_count == 1
    finally:
        session.close()


@pytest.mark.integration
def test_transaction_rollback_leaves_no_partial_order_or_consumed_preview(
    api_client: TestClient, make_user
):
    u = make_user(city="Bengaluru", diet="nonveg")
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]

    session = get_session_factory()()
    try:
        user_obj = session.scalar(
            select(User).options(selectinload(User.allergens)).where(User.id == u["id"])
        )
        assert user_obj is not None
        with patch("app.services.orders.OrderStatusEvent", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError, match="boom"):
                confirm_and_place_order(
                    session,
                    user_obj,
                    confirmation_id=prev["confirmation_id"],
                )
    finally:
        session.close()

    # Verify DB rolled back completely
    session = get_session_factory()()
    try:
        assert (
            session.scalar(select(func.count()).select_from(Order).where(Order.user_id == u["id"]))
            == 0
        )
        preview_row = session.scalar(
            select(OrderPreview).where(OrderPreview.id == prev["preview_id"])
        )
        assert preview_row is not None and preview_row.consumed_at is None
        cart_count = session.scalar(
            select(func.count())
            .select_from(CartItem)
            .join(Cart, Cart.id == CartItem.cart_id)
            .where(Cart.user_id == u["id"])
        )
        assert cart_count == 1
    finally:
        session.close()
