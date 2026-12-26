"""Phase B tests for exact order lifecycle PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.config import REPO_ROOT
from app.db import dispose_engine, get_session_factory
from app.models.commerce import Order, OrderStatusEvent


def _place_test_order(api_client: TestClient, headers: dict[str, str]) -> dict:
    assert (
        api_client.post(
            "/api/v1/cart/items",
            headers=headers,
            json={"dish_id": "D0001", "quantity": 1, "mode": "set"},
        ).status_code
        == 200
    )
    prev = api_client.post("/api/v1/orders/preview", headers=headers, json={}).json()["data"]
    placed = api_client.post(
        "/api/v1/orders",
        headers=headers,
        json={"confirmation_id": prev["confirmation_id"], "high_value_confirmed": False},
    )
    assert placed.status_code == 201, placed.text
    return placed.json()["data"]


def _set_placed_at_offset(order_id: str, minutes_ago: int) -> None:
    session = get_session_factory()()
    try:
        target_ts = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        session.execute(
            update(Order)
            .where(Order.id == uuid.UUID(order_id))
            .values(placed_at=target_ts)
        )
        # Keep the initial PLACED event aligned before simulating later elapsed checks.
        session.execute(
            update(OrderStatusEvent)
            .where(
                OrderStatusEvent.order_id == uuid.UUID(order_id),
                OrderStatusEvent.status == "PLACED",
            )
            .values(created_at=target_ts)
        )
        session.commit()
    finally:
        session.close()


def _db_order_and_events(order_id: str) -> tuple[str, list[tuple[str, datetime]]]:
    session = get_session_factory()()
    try:
        status = session.scalar(select(Order.status).where(Order.id == uuid.UUID(order_id)))
        events = session.execute(
            select(OrderStatusEvent.status, OrderStatusEvent.created_at)
            .where(OrderStatusEvent.order_id == uuid.UUID(order_id))
            .order_by(OrderStatusEvent.created_at.asc())
        ).all()
        assert status is not None
        return status, [(s, ts) for s, ts in events]
    finally:
        session.close()


@pytest.mark.integration
def test_every_lifecycle_transition_persists_with_ordered_timestamps(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="nonveg")
    order = _place_test_order(api_client, u["headers"])
    oid = order["order_id"]
    eta = order["eta_minutes"]
    out_offset = max(3, min(eta, max(5, eta - 10)))

    # 1. Initially PLACED
    assert order["status"] == "PLACED"
    db_status, db_events = _db_order_and_events(oid)
    assert db_status == "PLACED"
    assert [s for s, _ in db_events] == ["PLACED"]

    # 2. +2m -> ACCEPTED (never CONFIRMED)
    _set_placed_at_offset(oid, 2)
    r_acc = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]
    assert r_acc["status"] == "ACCEPTED"
    assert [e["status"] for e in r_acc["timeline"]] == ["PLACED", "ACCEPTED"]

    # 3. Repeated tracking is idempotent (no duplicate events)
    r_acc2 = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]
    assert r_acc2["status"] == "ACCEPTED"
    assert len(r_acc2["timeline"]) == 2
    db_status, db_events = _db_order_and_events(oid)
    assert db_status == "ACCEPTED"
    assert [s for s, _ in db_events] == ["PLACED", "ACCEPTED"]

    # 4. +4m -> PREPARING (keep placed_at anchored consistently by setting offset once per jump)
    _set_placed_at_offset(oid, max(4, out_offset - 1))
    session = get_session_factory()()
    try:
        # Remove previously simulated ACCEPTED event only so timestamps reflect new anchored placed_at cleanly
        session.execute(
            text(
                "DELETE FROM order_status_events WHERE order_id = :oid AND status != 'PLACED'"
            ),
            {"oid": uuid.UUID(oid)},
        )
        session.execute(
            update(Order).where(Order.id == uuid.UUID(oid)).values(status="PLACED")
        )
        session.commit()
    finally:
        session.close()
    r_prep = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]
    assert r_prep["status"] == "PREPARING"
    assert [e["status"] for e in r_prep["timeline"]] == ["PLACED", "ACCEPTED", "PREPARING"]

    # 5. +out_offset -> OUT_FOR_DELIVERY
    _set_placed_at_offset(oid, out_offset + 1)
    session = get_session_factory()()
    try:
        session.execute(
            text("DELETE FROM order_status_events WHERE order_id = :oid AND status != 'PLACED'"),
            {"oid": uuid.UUID(oid)},
        )
        session.execute(update(Order).where(Order.id == uuid.UUID(oid)).values(status="PLACED"))
        session.commit()
    finally:
        session.close()
    r_out = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]
    assert r_out["status"] == "OUT_FOR_DELIVERY"
    assert [e["status"] for e in r_out["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
    ]

    # 6. +eta -> DELIVERED with strictly non-decreasing timestamps
    _set_placed_at_offset(oid, eta + 2)
    session = get_session_factory()()
    try:
        session.execute(
            text("DELETE FROM order_status_events WHERE order_id = :oid AND status != 'PLACED'"),
            {"oid": uuid.UUID(oid)},
        )
        session.execute(update(Order).where(Order.id == uuid.UUID(oid)).values(status="PLACED"))
        session.commit()
    finally:
        session.close()
    r_del = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]
    assert r_del["status"] == "DELIVERED"
    assert [e["status"] for e in r_del["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    timestamps = [datetime.fromisoformat(e["timestamp"]) for e in r_del["timeline"]]
    assert timestamps == sorted(timestamps)
    db_status, db_events = _db_order_and_events(oid)
    assert db_status == "DELIVERED"
    assert len(db_events) == 5


@pytest.mark.integration
def test_cancellation_allowed_in_accepted_and_blocked_in_preparing(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="nonveg")

    # Allowed when ACCEPTED
    o1 = _place_test_order(api_client, u["headers"])
    _set_placed_at_offset(o1["order_id"], 2)
    t1 = api_client.get(f"/api/v1/orders/{o1['order_id']}", headers=u["headers"]).json()["data"]
    assert t1["status"] == "ACCEPTED"

    c1 = api_client.post(
        f"/api/v1/orders/{o1['order_id']}/cancel",
        headers=u["headers"],
        json={"reason": "Changed mind after accept"},
    )
    assert c1.status_code == 200
    assert c1.json()["data"]["status"] == "CANCELLED"
    assert [e["status"] for e in c1.json()["data"]["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "CANCELLED",
    ]

    # Cancelled order never advances even if placed_at is old
    _set_placed_at_offset(o1["order_id"], 120)
    after = api_client.get(f"/api/v1/orders/{o1['order_id']}", headers=u["headers"]).json()["data"]
    assert after["status"] == "CANCELLED"
    assert [e["status"] for e in after["timeline"]] == ["PLACED", "ACCEPTED", "CANCELLED"]

    # Blocked once PREPARING (persists PREPARING before rejecting cancellation!)
    o2 = _place_test_order(api_client, u["headers"])
    _set_placed_at_offset(o2["order_id"], 4)
    c2 = api_client.post(
        f"/api/v1/orders/{o2['order_id']}/cancel",
        headers=u["headers"],
        json={"reason": "Too late"},
    )
    assert c2.status_code == 409
    assert c2.json()["error"]["code"] == "ORDER_NOT_CANCELLABLE"
    assert c2.json()["error"]["details"]["current_status"] == "PREPARING"
    db_status, db_events = _db_order_and_events(o2["order_id"])
    assert db_status == "PREPARING"
    assert [s for s, _ in db_events] == ["PLACED", "ACCEPTED", "PREPARING"]


@pytest.mark.integration
def test_concurrent_tracking_is_idempotent_with_no_duplicate_events(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="nonveg")
    o = _place_test_order(api_client, u["headers"])
    oid = o["order_id"]
    _set_placed_at_offset(oid, o["eta_minutes"] + 10)

    def _track(_i: int) -> str:
        r = api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"])
        assert r.status_code == 200, r.text
        return r.json()["data"]["status"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(_track, range(6)))

    assert all(s == "DELIVERED" for s in statuses)
    db_status, db_events = _db_order_and_events(oid)
    assert db_status == "DELIVERED"
    assert [s for s, _ in db_events] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]


@pytest.mark.integration
def test_migration_upgrade_downgrade_converts_confirmed_and_accepted(
    api_client: TestClient, make_user
) -> None:
    u = make_user(city="Bengaluru", diet="nonveg")
    o = _place_test_order(api_client, u["headers"])
    oid = o["order_id"]

    # After upgrade (head), CONFIRMED must be rejected by ck_orders_status
    session = get_session_factory()()
    try:
        with pytest.raises(IntegrityError):
            session.execute(
                update(Order).where(Order.id == uuid.UUID(oid)).values(status="CONFIRMED")
            )
            session.commit()
        session.rollback()
    finally:
        session.close()

    # Move order to ACCEPTED, then downgrade one revision and confirm ACCEPTED -> CONFIRMED
    _set_placed_at_offset(oid, 2)
    assert (
        api_client.get(f"/api/v1/orders/{oid}", headers=u["headers"]).json()["data"]["status"]
        == "ACCEPTED"
    )

    alembic_cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(REPO_ROOT / "backend" / "alembic"))
    dispose_engine()
    command.downgrade(alembic_cfg, "8ed8e06a8893")
    try:
        s1 = get_session_factory()()
        try:
            assert s1.scalar(select(Order.status).where(Order.id == uuid.UUID(oid))) == "CONFIRMED"
            ev_statuses = s1.scalars(
                select(OrderStatusEvent.status).where(OrderStatusEvent.order_id == uuid.UUID(oid))
            ).all()
            assert "CONFIRMED" in ev_statuses
            assert "ACCEPTED" not in ev_statuses
        finally:
            s1.close()
    finally:
        # Always re-upgrade back to head so subsequent tests see the latest schema!
        dispose_engine()
        command.upgrade(alembic_cfg, "head")

    s2 = get_session_factory()()
    try:
        assert s2.scalar(select(Order.status).where(Order.id == uuid.UUID(oid))) == "ACCEPTED"
        ev_statuses = s2.scalars(
            select(OrderStatusEvent.status).where(OrderStatusEvent.order_id == uuid.UUID(oid))
        ).all()
        assert "ACCEPTED" in ev_statuses
        assert "CONFIRMED" not in ev_statuses
        # Unique constraint prevents duplicate (order_id, status) rows
        count_before = s2.scalar(
            select(func.count()).select_from(OrderStatusEvent).where(OrderStatusEvent.order_id == uuid.UUID(oid))
        )
        assert count_before == 2
        with pytest.raises(IntegrityError):
            s2.add(OrderStatusEvent(order_id=uuid.UUID(oid), status="ACCEPTED", note="dup"))
            s2.commit()
        s2.rollback()
    finally:
        s2.close()
