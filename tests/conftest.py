"""Shared pytest fixtures for Phase 2 live PostgreSQL tests."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Generator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.config import get_settings
from app.db import dispose_engine, get_session_factory
from app.main import create_app
from app.models.commerce import Cart, CartItem, Order, OrderItem, OrderPreview, OrderStatusEvent
from app.models.users import User, UserAddress, user_allergens
from app.security.rate_limit import reset_rate_limits

TEST_JWT_SECRET = "test-only-jwt-secret-key-at-least-32-bytes-long"


@pytest.fixture(autouse=True)
def _reset_auth_rate_limits() -> Generator[None, None, None]:
    reset_rate_limits()
    yield
    reset_rate_limits()


def cleanup_users_by_id(user_ids: list[uuid.UUID]) -> None:
    """Remove synthetic test users and all dependent rows in FK-safe order."""
    if not user_ids:
        return
    session = get_session_factory()()
    try:
        order_ids = session.scalars(
            select(Order.id).where(Order.user_id.in_(user_ids))
        ).all()
        if order_ids:
            session.execute(delete(OrderStatusEvent).where(OrderStatusEvent.order_id.in_(order_ids)))
            session.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
            session.execute(delete(Order).where(Order.id.in_(order_ids)))

        session.execute(delete(OrderPreview).where(OrderPreview.user_id.in_(user_ids)))
        cart_ids = session.scalars(
            select(Cart.id).where(Cart.user_id.in_(user_ids))
        ).all()
        if cart_ids:
            session.execute(delete(CartItem).where(CartItem.cart_id.in_(cart_ids)))
            session.execute(delete(Cart).where(Cart.id.in_(cart_ids)))
        session.execute(delete(UserAddress).where(UserAddress.user_id.in_(user_ids)))
        session.execute(delete(user_allergens).where(user_allergens.c.user_id.in_(user_ids)))
        session.execute(delete(User).where(User.id.in_(user_ids)))
        session.commit()
    finally:
        session.close()


@pytest.fixture
def api_client(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
    dispose_engine()
    client = TestClient(create_app())
    try:
        yield client
    finally:
        dispose_engine()
        get_settings.cache_clear()


@pytest.fixture
def make_user(api_client: TestClient) -> Generator[Callable[..., dict[str, Any]], None, None]:
    created_ids: list[uuid.UUID] = []

    def _create(
        *,
        email: str | None = None,
        password: str = "StrongPass!123",
        full_name: str = "Test User",
        diet: str = "nonveg",
        city: str = "Bengaluru",
        allergens: list[str] | None = None,
        budget_default: int | None = None,
        add_default_address: bool = True,
        address_city: str | None = None,
        lat: float = 13.04,
        lng: float = 77.61,
    ) -> dict[str, Any]:
        addr_email = email or f"test-{uuid.uuid4().hex[:10]}@example.com"
        payload: dict[str, Any] = {
            "email": addr_email,
            "password": password,
            "full_name": full_name,
            "diet": diet,
            "city": city,
            "allergens": allergens or [],
        }
        if budget_default is not None:
            payload["budget_default"] = budget_default

        resp = api_client.post("/api/v1/auth/register", json=payload)
        assert resp.status_code == 201, resp.text
        body = resp.json()["data"]
        user_id = uuid.UUID(body["user"]["id"])
        created_ids.append(user_id)
        token = body["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        default_address: dict[str, Any] | None = None
        if add_default_address:
            addr_resp = api_client.post(
                "/api/v1/addresses",
                headers=headers,
                json={
                    "label": "Home",
                    "address_line": "100 MG Road",
                    "city": address_city or city,
                    "lat": lat,
                    "lng": lng,
                    "is_default": True,
                },
            )
            assert addr_resp.status_code == 201, addr_resp.text
            default_address = addr_resp.json()["data"]

        return {
            "id": user_id,
            "email": addr_email,
            "password": password,
            "token": token,
            "headers": headers,
            "user": body["user"],
            "address": default_address,
        }

    try:
        yield _create
    finally:
        cleanup_users_by_id(created_ids)
