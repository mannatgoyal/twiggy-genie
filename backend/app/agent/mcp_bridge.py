"""Authenticated MCP client bridge connecting the orchestrator to `/mcp`.

Never imports database models or Phase 2 domain services directly — every tool
call travels over Streamable HTTP to the real FastMCP server using the caller's
Bearer JWT, guaranteeing full MCP parity.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.agent.dispatcher import ToolExecutor


class HTTPMCPBridge(ToolExecutor):
    """Streamable HTTP MCP client implementing the Phase 4 `ToolExecutor` boundary."""

    def __init__(self, mcp_url: str, *, timeout_seconds: float = 15.0) -> None:
        self.mcp_url = mcp_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        bearer_jwt: str,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {bearer_jwt}"}
        async with httpx.AsyncClient(
            headers=headers,
            trust_env=False,
            timeout=httpx.Timeout(self.timeout_seconds),
        ) as http_client:
            async with streamable_http_client(
                self.mcp_url,
                http_client=http_client,
            ) as (read_stream, write_stream, _get_session_id):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(tool_name, arguments)

        if not result.content:
            return {
                "ok": False,
                "error": {
                    "code": "MCP_EMPTY_RESPONSE",
                    "message": f"MCP tool '{tool_name}' returned no content.",
                    "details": {},
                },
            }

        raw_text = getattr(result.content[0], "text", None)
        if not isinstance(raw_text, str):
            return {
                "ok": False,
                "error": {
                    "code": "MCP_BAD_RESPONSE",
                    "message": f"MCP tool '{tool_name}' returned non-text content.",
                    "details": {},
                },
            }

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            return {
                "ok": False,
                "error": {
                    "code": "MCP_BAD_RESPONSE",
                    "message": f"MCP tool '{tool_name}' returned invalid JSON.",
                    "details": {},
                },
            }

        if not isinstance(parsed, dict):
            return {
                "ok": False,
                "error": {
                    "code": "MCP_BAD_RESPONSE",
                    "message": f"MCP tool '{tool_name}' returned non-object envelope.",
                    "details": {},
                },
            }
        return parsed
