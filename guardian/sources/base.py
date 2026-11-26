"""ResultsSource seam (plan section 5 / 2b slice section 4).

The graphs never know whether they read fixtures or the real MCP: they call gateway.read(tool, args) and the
gateway routes to a source object with `call(tool, args) -> ToolResult`. FixtureResultsSource serves the same
response envelopes as the real recorded calls (B0), including timelines driven by a clock.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..stats import parse_ts

ROOT = Path(__file__).resolve().parent.parent.parent

AUTH, NOT_FOUND, RATE_LIMITED, TIMEOUT, HTTP_ERROR = "AUTH", "NOT_FOUND", "RATE_LIMITED", "TIMEOUT", "HTTP_ERROR"
RETRYABLE = (RATE_LIMITED, TIMEOUT)

HTTP_RE = re.compile(r"HTTP error (\d{3})")
CODE_FOR_STATUS = {401: AUTH, 403: AUTH, 404: NOT_FOUND, 429: RATE_LIMITED, 408: TIMEOUT, 504: TIMEOUT}


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    text: str = ""
    code: str | None = None      # AUTH | NOT_FOUND | RATE_LIMITED | TIMEOUT | HTTP_ERROR


def map_error_text(text: str) -> str:
    """Tool errors are is_error:true text with 'HTTP error <code>' (B0 finding 12). 429 and timeouts are UNVERIFIED."""
    m = HTTP_RE.search(text or "")
    if m:
        return CODE_FOR_STATUS.get(int(m.group(1)), HTTP_ERROR)
    return TIMEOUT if "timed out" in (text or "").lower() else HTTP_ERROR


def err(status: int, reason: str, detail: str = "") -> ToolResult:
    text = f"HTTP error {status}: {reason} - {{'detail': '{detail}'}}"
    return ToolResult(False, None, text, map_error_text(text))
