"""Swappable LLM provider abstraction with Ollama (qwen3:4b) and cloud-ready adapter."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.config import Settings, get_settings


class LLMProviderError(RuntimeError):
    """Normalized provider failure that never leaks API keys or credentials."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class LLMProvider(ABC):
    """Narrow interface isolating model transport from validation and routing."""

    last_usage: dict[str, int] | None = None

    @abstractmethod
    async def generate_json(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any],
        max_tokens: int,
        temperature: float = 0.0,
    ) -> str:
        """Return raw JSON string produced by the configured model."""

    async def aclose(self) -> None:
        """Release underlying HTTP resources."""


class OllamaProvider(LLMProvider):
    """Local Ollama adapter configured for fast schema-constrained JSON output."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: int = 15,
        disable_thinking: bool = True,
        trust_env: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.disable_thinking = disable_thinking
        self._owns_client = client is None
        # Default trust_env=False so loopback Ollama (127.0.0.1/localhost) is
        # never intercepted by system HTTP(S)_PROXY variables.
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout_seconds)),
            trust_env=trust_env,
        )

    async def generate_json(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any],
        max_tokens: int,
        temperature: float = 0.0,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": json_schema,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if self.disable_thinking:
            payload["think"] = False

        try:
            response = await self._client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise LLMProviderError(
                "LLM_TIMEOUT",
                "Local Ollama request timed out.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                "LLM_UNAVAILABLE",
                "Could not connect to local Ollama server.",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            raise LLMProviderError(
                "LLM_HTTP_ERROR",
                f"Ollama returned HTTP {response.status_code}.",
                retryable=response.status_code >= 500,
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMProviderError(
                "LLM_BAD_RESPONSE",
                "Ollama returned non-JSON HTTP response.",
            ) from exc

        message = body.get("message") if isinstance(body, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMProviderError(
                "LLM_BAD_RESPONSE",
                "Ollama response did not include message.content string.",
            )
        p_tok = body.get("prompt_eval_count")
        c_tok = body.get("eval_count")
        if isinstance(p_tok, int) and not isinstance(p_tok, bool) and isinstance(c_tok, int) and not isinstance(c_tok, bool):
            self.last_usage = {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
            }
        else:
            self.last_usage = None
        return content

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class OpenAICompatProvider(LLMProvider):
    """Cloud-ready adapter for OpenAI-compatible structured-JSON chat endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: int = 15,
        trust_env: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key.strip():
            raise LLMProviderError(
                "LLM_CONFIG_ERROR",
                "LLM_API_KEY is required when LLM_PROVIDER=openai_compat.",
            )
        cleaned_base = base_url.rstrip("/")
        self.endpoint = (
            f"{cleaned_base}/chat/completions"
            if cleaned_base.endswith("/v1")
            else f"{cleaned_base}/v1/chat/completions"
        )
        self._api_key = api_key.strip()
        self.model = model
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout_seconds)),
            trust_env=trust_env,
        )

    async def generate_json(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any],
        max_tokens: int,
        temperature: float = 0.0,
    ) -> str:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "intent_extraction",
                    "schema": json_schema,
                    "strict": False,
                },
            },
        }
        try:
            response = await self._client.post(self.endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMProviderError(
                "LLM_TIMEOUT",
                "LLM provider request timed out.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                "LLM_UNAVAILABLE",
                "Could not reach configured LLM provider.",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            raise LLMProviderError(
                "LLM_HTTP_ERROR",
                f"LLM provider returned HTTP {response.status_code}.",
                retryable=response.status_code >= 500 or response.status_code == 429,
            )

        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(
                "LLM_BAD_RESPONSE",
                "LLM provider response did not contain choices[0].message.content.",
            ) from exc

        if not isinstance(content, str):
            raise LLMProviderError(
                "LLM_BAD_RESPONSE",
                "LLM provider message content was not a string.",
            )
        usage = body.get("usage") if isinstance(body, dict) else None
        p_tok = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        c_tok = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if isinstance(p_tok, int) and not isinstance(p_tok, bool) and isinstance(c_tok, int) and not isinstance(c_tok, bool):
            self.last_usage = {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
            }
        else:
            self.last_usage = None
        return content

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def build_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Instantiate the configured LLMProvider from Settings."""
    cfg = settings or get_settings()
    if cfg.llm_provider == "ollama":
        return OllamaProvider(
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            trust_env=cfg.llm_trust_env,
        )
    if cfg.llm_provider == "openai_compat":
        return OpenAICompatProvider(
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
            model=cfg.llm_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            trust_env=cfg.llm_trust_env,
        )
    raise LLMProviderError(
        "LLM_PROVIDER_NOT_IMPLEMENTED",
        f"LLM provider {cfg.llm_provider!r} is not implemented yet. Use 'ollama' or 'openai_compat'.",
    )
