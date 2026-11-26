"""Fake write backends for gateway tests. Real adapters arrive in B6 (flag store) and B8 (git, GitHub)."""
from __future__ import annotations

import copy
from typing import Any, Callable

from ..sources import ToolResult


class RecordingBackend:
    """Records every call; returns canned data. `fail` may raise or return an error result."""

    def __init__(self, responses: dict[str, Any] | None = None, fail: Callable[[str, dict], ToolResult | None] | None = None):
        self.responses = responses or {}
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, copy.deepcopy(args)))
        if self.fail:
            res = self.fail(tool, args)
            if res is not None:
                return res
        data = copy.deepcopy(self.responses.get(tool, {"ok": True}))
        return ToolResult(True, data, str(data))
