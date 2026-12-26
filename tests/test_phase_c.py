"""Phase C tests: conversational atomic cart swap (C1) and total delivery ETA filter (C2)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import selectinload

from app.agent.llm_provider import LLMProvider
from app.config import get_settings
from app.db import dispose_engine, get_session_factory
from app.main import create_app
from app.models.catalog import Dish, Restaurant
from app.services.pricing import compute_eta
from tests.conftest import TEST_JWT_SECRET, cleanup_users_by_id


class _QueuedLLM(LLMProvider):
    def __init__(self) -> None:
        self.queue: list[dict[str, Any]] = []

    def push(self, obj: dict[str, Any]) -> None:
        self.queue.append(obj)

    async def generate_json(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any],
        max_tokens: int,
        temperature: float = 0.0,
    ) -> str:
        if not self.queue:
            raise AssertionError("No queued LLM output")
        return json.dumps(self.queue.pop(0))


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live_phase_c_app(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[str, _QueuedLLM], None, None]:
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
    dispose_engine()
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    llm = _QueuedLLM()
    app = create_app(mcp_url=f"{base_url}/mcp", llm_provider=llm)
    srv = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    with httpx.Client(trust_env=False, timeout=2.0) as c:
        for _ in range(50):
            try:
                if c.get(f"{base_url}/health").status_code == 200:
                    break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            srv.should_exit = True
            t.join(timeout=5)
            raise RuntimeError("Phase C test server failed to start")
    try:
        yield base_url, llm
    finally:
        srv.should_exit = True
        t.join(timeout=5)
        dispose_engine()
        get_settings.cache_clear()


def _find_swap_fixture(*, require_tied: bool) -> tuple[str, str, list[str]]:
    """Find a real open Bengaluru restaurant + spicy veg dish with either 1 clear winner or >=2 tied."""
    session = get_session_factory()()
    try:
        rests = session.scalars(
            select(Restaurant)
            .where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True))
            .order_by(Restaurant.id.asc())
        ).all()
        for r in rests:
            dishes = session.scalars(
                select(Dish)
                .options(selectinload(Dish.allergens))
                .where(Dish.restaurant_id == r.id, Dish.veg_type == "veg")
            ).all()
            spicy_paneer = [
                d for d in dishes if d.spice_level >= 3 and "paneer" in d.name.lower()
            ]
            candidates_pool = spicy_paneer or [d for d in dishes if d.spice_level >= 3]
            for old in candidates_pool:
                lower = [
                    d
                    for d in dishes
                    if d.id != old.id and d.spice_level < old.spice_level
                ]
                if not lower:
                    continue
                lower.sort(
                    key=lambda d: (-round(float(d.rating), 1), d.spice_level, abs(d.price - old.price), d.id)
                )
                top = lower[0]
                top_key = (round(float(top.rating), 1), top.spice_level)
                tied = [
                    d for d in lower if (round(float(d.rating), 1), d.spice_level) == top_key
                ]
                if require_tied and len(tied) >= 2:
                    return r.id, old.id, [d.id for d in tied]
                if not require_tied and len(tied) == 1:
                    return r.id, old.id, [top.id]
        pytest.skip("No matching swap fixture found in seeded Bengaluru restaurants")
    finally:
        session.close()


def _find_zero_spice_veg_dish() -> tuple[str, str]:
    session = get_session_factory()()
    try:
        row = session.execute(
            select(Dish.restaurant_id, Dish.id)
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
            .where(
                Restaurant.city == "Bengaluru",
                Restaurant.is_open.is_(True),
                Dish.veg_type == "veg",
                Dish.spice_level == 0,
            )
            .limit(1)
        ).first()
        assert row is not None
        return str(row[0]), str(row[1])
    finally:
        session.close()


def _find_allergen_dish_in_restaurant(restaurant_id: str, allergen: str) -> str | None:
    session = get_session_factory()()
    try:
        dishes = session.scalars(
            select(Dish)
            .options(selectinload(Dish.allergens))
            .where(Dish.restaurant_id == restaurant_id, Dish.veg_type == "veg")
        ).all()
        for d in dishes:
            if allergen in {a.code for a in d.allergens}:
                return d.id
        return None
    finally:
        session.close()


@pytest.mark.integration
def test_conversational_swap_invalidates_preview_and_preserves_qty(live_phase_c_app) -> None:
    base_url, llm = live_phase_c_app
    _rest_id, old_dish_id, winners = _find_swap_fixture(require_tied=False)
    expected_new_id = winners[0]

    with httpx.Client(trust_env=False, timeout=20.0) as client:
        reg = client.post(
            f"{base_url}/api/v1/auth/register",
            json={
                "email": f"swap-{uuid.uuid4().hex[:8]}@example.com",
                "password": "StrongPassword!123",
                "full_name": "Swap User",
                "city": "Bengaluru",
                "diet": "veg",
                "allergens": [],
            },
        ).json()["data"]
        uid = uuid.UUID(reg["user"]["id"])
        hdr = {"Authorization": f"Bearer {reg['access_token']}"}
        try:
            client.post(
                f"{base_url}/api/v1/addresses",
                headers=hdr,
                json={
                    "label": "Home",
                    "address_line": "100 MG Road",
                    "city": "Bengaluru",
                    "lat": 12.9716,
                    "lng": 77.5946,
                    "is_default": True,
                },
            )
            conv_id = client.post(
                f"{base_url}/api/v1/conversations",
                headers=hdr,
                json={"title": "Swap flow"},
            ).json()["data"]["id"]

            # Add qty=2 and create a pending preview
            llm.push(
                {
                    "intent": "add_to_cart",
                    "entities": {"dish_id": old_dish_id},
                    "quantities": [{"dish_ref": None, "quantity": 2, "mode": "set"}],
                }
            )
            client.post(
                f"{base_url}/api/v1/chat",
                headers=hdr,
                json={"conversation_id": conv_id, "message": f"add 2 {old_dish_id}"},
            )
            llm.push({"intent": "preview_order"})
            r_prev = client.post(
                f"{base_url}/api/v1/chat",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "preview my order"},
            ).json()["data"]
            old_conf_id = r_prev["pending_confirmation"]["confirmation_id"]

            # Multi-turn swap over real /mcp
            llm.push(
                {
                    "intent": "swap_cart_item",
                    "entities": {"dish_query": None},
                    "less_spicy": True,
                }
            )
            r_swap = client.post(
                f"{base_url}/api/v1/chat",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "swap it for something less spicy"},
            )
            assert r_swap.status_code == 200, r_swap.text
            swap_data = r_swap.json()["data"]
            assert swap_data["mcp_calls"][0]["tool_name"] == "swap_cart_item"
            assert "Swapped" in swap_data["response"]

            # Cart has replacement with preserved quantity=2
            cart = client.get(f"{base_url}/api/v1/cart", headers=hdr).json()["data"]
            assert len(cart["items"]) == 1
            assert cart["items"][0]["dish_id"] == expected_new_id
            assert cart["items"][0]["quantity"] == 2

            # Stale preview MUST be invalidated!
            r_stale = client.post(
                f"{base_url}/api/v1/chat/confirm",
                headers=hdr,
                json={"confirmation_id": old_conf_id, "conversation_id": conv_id},
            )
            assert r_stale.status_code == 409
            assert r_stale.json()["error"]["code"] == "CONFIRMATION_INVALIDATED"

            # Conversation context pending_preview_id cleared
            detail = client.get(
                f"{base_url}/api/v1/conversations/{conv_id}", headers=hdr
            ).json()["data"]
            assert detail["context"]["pending_preview_id"] is None
        finally:
            cleanup_users_by_id([uid])


@pytest.mark.integration
def test_swap_ambiguous_no_replacement_allergen_block_and_rollback(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="veg", allergens=[])

    # 1. Ambiguous swap (tied best candidates) -> 409 AMBIGUOUS_SWAP_REPLACEMENT, cart & preview untouched
    _r_amb, old_amb_id, tied_ids = _find_swap_fixture(require_tied=True)
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": old_amb_id, "quantity": 1, "mode": "set"},
    )
    prev = api_client.post("/api/v1/orders/preview", headers=u["headers"], json={}).json()["data"]
    r_amb = api_client.post(
        "/api/v1/cart/swap",
        headers=u["headers"],
        json={"old_dish_id": old_amb_id, "less_spicy": True},
    )
    assert r_amb.status_code == 409
    assert r_amb.json()["error"]["code"] == "AMBIGUOUS_SWAP_REPLACEMENT"
    assert len(r_amb.json()["error"]["details"]["candidates"]) >= 2
    cart_after = api_client.get("/api/v1/cart", headers=u["headers"]).json()["data"]
    assert cart_after["items"][0]["dish_id"] == old_amb_id

    # 2. Rollback safety: simulated commit failure leaves original cart item intact
    real_commit = __import__("sqlalchemy.orm", fromlist=["Session"]).Session.commit

    def _fail_commit(self_sess):
        raise OperationalError("COMMIT", {}, Exception("simulated swap commit error"))

    with patch("sqlalchemy.orm.Session.commit", _fail_commit):
        with pytest.raises(OperationalError):
            api_client.post(
                "/api/v1/cart/swap",
                headers=u["headers"],
                json={"old_dish_id": old_amb_id, "new_dish_id": tied_ids[0], "less_spicy": True},
            )
    cart_rb = api_client.get("/api/v1/cart", headers=u["headers"]).json()["data"]
    assert cart_rb["items"][0]["dish_id"] == old_amb_id

    # Disambiguated explicit swap succeeds and invalidates preview
    r_ok = api_client.post(
        "/api/v1/cart/swap",
        headers=u["headers"],
        json={"old_dish_id": old_amb_id, "new_dish_id": tied_ids[0], "less_spicy": True},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["data"]["swapped_to"]["dish_id"] == tied_ids[0]
    assert (
        api_client.post(
            "/api/v1/orders",
            headers=u["headers"],
            json={"confirmation_id": prev["confirmation_id"]},
        ).status_code
        == 409
    )

    # 3. No eligible replacement (spice_level=0 dish cannot be less spicy)
    _rz, zero_dish_id = _find_zero_spice_veg_dish()
    api_client.post(
        "/api/v1/cart/items",
        headers=u["headers"],
        json={"dish_id": zero_dish_id, "quantity": 1, "mode": "set", "clear_if_different_restaurant": True},
    )
    r_none = api_client.post(
        "/api/v1/cart/swap",
        headers=u["headers"],
        json={"old_dish_id": zero_dish_id, "less_spicy": True},
    )
    assert r_none.status_code == 409
    assert r_none.json()["error"]["code"] == "NO_SWAP_REPLACEMENT"

    # 4. Allergen block on explicit swap target leaves cart untouched
    u_alg = make_user(city="Bengaluru", diet="veg", allergens=["dairy"])
    session = get_session_factory()()
    try:
        # Find an open Bengaluru restaurant with both a dairy-free veg dish and a dairy veg dish
        rests = session.scalars(
            select(Restaurant).where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True))
        ).all()
        safe_id = bad_id = None
        for r in rests:
            dishes = session.scalars(
                select(Dish)
                .options(selectinload(Dish.allergens))
                .where(Dish.restaurant_id == r.id, Dish.veg_type == "veg")
            ).all()
            safe = [d.id for d in dishes if "dairy" not in {a.code for a in d.allergens}]
            bad = [d.id for d in dishes if "dairy" in {a.code for a in d.allergens}]
            if safe and bad:
                safe_id, bad_id = safe[0], bad[0]
                break
    finally:
        session.close()
    assert safe_id and bad_id
    api_client.post(
        "/api/v1/cart/items",
        headers=u_alg["headers"],
        json={"dish_id": safe_id, "quantity": 1, "mode": "set"},
    )
    r_block = api_client.post(
        "/api/v1/cart/swap",
        headers=u_alg["headers"],
        json={"old_dish_id": safe_id, "new_dish_id": bad_id},
    )
    assert r_block.status_code == 409
    assert r_block.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    assert (
        api_client.get("/api/v1/cart", headers=u_alg["headers"]).json()["data"]["items"][0]["dish_id"]
        == safe_id
    )


@pytest.mark.integration
def test_max_eta_minutes_filter_boundaries_and_missing_address(
    api_client: TestClient, make_user
) -> None:
    # 1. Missing default address -> explicit 409 ADDRESS_REQUIRED (never invent distance!)
    no_addr_user = make_user(city="Bengaluru", diet="nonveg", add_default_address=False)
    r_missing = api_client.get(
        "/api/v1/restaurants",
        headers=no_addr_user["headers"],
        params={"max_eta_minutes": 30},
    )
    assert r_missing.status_code == 409
    assert r_missing.json()["error"]["code"] == "ADDRESS_REQUIRED"

    # 2. Address city mismatch -> explicit 409 ADDRESS_CITY_MISMATCH
    mismatch_user = make_user(city="Bengaluru", diet="nonveg", address_city="Mumbai")
    r_mismatch = api_client.get(
        "/api/v1/restaurants",
        headers=mismatch_user["headers"],
        params={"max_eta_minutes": 30},
    )
    assert r_mismatch.status_code == 409
    assert r_mismatch.json()["error"]["code"] == "ADDRESS_CITY_MISMATCH"

    # 3. Exact boundary checks (exact - 1 excluded, exact included, exact + 1 included)
    addr_lat, addr_lng = 12.9716, 77.5946
    u = make_user(city="Bengaluru", diet="nonveg", lat=addr_lat, lng=addr_lng)

    session = get_session_factory()()
    try:
        rest = session.scalar(select(Restaurant).where(Restaurant.id == "R001"))
        min_prep = session.scalar(
            select(func.min(Dish.prep_minutes)).where(Dish.restaurant_id == "R001")
        )
        assert rest is not None and min_prep is not None
        expected = compute_eta(int(min_prep), rest.lat, rest.lng, addr_lat, addr_lng)
        exact_eta = expected["eta_minutes"]
    finally:
        session.close()

    r_exact = api_client.get(
        "/api/v1/restaurants",
        headers=u["headers"],
        params={"query": "R001", "max_eta_minutes": exact_eta},
    ).json()["data"]
    assert len(r_exact["restaurants"]) == 1
    row = r_exact["restaurants"][0]
    assert row["id"] == "R001"
    assert row["estimated_eta_minutes"] == exact_eta
    assert row["estimated_travel_minutes"] == expected["travel_minutes"]
    assert row["min_prep_minutes"] == expected["max_prep_minutes"]
    assert r_exact["meta"]["max_eta_minutes"] == exact_eta
    assert r_exact["meta"]["distance_reference_address_id"] == u["address"]["id"]

    r_below = api_client.get(
        "/api/v1/restaurants",
        headers=u["headers"],
        params={"query": "R001", "max_eta_minutes": exact_eta - 1},
    ).json()["data"]
    assert r_below["restaurants"] == []

    r_above = api_client.get(
        "/api/v1/restaurants",
        headers=u["headers"],
        params={"query": "R001", "max_eta_minutes": exact_eta + 1},
    ).json()["data"]
    assert len(r_above["restaurants"]) == 1
    assert r_above["restaurants"][0]["estimated_eta_minutes"] == exact_eta


@pytest.mark.integration
def test_mcp_search_restaurants_max_eta_matches_rest(live_phase_c_app) -> None:
    base_url, _llm = live_phase_c_app
    with httpx.Client(trust_env=False, timeout=15.0) as client:
        reg = client.post(
            f"{base_url}/api/v1/auth/register",
            json={
                "email": f"eta-mcp-{uuid.uuid4().hex[:8]}@example.com",
                "password": "StrongPassword!123",
                "full_name": "ETA MCP",
                "city": "Bengaluru",
                "diet": "nonveg",
                "allergens": [],
            },
        ).json()["data"]
        uid = uuid.UUID(reg["user"]["id"])
        tok = reg["access_token"]
        try:
            async def _call(args: dict[str, Any]) -> dict[str, Any]:
                async with httpx.AsyncClient(
                    headers={"Authorization": f"Bearer {tok}"},
                    trust_env=False,
                    timeout=15.0,
                ) as hc:
                    async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (r, w, _):
                        async with ClientSession(r, w) as s:
                            await s.initialize()
                            res = await s.call_tool("search_restaurants", args)
                            return json.loads(res.content[0].text)

            # Without address -> explicit ADDRESS_REQUIRED error envelope
            env_err = asyncio.run(_call({"query": "R001", "max_eta_minutes": 40}))
            assert env_err["ok"] is False
            assert env_err["error"]["code"] == "ADDRESS_REQUIRED"
        finally:
            cleanup_users_by_id([uid])
