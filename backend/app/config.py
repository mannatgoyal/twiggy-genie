"""Environment-based application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"


class Settings(BaseSettings):
    """Typed runtime settings loaded from environment variables and optional .env."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Twiggy Genie"
    app_env: Literal["development", "test", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)

    database_url: str = (
        "postgresql+psycopg://twiggy:twiggy_local_dev_password@127.0.0.1:5432/twiggy_genie"
    )
    db_connect_timeout_seconds: int = Field(default=3, ge=1, le=30)

    # Security & commerce configuration
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=1440, ge=1, le=10080)
    auth_cookie_name: str = "twiggy_access_token"
    auth_cookie_secure: bool = False
    auth_rate_limit_enabled: bool = True
    auth_rate_limit_max_attempts: int = Field(default=20, ge=1, le=1000)
    auth_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    confirmation_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    high_value_threshold_inr: int = Field(default=2000, ge=1)

    # Browser & MCP origin/host security
    cors_allowed_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:8000,http://127.0.0.1:8000"
    )
    mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*,[::1]:*,testserver"
    mcp_allowed_origins: str = "http://127.0.0.1:*,http://localhost:*"
    frontend_dist_dir: str = ""

    def require_jwt_secret(self) -> str:
        """Return configured JWT signing secret or fail closed if missing."""
        secret = self.jwt_secret.strip()
        if not secret:
            raise RuntimeError("JWT_SECRET is not configured. Set a strong secret in .env.")
        return secret

    def parse_cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    def parse_mcp_allowed_hosts(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    def parse_mcp_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()]

    def resolve_frontend_dist(self) -> Path:
        if self.frontend_dist_dir.strip():
            return Path(self.frontend_dist_dir.strip())
        return REPO_ROOT / "frontend" / "dist"

    def validate_production_safety(self) -> None:
        """Fail closed on unsafe production configuration."""
        if self.app_env != "production":
            return
        secret = self.require_jwt_secret()
        if len(secret) < 32:
            raise RuntimeError("JWT_SECRET must be at least 32 characters in production.")
        if not self.auth_cookie_secure:
            raise RuntimeError("AUTH_COOKIE_SECURE must be true in production.")
        if "*" in self.parse_cors_origins():
            raise RuntimeError("CORS_ALLOWED_ORIGINS cannot contain '*' in production.")
        if self.llm_provider == "ollama" and (
            "127.0.0.1" in self.llm_base_url or "localhost" in self.llm_base_url
        ):
            raise RuntimeError(
                "Production cannot rely on loopback Ollama (127.0.0.1/localhost). "
                "Configure a hosted LLM_PROVIDER=openai_compat or an explicit remote LLM_BASE_URL."
            )

    llm_provider: Literal["ollama", "openai_compat", "gemini"] = "ollama"
    llm_base_url: str = "http://127.0.0.1:11434"
    llm_api_key: str = ""
    llm_model: str = "qwen3:4b"
    llm_timeout_seconds: int = Field(default=15, ge=1, le=120)
    llm_max_tokens: int = Field(default=256, ge=32, le=2048)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_trust_env: bool = False
    enable_llm_response_rephrase: bool = False
    mcp_internal_url: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
