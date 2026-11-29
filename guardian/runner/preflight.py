"""Startup preflight: what this process is about to do, and whether it may. Names only, never values. Fails closed."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Preflight:
    mode: str = "dry_run"
    live: bool = False
    source: str = "fixtures"
    target: str = ""
    kill_switch: bool = False
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]


def required_secrets(mode: str, source: str, github_mode: str, coder: bool = False) -> list[str]:
    need = ["APPROVAL_HMAC_SECRET"]                                 # without it no approval can be minted
    if source == "mcp":
        need.append("FLAGSMITH_API_KEY")
    if mode == "live":
        need += ["FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY"]
    if github_mode == "real":
        need.append("GITHUB_TOKEN")
    if coder:
        # The coder writes the cleanup edits. `build_coder` falls back to the SCRIPTED one when the key
        # is absent, which on a real repository means the cleanup is approved at A2 and then stops at
        # `generate_edits` with `no_coder` - after a person has already said yes. Say so at startup.
        need.append("OPENROUTER_API_KEY")
    return list(dict.fromkeys(need))


def repo_check(cfg) -> Check:
    """Is the target repository there, and a git top level of its own?

    `load_job` answers this, but only once a person has approved A2 on a proposal that then stops with
    `bad_repo`. It is two local git calls, so it belongs at startup with everything else.
    """
    from ..adapters import git
    path = os.environ.get("TARGET_REPO_PATH") or cfg.target_repo_path
    if not path:
        return Check("target repo", True, "none configured: the monitor and the gates still run, but no cleanup can start")
    try:
        repo = git.check_repo(path)
        branch, clean = git.current_branch(repo), git.is_clean(repo)
    except (git.GitError, OSError) as e:
        return Check("target repo", False, f"{path}: {e}")
    return Check("target repo", True, f"{repo.name} on branch {branch}"
                                      + ("" if clean else " (uncommitted changes: a cleanup will refuse to start)"))


def environments_check(cfg, policy, root: Path = ROOT) -> Check:
    """Does `policy.allowed_environments` name the environment this install is actually pointed at?

    `guardian setup` discovers the environment from the API key and drafts it into `policy.draft.yaml`,
    but policy.yaml holds APPROVED values and setup never edits it (D-L-03): a person merges the draft.
    Nothing checked that they had. Point the install at a new Flagsmith project - a new account, a new
    project, new environment ids - and policy.yaml goes on naming the old ones, so `discover_experiments`
    filters every environment out and the monitor runs for ever over an empty queue. No error, no
    unhealthy status, just all-zero cycles. This is a local comparison of two files, so it costs nothing
    and runs before anything listens.
    """
    allowed = list(policy.allowed_environments)
    sandbox = cfg.flagsmith.sandbox_environment
    known = [e.id for e in [sandbox, *cfg.flagsmith.target_environments] if e and e.id]
    if not allowed:
        return Check("environments", False, "policy.yaml allowed_environments is empty: nothing can be monitored")
    if not known:
        return Check("environments", True, f"allowed_environments {allowed}; guardian.yaml names no environment to check against")
    if any(i in allowed for i in known):
        return Check("environments", True, f"allowed_environments {allowed} covers this install's environment(s) {known}")
    draft = root / "policy.draft.yaml"
    hint = f"; {draft.name} drafts it - merge it into policy.yaml" if draft.exists() else ""
    return Check("environments", False,
                 f"guardian.yaml is set up for environment(s) {known}, but policy.yaml allows {allowed}: "
                 f"every experiment is filtered out and no cycle can do anything{hint}")


def run(root: Path = ROOT) -> Preflight:
    from ..policy import load as load_policy
    from ..setup.config import load as load_config
    from ..setup.store import SecretStore

    mode = os.environ.get("GUARDIAN_MODE", "dry_run")
    pf = Preflight(mode=mode, live=mode == "live")
    gh_mode = os.environ.get("GITHUB_MODE", "")          # replaced by the config's value once it loads
    real_coder = os.environ.get("CODER") == "openrouter"
    try:
        policy = load_policy(root / "policy.yaml")
        pf.checks.append(Check("policy", True, f"policy.yaml v{policy.policy_version} loaded, no unknown keys"))
        pf.source = os.environ.get("RESULTS_SOURCE", policy.results_source)
        pf.kill_switch = Path(policy.kill_switch_file).exists()
    except Exception as e:  # noqa: BLE001
        policy = None
        pf.checks.append(Check("policy", False, f"policy.yaml did not load: {e}"))
    if mode not in ("dry_run", "live"):
        pf.checks.append(Check("mode", False, f"GUARDIAN_MODE must be dry_run or live, got {mode!r}"))
    else:
        pf.checks.append(Check("mode", True, "DRY RUN: nothing can be written" if mode == "dry_run" else "LIVE: approvals write to the real service"))
    if pf.source not in ("fixtures", "mcp"):
        pf.checks.append(Check("source", False, f"RESULTS_SOURCE must be fixtures or mcp, got {pf.source!r}"))
    try:
        cfg = load_config(root=root)
        project = int(os.environ.get("GUARDIAN_PROJECT_ID", 0) or 0) or cfg.flagsmith.project_id
        pf.target = (f"Flagsmith project {project}" if pf.source == "mcp" else "fixture world") + \
                    f", repo {os.environ.get('TARGET_REPO_PATH') or cfg.target_repo_path or '(demo repo)'}"
        if policy is not None and pf.source == "mcp":
            pf.checks.append(environments_check(cfg, policy, root))
        if policy is not None:
            pf.checks.append(Check("recompute", True,
                                   "results are recomputed before each cycle" if policy.refresh_before_cycle
                                   else "OFF (refresh_before_cycle: false): a stale experiment stays DATA_UNTRUSTED "
                                        "until `guardian refresh` is run by hand"))
        pf.checks.append(repo_check(cfg))
        real_coder = real_coder or bool(cfg.llm.enabled and cfg.llm.coder_model)
        # Which GitHub a pull request reaches was invisible: the banner named the real repository
        # while the adapter opened `fake://` ones.
        from .. import app as appmod
        gh_mode = appmod.github_mode_for(cfg)                                              # noqa: F841 - read below
        pf.checks.append(Check("github", gh_mode in ("fake", "real"),
                               (f"REAL: pull requests are opened on github.com/{cfg.github.repo}" if gh_mode == "real"
                                else "fake: pull requests go to the local stand-in, not github.com"
                                if gh_mode == "fake" else f"github.mode must be fake or real, got {gh_mode!r}")))
    except Exception as e:  # noqa: BLE001
        pf.checks.append(Check("config", False, f"guardian.yaml did not load: {e}"))
    store = SecretStore(path=root / ".env")
    have = set(store.names_present()) | {k for k in ("APPROVAL_HMAC_SECRET", "FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY", "GITHUB_TOKEN", "OPENROUTER_API_KEY") if os.environ.get(k)}
    need = required_secrets(mode, pf.source, gh_mode or "fake", coder=real_coder)
    missing = [n for n in need if n not in have]
    pf.checks.append(Check("credentials", not missing,
                           "present: " + (", ".join(n for n in need if n in have) or "none needed")
                           + ("; MISSING: " + ", ".join(missing) if missing else "")))
    if mode == "live" and os.environ.get("GUARDIAN_REPLAY_DIR"):
        pf.checks.append(Check("replay", False, "a replay may not drive live writes"))
    return pf
