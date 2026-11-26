"""The single egress point. Every external call goes through here.

`core` is the gateway itself (allow-list, write tagging, token check, dry-run, kill switch,
action log, environment fail-closed), `redact` the one redactor, `toolpolicy` the read/write
gating, `mgmt_api` the allowed Management API routes. `mcp_client` (the live transport from
Mini-Graph 1) and `git`/`github` arrive at I3 and I9/I10.

Re-exported so `from .gateway import X` is unchanged by the I1 restructure.
"""
from .core import (  # noqa: F401
    MODES, RETRY_BACKOFF_SECONDS, WRITE_REGISTRY, ENV_ID_FIELDS, KEYED_ROUTES, PLACEHOLDER,
    GatewayError, Refused, NeedsReconcile, WriteResult, Gateway,
)
