"""Wiring for the command line: policy, database, gateway and channel from the environment."""
from __future__ import annotations

import os
from dataclasses import replace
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
from .setup.broker import Broker, MissingSecret, is_interactive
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


def github_mode_for(cfg) -> str:
    """fake | real, from `guardian.yaml` unless the environment overrides it for one run.

    It used to be read from GITHUB_MODE alone, defaulting to "fake". Setup never set that variable,
    so an install with a verified token and repository still opened `fake://` pull requests while
    every banner named the real repository - there was nothing anywhere saying which GitHub was
    meant. The config now answers, and the variable remains the one-off override it always was.
    """
    return os.environ.get("GITHUB_MODE") or getattr(getattr(cfg, "github", None), "mode", "") or "fake"


def build_runtime(*, max_cycles: int = 1, advance_clock: bool = False, channel=None) -> Runtime:
    policy = load(ROOT / "policy.yaml")
    cfg = load_config(root=ROOT)
    mode = os.environ.get("GUARDIAN_MODE", "dry_run")
    source_name = os.environ.get("RESULTS_SOURCE", policy.results_source)
    if source_name == "mcp":
        return _build_live_runtime(policy, cfg, mode, max_cycles=max_cycles, channel=channel)
    if source_name != "fixtures":
        raise NotWired(f"RESULTS_SOURCE must be fixtures or mcp, got {source_name!r}")
    conn = db.open_db(db_path())
    source = FixtureResultsSource(clock=FixtureClock(CLOCK_FILE))
    policy = replace(policy, allowed_environments=source.monitored_environments(policy))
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
    github_mode = github_mode_for(cfg)
    if github_mode == "real":                                       # a real repository: needs GITHUB_REPO and a fine-grained GITHUB_TOKEN
        try:
            # `broker.require` is an argument here, so a missing token used to escape as MissingSecret before
            # RealGithub could check anything, and the CLI showed a traceback instead of the actionable message.
            # The test for this only ever passed on a machine that happened to have a token (`D-I9-07`).
            github = RealGithub(os.environ.get("GITHUB_REPO") or cfg.github.repo,
                                broker.require("GITHUB_TOKEN", "push a branch and open a pull request"),
                                base_branch=cfg.github.default_branch)
        except (GithubError, MissingSecret) as e:
            raise NotWired(str(e)) from e
        remote_url = os.environ.get("GITHUB_REMOTE_URL", github.remote_url)
        github.remote_url = remote_url
        secrets += gitmod.secret_forms(broker.optional("GITHUB_TOKEN", "git credential forms"))
    elif github_mode == "fake":
        github = FakeGithub(os.environ.get("FAKE_GITHUB_PATH", FAKE_GITHUB_FILE), os.environ.get("FAKE_REMOTE_PATH", FAKE_REMOTE),
                        base_branch=cfg.github.default_branch)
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
                   worktree_root=worktree_root, github=github, coder=OpenRouterCoder() if os.environ.get("CODER") == "openrouter" else ScriptedCoder(),
                   notices=build_notices(cfg, broker), **extra)



LIVE_DB = ".guardian/live.db"
REPLAY_DB = ".guardian/replay.db"
REPLAY_DIR = "fixtures/replay_661"


def db_path() -> str:
    """One answer for every command: the fixture world, live reads, or a replay each keep their own database."""
    if os.environ.get("GUARDIAN_DB_PATH"):
        return os.environ["GUARDIAN_DB_PATH"]
    if os.environ.get("RESULTS_SOURCE") == "mcp":
        return REPLAY_DB if os.environ.get("GUARDIAN_REPLAY_DIR") else LIVE_DB
    return ".guardian/guardian.db"


def build_notices(cfg, broker):
    """The Slack notifier, or a disabled one that says why. Never raises, so a half-configured channel
    cannot stop `guardian run` from starting.

    Taking the token through the broker is what keeps it out of everything else: `broker.optional`
    registers the value with the redactor, so the token is masked in audit payloads, logs and notice
    text without this file doing anything about it.
    """
    from .notify import setup as notify_setup
    return notify_setup.build(cfg, broker)


def build_coder(cfg, broker, *, channel=None):
    """The real coder when `guardian setup --only llm` configured one and consent was given, else the scripted one.

    `CODER=openrouter` stays an explicit override. The model id comes from `guardian.yaml` (the coder itself only ever
    read `LLM_MODEL_CODER`, so what setup wrote was being ignored) and the key from the broker, never from a plan.
    """
    forced = os.environ.get("CODER") == "openrouter"
    configured = bool(cfg.llm.enabled and cfg.llm.coder_model)
    if not (forced or configured):
        return ScriptedCoder()
    key = broker.optional("OPENROUTER_API_KEY", "write cleanup edits")
    if not key:
        return ScriptedCoder()
    return OpenRouterCoder(model=os.environ.get("LLM_MODEL_CODER") or cfg.llm.coder_model, api_key=key,
                           consent=True if forced and os.environ.get("ALLOW_SOURCE_TO_LLM") == "1" else cfg.llm.llm_for_code)


def _replay_now(directory: str) -> str:
    """Just after the recorded results' as_of, so the staleness gate (D-I5-04) judges the recording as fresh."""
    import json
    from datetime import datetime, timedelta
    f = next(Path(directory).glob("call_get_experiment_results_*.json"))
    as_of = json.loads(f.read_text(encoding="utf-8"))["structured_content"]["results"]["as_of"]
    return (datetime.fromisoformat(as_of.replace("Z", "+00:00")) + timedelta(minutes=1)).isoformat()


def _build_live_runtime(policy, cfg, mode: str, *, max_cycles: int, channel=None) -> Runtime:
    """The graphs on live Flagsmith data (plan I6 read-only, I8 writes).

    In `dry_run` the gateway gets no write backend at all, so there is nothing a write could reach. In `live` it gets
    the real Management API and MCP write backends plus the identity probe (I8) - still behind the approval token,
    the plan hash, the environment allow-list and the typed phrase. The database is its own file so live records
    never mix with the fixture world's dummy experiment ids.

    A replay source may never drive live writes: the recording's pinned clock exists to get past the staleness gate,
    and faking freshness for an irreversible call is exactly what must not happen (`D-I8-03`).
    """
    from .gateway.mcp_client import McpTransport, TransportError
    from .refresh import recompute_port
    from .sources.mcp import McpResultsSource

    if mode not in ("dry_run", "live"):
        raise NotWired(f"GUARDIAN_MODE must be dry_run or live, got {mode!r}")
    if mode == "live" and os.environ.get("GUARDIAN_REPLAY_DIR"):
        raise NotWired("a replay may not drive live writes: its clock is pinned, so the staleness gate would be "
                       "bypassed on an irreversible call. Use --live with fresh evidence.")
    conn = db.open_db(db_path())
    redactor = Redactor()
    broker = Broker(store=SecretStore(path=ROOT / ".env"), redactor=redactor, conn=conn,
                    channel=channel, interactive=is_interactive())
    project = int(os.environ.get("GUARDIAN_PROJECT_ID", 0) or 0) or cfg.flagsmith.project_id
    replay = os.environ.get("GUARDIAN_REPLAY_DIR")
    if replay:                                   # recorded real payloads: no network, no Flagsmith key needed
        from .gateway.mcp_client import FixtureTransport
        source = McpResultsSource(transport=FixtureTransport(replay), project_id=project, fixed_now=_replay_now(replay))
    else:
        key = broker.require("FLAGSMITH_API_KEY", "read experiments for the live monitor")
        try:
            transport = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url, key, redact=redactor.text)
        except TransportError as e:
            raise NotWired(f"could not reach the MCP server: {e}") from e
        source = McpResultsSource(transport=transport, project_id=project)
    secrets = [broker.optional(k, "redaction") or "" for k in ("OPENROUTER_API_KEY", "APPROVAL_HMAC_SECRET", "GITHUB_TOKEN")]
    redactor.add(*[x for x in secrets if x])
    backends: dict = {}
    extra: dict = {}
    prober = None
    env_keys: dict[str, int] = {}
    if mode == "live":
        from .adapters.live import LiveProber, LiveWriteRefused, McpWriteBackend, MgmtBackend
        allowed = tuple(policy.allowed_environments)
        production = tuple(policy.production_environments)
        # Every environment key up front: a live apply resumed in a fresh process (status SHIFTING or PARTIAL) skips
        # discovery, and the gateway injects the key by environment id, so an empty registry would refuse the retry.
        for e in source.environments():
            if e.api_key:
                env_keys[e.api_key] = e.id
        redactor.add(*[e.api_key for e in source.environments() if e.api_key])
        try:
            backends = {
                "mgmt": MgmtBackend(cfg.flagsmith.api_url, broker.require("FLAGSMITH_API_KEY", "end the experiment and shift traffic"),
                                    allowed_envs=allowed, production_envs=production),
                "mcp": McpWriteBackend(source.transport, allowed_envs=allowed, production_envs=production),
            }

            def _experiment_of(row: dict) -> dict:
                key = next((k for k, v in env_keys.items() if v == row["environment_id"]), None)
                if key is None:
                    raise LiveWriteRefused(f"no environment key known for environment {row['environment_id']}")
                res = source.call("get_experiment", {"environment_api_key": key, "experiment_id": row["experiment_id"]})
                if not res.ok:
                    raise LiveWriteRefused(f"could not read experiment {row['experiment_id']}: {res.text[:200]}")
                return res.data

            prober = LiveProber(broker.require("FLAGSMITH_CLIENT_ENV_KEY", "the identity probe (P9)"), _experiment_of)
        except LiveWriteRefused as e:
            raise NotWired(str(e)) from e
        # A real server takes a moment to show an irreversible call; trust only read-back, but give it time (I8).
        extra = {"probe_attempts": 8, "probe_wait": 3.0, "readback_attempts": 6, "readback_wait": 5.0}
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()}, results_source=source,
                 backends=backends, mode=mode, hmac_secret=broker.optional("APPROVAL_HMAC_SECRET", "mint approval tokens"),
                 redactor=redactor, env_keys=env_keys)
    # Cleanup wiring (I9): the live target repository, a worktree root of its own, and the coder. GitHub stays fake
    # unless GITHUB_MODE=real, and nothing can push anyway without an A3 approval token.
    repo = os.environ.get("TARGET_REPO_PATH") or cfg.target_repo_path or None
    github = FakeGithub(os.environ.get("FAKE_GITHUB_PATH", FAKE_GITHUB_FILE), os.environ.get("FAKE_REMOTE_PATH", FAKE_REMOTE),
                        base_branch=cfg.github.default_branch)
    if github_mode_for(cfg) == "real":
        try:
            github = RealGithub(os.environ.get("GITHUB_REPO") or cfg.github.repo,
                                broker.require("GITHUB_TOKEN", "push a branch and open a pull request"),
                                base_branch=cfg.github.default_branch)
        except GithubError as e:
            raise NotWired(str(e)) from e
    # The pre-cycle recompute (allowed in dry_run too: it changes nothing that is served, `refresh.py`).
    # A replay has no network and a pinned clock, so there is nothing to ask and nothing to ask it of.
    recompute = None
    if not replay and policy.refresh_before_cycle:
        recompute = recompute_port(api_base=cfg.flagsmith.api_url,
                                   api_key=broker.require("FLAGSMITH_API_KEY", "ask for a results recompute"),
                                   policy=policy, source=source, conn=conn, kill_switch=gw.kill_switch)
    worktree_root = os.environ.get("WORKTREE_ROOT", ".guardian/live_worktrees")
    if mode == "live":                      # dry_run keeps its I8 guarantee: no write backend of any kind exists
        gw.backends.setdefault("git", GitBackend(worktree_root, github.remote_url,
                                                 broker.optional("GITHUB_TOKEN", "git push")
                                                 if github_mode_for(cfg) == "real" else None))
        gw.backends.setdefault("gh", GhBackend(github))
    return Runtime(policy=policy, conn=conn, gateway=gw, channel=channel or CliChannel(), source=source,
                   evidence_dir=Path(".guardian/evidence"), advance_clock=False, wait_between_cycles=True,
                   max_cycles=max_cycles, prober=prober, repo_path=repo, worktree_root=worktree_root,
                   cleanup_dir=os.environ.get("CLEANUP_DIR", ".guardian/live_cleanup"),
                   github=github, coder=build_coder(cfg, broker, channel=channel),
                   notices=build_notices(cfg, broker), recompute=recompute, **extra)
