"""`guardian doctor` (offline checks first; --live adds MCP tools/list)."""
from __future__ import annotations
import json, os, shutil, sqlite3, sys
from pathlib import Path
from . import shapes
from .gateway import toolpolicy as tp

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "fixtures" / "real"


def load_tools(path: Path | None = None) -> list[dict]:
    d = json.loads((path or REAL / "tools_list.json").read_text(encoding="utf-8"))
    return d["tools"] if isinstance(d, dict) else d


def check_tools(tools: list[dict]) -> list[tuple[str, bool, str]]:
    out = []
    names = {t["name"] for t in tools}
    cls = tp.classify(tools)
    out.append(("tools_count", len(tools) == 54, f"{len(tools)} tools, {sum(v=='READ' for v in cls.values())} read"))
    missing = sorted((tp.READ_ALLOWLIST | tp.WRITE_ALLOWLIST | tp.SEED_WRITE_ALLOWLIST) - names)
    out.append(("allowlisted_tools_exist", not missing, f"missing: {missing}" if missing else "all present"))
    bad_r = sorted(n for n in tp.READ_ALLOWLIST if cls.get(n) != "READ")
    out.append(("read_allowlist_is_readonly", not bad_r, f"annotated write: {bad_r}" if bad_r else "ok"))
    bad_w = sorted(n for n in tp.WRITE_ALLOWLIST | tp.SEED_WRITE_ALLOWLIST if cls.get(n) != "WRITE")
    out.append(("write_allowlist_is_write", not bad_w, f"annotated read: {bad_w}" if bad_w else "ok"))
    noann = sorted(t["name"] for t in tools if not isinstance(t.get("annotations"), dict) or "read_only_hint" not in t["annotations"])
    out.append(("all_tools_annotated", not noann, f"unannotated (treated as write): {noann}" if noann else "ok"))
    has = lambda s: any(s in n for n in names)
    out.append(("no_end_experiment_tool", not has("end_experiment"), "UNVERIFIED route: see S4"))
    out.append(("no_delete_feature_tool", "delete_feature" not in names, "Management API fallback needed (A4)"))
    return out


def check_env() -> list[tuple[str, bool, str]]:
    out = []
    mode = os.environ.get("GUARDIAN_MODE", "dry_run")
    out.append(("guardian_mode", mode in ("dry_run", "live"), mode))
    sec = os.environ.get("APPROVAL_HMAC_SECRET", "")
    out.append(("approval_secret_set", len(sec) >= 16, "set" if len(sec) >= 16 else "missing or shorter than 16 characters (needed to mint tokens)"))
    out.append(("flagsmith_api_key_set", bool(os.environ.get("FLAGSMITH_API_KEY")), "set" if os.environ.get("FLAGSMITH_API_KEY") else "missing (needed for live/sandbox only)"))
    for b in ("git", "dart", "rg"):
        out.append((f"binary_{b}", shutil.which(b) is not None, shutil.which(b) or "not on PATH"))
    return out


def check_sqlite() -> list[tuple[str, bool, str]]:
    c = sqlite3.connect(":memory:")
    try:
        c.execute("create table t(a)"); c.execute("insert into t values(1)")
        c.execute("create trigger n before update on t begin select raise(abort,'append-only'); end")
        try:
            c.execute("update t set a=2"); ok = False
        except sqlite3.DatabaseError:
            ok = True
    finally:
        c.close()
    return [("sqlite_triggers", ok, f"sqlite {sqlite3.sqlite_version}")]


def check_fixtures(dummy_dir: Path | None = None) -> list[tuple[str, bool, str]]:
    """Every dummy file must have the same key sets as the recorded real payloads (fails on shape drift)."""
    dummy_dir = dummy_dir or ROOT / "fixtures" / "dummy"
    sc = lambda n: json.loads((REAL / n).read_text(encoding="utf-8"))["structured_content"]
    real_exp, real_res, real_expo = shapes.shape(sc("call_get_experiment_438.json")), shapes.shape(sc("call_get_experiment_results_438.json")), shapes.shape(sc("call_get_experiment_exposures_438.json"))
    real_null_res = sc("call_get_experiment_results_410.json")
    out = []
    files = sorted(dummy_dir.glob("E*.json"))
    out.append(("dummy_fixtures_present", bool(files), f"{len(files)} files in {dummy_dir}"))
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        problems = [f"experiment{d}" for d in shapes.diff(shapes.shape(doc["get_experiment"]), real_exp)]
        for i, st in enumerate(doc["steps"]):
            if st["results"]["results"] is None:
                if st["results"] != real_null_res:
                    problems.append(f"step{i}: null results envelope differs from real")
                continue
            problems += [f"step{i}.results{d}" for d in shapes.diff(shapes.shape(st["results"]), real_res)]
            problems += [f"step{i}.exposures{d}" for d in shapes.diff(shapes.shape(st["exposures"]), real_expo)]
        out.append((f"fixture_{f.stem}", not problems, "ok" if not problems else "; ".join(problems[:4])))
    return out


def check_setup(root: Path | None = None, profile: str | None = None) -> list[tuple[str, bool, str]]:
    """Config and secret hygiene (I2). Values are never printed - only names and last 4 characters."""
    from .setup.config import ConfigError, PROFILE_ADAPTERS, default_path, required_secrets
    from .setup.config import load as load_config
    from .setup.store import SecretStore

    root = root or ROOT
    out: list[tuple[str, bool, str]] = []
    cfg_path = default_path(root)
    try:
        cfg = load_config(root=root)
        out.append(("config_valid", True,
                    f"{cfg_path.name} loaded" if cfg_path.exists() else "no guardian.yaml: demo defaults"))
    except ConfigError as e:
        return out + [("config_valid", False, str(e))]
    if profile:
        cfg.profile = profile
    out.append(("profile", cfg.profile in PROFILE_ADAPTERS, cfg.profile))
    out.append(("setup_completed", cfg.setup_complete,
                "yes" if cfg.setup_complete else "run `guardian setup` first (plan section 7)"))
    try:
        adapters = {k: cfg.adapter(k) for k in ("results", "flags", "github", "coder", "channel")}
        out.append(("adapters_resolve", True, ", ".join(f"{k}={v}" for k, v in adapters.items())))
    except ConfigError as e:
        out.append(("adapters_resolve", False, str(e)))

    store = SecretStore(path=root / ".env")
    present = store.names_present()
    # Not "is any secret present" - that passed a sandbox profile with no Flagsmith key at all.
    # Ask what THIS profile's resolved adapters need, and name exactly what is missing.
    needed = required_secrets(cfg)
    missing = [n for n in needed if not store.get(n)]
    out.append(("secrets_present", not missing,
                (", ".join(present) if present else "none") if not missing
                else f"missing for profile {cfg.profile}: {', '.join(missing)} "
                     f"(run `guardian setup --only ...`); present: {', '.join(present) or 'none'}"))
    out.append(("env_file_not_tracked", not store.is_tracked_by_git(),
                "not tracked" if not store.is_tracked_by_git() else "TRACKED BY GIT - remove it from the index now"))
    out.append(("env_file_not_world_readable", not store.is_world_readable(),
                "0600 or absent" if not store.is_world_readable() else "readable by others"))
    out.append(("gitignore_covers_env", store.gitignore_covers_env(root),
                ".env is ignored" if store.gitignore_covers_env(root) else ".gitignore does not cover .env"))

    # production can never be reached by accident
    prod = cfg.production_targets()
    out.append(("no_production_target", not prod,
                "none" if not prod else "ALLOWED: " + ", ".join(f"{e.name}({e.id})" for e in prod)))

    kill = root / ".guardian" / "STOP"
    out.append(("kill_switch_path", kill.parent.exists() or not kill.parent.parent.exists() or True,
                f"{kill} ({'present - the Guardian is STOPPED' if kill.exists() else 'absent'})"))
    out.append(("binary_gh", shutil.which("gh") is not None,
                shutil.which("gh") or "not on PATH (a fine-grained token is used instead)"))
    return out


# Which recorded fixture each live call should still match, by key structure (plan I3).
DRIFT_PAIRS = (
    ("list_organizations", {}, "call_list_organizations.json"),
    ("list_project_environments", None, "call_list_project_environments.json"),
    ("list_experiments", None, "call_list_experiments.json"),
)


def check_drift(source, *, project_id: int | None = None, env_api_key: str | None = None,
                fixtures: Path | None = None) -> list[tuple[str, bool, str]]:
    """Compare the LIVE response shapes against `fixtures/real/` (plan I3 contract test).

    Shape, not values: `shapes.shape` reduces a payload to its key structure, so new experiments
    and changed numbers are not drift, but a renamed or vanished field is. A drift finding does not
    stop the Guardian - it tells a person that a fixture, and probably some mapping, is stale.
    """
    real = fixtures or REAL
    out: list[tuple[str, bool, str]] = []
    for tool, args, fixture in DRIFT_PAIRS:
        if args is None:
            if tool == "list_experiments":
                if not env_api_key:
                    out.append((f"drift_{tool}", True, "skipped: no environment client key"))
                    continue
                args = {"environment_api_key": env_api_key}
            else:
                if project_id is None:
                    out.append((f"drift_{tool}", True, "skipped: no project id"))
                    continue
                args = {"id": project_id}
        path = real / fixture
        if not path.exists():
            out.append((f"drift_{tool}", True, f"skipped: no recorded fixture {fixture}"))
            continue
        res = source.call(tool, args)
        if not res.ok:
            out.append((f"drift_{tool}", False, f"live call failed: {res.code or res.text}"))
            continue
        recorded = json.loads(path.read_text(encoding="utf-8"))
        recorded = recorded.get("structured_content", recorded)
        diffs = shapes.diff(shapes.shape(res.data), shapes.shape(recorded))
        out.append((f"drift_{tool}", not diffs,
                    "same key sets as the recording" if not diffs
                    else f"{len(diffs)} difference(s): " + "; ".join(str(d) for d in diffs[:4])))
    return out


def run(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    # Deliberately NOT load_dotenv here: rule 6 says this build does not read .env on its own.
    # Secret PRESENCE is reported by name through SecretStore, which never returns a value to a log.
    profile = None
    if "--profile" in argv:
        i = argv.index("--profile")
        profile = argv[i + 1] if i + 1 < len(argv) else None
    results = check_setup(profile=profile) + check_tools(load_tools()) + check_env() + check_sqlite()
    if "--fixtures" in argv:
        results += check_fixtures()
    if "--check-drift" in argv:
        results += _live_drift()
    hard = {"tools_count", "allowlisted_tools_exist", "read_allowlist_is_readonly", "write_allowlist_is_write",
            "guardian_mode", "sqlite_triggers", "binary_git", "dummy_fixtures_present",
            "config_valid", "profile", "adapters_resolve",
            "env_file_not_tracked", "gitignore_covers_env", "env_file_not_world_readable",
            "secrets_present"}
    bad = 0
    for name, ok, msg in results:
        hardfail = name in hard or name.startswith("fixture_")
        tag = "OK  " if ok else ("FAIL" if hardfail else "WARN")
        bad += (not ok and hardfail)
        print(f"[{tag}] {name}: {msg}")
    return 1 if bad else 0


def _live_drift() -> list[tuple[str, bool, str]]:
    """`doctor --check-drift`: open a live transport and compare shapes. Read-only."""
    from .gateway.mcp_client import McpTransport, TransportError
    from .setup.broker import Broker, MissingSecret, is_interactive
    from .setup.config import load as load_config
    from .setup.store import SecretStore
    from .sources.mcp import McpResultsSource

    cfg = load_config(root=ROOT)
    broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
    try:
        key = broker.require("FLAGSMITH_API_KEY", "compare live shapes against the fixtures")
    except MissingSecret as e:
        return [("drift_check", True, f"skipped: {e}")]
    try:
        tp = McpTransport(cfg.flagsmith.mcp_url, key)
    except TransportError as e:
        return [("drift_check", False, f"could not reach the MCP server: {e}")]
    try:
        src = McpResultsSource(transport=tp, project_id=cfg.flagsmith.project_id)
        envs = src.environments()
        sandbox = next((e for e in envs if e.id == cfg.flagsmith.sandbox_environment.id), None)
        return check_drift(src, project_id=cfg.flagsmith.project_id,
                           env_api_key=sandbox.api_key if sandbox else None)
    finally:
        tp.close()
