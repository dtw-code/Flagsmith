"""The live MCP transport: Streamable HTTP, the one proved against the real server (B0/B1).

Imported from Mini-Graph 1 (`transport.py` at `cc80666`) and adapted, not merely moved:

* Mini-Graph 1's `ToolResult` is `(is_error, data, text, raw)`; this package's is
  `(ok, data, text, code)` with a mapped error code. `_to_result` converts, so the gateway and
  the sources see one shape (`D-I3-01`).
* One long-lived session on a private asyncio thread, rather than Phase 2b's session-per-call.
  That is the arrangement Mini-Graph 1 ran live, and it avoids paying the handshake on every read
  of a monitor cycle.
* The key arrives from the credential broker and is never logged: error text is scrubbed here as
  well, since a transport error can echo the request headers.

`FixtureTransport` replays the recorded payloads so the read path has offline tests.
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

from ..sources.base import ToolResult, map_error_text

ROOT = Path(__file__).resolve().parent.parent.parent
CONNECT_TIMEOUT = 60.0
LIST_TOOLS_TIMEOUT = 30.0


class TransportError(Exception):
    """The session could not be established. Callers turn this into a failed read, never a crash."""


def describe_exception(exc: BaseException, redact: Any = None, limit: int = 300) -> str:
    """`Type: message`, flattening an ExceptionGroup down to the leaves that say what went wrong.

    `type(e).__name__` on its own produced "MCP connect failed: ExceptionGroup" and
    "transport error: MCPError" - the name of the wrapper and nothing else. anyio raises an
    ExceptionGroup for every connect failure, so a bad key, a DNS failure, a TLS error and a refused
    connection were one indistinguishable string, in the two places a person goes to find out why
    Flagsmith is unreachable (`guardian setup` and the runner's error banner).

    Scrubbed through the same redactor the rest of this module uses: a transport error can echo the
    request headers, which is why the class name was all that was kept in the first place.
    """
    parts: list[str] = []
    stack: list[BaseException] = [exc]
    while stack and len(parts) < 6:
        e = stack.pop(0)
        subs = getattr(e, "exceptions", None)                  # ExceptionGroup: the wrapper says nothing
        if subs:
            stack.extend(subs)
            continue
        msg = str(e).strip()
        parts.append(f"{type(e).__name__}: {msg}" if msg else type(e).__name__)
    text = "; ".join(dict.fromkeys(parts)) or type(exc).__name__
    return (redact(text) if redact is not None else text)[:limit]


def _to_result(dump: dict, redact: Any = None) -> ToolResult:
    """One MCP `CallToolResult` dump -> this package's ToolResult.

    B0 finding: a tool error is `is_error: true` with text like `HTTP error 404: Not Found`, so
    the code is derived from that text by the same mapper the fixture source uses.
    """
    text = "".join(c.get("text", "") for c in (dump.get("content") or []) if c.get("type") == "text")
    if redact is not None:
        text = redact(text)
    data = dump.get("structured_content")
    if data is None and text and not dump.get("is_error"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if dump.get("is_error"):
        return ToolResult(False, None, text, map_error_text(text))
    return ToolResult(True, data, text, None)


class McpTransport:
    """A live session on its own event loop thread. `close()` must be called (the CLI does)."""

    def __init__(self, url: str, api_key: str, *, redact: Any = None):
        if not url or not api_key:
            raise TransportError("both an MCP URL and a Flagsmith API key are required")
        self.url = url
        self._headers = {"Authorization": f"Api-Key {api_key}"}
        self._redact = redact
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._session = None
        self._stop: asyncio.Event | None = None
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="mcp-transport").start()
        self._runner = asyncio.run_coroutine_threadsafe(self._run(), self._loop)
        if not self._ready.wait(CONNECT_TIMEOUT):
            raise TransportError(f"MCP connect timed out after {CONNECT_TIMEOUT:.0f}s")
        if self._start_error is not None:
            raise TransportError(f"MCP connect failed: {describe_exception(self._start_error, self._redact)}")

    async def _run(self) -> None:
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
        except BaseException as e:            # noqa: BLE001 - reported through _start_error
            self._start_error = e
            self._ready.set()

    def _submit(self, coro, timeout: float):
        fut = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self._loop)
        return fut.result(timeout + 5)

    def list_tools(self) -> dict:
        return self._submit(self._session.list_tools(), LIST_TOOLS_TIMEOUT).model_dump(mode="json")

    def call(self, tool: str, args: dict, timeout: float = 30.0) -> ToolResult:
        """Never raises for a tool-level failure: it comes back as `ok=False` with a code."""
        try:
            dump = self._submit(self._session.call_tool(tool, args), timeout).model_dump(mode="json")
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(False, None, f"{tool} timed out after {timeout:.0f}s", map_error_text("timed out"))
        except Exception as e:                # noqa: BLE001 - transport failure, not a crash
            return ToolResult(False, None, f"transport error: {describe_exception(e, self._redact)}",
                              map_error_text(""))
        return _to_result(dump, self._redact)

    # the sources call `call(tool, args)`; keep the 2b name too so either works
    call_tool = call

    def close(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        try:
            self._runner.result(10)
        except Exception:                     # noqa: BLE001
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)


class FixtureTransport:
    """Replays the recorded payloads in `fixtures/real/`, so the live read path has offline tests.

    `list_experiments` returns the recorded page only for the environment key in `meta.json`, and
    an empty page for any other key - which is what makes "one environment has experiments, the
    other does not" testable without a network.
    """

    def __init__(self, fixtures: Path | str | None = None):
        self.dir = Path(fixtures or ROOT / "fixtures" / "real")
        meta = self.dir / "meta.json"
        self.exp_env_key = (json.loads(meta.read_text(encoding="utf-8"))["experiments_env_key"]
                            if meta.exists() else None)
        self.calls: list[tuple[str, dict]] = []

    def _load(self, name: str) -> dict:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def list_tools(self) -> dict:
        return self._load("tools_list.json")

    def call(self, tool: str, args: dict, timeout: float = 30.0) -> ToolResult:
        self.calls.append((tool, dict(args)))
        if tool == "list_experiments":
            if args.get("environment_api_key") != self.exp_env_key:
                empty = {"count": 0, "next": None, "previous": None, "results": [], "status_counts": {}}
                return ToolResult(True, empty, json.dumps(empty), None)
            name = "call_list_experiments.json"
        elif tool == "list_project_environments":
            name = "call_list_project_environments.json"
        elif tool == "list_organizations":
            name = "call_list_organizations.json"
        elif tool == "list_projects_in_organization":
            name = "call_list_projects.json"
        else:
            name = f"call_{tool}_{args.get('experiment_id')}.json"
        if not (self.dir / name).exists():
            text = f"HTTP error 404: Not Found - no fixture {name}"
            return ToolResult(False, None, text, map_error_text(text))
        return _to_result(self._load(name))

    call_tool = call

    def close(self) -> None:
        pass
