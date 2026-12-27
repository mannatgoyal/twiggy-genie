"""Phase J1 tests: POST /api/v1/chat/stream SSE protocol, ASGI delivery guarantees, and safety."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.agent.llm_provider import LLMProviderError
from app.agent.mcp_bridge import HTTPMCPBridge
from app.api.chat import _WarningTrackingSSEResponse
from app.config import get_settings
from app.db import get_session_factory
from app.models.commerce import Order
from app.models.conversations import Conversation, Message
from app.models.users import User
from tests.conftest import cleanup_users_by_id
from tests.test_chat_orchestration import (  # noqa: F401
    QueuedLLMProvider,
    _register_and_address,
    live_chat_app,
)


def _ext(
    intent: str,
    *,
    restaurant_id: str | None = None,
    dish_id: str | None = None,
    quantities: list[dict[str, Any]] | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    clarification_required: bool = False,
    clarification_question: str | None = None,
) -> dict[str, Any]:
    return {
        "intent": intent,
        "entities": {
            "restaurant_id": restaurant_id,
            "restaurant_name": None,
            "cuisine": cuisine,
            "dish_id": dish_id,
            "dish_query": None,
            "replacement_dish_id": None,
            "replacement_query": None,
            "order_id": None,
            "reference_type": "none",
        },
        "city": city,
        "dietary_preferences": [],
        "allergens": [],
        "budget": {"max_total": None, "max_item_price": None},
        "spice_preference": None,
        "less_spicy": False,
        "delivery_time_constraints": {"max_total_minutes": None},
        "quantities": quantities or [],
        "missing_information": [],
        "clarification_required": clarification_required,
        "clarification_question": clarification_question,
    }


def _parse_sse_stream(raw: str) -> list[dict[str, Any]]:
    """Parse standard SSE blocks into [{id, event, data}]."""
    events: list[dict[str, Any]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        eid: int | None = None
        etype: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("id: "):
                eid = int(line[4:].strip())
            elif line.startswith("event: "):
                etype = line[7:].strip()
            elif line.startswith("data: "):
                data_lines.append(line[6:])
        assert eid is not None and etype is not None and data_lines, f"Malformed SSE block: {block!r}"
        events.append({"id": eid, "event": etype, "data": json.loads("\n".join(data_lines))})
    return events


def _stream_chat(
    client: httpx.Client,
    base_url: str,
    *,
    headers: dict[str, str],
    message: str,
    conversation_id: str | None = None,
) -> tuple[httpx.Response, list[dict[str, Any]]]:
    payload: dict[str, Any] = {"message": message}
    if conversation_id is not None:
        payload["conversation_id"] = conversation_id
    with client.stream(
        "POST",
        f"{base_url}/api/v1/chat/stream",
        headers=headers,
        json=payload,
        timeout=15.0,
    ) as resp:
        raw = resp.read().decode("utf-8")
        if resp.headers.get("content-type", "").startswith("text/event-stream"):
            return resp, _parse_sse_stream(raw)
        return resp, []


def test_sse_ordering_monotonic_ids_redaction_and_persistence_parity(live_chat_app):
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg", allergens=["peanut"])
            created_users.append(u["id"])
            h = u["headers"]

            # 1. Search -> Menu -> Add -> Preview over SSE
            provider.push(_ext("search_restaurants", city="Bengaluru"))
            r1, ev1 = _stream_chat(client, base_url, headers=h, message="Find veg restaurants in Bengaluru")
            assert r1.status_code == 200
            assert "text/event-stream" in r1.headers["content-type"]
            assert r1.headers.get("cache-control") == "no-cache"
            assert r1.headers.get("x-accel-buffering") == "no"

            ids = [e["id"] for e in ev1]
            assert ids == list(range(1, len(ev1) + 1))
            names = [e["event"] for e in ev1]
            assert names[0] == "message_start"
            assert "status" in names
            assert names.index("tool_start") < names.index("tool_result") < names.index("text_delta")
            terminals = [e for e in ev1 if e["event"] in ("message_complete", "error")]
            assert len(terminals) == 1 and terminals[0]["event"] == "message_complete"

            term = terminals[0]["data"]
            conv_id = term["conversation_id"]
            deltas = "".join(e["data"]["delta"] for e in ev1 if e["event"] == "text_delta")
            assert deltas == term["response"]
            assert term["action_kind"] == "tool_calls"
            assert term["reason_code"] == "SEARCH_RESTAURANTS"
            assert term["message_id"]

            # Persistence parity matches message_complete exactly
            detail = client.get(f"{base_url}/api/v1/conversations/{conv_id}", headers=h).json()["data"]
            assert len(detail["messages"]) == 2
            assert detail["messages"][0]["id"] == ev1[0]["data"]["user_message_id"]
            assert detail["messages"][1]["id"] == term["message_id"]
            assert detail["messages"][1]["content"] == term["response"]
            assert detail["messages"][1]["mcp_calls"] == term["mcp_calls"]

            # 2. Add D0001 and request preview -> verify confirmation_id NEVER leaks in tool_start/tool_result/mcp_calls
            provider.push(
                _ext("add_to_cart", dish_id="D0001", quantities=[{"dish_ref": "D0001", "quantity": 1, "mode": "add"}]),
                _ext("confirm_order"),
            )
            _, ev_add = _stream_chat(client, base_url, headers=h, message="Add D0001", conversation_id=conv_id)
            assert [e for e in ev_add if e["event"] == "tool_start"][0]["data"]["tool_name"] == "add_to_cart"

            _, ev_prev = _stream_chat(
                client, base_url, headers=h, message="Place my order now", conversation_id=conv_id
            )
            prev_term = [e for e in ev_prev if e["event"] == "message_complete"][0]["data"]
            assert prev_term["reason_code"] == "PREVIEW_REQUIRED_BEFORE_CONFIRM"
            assert prev_term["requires_confirmation"] is True
            assert prev_term["pending_confirmation"] is not None
            raw_token = prev_term["pending_confirmation"]["confirmation_id"]
            assert raw_token.startswith("cnf_")

            # Confirm raw token NEVER appears in tool_start, tool_result, text_delta, or mcp_calls
            for e in ev_prev:
                if e["event"] in ("tool_start", "tool_result", "text_delta", "status"):
                    assert raw_token not in json.dumps(e["data"])
            assert raw_token not in json.dumps(prev_term["mcp_calls"])
            assert raw_token not in prev_term["response"]

            # Confirm no order was created without explicit confirmation
            with get_session_factory()() as db:
                order_count = db.scalar(
                    select(func.count(Order.id)).where(Order.user_id == u["id"])
                )
                assert order_count == 0
                msgs = db.scalars(
                    select(Message).where(Message.conversation_id == uuid.UUID(conv_id))
                ).all()
                assert all(raw_token not in json.dumps(m.mcp_calls or []) for m in msgs)
    finally:
        cleanup_users_by_id(created_users)


def test_sse_auth_isolation_and_csrf(live_chat_app):
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            # Missing auth -> 401
            unauth = client.post(f"{base_url}/api/v1/chat/stream", json={"message": "hi"})
            assert unauth.status_code == 401

            u_a = _register_and_address(client, base_url)
            u_b = _register_and_address(client, base_url)
            created_users.extend([u_a["id"], u_b["id"]])

            # Create conversation owned by A
            conv_a = client.post(
                f"{base_url}/api/v1/conversations",
                headers=u_a["headers"],
                json={"title": "A private chat"},
            ).json()["data"]["id"]

            # B cannot stream into A's conversation -> real HTTP 404 before SSE starts
            cross = client.post(
                f"{base_url}/api/v1/chat/stream",
                headers=u_b["headers"],
                json={"message": "peek", "conversation_id": conv_a},
            )
            assert cross.status_code == 404

            # Cookie-authenticated SSE mutation without Origin -> 403 CSRF_ORIGIN_DENIED
            cookie_name = get_settings().auth_cookie_name
            csrf_client = httpx.Client(
                trust_env=False,
                timeout=15.0,
                cookies={cookie_name: u_a["token"]},
            )
            try:
                no_origin = csrf_client.post(
                    f"{base_url}/api/v1/chat/stream",
                    json={"message": "hello"},
                )
                assert no_origin.status_code == 403
                assert no_origin.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

                bad_origin = csrf_client.post(
                    f"{base_url}/api/v1/chat/stream",
                    headers={"Origin": "https://evil.example.com"},
                    json={"message": "hello"},
                )
                assert bad_origin.status_code == 403

                provider.push(_ext("clarify", clarification_required=True, clarification_question="What dish?"))
                with csrf_client.stream(
                    "POST",
                    f"{base_url}/api/v1/chat/stream",
                    headers={"Origin": "http://127.0.0.1:8000"},
                    json={"message": "hello"},
                ) as ok_resp:
                    assert ok_resp.status_code == 200
                    evs = _parse_sse_stream(ok_resp.read().decode("utf-8"))
                    assert evs[-1]["event"] == "message_complete"
            finally:
                csrf_client.close()
    finally:
        cleanup_users_by_id(created_users)


def test_sse_provider_timeout_and_no_duplicate_order(live_chat_app):
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg")
            created_users.append(u["id"])
            h = u["headers"]

            # LLM timeout emits fail-closed CLARIFY + single terminal message_complete (no stack trace)
            provider.push(LLMProviderError("LLM_TIMEOUT", "timed out", retryable=True))
            r, evs = _stream_chat(client, base_url, headers=h, message="Find dosa")
            assert r.status_code == 200
            terminals = [e for e in evs if e["event"] in ("message_complete", "error")]
            assert len(terminals) == 1 and terminals[0]["event"] == "message_complete"
            assert terminals[0]["data"]["action_kind"] == "clarify"
            assert terminals[0]["data"]["reason_code"] == "LLM_TIMEOUT"
            assert "Traceback" not in r.text
            conv_id = terminals[0]["data"]["conversation_id"]

            # Normal confirm + replay -> exactly 1 order created
            provider.push(
                _ext("add_to_cart", dish_id="D0001", quantities=[{"dish_ref": "D0001", "quantity": 1, "mode": "add"}]),
                _ext("preview_order"),
                _ext("confirm_order"),
            )
            _stream_chat(client, base_url, headers=h, message="Add D0001", conversation_id=conv_id)
            _, ev_prev = _stream_chat(client, base_url, headers=h, message="Preview order", conversation_id=conv_id)
            prev_data = [e for e in ev_prev if e["event"] == "message_complete"][0]["data"]
            raw_token = prev_data["pending_confirmation"]["confirmation_id"]

            _, ev_conf = _stream_chat(client, base_url, headers=h, message="yes, confirm", conversation_id=conv_id)
            conf_data = [e for e in ev_conf if e["event"] == "message_complete"][0]["data"]
            assert conf_data["order"] is not None
            assert conf_data["order"]["status"] == "PLACED"

            replay = client.post(
                f"{base_url}/api/v1/chat/confirm",
                headers=h,
                json={"confirmation_id": raw_token, "conversation_id": conv_id},
            )
            assert replay.status_code == 409

            with get_session_factory()() as db:
                assert (
                    db.scalar(
                        select(func.count(Order.id)).where(Order.user_id == u["id"])
                    )
                    == 1
                )
    finally:
        cleanup_users_by_id(created_users)


def test_sse_high_value_warning_only_persisted_after_asgi_delivery(live_chat_app):
    """If ASGI send() fails before message_complete completes, HV warning MUST NOT be recorded."""
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg")
            uid = u["id"]
            created_users.append(uid)
            h = u["headers"]

            # Put 6 x D0001 (₹2,058 -> total ₹2,161 > ₹2,000) in cart
            add_r = client.post(
                f"{base_url}/api/v1/cart/items",
                headers=h,
                json={"dish_id": "D0001", "quantity": 6, "mode": "set"},
            )
            assert add_r.status_code == 200
            conv_id = client.post(
                f"{base_url}/api/v1/conversations",
                headers=h,
                json={"title": "HV SSE test"},
            ).json()["data"]["id"]

            # 1. Invoke _WarningTrackingSSEResponse directly with an ASGI send() that FAILS on message_complete!
            provider.push(_ext("preview_order"))
            bearer_jwt = u["token"]
            sent_events: list[str] = []

            async def _run_failed_delivery() -> None:
                with get_session_factory()() as db:
                    user_row = db.scalar(select(User).where(User.id == uid))
                    assert user_row is not None
                    resp = _WarningTrackingSSEResponse(
                        db=db,
                        user=user_row,
                        bearer_jwt=bearer_jwt,
                        message="Preview my order",
                        mcp_bridge=HTTPMCPBridge(f"{base_url}/mcp"),
                        llm_provider=provider,
                        owns_provider=False,
                        conversation_id=uuid.UUID(conv_id),
                    )

                    async def _receive() -> dict[str, Any]:
                        await asyncio.sleep(60)
                        return {"type": "http.disconnect"}

                    async def _send_fail_terminal(msg: dict[str, Any]) -> None:
                        if msg.get("type") == "http.response.body":
                            text = msg.get("body", b"").decode("utf-8", errors="ignore")
                            for line in text.splitlines():
                                if line.startswith("event: "):
                                    evt = line[7:].strip()
                                    sent_events.append(evt)
                                    if evt == "message_complete":
                                        raise ConnectionResetError("Simulated client disconnect")

                    await resp({}, _receive, _send_fail_terminal)

            asyncio.run(_run_failed_delivery())
            assert "message_complete" in sent_events

            # Critical guarantee: warning MUST NOT have been recorded because send() failed!
            with get_session_factory()() as db:
                conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                assert conv_row is not None
                assert conv_row.context.get("pending_preview_id") is not None
                assert conv_row.context.get("high_value_warned_preview_id") is None

            # 2. Also verify http.disconnect during streaming prevents HV warning persistence!
            provider.push(_ext("preview_order"))
            disconnect_sent: list[str] = []

            async def _run_http_disconnect() -> None:
                with get_session_factory()() as db:
                    user_row = db.scalar(select(User).where(User.id == uid))
                    assert user_row is not None
                    resp = _WarningTrackingSSEResponse(
                        db=db,
                        user=user_row,
                        bearer_jwt=bearer_jwt,
                        message="Preview again disconnect",
                        mcp_bridge=HTTPMCPBridge(f"{base_url}/mcp"),
                        llm_provider=provider,
                        owns_provider=False,
                        conversation_id=uuid.UUID(conv_id),
                    )
                    disconnect_trigger = asyncio.Event()

                    async def _receive_disconnect() -> dict[str, Any]:
                        await disconnect_trigger.wait()
                        return {"type": "http.disconnect"}

                    async def _send_then_disconnect(msg: dict[str, Any]) -> None:
                        if msg.get("type") == "http.response.body":
                            text = msg.get("body", b"").decode("utf-8", errors="ignore")
                            for line in text.splitlines():
                                if line.startswith("event: "):
                                    evt = line[7:].strip()
                                    disconnect_sent.append(evt)
                                    if evt == "tool_result":
                                        disconnect_trigger.set()
                                        await asyncio.sleep(0)

                    await resp({}, _receive_disconnect, _send_then_disconnect)

            asyncio.run(_run_http_disconnect())
            assert "message_complete" not in disconnect_sent

            with get_session_factory()() as db:
                conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                assert conv_row is not None
                assert conv_row.context.get("high_value_warned_preview_id") is None

            # 3. Now deliver the HV warning cleanly over real HTTP SSE -> NO polling/sleeping!
            provider.push(_ext("preview_order"))
            _, ev_ok = _stream_chat(client, base_url, headers=h, message="Preview my order again", conversation_id=conv_id)
            term = [e for e in ev_ok if e["event"] == "message_complete"][0]["data"]
            assert term["requires_high_value_confirm"] is True
            preview_id = term["pending_confirmation"]["preview_id"]

            # Immediately inspect PostgreSQL without any sleep or polling!
            with get_session_factory()() as db:
                conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                assert conv_row is not None
                assert conv_row.context.get("high_value_warned_preview_id") == preview_id

            # 4. Immediately submit second-turn explicit high-value confirmation!
            provider.push(_ext("confirm_order"))
            _, ev_hv_ok = _stream_chat(
                client,
                base_url,
                headers=h,
                message="Yes, I confirm this high-value order",
                conversation_id=conv_id,
            )
            hv_data = [e for e in ev_hv_ok if e["event"] == "message_complete"][0]["data"]
            assert hv_data["order"] is not None
            assert hv_data["order"]["total_amount"] == 2161
    finally:
        cleanup_users_by_id(created_users)


def test_sse_hv_warning_zero_poll_repeated_no_race(live_chat_app):
    """Repeat HV preview -> immediate zero-poll confirm 5x to expose any delivery timing race."""
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg")
            uid = u["id"]
            created_users.append(uid)
            h = u["headers"]

            for iteration in range(5):
                # Add 6 x D0001 (₹2,161 > ₹2,000) into cart
                add_r = client.post(
                    f"{base_url}/api/v1/cart/items",
                    headers=h,
                    json={"dish_id": "D0001", "quantity": 6, "mode": "set"},
                )
                assert add_r.status_code == 200
                conv_id = client.post(
                    f"{base_url}/api/v1/conversations",
                    headers=h,
                    json={"title": f"HV Race Check {iteration}"},
                ).json()["data"]["id"]

                # Stream high-value preview warning
                provider.push(_ext("preview_order"))
                _, ev_prev = _stream_chat(
                    client, base_url, headers=h, message="Preview order", conversation_id=conv_id
                )
                prev_term = [e for e in ev_prev if e["event"] == "message_complete"][0]["data"]
                assert prev_term["requires_high_value_confirm"] is True
                preview_id = prev_term["pending_confirmation"]["preview_id"]

                # Zero sleep / zero poll: DB marker MUST already be committed on stream EOF!
                with get_session_factory()() as db:
                    conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                    assert conv_row is not None
                    assert conv_row.context.get("high_value_warned_preview_id") == preview_id, (
                        f"Race detected on iteration {iteration}"
                    )

                # Zero sleep / zero poll: immediately submit explicit high-value confirmation!
                provider.push(_ext("confirm_order"))
                _, ev_conf = _stream_chat(
                    client,
                    base_url,
                    headers=h,
                    message="Yes, I confirm this high-value order",
                    conversation_id=conv_id,
                )
                conf_term = [e for e in ev_conf if e["event"] == "message_complete"][0]["data"]
                assert conf_term["order"] is not None, (
                    f"Confirmation failed on iteration {iteration}: {conf_term['reason_code']}"
                )
                assert conf_term["order"]["total_amount"] == 2161

            with get_session_factory()() as db:
                assert (
                    db.scalar(select(func.count(Order.id)).where(Order.user_id == uid)) == 5
                )
    finally:
        cleanup_users_by_id(created_users)


def test_sse_error_event_sanitizes_unexpected_exceptions(live_chat_app):
    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url)
            created_users.append(u["id"])

            # Inject a raw non-LLM runtime crash inside extract_intent via provider
            provider.push(RuntimeError("secret internal db password leak!"))
            r, evs = _stream_chat(client, base_url, headers=u["headers"], message="boom")
            assert r.status_code == 200
            terminals = [e for e in evs if e["event"] in ("message_complete", "error")]
            assert len(terminals) == 1 and terminals[0]["event"] == "error"
            assert terminals[0]["data"]["code"] == "INTERNAL_ERROR"
            assert "secret internal db password" not in r.text
            assert "Traceback" not in r.text
    finally:
        cleanup_users_by_id(created_users)


def test_sse_terminal_event_vs_eof_ordering_and_security_headers(live_chat_app, monkeypatch):
    """Deterministic synchronization test (zero sleep/polling):

    1. When `message_complete` (more_body=True) has been sent to the client BEFORE
       `persist_delivered_high_value_warning` commits, an immediate confirmation MUST
       fail closed (`HIGH_VALUE_CONFIRMATION_REQUIRED`, 0 orders placed).
    2. Once `persist_delivered_high_value_warning` commits — even while the closing
       EOF frame (`more_body=False`) is still held open — the marker IS committed.
    3. Security headers remain present on SSE, 200, 401, and 403 CSRF responses under
       the pure-ASGI `_CSRFAndSecurityHeadersMiddleware`.
    """
    import app.api.chat as chat_module

    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    orig_persist = chat_module.persist_delivered_high_value_warning

    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            # Verify security headers on 401 and 403 CSRF under pure-ASGI middleware
            r401 = client.post(f"{base_url}/api/v1/chat/stream", json={"message": "hi"})
            assert r401.status_code == 401
            assert r401.headers.get("x-content-type-options") == "nosniff"
            assert r401.headers.get("x-frame-options") == "DENY"
            assert r401.headers.get("referrer-policy") == "strict-origin-when-cross-origin"

            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg")
            uid = u["id"]
            created_users.append(uid)
            h = u["headers"]

            cookie_name = get_settings().auth_cookie_name
            with httpx.Client(trust_env=False, timeout=15.0, cookies={cookie_name: u["token"]}) as cc:
                r403 = cc.post(f"{base_url}/api/v1/chat/stream", json={"message": "hi"})
                assert r403.status_code == 403
                assert r403.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"
                assert r403.headers.get("x-content-type-options") == "nosniff"
                assert r403.headers.get("x-frame-options") == "DENY"
                assert r403.headers.get("referrer-policy") == "strict-origin-when-cross-origin"

            # Setup high-value cart (6 x D0001 = ₹2,161 > ₹2,000)
            assert client.post(
                f"{base_url}/api/v1/cart/items",
                headers=h,
                json={"dish_id": "D0001", "quantity": 6, "mode": "set"},
            ).status_code == 200
            conv_id = client.post(
                f"{base_url}/api/v1/conversations",
                headers=h,
                json={"title": "Terminal vs EOF ordering"},
            ).json()["data"]["id"]

            # Synchronization primitives (zero sleep, zero polling)
            import threading

            commit_entered = threading.Event()
            allow_commit = threading.Event()
            commit_done = threading.Event()
            mid_errors: list[BaseException] = []
            mid_result: dict[str, Any] = {}

            def _mid_confirm_worker() -> None:
                try:
                    assert commit_entered.wait(timeout=10), "persist hook was never entered"
                    with httpx.Client(trust_env=False, timeout=15.0) as worker_client:
                        provider.push(_ext("confirm_order"))
                        r_mid = worker_client.post(
                            f"{base_url}/api/v1/chat",
                            headers=h,
                            json={
                                "message": "Yes, I confirm this high-value order",
                                "conversation_id": conv_id,
                            },
                        )
                        mid_result["status_code"] = r_mid.status_code
                        mid_result["data"] = r_mid.json()["data"]
                        with get_session_factory()() as check_db:
                            mid_result["orders_during_hold"] = check_db.scalar(
                                select(func.count(Order.id)).where(Order.user_id == uid)
                            )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    mid_errors.append(exc)
                finally:
                    allow_commit.set()

            async def _run_sync_scenario() -> None:
                eof_seen = asyncio.Event()
                hold_eof = asyncio.Event()
                eof_released = asyncio.Event()
                sse_headers: dict[str, str] = {}
                mc_more_body: list[bool] = []
                worker_thread = threading.Thread(target=_mid_confirm_worker, daemon=True)

                gated_once = threading.Event()

                def _gated_persist(delivery: Any) -> None:
                    # Gate only the SSE stream's first persist call (not the mid-flight /chat call).
                    if not gated_once.is_set():
                        gated_once.set()
                        commit_entered.set()
                        assert allow_commit.wait(timeout=10), "mid-flight confirm worker timed out"
                        orig_persist(delivery)
                        commit_done.set()
                        return
                    orig_persist(delivery)

                monkeypatch.setattr(chat_module, "persist_delivered_high_value_warning", _gated_persist)
                provider.push(_ext("preview_order"))

                with get_session_factory()() as db:
                    user_row = db.scalar(select(User).where(User.id == uid))
                    assert user_row is not None
                    resp = _WarningTrackingSSEResponse(
                        db=db,
                        user=user_row,
                        bearer_jwt=u["token"],
                        message="Preview my high-value order",
                        mcp_bridge=HTTPMCPBridge(f"{base_url}/mcp"),
                        llm_provider=provider,
                        owns_provider=False,
                        conversation_id=uuid.UUID(conv_id),
                    )

                    async def _receive() -> dict[str, Any]:
                        await eof_released.wait()
                        return {"type": "http.disconnect"}

                    async def _send(msg: dict[str, Any]) -> None:
                        if msg.get("type") == "http.response.start":
                            for k, v in msg.get("headers", []):
                                sse_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
                            return
                        if msg.get("type") == "http.response.body":
                            body = msg.get("body", b"")
                            if b"event: message_complete" in body:
                                mc_more_body.append(bool(msg.get("more_body")))
                            elif msg.get("more_body") is False:
                                eof_seen.set()
                                # Marker MUST already be committed before EOF is released!
                                with get_session_factory()() as check_db:
                                    conv_row = check_db.scalar(
                                        select(Conversation).where(Conversation.id == uuid.UUID(conv_id))
                                    )
                                    assert conv_row is not None
                                    assert conv_row.context.get("high_value_warned_preview_id") is not None
                                hold_eof.set()
                                eof_released.set()

                    worker_thread.start()
                    await asyncio.wait_for(resp({}, _receive, _send), timeout=15)
                    worker_thread.join(timeout=10)

                    assert not mid_errors, f"mid-flight worker failed: {mid_errors!r}"
                    assert mc_more_body == [True]
                    assert commit_done.is_set()
                    assert eof_seen.is_set()
                    assert hold_eof.is_set()
                    # Mid-flight confirm (before DB commit finished) MUST fail closed!
                    assert mid_result["status_code"] == 200
                    assert mid_result["data"]["order"] is None
                    assert mid_result["data"]["reason_code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
                    assert mid_result["orders_during_hold"] == 0
                    assert sse_headers.get("content-type", "").startswith("text/event-stream")
                    assert sse_headers.get("x-accel-buffering") == "no"

            asyncio.run(_run_sync_scenario())
            monkeypatch.setattr(chat_module, "persist_delivered_high_value_warning", orig_persist)

            # Confirm final second-turn confirmation places the order cleanly (exactly 1 order)
            provider.push(_ext("confirm_order"))
            final_r = client.post(
                f"{base_url}/api/v1/chat",
                headers=h,
                json={
                    "message": "Yes, I confirm this high-value order",
                    "conversation_id": conv_id,
                },
            )
            assert final_r.status_code == 200
            final_data = final_r.json()["data"]
            assert final_data["order"] is not None
            assert final_data["order"]["total_amount"] == 2161
            with get_session_factory()() as db:
                assert db.scalar(select(func.count(Order.id)).where(Order.user_id == uid)) == 1
    finally:
        cleanup_users_by_id(created_users)


def test_sse_hv_warning_db_commit_failure_rolls_back_and_fails_closed(
    live_chat_app,
    monkeypatch,
    caplog,
):
    """A SQLAlchemy commit failure during post-send HV warning persistence must:
    - Roll back and close the DB session safely
    - Log a structured warning without sensitive tokens/customer data
    - Close the SSE stream cleanly (`more_body=False`) without escaping after message_complete
    - Leave `high_value_warned_preview_id` unset so subsequent confirm fails closed
    """
    import logging

    from sqlalchemy.exc import OperationalError

    import app.agent.orchestrator as orchestrator_module

    base_url, provider = live_chat_app
    created_users: list[uuid.UUID] = []
    real_factory = orchestrator_module.get_session_factory()

    rollback_called = False
    session_closed = False

    class _FailingCommitSession:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def scalar(self, *args: Any, **kwargs: Any) -> Any:
            return self._inner.scalar(*args, **kwargs)

        def commit(self) -> None:
            raise OperationalError("COMMIT", {}, Exception("simulated secret_db_token failure"))

        def rollback(self) -> None:
            nonlocal rollback_called
            rollback_called = True
            self._inner.rollback()

        def close(self) -> None:
            nonlocal session_closed
            session_closed = True
            self._inner.close()

    def _failing_session_factory():
        def _make() -> _FailingCommitSession:
            return _FailingCommitSession(real_factory())

        return _make

    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            u = _register_and_address(client, base_url, city="Bengaluru", diet="veg")
            uid = u["id"]
            created_users.append(uid)
            h = u["headers"]

            assert client.post(
                f"{base_url}/api/v1/cart/items",
                headers=h,
                json={"dish_id": "D0001", "quantity": 6, "mode": "set"},
            ).status_code == 200
            conv_id = client.post(
                f"{base_url}/api/v1/conversations",
                headers=h,
                json={"title": "HV DB failure"},
            ).json()["data"]["id"]

            # 1. Simulate SQLAlchemyError during post-message_complete HV warning commit.
            monkeypatch.setattr(orchestrator_module, "get_session_factory", _failing_session_factory)
            provider.push(_ext("preview_order"))

            with caplog.at_level(logging.WARNING, logger="app.agent.orchestrator"):
                r_prev, ev_prev = _stream_chat(
                    client, base_url, headers=h, message="Preview my order", conversation_id=conv_id
                )

            assert r_prev.status_code == 200
            terminals = [e for e in ev_prev if e["event"] in ("message_complete", "error")]
            assert len(terminals) == 1 and terminals[0]["event"] == "message_complete"
            prev_term = terminals[0]["data"]
            assert prev_term["requires_high_value_confirm"] is True
            raw_token = prev_term["pending_confirmation"]["confirmation_id"]
            preview_id = prev_term["pending_confirmation"]["preview_id"]

            assert rollback_called is True
            assert session_closed is True

            # Verify structured warning logged without sensitive fields
            db_warn_logs = [
                rec for rec in caplog.records if rec.getMessage() == "high_value_warning_persistence_db_error"
            ]
            assert len(db_warn_logs) == 1
            rec = db_warn_logs[0]
            assert rec.conversation_id == conv_id
            assert rec.preview_id == preview_id
            assert rec.user_id == str(uid)
            assert rec.error_type == "OperationalError"
            assert raw_token not in rec.getMessage()
            assert "secret_db_token" not in str(rec.__dict__)
            assert u["token"] not in str(rec.__dict__)

            # Warning marker MUST NOT be persisted in PostgreSQL
            with real_factory() as db:
                conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                assert conv_row is not None
                assert conv_row.context.get("pending_preview_id") == preview_id
                assert conv_row.context.get("high_value_warned_preview_id") is None

            # Restore real session factory; immediate confirm MUST still fail closed!
            monkeypatch.setattr(orchestrator_module, "get_session_factory", lambda: real_factory)
            provider.push(_ext("confirm_order"))
            _, ev_blocked = _stream_chat(
                client,
                base_url,
                headers=h,
                message="Yes, I confirm this high-value order",
                conversation_id=conv_id,
            )
            blocked_term = [e for e in ev_blocked if e["event"] == "message_complete"][0]["data"]
            assert blocked_term["order"] is None
            assert blocked_term["reason_code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"

            with real_factory() as db:
                assert db.scalar(select(func.count(Order.id)).where(Order.user_id == uid)) == 0
                conv_row = db.scalar(select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
                assert conv_row is not None
                # The re-delivered warning turn (with DB healthy) now records the marker.
                assert conv_row.context.get("high_value_warned_preview_id") == preview_id

            # Final explicit high-value confirmation succeeds cleanly (1 order total).
            provider.push(_ext("confirm_order"))
            _, ev_ok = _stream_chat(
                client,
                base_url,
                headers=h,
                message="Yes, I confirm this high-value order",
                conversation_id=conv_id,
            )
            ok_term = [e for e in ev_ok if e["event"] == "message_complete"][0]["data"]
            assert ok_term["order"] is not None
            assert ok_term["order"]["total_amount"] == 2161
            with real_factory() as db:
                assert db.scalar(select(func.count(Order.id)).where(Order.user_id == uid)) == 1
    finally:
        cleanup_users_by_id(created_users)
