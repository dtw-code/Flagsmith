"""Read-only MCP gateway: allow-list, timeout, retry, redaction, results cache, optional recording."""
from __future__ import annotations
import asyncio, json, re, time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# Tools this graph may use (names verified against tools/list in B0).
REQUIRED_TOOLS = {
    "list_project_environments", "list_experiments", "get_experiment",
    "get_experiment_exposures", "get_experiment_results",
}
WRITE_PREFIXES = ("create_", "update_", "publish_", "delete_", "add_", "remove_", "set_", "patch_")
CACHED_TOOLS = {"get_experiment_exposures", "get_experiment_results"}
CACHE_SECONDS = 300


class GatewayError(Exception):
    def __init__(self, message: str, status: int | None = None, tool: str | None = None):
        super().__init__(message)
        self.status, self.tool = status, tool


class NotAllowed(GatewayError):
    pass


@dataclass
class ToolResult:
    is_error: bool
    data: Any = None        # structured_content, else parsed text JSON
    text: str = ""
    raw: dict = field(default_factory=dict)  # full CallToolResult dump (for fixtures)


class Transport(Protocol):
    def list_tools(self) -> dict: ...
    def call_tool(self, name: str, args: dict, timeout: float) -> ToolResult: ...
    def close(self) -> None: ...


def is_write_style(name: str) -> bool:
    return name.startswith(WRITE_PREFIXES)


def build_allowed_tools(tools_list: dict) -> tuple[list[str], list[str]]:
    """Return (allowed, missing): required names that exist AND are read_only_hint true."""
    by_name = {t["name"]: t for t in tools_list.get("tools", [])}
    allowed, missing = [], []
    for name in sorted(REQUIRED_TOOLS):
        t = by_name.get(name)
        ann = (t or {}).get("annotations") or {}
        ro = ann.get("read_only_hint", ann.get("readOnlyHint"))
        if t is None or ro is not True or is_write_style(name):
            missing.append(name)
        else:
            allowed.append(name)
    return allowed, missing


def parse_status(text: str) -> int | None:
    m = re.search(r"HTTP error (\d{3})", text or "")
    return int(m.group(1)) if m else None


class Gateway:
    def __init__(self, transport: Transport, allowed_tools: list[str], secrets: list[str] | None = None,
                 timeout: float = 30.0, attempts: int = 3, backoff: float = 1.0,
                 record_dir: Path | None = None, sleep=time.sleep, clock=time.monotonic):
        bad = [t for t in allowed_tools if is_write_style(t)]
        if bad:
            raise ValueError(f"write-style tools cannot be allowed: {bad}")
        self.transport, self.allowed = transport, set(allowed_tools)
        self.secrets = [s for s in (secrets or []) if s]
        self.timeout, self.attempts, self.backoff = timeout, attempts, backoff
        self.record_dir, self._sleep, self._clock = record_dir, sleep, clock
        self._cache: dict[tuple, tuple[float, ToolResult]] = {}

    def redact(self, s: str) -> str:
        for k in self.secrets:
            s = s.replace(k, "***")
        return s

    def call(self, name: str, args: dict | None = None) -> ToolResult:
        args = args or {}
        if name not in self.allowed or is_write_style(name):
            raise NotAllowed(f"tool '{name}' is not on the read-only allow-list", tool=name)
        key = (name, json.dumps(args, sort_keys=True))
        if name in CACHED_TOOLS and key in self._cache:
            ts, res = self._cache[key]
            if self._clock() - ts < CACHE_SECONDS:
                return res
        last: GatewayError | None = None
        for attempt in range(1, self.attempts + 1):
            try:
                res = self.transport.call_tool(name, args, self.timeout)
            except (asyncio.TimeoutError, TimeoutError):
                last = GatewayError(f"{name}: timeout after {self.timeout}s", tool=name)
            except Exception as e:  # transport-level failure
                last = GatewayError(self.redact(f"{name}: {type(e).__name__}: {e}"), tool=name)
            else:
                if not res.is_error:
                    if name in CACHED_TOOLS:
                        self._cache[key] = (self._clock(), res)
                    self._record(name, args, res)
                    return res
                status = parse_status(res.text)
                err = GatewayError(self.redact(f"{name}: {res.text}"), status=status, tool=name)
                if status is not None and status < 500:
                    raise err            # 401/403/404/429: no retry
                last = err
            if attempt < self.attempts:
                self._sleep(self.backoff * 2 ** (attempt - 1))
        assert last is not None
        raise last

    def _record(self, name: str, args: dict, res: ToolResult) -> None:
        if not self.record_dir:
            return
        self.record_dir.mkdir(parents=True, exist_ok=True)
        suffix = f"_{args['experiment_id']}" if "experiment_id" in args else ""
        text = self.redact(json.dumps(res.raw, indent=2, default=str))
        (self.record_dir / f"call_{name}{suffix}.json").write_text(text, encoding="utf-8")

    def close(self) -> None:
        self.transport.close()
