"""Phase 7 production-readiness and security hardening tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent.llm_provider import OllamaProvider, build_llm_provider
from app.config import Settings, get_settings
from app.main import create_app
from app.mcp_server.server import create_mcp_server
from app.security.rate_limit import reset_rate_limits


def test_ollama_provider_defaults_to_trust_env_false() -> None:
    provider = OllamaProvider(base_url="http://127.0.0.1:11434", model="qwen3:4b")
    assert provider._client._trust_env is False


def test_build_llm_provider_passes_llm_trust_env_setting() -> None:
    settings = Settings(
        llm_provider="ollama",
        llm_base_url="http://127.0.0.1:11434",
        llm_model="qwen3:4b",
        llm_trust_env=False,
    )
    provider = build_llm_provider(settings)
    assert isinstance(provider, OllamaProvider)
    assert provider._client._trust_env is False


def test_production_safety_validation_fails_closed() -> None:
    # Weak / missing secret
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        Settings(app_env="production", jwt_secret="").validate_production_safety()

    # Insecure cookies
    with pytest.raises(RuntimeError, match="AUTH_COOKIE_SECURE"):
        Settings(
            app_env="production",
            jwt_secret="x" * 40,
            auth_cookie_secure=False,
        ).validate_production_safety()

    # Wildcard CORS
    with pytest.raises(RuntimeError, match="CORS_ALLOWED_ORIGINS"):
        Settings(
            app_env="production",
            jwt_secret="x" * 40,
            auth_cookie_secure=True,
            cors_allowed_origins="*",
        ).validate_production_safety()

    # Loopback Ollama in production
    with pytest.raises(RuntimeError, match="loopback Ollama"):
        Settings(
            app_env="production",
            jwt_secret="x" * 40,
            auth_cookie_secure=True,
            cors_allowed_origins="https://twiggy.example.com",
            llm_provider="ollama",
            llm_base_url="http://127.0.0.1:11434",
        ).validate_production_safety()

    # Valid hosted config passes
    Settings(
        app_env="production",
        jwt_secret="x" * 40,
        auth_cookie_secure=True,
        cors_allowed_origins="https://twiggy.example.com",
        llm_provider="openai_compat",
        llm_base_url="https://api.openai.com/v1",
        llm_api_key="sk-test-placeholder",
        llm_model="gpt-4o-mini",
    ).validate_production_safety()


def test_mcp_allowed_hosts_and_origins_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "genie.example.com,127.0.0.1:*")
    monkeypatch.setenv("MCP_ALLOWED_ORIGINS", "https://genie.example.com")
    get_settings.cache_clear()
    try:
        server, _asgi = create_mcp_server()
        assert server.settings.transport_security is not None
        assert "genie.example.com" in server.settings.transport_security.allowed_hosts
        assert "https://genie.example.com" in server.settings.transport_security.allowed_origins
    finally:
        get_settings.cache_clear()


def test_security_headers_cors_and_auth_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "test-only-jwt-secret-key-at-least-32-bytes-long")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RATE_LIMIT_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://allowed.example.com")
    get_settings.cache_clear()
    reset_rate_limits()
    try:
        with TestClient(create_app()) as client:
            # Security headers + CORS allowlist
            r_ok = client.get("/health", headers={"Origin": "https://allowed.example.com"})
            assert r_ok.status_code == 200
            assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
            assert r_ok.headers["X-Frame-Options"] == "DENY"
            assert r_ok.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
            assert r_ok.headers.get("access-control-allow-origin") == "https://allowed.example.com"

            r_bad_origin = client.get("/health", headers={"Origin": "https://evil.example.com"})
            assert "access-control-allow-origin" not in r_bad_origin.headers

            # Auth rate limit triggers on 3rd attempt with 429 + Retry-After
            payload = {"email": "nope@example.com", "password": "wrongpassword"}
            r1 = client.post("/api/v1/auth/login", json=payload)
            r2 = client.post("/api/v1/auth/login", json=payload)
            r3 = client.post("/api/v1/auth/login", json=payload)
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429
            assert r3.json()["error"]["code"] == "RATE_LIMITED"
            assert int(r3.headers["Retry-After"]) >= 1
    finally:
        reset_rate_limits()
        get_settings.cache_clear()


def test_spa_static_hosting_preserves_api_and_mcp_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "test-only-jwt-secret-key-at-least-32-bytes-long")
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
    try:
        dist_index = get_settings().resolve_frontend_dist() / "index.html"
        if not dist_index.is_file():
            pytest.skip("frontend/dist not built")
        with TestClient(create_app()) as client:
            r_root = client.get("/")
            assert r_root.status_code == 200
            assert "text/html" in r_root.headers["content-type"]
            assert "Twiggy Genie" in r_root.text

            r_api_404 = client.get("/api/v1/does-not-exist")
            assert r_api_404.status_code == 404
            assert r_api_404.json()["error"]["code"] == "NOT_FOUND"

            r_mcp = client.post("/mcp", json={})
            assert r_mcp.status_code == 401
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_httponly_cookie_auth_csrf_and_bearer_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from datetime import UTC, datetime, timedelta
    import jwt as pyjwt
    from tests.conftest import cleanup_users_by_id

    secret = "test-only-jwt-secret-key-at-least-32-bytes-long"
    monkeypatch.setenv("JWT_SECRET", secret)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://trusted.example.com")
    get_settings.cache_clear()
    reset_rate_limits()
    created_ids: list[uuid.UUID] = []
    try:
        email = f"cookie-audit-{uuid.uuid4().hex[:8]}@example.com"
        with TestClient(create_app()) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "email": email,
                    "password": "StrongPassword!123",
                    "full_name": "Cookie User",
                    "city": "Bengaluru",
                    "diet": "veg",
                    "allergens": [],
                },
            )
            assert reg.status_code == 201, reg.text
            data = reg.json()["data"]
            uid = uuid.UUID(data["user"]["id"])
            created_ids.append(uid)
            set_cookie = reg.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie
            assert "samesite=lax" in set_cookie
            assert "twiggy_access_token=" in set_cookie

            # Cookie-authenticated GET succeeds
            assert client.get("/api/v1/me").status_code == 200

            # Cookie-authenticated state-changing request WITHOUT Origin -> 403 CSRF
            r_no_origin = client.patch("/api/v1/me", json={"full_name": "No Origin"})
            assert r_no_origin.status_code == 403
            assert r_no_origin.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

            # Untrusted cross-origin -> 403 CSRF
            r_evil = client.patch(
                "/api/v1/me",
                json={"full_name": "Evil Origin"},
                headers={"Origin": "https://evil.example.com"},
            )
            assert r_evil.status_code == 403
            assert r_evil.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

            # Trusted Origin -> 200 OK
            r_ok = client.patch(
                "/api/v1/me",
                json={"full_name": "Trusted Update"},
                headers={"Origin": "https://trusted.example.com"},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["data"]["full_name"] == "Trusted Update"

            # Strict Bearer precedence: invalid Bearer MUST fail 401 even with valid cookie
            r_bad_bearer = client.get(
                "/api/v1/me",
                headers={"Authorization": "Bearer invalid-token"},
            )
            assert r_bad_bearer.status_code == 401

            # Expired cookie returns 401
            expired_tok = pyjwt.encode(
                {
                    "sub": str(uid),
                    "type": "access",
                    "iat": int((datetime.now(UTC) - timedelta(hours=2)).timestamp()),
                    "exp": int((datetime.now(UTC) - timedelta(hours=1)).timestamp()),
                },
                secret,
                algorithm="HS256",
            )
            with TestClient(create_app(), cookies={"twiggy_access_token": expired_tok}) as c_exp:
                assert c_exp.get("/api/v1/me").status_code == 401

            # Logout with trusted Origin clears cookie, re-login works
            r_out = client.post(
                "/api/v1/auth/logout",
                headers={"Origin": "https://trusted.example.com"},
            )
            assert r_out.status_code == 200
            assert client.get("/api/v1/me").status_code == 401

            r_in = client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "StrongPassword!123"},
            )
            assert r_in.status_code == 200
            assert client.get("/api/v1/me").status_code == 200

            # External Bearer client works on state-changing endpoint without Origin
            r_bearer_patch = client.patch(
                "/api/v1/me",
                json={"full_name": "Bearer Update"},
                headers={"Authorization": f"Bearer {r_in.json()['data']['access_token']}"},
            )
            assert r_bearer_patch.status_code == 200
            assert r_bearer_patch.json()["data"]["full_name"] == "Bearer Update"
    finally:
        cleanup_users_by_id(created_ids)
        reset_rate_limits()
        get_settings.cache_clear()
