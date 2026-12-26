"""Phase 0 tests for configuration, FastAPI /health, and PostgreSQL connectivity."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db import check_database_connection, dispose_engine
from app.main import create_app


@pytest.fixture(autouse=True)
def _reset_caches():
    """Keep tests isolated from cached settings or engine state."""
    dispose_engine()
    get_settings.cache_clear()
    yield
    dispose_engine()
    get_settings.cache_clear()


def test_settings_defaults_without_secrets():
    settings = Settings(_env_file=None)
    assert settings.app_name == "Twiggy Genie"
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.jwt_secret == ""
    assert settings.llm_api_key == ""
    assert settings.llm_provider == "ollama"
    assert settings.llm_model == "qwen3:4b"
    assert settings.confirmation_ttl_seconds == 300
    assert settings.high_value_threshold_inr == 2000


def test_health_endpoint_ok_when_db_reachable():
    client = TestClient(create_app())
    with patch("app.main.check_database_connection", return_value=(True, None)):
        response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert "environment" in payload


def test_health_endpoint_503_when_db_unreachable_without_leaking_credentials():
    client = TestClient(create_app())
    with patch(
        "app.main.check_database_connection",
        return_value=(False, "OperationalError"),
    ):
        response = client.get("/health")
    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["database"] == "unreachable"
    assert payload["error"] == "OperationalError"
    assert "password" not in response.text.lower()
    assert "postgresql" not in response.text.lower()


@pytest.mark.integration
def test_live_postgres_connectivity():
    ok, error_type = check_database_connection()
    assert ok, f"PostgreSQL unreachable ({error_type}). Start it with docker compose up -d."

    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["database"] == "ok"
