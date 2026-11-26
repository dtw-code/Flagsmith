"""Synchronous MCP client over Streamable HTTP, the transport recorded in B0/B1 (`Authorization: Api-Key <key>`).

One short session per call: simple and robust, at the cost of a little latency (fine for a handful of writes).
The API key is never logged or returned; error text is passed through the caller's redactor.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from ..sources import ToolResult, map_error_text


class McpClient:
    def __init__(self, url: str, api_key: str, *, timeout: float = 60.0):
        if not url or not api_key:
            raise ValueError("FLAGSMITH_MCP_URL and FLAGSMITH_API_KEY are required for the sandbox")
        self.url, self._key, self.timeout = url, api_key, timeout

    def call(self, tool: str, args: dict) -> ToolResult:
        try:
            return asyncio.run(asyncio.wait_for(self._call(tool, args), self.timeout))
        except asyncio.TimeoutError:
            return ToolResult(False, None, f"{tool} timed out", map_error_text("timed out"))
        except Exception as e:  # noqa: BLE001 - transport errors become a failed result, never a crash
            text = f"transport error: {type(e).__name__}"
            return ToolResult(False, None, text, "HTTP_ERROR")

    async def _call(self, tool: str, args: dict) -> ToolResult:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
        async with create_mcp_http_client(headers={"Authorization": f"Api-Key {self._key}"}) as http, \
                streamable_http_client(self.url, http_client=http) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in (res.content or []))
        if res.is_error:
            return ToolResult(False, None, text.replace(self._key, "***"), map_error_text(text))
        data: Any = res.structured_content
        if data is None:
            try:
                data = json.loads(text)
            except ValueError:
                data = {"text": text}
        return ToolResult(True, data, text.replace(self._key, "***"))
