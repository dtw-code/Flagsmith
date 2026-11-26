"""Non-state runtime objects (gateway, env api keys). Never stored in graph state."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path

from .gateway import Gateway


@dataclass
class Holder:
    """Mutable holder passed through LangGraph config['configurable']['holder']."""
    gateway: Gateway | None = None
    env_keys: dict[int, str] = field(default_factory=dict)   # environment id -> client api key
    env_names: dict[int, str] = field(default_factory=dict)


@dataclass
class RunConfig:
    """Passed via config['configurable']['run_config']; builds the gateway lazily in bootstrap_clients."""
    offline: bool
    fixtures_dir: Path
    out_dir: Path
    mcp_url: str | None = None
    api_key: str | None = None
    record: bool = False

    def make_transport(self):
        from .transport import FixtureTransport, McpTransport
        if self.offline:
            return FixtureTransport(self.fixtures_dir)
        return McpTransport(self.mcp_url, self.api_key)


def missing_env(names=("FLAGSMITH_MCP_URL", "FLAGSMITH_API_KEY")) -> list[str]:
    return [n for n in names if not os.environ.get(n)]
