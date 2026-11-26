"""Transports: live MCP (Streamable HTTP, in a private asyncio thread) and offline fixture replay."""
from __future__ import annotations
import asyncio, json, threading
from pathlib import Path
from .gateway import GatewayError, ToolResult


def to_result(dump: dict) -> ToolResult:
    text = "".join(c.get("text", "") for c in dump.get("content") or [] if c.get("type") == "text")
    data = dump.get("structured_content")
    if data is None and text and not dump.get("is_error"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    return ToolResult(is_error=bool(dump.get("is_error")), data=data, text=text, raw=dump)


class McpTransport:
    def __init__(self, url: str, api_key: str):
        self.url, self._headers = url, {"Authorization": f"Api-Key {api_key}"}
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._session = None
        self._stop: asyncio.Event | None = None
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        self._runner = asyncio.run_coroutine_threadsafe(self._run(), self._loop)
        if not self._ready.wait(60):
            raise GatewayError("MCP connect timed out")
        if self._start_error is not None:
            raise GatewayError(f"MCP connect failed: {type(self._start_error).__name__}: {self._start_error}")

    async def _run(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
        self._stop = asyncio.Event()
        try:
            async with create_mcp_http_client(headers=self._headers) as http, \
                    streamable_http_client(self.url, http_client=http) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    self._session = s
                    self._ready.set()
                    await self._stop.wait()
        except BaseException as e:  # noqa: BLE001
            self._start_error = e
            self._ready.set()

    def _submit(self, coro, timeout):
        fut = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self._loop)
        return fut.result(timeout + 5)

    def list_tools(self) -> dict:
        return self._submit(self._session.list_tools(), 30).model_dump(mode="json")

    def call_tool(self, name: str, args: dict, timeout: float) -> ToolResult:
        return to_result(self._submit(self._session.call_tool(name, args), timeout).model_dump(mode="json"))

    def close(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        try:
            self._runner.result(10)
        except Exception:  # noqa: BLE001
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)


class FixtureTransport:
    """Replays fixtures/. list_experiments returns the recorded page for the environment key in
    fixtures/meta.json and an empty page for any other key."""

    def __init__(self, fixtures: Path):
        self.dir = Path(fixtures)
        meta = self.dir / "meta.json"
        self.exp_env_key = json.loads(meta.read_text())["experiments_env_key"] if meta.exists() else None

    def _load(self, name: str) -> dict:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def list_tools(self) -> dict:
        return self._load("tools_list.json")

    def call_tool(self, name: str, args: dict, timeout: float) -> ToolResult:
        if name == "list_experiments":
            if args.get("environment_api_key") != self.exp_env_key:
                empty = {"count": 0, "next": None, "previous": None, "results": [], "status_counts": {}}
                return ToolResult(False, empty, json.dumps(empty), {})
            fname = "call_list_experiments.json"
        elif name == "list_project_environments":
            fname = "call_list_project_environments.json"
        else:
            fname = f"call_{name}_{args.get('experiment_id')}.json"
        if not (self.dir / fname).exists():
            return ToolResult(True, None, f"HTTP error 404: Not Found - no fixture {fname}", {})
        return to_result(self._load(fname))

    def close(self) -> None:
        pass
