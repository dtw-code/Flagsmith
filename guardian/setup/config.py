"""`guardian.yaml`: everything that is NOT a secret (plan section 6).

Secrets live only in `.env` or the OS keyring and are reached through `setup.broker`; this file
holds the profile, URLs, ids, the target repo, model ids and adapter overrides. It is committed.

Two rules shape the design:

* **The `demo` profile must reproduce Phase 2b exactly**, or the S1-S14 regression lock changes
  meaning. So `demo` defaults are the hard-coded values 2b used (project 55611, Development
  119158) and `load()` works with **no `guardian.yaml` present at all`.
* **Environment variables still win.** 2b reads `os.environ` everywhere, and the scenario runner
  clears the environment and forces the fake adapters (D-2B-53). Config is a *default provider*,
  never an override, so nothing that passes today starts failing.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

CONFIG_VERSION = 1
PROFILES = ("demo", "sandbox", "live")

# Phase 2b's hard-coded values, which the `demo` profile keeps (INTEGRATION_MAP section 5).
DEMO_PROJECT_ID = 55611
DEMO_SANDBOX_ENV = {"id": 119158, "name": "Development"}
PRODUCTION_ENV_ID = 119157
DEMO_FLAG_PREFIX = "guardian_demo_"

# A name matching any of these is treated as production and is never writable unless the person
# typed `PROD <env name>` at setup (plan section 6). Matched case-insensitively as a substring.
PROD_NAME_MARKERS = ("prod", "production", "live", "release")

# The notice kinds `slack.notify` may name. Spelled out here rather than imported from
# `guardian.notify`, so reading a config file does not drag in the store; a unit test asserts the two
# lists are the same, which is what stops them drifting.
NOTICE_KINDS = ("ask", "alert", "reminder", "info")

# profile -> adapter choices (plan section 5 adapter table). A single key may be overridden.
PROFILE_ADAPTERS: dict[str, dict[str, str]] = {
    "demo":    {"results": "fixtures", "flags": "fake",    "github": "fake", "coder": "scripted", "channel": "cli"},
    "sandbox": {"results": "mcp",      "flags": "sandbox", "github": "fake", "coder": "scripted", "channel": "cli"},
    "live":    {"results": "mcp",      "flags": "sandbox", "github": "real", "coder": "scripted", "channel": "cli"},
}


class ConfigError(Exception):
    pass


def _strict(cls, data: dict, where: str):
    """Refuse unknown keys, the way policy.py does: a typo must fail loudly, not silently."""
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}; known: {sorted(known)}")
    return cls(**data)


@dataclass
class EnvRef:
    id: int | None = None
    name: str = ""

    @property
    def looks_production(self) -> bool:
        return is_production_name(self.name) or self.id == PRODUCTION_ENV_ID


@dataclass
class Flagsmith:
    mcp_url: str = "https://mcp.flagsmith.com"
    api_url: str = ""                       # Management API base; fallbacks only (B1)
    organisation_id: int | None = None
    project_id: int | None = None
    sandbox_environment: EnvRef = field(default_factory=EnvRef)
    target_environments: list[EnvRef] = field(default_factory=list)


@dataclass
class Github:
    repo: str = ""                          # owner/name
    default_branch: str = ""                # read from the API, never typed
    auth: str = "token"                     # gh | token. `gh` is absent on this machine (V10)
    # fake | real. Whether a push and a pull request reach GitHub or the local stand-in.
    # It lived only in the GITHUB_MODE environment variable, defaulting to "fake", and setup never
    # set it - so an install that had given a repo, a verified token and a default branch still
    # opened `fake://` pull requests, with nothing on screen to say which GitHub it meant. Setup now
    # records what it verified; the environment variable still overrides, for a one-off run.
    mode: str = "fake"


@dataclass
class Llm:
    enabled: bool = False
    narrator_model: str = ""
    coder_model: str = ""
    llm_for_code: bool = False              # consent: may real source go to the provider


@dataclass
class Slack:
    """One-way notices (K1). There is no inbound route, so none of this can approve anything.

    `notify` is which kinds go out, and the default is the set a person needs to do their job: an ask
    is the whole point, an alert is something they must know about, a reminder is because nothing is
    ever auto-approved and a forgotten gate just sits there. `info` is off, because "PR raised" and
    "flag deleted" are pleasant and not actionable, and a channel nobody reads is worse than no channel.
    """
    enabled: bool = False
    channel: str = ""                       # the channel id, not the name: a renamed channel must not redirect notices
    notify: list[str] = field(default_factory=lambda: ["ask", "alert", "reminder"])
    remind_after_minutes: int = 240


@dataclass
class Config:
    config_version: int = CONFIG_VERSION
    profile: str = "demo"
    flagsmith: Flagsmith = field(default_factory=Flagsmith)
    github: Github = field(default_factory=Github)
    target_repo_path: str = ""              # no default: it is one path on one machine (D-L-01)
    llm: Llm = field(default_factory=Llm)
    slack: Slack = field(default_factory=Slack)
    # Where a notice tells a person to go. The default is this machine, which is right while the UI is
    # localhost only; a team link needs a reachable address and the GitHub login (`--auth github`).
    public_url: str = "http://127.0.0.1:8765"
    channels: list[str] = field(default_factory=lambda: ["cli"])
    adapters: dict[str, str] = field(default_factory=dict)
    completed_steps: list[str] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- derived
    def adapter(self, name: str) -> str:
        """The chosen adapter for `name`, profile default unless explicitly overridden."""
        base = PROFILE_ADAPTERS.get(self.profile, PROFILE_ADAPTERS["demo"])
        if name not in base:
            raise ConfigError(f"unknown adapter {name!r}; known: {sorted(base)}")
        return self.adapters.get(name, base[name])

    @property
    def setup_complete(self) -> bool:
        """`guardian setup` must have run once before any other command (plan section 7)."""
        return "summary" in self.completed_steps

    def writable_environment_ids(self) -> list[int]:
        ids = [e.id for e in self.flagsmith.target_environments if e.id is not None]
        if self.flagsmith.sandbox_environment.id is not None:
            ids.insert(0, self.flagsmith.sandbox_environment.id)
        return list(dict.fromkeys(ids))

    def production_targets(self) -> list[EnvRef]:
        return [e for e in self.flagsmith.target_environments if e.looks_production]

    def to_dict(self) -> dict[str, Any]:
        def env(e: EnvRef) -> dict:
            return {"id": e.id, "name": e.name}
        return {
            "config_version": self.config_version,
            "profile": self.profile,
            "flagsmith": {
                "mcp_url": self.flagsmith.mcp_url,
                "api_url": self.flagsmith.api_url,
                "organisation_id": self.flagsmith.organisation_id,
                "project_id": self.flagsmith.project_id,
                "sandbox_environment": env(self.flagsmith.sandbox_environment),
                "target_environments": [env(e) for e in self.flagsmith.target_environments],
            },
            "github": {"repo": self.github.repo, "default_branch": self.github.default_branch,
                       "auth": self.github.auth, "mode": self.github.mode},
            "target_repo_path": self.target_repo_path,
            "llm": {"enabled": self.llm.enabled, "narrator_model": self.llm.narrator_model,
                    "coder_model": self.llm.coder_model, "llm_for_code": self.llm.llm_for_code},
            "slack": {"enabled": self.slack.enabled, "channel": self.slack.channel,
                      "notify": list(self.slack.notify), "remind_after_minutes": self.slack.remind_after_minutes},
            "public_url": self.public_url,
            "channels": list(self.channels),
            "adapters": dict(self.adapters),
            "completed_steps": list(self.completed_steps),
            "skipped_steps": list(self.skipped_steps),
        }


def is_production_name(name: str) -> bool:
    n = (name or "").lower()
    return any(m in n for m in PROD_NAME_MARKERS)


def prod_phrase(name: str) -> str:
    """The phrase a person must type to allow a production-named environment (plan section 6)."""
    return f"PROD {name}"


def default_path(root: Path | None = None) -> Path:
    return (root or Path(".")) / "guardian.yaml"


def demo_config() -> Config:
    """Phase 2b's world, so the regression lock is unchanged when no config file exists."""
    c = Config(profile="demo")
    c.flagsmith.project_id = DEMO_PROJECT_ID
    c.flagsmith.sandbox_environment = EnvRef(**DEMO_SANDBOX_ENV)
    c.completed_steps = ["profile", "summary"]        # demo needs no credentials at all
    return c


def normalise_api_base(url: str) -> str:
    """The Management API HOST, without the `/api/v1` its callers add for themselves.

    Every caller builds its own path onto this value - `mgmt_api.build` prepends `BASE_PATH`, and
    `sim/traffic.py` appends `/api/v1/events/` - so an `api_url` that already ends in `/api/v1`
    produces `/api/v1/api/v1/...` and a 404 on every call: `guardian refresh`, event posting, and
    the live `MgmtBackend` writes alike. `guardian.yaml` is per-install and untracked (`D-L-07`),
    so a wrong value survives in a checkout with nothing to say so. Normalise on read instead of
    trusting what was written, and `save()` then writes the clean value back.
    """
    u = (url or "").strip().rstrip("/")
    while u.endswith("/api/v1"):
        u = u[: -len("/api/v1")].rstrip("/")
    return u


def load(path: Path | None = None, *, root: Path | None = None, for_setup: bool = False) -> Config:
    """Read `guardian.yaml`.

    A missing file normally means the `demo` profile, so Phase 2b keeps working on a bare
    checkout. **`for_setup=True` returns an empty `Config` instead**, because the wizard must not
    inherit demo's hard-coded project and environment ids: it would write them into a `sandbox`
    profile as though they had been confirmed, when plan section 6 says every id is filled from a
    live list and never typed from memory. (They are even *correct* on this machine, which is
    worse: it looks verified and is not.)
    """
    p = path or default_path(root)
    if not p.exists():
        return Config() if for_setup else demo_config()
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: expected a mapping at the top level")
    ver = raw.pop("config_version", CONFIG_VERSION)
    if ver != CONFIG_VERSION:
        raise ConfigError(f"{p}: config_version {ver}, this build understands {CONFIG_VERSION}")
    fs_raw = raw.pop("flagsmith", {}) or {}
    gh_raw = raw.pop("github", {}) or {}
    llm_raw = raw.pop("llm", {}) or {}
    slack_raw = raw.pop("slack", {}) or {}
    sandbox_raw = fs_raw.pop("sandbox_environment", {}) or {}
    targets_raw = fs_raw.pop("target_environments", []) or []
    fs = _strict(Flagsmith, fs_raw, f"{p}: flagsmith")
    fs.api_url = normalise_api_base(fs.api_url)
    fs.sandbox_environment = _strict(EnvRef, sandbox_raw, f"{p}: flagsmith.sandbox_environment")
    fs.target_environments = [_strict(EnvRef, t or {}, f"{p}: flagsmith.target_environments[{i}]")
                              for i, t in enumerate(targets_raw)]
    cfg = _strict(Config, {**raw, "config_version": CONFIG_VERSION}, str(p))
    cfg.flagsmith, cfg.github, cfg.llm = fs, _strict(Github, gh_raw, f"{p}: github"), _strict(Llm, llm_raw, f"{p}: llm")
    cfg.slack = _strict(Slack, slack_raw, f"{p}: slack")
    if cfg.profile not in PROFILES:
        raise ConfigError(f"{p}: profile must be one of {PROFILES}, got {cfg.profile!r}")
    unknown_kinds = sorted(set(cfg.slack.notify) - set(NOTICE_KINDS))
    if unknown_kinds:
        raise ConfigError(f"{p}: slack.notify has unknown kind(s) {unknown_kinds}; known: {list(NOTICE_KINDS)}")
    if cfg.slack.enabled and not cfg.slack.channel:
        raise ConfigError(f"{p}: slack.enabled is true but slack.channel is empty; notices would have nowhere to go")
    for name in cfg.adapters:
        cfg.adapter(name)                     # raises on an unknown adapter name
    return cfg


def save(cfg: Config, path: Path | None = None, *, root: Path | None = None) -> Path:
    p = path or default_path(root)
    p.write_text(
        "# guardian.yaml - written by `guardian setup`, safe to edit by hand.\n"
        "# NO SECRETS HERE: keys and tokens live in .env or the OS keyring (plan section 6).\n"
        + yaml.safe_dump(cfg.to_dict(), sort_keys=False, allow_unicode=True),
        encoding="utf-8")
    return p


# Which secrets each adapter choice needs. `doctor` uses this so a profile that cannot possibly
# work is reported as broken, rather than passing because *some* secret happened to be present.
ADAPTER_SECRETS: dict[tuple[str, str], tuple[str, ...]] = {
    ("results", "mcp"): ("FLAGSMITH_API_KEY",),
    ("flags", "sandbox"): ("FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY"),
    ("github", "real"): ("GITHUB_TOKEN",),
    ("coder", "openrouter"): ("OPENROUTER_API_KEY",),
}


def required_secrets(cfg: "Config") -> list[str]:
    """Every secret the resolved adapters need.

    APPROVAL_HMAC_SECRET is required for every profile EXCEPT demo: the scenario runner sets its
    own throwaway secret and ignores .env (D-2B-53), and the I2 definition of done is that
    `doctor --profile demo` passes with no secrets present at all. `doctor` still WARNs about a
    missing approval secret separately, so it is never silently absent.
    """
    needed = set() if cfg.profile == "demo" else {"APPROVAL_HMAC_SECRET"}
    for name in ("results", "flags", "github", "coder"):
        needed.update(ADAPTER_SECRETS.get((name, cfg.adapter(name)), ()))
    if cfg.slack.enabled or "slack" in cfg.channels:
        needed.add("SLACK_BOT_TOKEN")
    return sorted(needed)
