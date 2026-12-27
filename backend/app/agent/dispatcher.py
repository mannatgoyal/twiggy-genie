"""Authenticated tool-dispatch boundary between the deterministic router and MCP.

Phase 5 will plug the real FastMCP `/mcp` Streamable HTTP client into `ToolExecutor`.
Every invocation enforces JWT authentication, strict tool allowlisting, and
validated Pydantic arguments before leaving the router layer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.agent.router import ALLOWED_MCP_TOOLS, RoutingDecision, ToolCallSpec, validate_tool_args
from app.errors import AppError
from app.security.tokens import decode_access_token


class ToolExecutor(ABC):
    """Protocol implemented by the authenticated MCP client bridge (Phase 5/6)."""

    @abstractmethod
    async def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        bearer_jwt: str,
    ) -> dict[str, Any]:
        """Execute a single authenticated MCP tool call and return its structured envelope."""


@dataclass(frozen=True)
class DispatchResult:
    """Structured trace of executing a RoutingDecision through a ToolExecutor."""

    decision: RoutingDecision
    tool_results: list[dict[str, Any]]
    ok: bool
    error_code: str | None = None
    error_message: str | None = None


def _verify_caller_jwt(bearer_jwt: str | None) -> str:
    """Ensure a valid, unexpired JWT is present before dispatching any tool."""
    if not bearer_jwt or not bearer_jwt.strip():
        raise AppError(
            code="AUTHENTICATION_REQUIRED",
            message="Authenticated Bearer JWT is required to invoke tools.",
            status_code=401,
        )
    cleaned = bearer_jwt.strip()
    # Validates signature, expiry, token type, and UUID subject (fail closed).
    decode_access_token(cleaned)
    return cleaned


async def dispatch_decision(
    decision: RoutingDecision,
    executor: ToolExecutor,
    *,
    bearer_jwt: str | None,
    on_tool_start: Callable[[int, str, dict[str, Any], bool], Awaitable[None]] | None = None,
    on_tool_result: Callable[[int, str, dict[str, Any], bool], Awaitable[None]] | None = None,
) -> DispatchResult:
    """Validate JWT and tool specs, then execute each planned tool call sequentially."""
    if not decision.tool_calls:
        return DispatchResult(decision=decision, tool_results=[], ok=True)

    token = _verify_caller_jwt(bearer_jwt)
    results: list[dict[str, Any]] = []

    for call_index, call in enumerate(decision.tool_calls):
        if call.tool_name not in ALLOWED_MCP_TOOLS:
            return DispatchResult(
                decision=decision,
                tool_results=results,
                ok=False,
                error_code="UNSUPPORTED_TOOL",
                error_message=f"Tool {call.tool_name!r} is not permitted.",
            )
        safe_args = _sanitize_and_validate_call(call)
        if on_tool_start is not None:
            await on_tool_start(call_index, call.tool_name, safe_args, call.read_only)
        try:
            env = await executor.execute_tool(
                call.tool_name,
                safe_args,
                bearer_jwt=token,
            )
        except Exception as exc:
            err_env: dict[str, Any] = {
                "ok": False,
                "error": {
                    "code": "TOOL_EXECUTION_ERROR",
                    "message": "Tool execution failed.",
                    "details": {},
                },
            }
            if on_tool_result is not None:
                await on_tool_result(call_index, call.tool_name, err_env, call.read_only)
            return DispatchResult(
                decision=decision,
                tool_results=results,
                ok=False,
                error_code="TOOL_EXECUTION_ERROR",
                error_message=str(exc),
            )
        if on_tool_result is not None:
            await on_tool_result(call_index, call.tool_name, env, call.read_only)
        results.append(
            {
                "tool_name": call.tool_name,
                "arguments": safe_args,
                "read_only": call.read_only,
                "response": env,
            }
        )
        if not env.get("ok", False):
            err = env.get("error") or {}
            return DispatchResult(
                decision=decision,
                tool_results=results,
                ok=False,
                error_code=str(err.get("code") or "TOOL_ERROR"),
                error_message=str(err.get("message") or "Tool execution failed."),
            )

    return DispatchResult(decision=decision, tool_results=results, ok=True)


def _sanitize_and_validate_call(call: ToolCallSpec) -> dict[str, Any]:
    """Re-validate arguments right before dispatch (never allow user_id smuggling)."""
    if "user_id" in call.arguments:
        raise AppError(
            code="FORBIDDEN_ARGUMENT",
            message="user_id must never be supplied in tool arguments.",
            status_code=400,
        )
    return validate_tool_args(call.tool_name, call.arguments)
