"""Authentication, profile, address, and cross-user isolation tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.config import get_settings
from app.db import get_session_factory
from app.models.commerce import OrderPreview
from app.models.users import User
from app.security.tokens import create_access_token
from tests.conftest import TEST_JWT_SECRET


@pytest.mark.integration
def test_register_login_argon2_and_duplicate_email(api_client: TestClient, make_user):
    u = make_user(diet="veg", allergens=["peanut"], city="Bengaluru", budget_default=500)
    assert u["user"]["diet"] == "veg"
    assert u["user"]["allergens"] == ["peanut"]
    assert u["user"]["budget_default"] == 500

    # Password stored as Argon2id hash, never plaintext
    session = get_session_factory()()
    try:
        row = session.scalar(select(User).where(User.id == u["id"]))
        assert row is not None
        assert row.password_hash.startswith("$argon2id$")
        assert u["password"] not in row.password_hash
    finally:
        session.close()

    # Duplicate email (case-insensitive)
    dup = api_client.post(
        "/api/v1/auth/register",
        json={
            "email": u["email"].upper(),
            "password": "AnotherStrongPassword!1",
            "full_name": "Dup User",
            "diet": "veg",
            "city": "Bengaluru",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"

    # Invalid login credentials
    bad_pw = api_client.post(
        "/api/v1/auth/login",
        json={"email": u["email"], "password": "WrongPassword!999"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

    # Valid login works
    good_login = api_client.post(
        "/api/v1/auth/login",
        json={"email": u["email"], "password": u["password"]},
    )
    assert good_login.status_code == 200
    assert good_login.json()["data"]["token_type"] == "bearer"


@pytest.mark.integration
def test_jwt_missing_expired_invalid_signature_and_wrong_type(api_client: TestClient, make_user):
    u = make_user()

    # Clear cookie jar set during register so missing-token check has neither header nor cookie
    api_client.cookies.clear()

    # Missing token
    r_missing = api_client.get("/api/v1/me")
    assert r_missing.status_code == 401
    assert r_missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    # Malformed header
    r_bad_hdr = api_client.get("/api/v1/me", headers={"Authorization": "Basic abc"})
    assert r_bad_hdr.status_code == 401
    assert r_bad_hdr.json()["error"]["code"] == "TOKEN_INVALID"

    # Expired token
    expired_token, _ = create_access_token(u["id"], expires_delta=timedelta(seconds=-10))
    r_exp = api_client.get("/api/v1/me", headers={"Authorization": f"Bearer {expired_token}"})
    assert r_exp.status_code == 401
    assert r_exp.json()["error"]["code"] == "TOKEN_EXPIRED"

    # Invalid signature
    bad_sig = jwt.encode(
        {
            "sub": str(u["id"]),
            "typ": "access",
            "iat": int(datetime.now(UTC).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
        },
        "completely-wrong-signing-secret-key",
        algorithm=get_settings().jwt_algorithm,
    )
    r_sig = api_client.get("/api/v1/me", headers={"Authorization": f"Bearer {bad_sig}"})
    assert r_sig.status_code == 401
    assert r_sig.json()["error"]["code"] == "TOKEN_INVALID"

    # Wrong token type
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
    r_typ = api_client.get("/api/v1/me", headers={"Authorization": f"Bearer {wrong_typ}"})
    assert r_typ.status_code == 401
    assert r_typ.json()["error"]["code"] == "TOKEN_INVALID"


@pytest.mark.integration
def test_profile_updates_and_rejects_spoofed_user_id(api_client: TestClient, make_user):
    u = make_user(diet="veg", allergens=["dairy"], budget_default=400)

    upd = api_client.patch(
        "/api/v1/me",
        headers=u["headers"],
        json={
            "diet": "jain",
            "allergens": ["gluten", "peanut"],
            "clear_budget_default": True,
        },
    )
    assert upd.status_code == 200
    data = upd.json()["data"]
    assert data["diet"] == "jain"
    assert data["allergens"] == ["gluten", "peanut"]
    assert data["budget_default"] is None

    # Client-supplied user_id rejected by extra="forbid"
    spoof = api_client.patch(
        "/api/v1/me",
        headers=u["headers"],
        json={"user_id": "00000000-0000-0000-0000-000000000000", "diet": "nonveg"},
    )
    assert spoof.status_code == 422


@pytest.mark.integration
def test_address_crud_and_delete_conflict_rules(api_client: TestClient, make_user):
    u = make_user(city="Bengaluru", diet="nonveg")
    addr_id = u["address"]["id"]

    # Add second address, delete it cleanly while unreferenced
    a2 = api_client.post(
        "/api/v1/addresses",
        headers=u["headers"],
        json={
            "label": "Office",
            "address_line": "200 Outer Ring Road",
            "city": "Bengaluru",
            "lat": 12.97,
            "lng": 77.64,
            "is_default": False,
        },
    )
    assert a2.status_code == 201
    a2_id = a2.json()["data"]["id"]
    upd = api_client.patch(
        f"/api/v1/addresses/{a2_id}",
        headers=u["headers"],
        json={"label": "HQ", "is_default": True},
    )
    assert upd.status_code == 200
    assert upd.json()["data"]["label"] == "HQ"
    assert upd.json()["data"]["is_default"] is True

    # Delete unreferenced address succeeds
    assert api_client.delete(f"/api/v1/addresses/{a2_id}", headers=u["headers"]).status_code == 204

    # Add D0001 (R001, Bengaluru, no allergens) and create active preview bound to addr_id
    assert (
        api_client.post(
            "/api/v1/cart/items",
            headers=u["headers"],
            json={"dish_id": "D0001", "quantity": 1},
        ).status_code
        == 200
    )
    prev = api_client.post(
        "/api/v1/orders/preview",
        headers=u["headers"],
        json={"address_id": addr_id},
    )
    assert prev.status_code == 200

    # Active preview blocks deletion with 409
    del_active = api_client.delete(f"/api/v1/addresses/{addr_id}", headers=u["headers"])
    assert del_active.status_code == 409
    assert del_active.json()["error"]["code"] == "ADDRESS_IN_USE_BY_PREVIEW"

    # Historical (expired) preview still blocks deletion with 409 without deleting history
    session = get_session_factory()()
    try:
        session.execute(
            update(OrderPreview)
            .where(OrderPreview.user_id == u["id"])
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=10))
        )
        session.commit()
    finally:
        session.close()

    del_hist = api_client.delete(f"/api/v1/addresses/{addr_id}", headers=u["headers"])
    assert del_hist.status_code == 409
    assert del_hist.json()["error"]["code"] == "ADDRESS_REFERENCED_BY_HISTORY"


@pytest.mark.integration
def test_cross_user_isolation(api_client: TestClient, make_user):
    alice = make_user(city="Bengaluru", diet="nonveg")
    bob = make_user(city="Bengaluru", diet="nonveg")

    # Alice creates cart, preview, and order
    api_client.post(
        "/api/v1/cart/items",
        headers=alice["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    preview = api_client.post(
        "/api/v1/orders/preview",
        headers=alice["headers"],
        json={"address_id": alice["address"]["id"]},
    ).json()["data"]
    conf_id = preview["confirmation_id"]

    # Bob cannot use Alice's address
    assert (
        api_client.patch(
            f"/api/v1/addresses/{alice['address']['id']}",
            headers=bob["headers"],
            json={"label": "Hacked"},
        ).status_code
        == 404
    )
    assert (
        api_client.delete(
            f"/api/v1/addresses/{alice['address']['id']}",
            headers=bob["headers"],
        ).status_code
        == 404
    )

    # Bob cannot redeem Alice's confirmation_id
    steal = api_client.post(
        "/api/v1/orders",
        headers=bob["headers"],
        json={"confirmation_id": conf_id},
    )
    assert steal.status_code == 404
    assert steal.json()["error"]["code"] == "CONFIRMATION_INVALID"

    # Bob cannot preview using Alice's address_id
    api_client.post(
        "/api/v1/cart/items",
        headers=bob["headers"],
        json={"dish_id": "D0001", "quantity": 1},
    )
    bob_prev_alice_addr = api_client.post(
        "/api/v1/orders/preview",
        headers=bob["headers"],
        json={"address_id": alice["address"]["id"]},
    )
    assert bob_prev_alice_addr.status_code == 404

    # Alice places order; Bob cannot track or cancel it
    order = api_client.post(
        "/api/v1/orders",
        headers=alice["headers"],
        json={"confirmation_id": conf_id},
    ).json()["data"]
    assert api_client.get(f"/api/v1/orders/{order['order_id']}", headers=bob["headers"]).status_code == 404
    assert api_client.get(f"/api/v1/orders/{order['order_code']}", headers=bob["headers"]).status_code == 404
    assert (
        api_client.post(
            f"/api/v1/orders/{order['order_id']}/cancel",
            headers=bob["headers"],
            json={"reason": "hijack"},
        ).status_code
        == 404
    )
