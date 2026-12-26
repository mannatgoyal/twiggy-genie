"""Phase 5 real HTTP Streamable MCP protocol, auth, isolation, and security tests."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
import jwt
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import func, select

from app.config import get_settings
from app.db import dispose_engine, get_session_factory
from app.main import create_app
from app.mcp_server.auth import MCPBearerAuthASGIApp
from app.models.commerce import Cart, CartItem, Order
from app.security.context import get_context_user_id
from app.security.tokens import create_access_token
from tests.conftest import TEST_JWT_SECRET, cleanup_users_by_id

EXPECTED_EIGHT_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "swap_cart_item",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live_mcp_server(monkeypatch: pytest.MonkeyPatch) -> Generator[str, None, None]:
    """Run real FastAPI + FastMCP /mcp over HTTP on an ephemeral loopback port."""
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
    dispose_engine()

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait for server to accept HTTP requests
    with httpx.Client(trust_env=False, timeout=2.0) as client:
        for _ in range(50):
            try:
                r = client.get(f"{base_url}/health")
                if r.status_code == 200:
                    break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            server.should_exit = True
            thread.join(timeout=5)
            raise RuntimeError("Live test server failed to start")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        dispose_engine()
        get_settings.cache_clear()


def _register_user_http(
    base_url: str,
    *,
    diet: str = "nonveg",
    city: str = "Bengaluru",
    allergens: list[str] | None = None,
    add_address: bool = True,
) -> dict[str, Any]:
    email = f"mcp-{uuid.uuid4().hex[:10]}@example.com"
    with httpx.Client(trust_env=False, timeout=10.0) as client:
        r = client.post(
            f"{base_url}/api/v1/auth/register",
            json={
                "email": email,
                "password": "StrongPassword!123",
                "full_name": "MCP Test User",
                "diet": diet,
                "city": city,
                "allergens": allergens or [],
            },
        )
        assert r.status_code == 201, r.text
        data = r.json()["data"]
        token = data["access_token"]
        uid = uuid.UUID(data["user"]["id"])
        address = None
        if add_address:
            ar = client.post(
                f"{base_url}/api/v1/addresses",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "label": "Home",
                    "address_line": "100 MG Road",
                    "city": city,
                    "lat": 13.04,
                    "lng": 77.61,
                    "is_default": True,
                },
            )
            assert ar.status_code == 201, ar.text
            address = ar.json()["data"]
        return {"id": uid, "token": token, "address": address, "user": data["user"]}


async def _mcp_list_and_call(
    mcp_url: str,
    token: str,
    calls: list[tuple[str, dict[str, Any]]],
) -> tuple[list[Any], list[dict[str, Any]]]:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=30.0) as http_client:
        async with streamable_http_client(
            mcp_url,
            http_client=http_client,
        ) as (read_stream, write_stream, _get_session_id):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                results: list[dict[str, Any]] = []
                for tool_name, args in calls:
                    res = await session.call_tool(tool_name, args)
                    assert res.content, f"Empty content for {tool_name}"
                    results.append(json.loads(res.content[0].text))
                return list(listed.tools), results


def _init_payload() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }


@pytest.mark.integration
def test_mcp_rejects_missing_malformed_cookie_expired_and_invalid_jwt(live_mcp_server: str):
    mcp_url = f"{live_mcp_server}/mcp"
    u = _register_user_http(live_mcp_server)
    try:
        headers_base = {"Accept": "application/json, text/event-stream"}
        with httpx.Client(trust_env=False, timeout=10.0) as client:
            # 1. Missing Authorization header -> 401
            r = client.post(mcp_url, headers=headers_base, json=_init_payload())
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

            # 2. Malformed Authorization header -> 401
            r = client.post(
                mcp_url,
                headers={**headers_base, "Authorization": "Basic abc"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "TOKEN_INVALID"

            # 3. Cookie-only (NO Bearer header) MUST be rejected on /mcp -> 401
            with httpx.Client(
                trust_env=False,
                timeout=10.0,
                cookies={"twiggy_access_token": u["token"]},
            ) as cookie_client:
                r = cookie_client.post(mcp_url, headers=headers_base, json=_init_payload())
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

            # 4. Expired JWT -> 401
            expired, _ = create_access_token(u["id"], expires_delta=timedelta(seconds=-10))
            r = client.post(
                mcp_url,
                headers={**headers_base, "Authorization": f"Bearer {expired}"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "TOKEN_EXPIRED"

            # 5. Invalid signature -> 401
            bad_sig = jwt.encode(
                {
                    "sub": str(u["id"]),
                    "typ": "access",
                    "iat": int(datetime.now(UTC).timestamp()),
                    "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
                },
                "wrong-signing-secret-key-for-test",
                algorithm=get_settings().jwt_algorithm,
            )
            r = client.post(
                mcp_url,
                headers={**headers_base, "Authorization": f"Bearer {bad_sig}"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "TOKEN_INVALID"

            # 6. Wrong token typ -> 401
            wrong_typ = jwt.encode(
                {
                    "sub": str(u["id"]),
                    "typ": "refresh",
                    "iat": int(datetime.now(UTC).timestamp()),
                    "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
                },
                TEST_JWT_SECRET,
                algorithm=get_settings().jwt_algorithm,
            )
            r = client.post(
                mcp_url,
                headers={**headers_base, "Authorization": f"Bearer {wrong_typ}"},
                json=_init_payload(),
            )
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "TOKEN_INVALID"
    finally:
        cleanup_users_by_id([u["id"]])


@pytest.mark.integration
def test_mcp_discovery_and_all_eight_tools_full_lifecycle(live_mcp_server: str):
    mcp_url = f"{live_mcp_server}/mcp"
    alice = _register_user_http(live_mcp_server, diet="nonveg", city="Bengaluru")
    try:
        # 1. Discovery + read-only operations cause zero DB mutations
        tools, results = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("search_restaurants", {"city": "Bengaluru", "open_only": True, "limit": 5}),
                    ("get_menu", {"restaurant_id": "R001"}),
                    ("view_cart", {}),
                ],
            )
        )
        tool_names = {t.name for t in tools}
        assert tool_names == EXPECTED_EIGHT_TOOLS
        # Verify strict schemas forbid extra properties & never expose user_id/price/delivery_address
        for t in tools:
            schema = t.inputSchema
            assert schema.get("additionalProperties") is False, f"{t.name} must forbid extras"
            props = set((schema.get("properties") or {}).keys())
            assert "user_id" not in props
            assert "price" not in props
            assert "delivery_address" not in props

        assert results[0]["ok"] is True and len(results[0]["data"]["restaurants"]) >= 1
        assert results[1]["ok"] is True and results[1]["data"]["restaurant"]["id"] == "R001"
        assert results[2]["ok"] is True and results[2]["data"]["items"] == []

        session = get_session_factory()()
        try:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(CartItem)
                    .join(Cart, Cart.id == CartItem.cart_id)
                    .where(Cart.user_id == alice["id"])
                )
                == 0
            )
            assert (
                session.scalar(select(func.count()).select_from(Order).where(Order.user_id == alice["id"]))
                == 0
            )
        finally:
            session.close()

        # 2. Mutating lifecycle: add_to_cart (add + set), preview_order, place_order, track_order, cancel_order
        _, mut_results = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 2, "mode": "add"}),
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 1, "mode": "set"}),
                    ("preview_order", {"address_id": alice["address"]["id"]}),
                ],
            )
        )
        assert mut_results[0]["ok"] is True and mut_results[0]["data"]["items"][0]["quantity"] == 2
        assert mut_results[1]["ok"] is True and mut_results[1]["data"]["items"][0]["quantity"] == 1
        assert mut_results[2]["ok"] is True
        preview = mut_results[2]["data"]
        conf_id = preview["confirmation_id"]
        assert conf_id.startswith("cnf_")

        # Place, replay (single-use check!), track, cancel
        _, order_results = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("place_order", {"confirmation_id": conf_id}),
                    ("place_order", {"confirmation_id": conf_id}),
                ],
            )
        )
        assert order_results[0]["ok"] is True
        placed = order_results[0]["data"]
        assert placed["status"] == "PLACED"
        assert order_results[1]["ok"] is False
        assert order_results[1]["error"]["code"] == "CONFIRMATION_ALREADY_USED"

        _, post_results = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("track_order", {"order_id": placed["order_code"]}),
                    ("cancel_order", {"order_id": placed["order_id"], "reason": "MCP test cancel"}),
                ],
            )
        )
        assert post_results[0]["ok"] is True and post_results[0]["data"]["order_id"] == placed["order_id"]
        assert post_results[1]["ok"] is True and post_results[1]["data"]["status"] == "CANCELLED"
    finally:
        cleanup_users_by_id([alice["id"]])


@pytest.mark.integration
def test_mcp_security_isolation_invalid_args_and_rollback(live_mcp_server: str):
    mcp_url = f"{live_mcp_server}/mcp"
    alice = _register_user_http(live_mcp_server, diet="nonveg", city="Bengaluru")
    bob = _register_user_http(live_mcp_server, diet="veg", city="Bengaluru", allergens=["tree_nut"])
    try:
        # Alice creates preview & order
        _, a_res = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 1}),
                    ("preview_order", {}),
                ],
            )
        )
        a_prev = a_res[1]["data"]
        _, a_place = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [("place_order", {"confirmation_id": a_prev["confirmation_id"]})],
            )
        )
        a_order = a_place[0]["data"]

        # Bob tests: user_id injection, extra privileged fields, UUID as confirmation_id,
        # unknown tool, cross-user track/cancel/address/preview, allergen (D0003), closed rest (R013)
        _, b_res = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                bob["token"],
                [
                    ("search_restaurants", {"user_id": str(alice["id"])}),
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 1, "price": 1}),
                    ("preview_order", {"delivery_address": "221B Baker Street"}),
                    ("place_order", {"confirmation_id": a_prev["preview_id"]}),
                    ("place_order", {"expected_preview_id": a_prev["preview_id"]}),
                    ("nonexistent_tool", {}),
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 51}),
                    ("track_order", {"order_id": a_order["order_id"]}),
                    ("cancel_order", {"order_id": a_order["order_id"]}),
                    ("add_to_cart", {"dish_id": "D0003", "quantity": 1}),
                    ("get_menu", {"restaurant_id": "R013"}),
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 1}),
                    ("preview_order", {"address_id": alice["address"]["id"]}),
                ],
            )
        )
        assert b_res[0]["error"]["code"] == "FORBIDDEN_ARGUMENT"
        assert b_res[1]["error"]["code"] == "INVALID_ARGUMENTS"
        assert b_res[2]["error"]["code"] == "INVALID_ARGUMENTS"
        assert b_res[3]["error"]["code"] == "INVALID_ARGUMENTS"
        assert b_res[4]["error"]["code"] == "INVALID_ARGUMENTS"
        assert b_res[5]["error"]["code"] == "UNSUPPORTED_TOOL"
        assert b_res[6]["error"]["code"] == "INVALID_ARGUMENTS"
        assert b_res[7]["error"]["code"] == "ORDER_NOT_FOUND"
        assert b_res[8]["error"]["code"] == "ORDER_NOT_FOUND"
        assert b_res[9]["error"]["code"] == "ALLERGEN_CONFLICT"
        assert b_res[10]["ok"] is True and b_res[10]["data"]["restaurant"]["is_open"] is False
        assert b_res[11]["ok"] is True
        assert b_res[12]["error"]["code"] == "ADDRESS_NOT_FOUND"

        # Closed restaurant R013 dish cannot be added to cart
        r013_dish = b_res[10]["data"]["dishes"][0]["id"]
        _, closed_res = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                bob["token"],
                [("add_to_cart", {"dish_id": r013_dish, "quantity": 1})],
            )
        )
        assert closed_res[0]["error"]["code"] == "RESTAURANT_CLOSED"

        # High-value (>INR 2,000) gate & cart-mutation invalidation via MCP
        _, hv_res = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 7, "mode": "set"}),
                    ("preview_order", {}),
                ],
            )
        )
        hv_prev = hv_res[1]["data"]
        assert hv_prev["requires_high_value_confirm"] is True
        _, hv_try = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [
                    ("place_order", {"confirmation_id": hv_prev["confirmation_id"], "high_value_confirmed": False}),
                    ("add_to_cart", {"dish_id": "D0001", "quantity": 6, "mode": "set"}),
                    ("place_order", {"confirmation_id": hv_prev["confirmation_id"], "high_value_confirmed": True}),
                ],
            )
        )
        assert hv_try[0]["error"]["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        assert hv_try[1]["ok"] is True
        assert hv_try[2]["error"]["code"] == "CONFIRMATION_INVALIDATED"

        # Unexpected DB/service error rolls back cleanly and hides internals
        with patch("app.mcp_server.server.catalog_service.search_restaurants", side_effect=RuntimeError("secret db crash")):
            _, err_res = asyncio.run(
                _mcp_list_and_call(
                    mcp_url,
                    alice["token"],
                    [("search_restaurants", {})],
                )
            )
        assert err_res[0]["ok"] is False
        assert err_res[0]["error"]["code"] == "INTERNAL_ERROR"
        assert "secret db crash" not in json.dumps(err_res[0])
    finally:
        cleanup_users_by_id([alice["id"], bob["id"]])


@pytest.mark.integration
def test_mcp_concurrent_auth_isolation_and_contextvar_cleanup(live_mcp_server: str):
    mcp_url = f"{live_mcp_server}/mcp"
    alice = _register_user_http(live_mcp_server, diet="nonveg", city="Bengaluru")
    bob = _register_user_http(live_mcp_server, diet="veg", city="Mumbai")
    try:
        # Seed distinct carts for Alice (Bengaluru D0001 x 2) and Bob (Mumbai veg dish x 3)
        _, b_disc = asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                bob["token"],
                [("search_restaurants", {"open_only": True, "limit": 1})],
            )
        )
        b_rest_id = b_disc[0]["data"]["restaurants"][0]["id"]
        _, b_menu = asyncio.run(
            _mcp_list_and_call(mcp_url, bob["token"], [("get_menu", {"restaurant_id": b_rest_id})])
        )
        b_dish_id = b_menu[0]["data"]["dishes"][0]["id"]

        asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                alice["token"],
                [("add_to_cart", {"dish_id": "D0001", "quantity": 2, "mode": "set"})],
            )
        )
        asyncio.run(
            _mcp_list_and_call(
                mcp_url,
                bob["token"],
                [("add_to_cart", {"dish_id": b_dish_id, "quantity": 3, "mode": "set"})],
            )
        )

        # Fire 16 concurrent MCP requests interleaved across Alice and Bob
        async def _run_concurrent() -> list[tuple[str, dict[str, Any]]]:
            async def _call_for(label: str, token: str) -> tuple[str, dict[str, Any]]:
                _, res = await _mcp_list_and_call(
                    mcp_url,
                    token,
                    [("view_cart", {}), ("search_restaurants", {"limit": 3})],
                )
                return label, {"cart": res[0], "search": res[1]}

            tasks = [
                _call_for("alice", alice["token"]) if i % 2 == 0 else _call_for("bob", bob["token"])
                for i in range(16)
            ]
            return await asyncio.gather(*tasks)

        outcomes = asyncio.run(_run_concurrent())
        for label, data in outcomes:
            cart = data["cart"]["data"]
            meta = data["search"]["data"]["meta"]
            if label == "alice":
                assert cart["restaurant_id"] == "R001"
                assert cart["items"][0]["dish_id"] == "D0001"
                assert cart["items"][0]["quantity"] == 2
                assert meta["city"] == "Bengaluru"
                assert meta["effective_diet"] == "nonveg"
            else:
                assert cart["restaurant_id"] == b_rest_id
                assert cart["items"][0]["dish_id"] == b_dish_id
                assert cart["items"][0]["quantity"] == 3
                assert meta["city"] == "Mumbai"
                assert meta["effective_diet"] == "veg"

        # Simulate cancellation inside wrapped ASGI app -> ContextVar MUST reset to None
        assert get_context_user_id() is None

        async def _cancelling_app(_scope: Any, _receive: Any, _send: Any) -> None:
            assert get_context_user_id() == alice["id"]
            raise asyncio.CancelledError()

        wrapped = MCPBearerAuthASGIApp(_cancelling_app)
        scope = {
            "type": "http",
            "headers": [(b"authorization", f"Bearer {alice['token']}".encode("ascii"))],
        }

        async def _noop_receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b""}

        async def _noop_send(_msg: dict[str, Any]) -> None:
            return None

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(wrapped(scope, _noop_receive, _noop_send))
        assert get_context_user_id() is None

        # Subsequent unauthenticated call still gets 401; Bob still gets Bob's cart
        with httpx.Client(trust_env=False, timeout=10.0) as client:
            r_unauth = client.post(
                mcp_url,
                headers={"Accept": "application/json, text/event-stream"},
                json=_init_payload(),
            )
            assert r_unauth.status_code == 401

        _, after_bob = asyncio.run(_mcp_list_and_call(mcp_url, bob["token"], [("view_cart", {})]))
        assert after_bob[0]["data"]["items"][0]["dish_id"] == b_dish_id
    finally:
        cleanup_users_by_id([alice["id"], bob["id"]])
