"""Wiring for the command line: policy, database, gateway and channel from the environment."""
from __future__ import annotations

import os
from pathlib import Path

from . import doctor
from .adapters.flagstore import FakeFlagStore, FakeProber
from .adapters import git as gitmod
from .adapters.git import GitBackend
from .adapters.github import FakeGithub, GhBackend, GithubError, RealGithub
from .channels.cli import CliChannel
from .coder import OpenRouterCoder, ScriptedCoder
from .gateway import Gateway
from .graphs.monitor import Runtime
from .policy import load
from .gateway.redact import Redactor
from .setup.broker import Broker, is_interactive
from .setup.config import load as load_config
from .setup.store import SecretStore
from .sources import FixtureClock, FixtureResultsSource
from .store import db

ROOT = Path(__file__).resolve().parent.parent
CLOCK_FILE = ".guardian/fixture_clock.json"
FAKE_STORE_FILE = ".guardian/fake_flagstore.json"
FAKE_GITHUB_FILE = ".guardian/fake_github.json"
FAKE_REMOTE = ".guardian/fake_remote.git"
DEMO_REPO = ".guardian/demo_repo"


class NotWired(Exception):
    pass


def build_runtime(*, max_cycles: int = 1, advance_clock: bool = False, channel=None) -> Runtime:
    policy = load(ROOT / "policy.yaml")
    cfg = load_config(root=ROOT)
    mode = os.environ.get("GUARDIAN_MODE", "dry_run")
    source_name = os.environ.get("RESULTS_SOURCE", policy.results_source)
    if source_name != "fixtures":
        raise NotWired("RESULTS_SOURCE=mcp is wired in B6 (sandbox); use RESULTS_SOURCE=fixtures")
    conn = db.open_db(os.environ.get("GUARDIAN_DB_PATH", ".guardian/guardian.db"))
    source = FixtureResultsSource(clock=FixtureClock(CLOCK_FILE))
    # The credential broker (plan section 7.2). Adapters get their secrets through it, so every
    # value handed out is registered with the redactor BY VALUE and a missing secret in a
    # non-interactive run fails closed with an audited skip instead of a blank string. It reads
    # os.environ first, so the scenario runner and a plain shell export behave exactly as before.
    redactor = Redactor()
    broker = Broker(store=SecretStore(path=ROOT / ".env"), redactor=redactor, conn=conn,
                    channel=channel, interactive=is_interactive())
    secrets = [broker.optional(k, "redaction") or "" for k in
               ("FLAGSMITH_API_KEY", "OPENROUTER_API_KEY", "APPROVAL_HMAC_SECRET", "GITHUB_TOKEN")]
    # fake flag store (slice section 2): the dummy experiments do not exist in Flagsmith, so writes land in a small model of
    # it that is persisted between commands. Live mode here means FAKE state only; the sandbox adapters come separately.
    store = FakeFlagStore(source.docs, path=os.environ.get("FAKE_STORE_PATH", FAKE_STORE_FILE))
    source.overlay = store
    worktree_root = os.environ.get("WORKTREE_ROOT", ".guardian/worktrees")
    github_mode = os.environ.get("GITHUB_MODE", "fake")
    if github_mode == "real":                                       # a real repository: needs GITHUB_REPO and a fine-grained GITHUB_TOKEN
        try:
            github = RealGithub(os.environ.get("GITHUB_REPO", ""),
                                broker.require("GITHUB_TOKEN", "push a branch and open a pull request"))
        except GithubError as e:
            raise NotWired(str(e)) from e
        remote_url = os.environ.get("GITHUB_REMOTE_URL", github.remote_url)
        github.remote_url = remote_url
        secrets += gitmod.secret_forms(broker.optional("GITHUB_TOKEN", "git credential forms"))
    elif github_mode == "fake":
        github = FakeGithub(os.environ.get("FAKE_GITHUB_PATH", FAKE_GITHUB_FILE), os.environ.get("FAKE_REMOTE_PATH", FAKE_REMOTE))
    else:
        raise NotWired(f"GITHUB_MODE must be fake or real, got {github_mode!r}")
    backends = {"mgmt": store.backend("mgmt"), "mcp": store.backend("mcp"),
                "git": GitBackend(worktree_root, github.remote_url,
                                  broker.optional("GITHUB_TOKEN", "git push") if github_mode == "real" else None),
                "gh": GhBackend(github)}
    prober: object = FakeProber(store)
    extra: dict = {}
    flag_backend = os.environ.get("FLAG_BACKEND", "fake")
    if flag_backend == "sandbox":
        # the experiment stays simulated (fake store); the FLAG is real: a throwaway guardian_demo_* flag in Development only
        from .gateway.mcp_client import McpTransport
        from .adapters.sandbox import EdgeProber, SandboxMap, SandboxMcpBackend, SandboxOverlay
        client = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url,
                           broker.require("FLAGSMITH_API_KEY", "read and write sandbox flags"))
        smap = SandboxMap.load(os.environ.get("SANDBOX_MAP_PATH", ".guardian/sandbox_map.json"))
        allowed = tuple(policy.allowed_environments)
        source.overlay = SandboxOverlay(store, client, smap, allowed)
        backends["mcp"] = SandboxMcpBackend(client, smap, allowed)
        from .adapters.sandbox import SandboxMgmtBackend
        backends["mgmt"] = SandboxMgmtBackend(store.backend("mgmt"), smap,
                                              broker.require("FLAGSMITH_API_KEY", "Management API calls"))
        prober = EdgeProber(smap, broker.require("FLAGSMITH_CLIENT_ENV_KEY", "the identity probe (P9)"))
        extra = {"shift_v2": True, "probe_attempts": 8, "probe_wait": 3.0}
    elif flag_backend != "fake":
        raise NotWired(f"FLAG_BACKEND must be fake or sandbox, got {flag_backend!r}")
    redactor.add(*[s for s in secrets if s], *source.env_keys)
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()}, results_source=source,
                 backends=backends, mode=mode, hmac_secret=broker.optional("APPROVAL_HMAC_SECRET", "mint approval tokens"),
                 redactor=redactor)
    return Runtime(policy=policy, conn=conn, gateway=gw, channel=channel or CliChannel(), source=source,
                   evidence_dir=Path(".guardian/evidence"), advance_clock=advance_clock, wait_between_cycles=False,
                   max_cycles=max_cycles, prober=prober, repo_path=os.environ.get("TARGET_REPO_PATH", DEMO_REPO),
                   worktree_root=worktree_root, github=github, coder=OpenRouterCoder() if os.environ.get("CODER") == "openrouter" else ScriptedCoder(), **extra)
