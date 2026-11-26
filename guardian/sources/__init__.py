"""Results sources. `base` holds the seam, `fixture` the fake adapter, `mcp` the live one (I3).

Re-exported here so that `from .sources import X` keeps working across the I1 restructure:
the 2b call sites are unchanged, which is how "no behaviour change" stays checkable.
"""
from .base import (  # noqa: F401
    AUTH, NOT_FOUND, RATE_LIMITED, TIMEOUT, HTTP_ERROR, RETRYABLE,
    HTTP_RE, CODE_FOR_STATUS, ROOT,
    ToolResult, map_error_text, err,
)
from .fixture import FixtureClock, FixtureResultsSource  # noqa: F401
