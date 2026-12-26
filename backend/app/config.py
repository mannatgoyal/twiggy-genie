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
    confirmation_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    high_value_threshold_inr: int = Field(default=2000, ge=1)

    def require_jwt_secret(self) -> str:
        """Return configured JWT signing secret or fail closed if missing."""
        secret = self.jwt_secret.strip()
        if not secret:
            raise RuntimeError("JWT_SECRET is not configured. Set a strong secret in .env.")
        return secret

    llm_provider: Literal["ollama", "openai_compat", "gemini"] = "ollama"
    llm_base_url: str = "http://127.0.0.1:11434"
    llm_api_key: str = ""
    llm_model: str = "qwen3:4b"
    llm_timeout_seconds: int = Field(default=15, ge=1, le=120)
    llm_max_tokens: int = Field(default=256, ge=32, le=2048)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    enable_llm_response_rephrase: bool = False
    mcp_internal_url: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
