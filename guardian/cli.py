"""guardian command line."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import doctor

ROOT = Path(__file__).resolve().parent.parent
CLOCK_FILE = ".guardian/fixture_clock.json"
USAGE = ("usage: guardian run [--live [--dry-run]|--replay] [--port N] [--host H] [--no-auth | --auth github] [--base-url URL] [--poll-seconds N] | sim --feature NAME --event NAME --users N [--rate arm=0.1] [--send] | report [--project N] [--environment N] [--offline] [--json-only] | setup [--profile demo|sandbox|live] [--only flagsmith|github|github-login|llm|metrics|slack|approval] [--check] [--rotate NAME] | refresh [<experiment id>...] [--environment N] | doctor [--fixtures] | verdicts [--live] [--detail] [--project N] [--environment N] | verdicts-detail [--live] | watch [--cycles N] [--advance] [--live|--replay] | inbox [--live|--replay] | review <proposal_id> [--live|--replay] [--web [--port N]] | cleanup <proposal_id> [--web [--port N]] | finish <proposal_id> [--web [--port N]] | github seed-base|status|fake-merge <n> | demo init-repo | demo run <scenario|all|list> [--interactive] | demo chaos [--runs N] [--seed S] | sandbox seed|status|teardown | "
         "flags stale [--repo PATH] [--live|--replay] | audit show --proposal <id> | --experiment <id> | audit verify | fixtures advance|reset")


def _db():
    from .store import db
    from . import app
    return db.open_db(app.db_path())


def _arg(a: list[str], flag: str) -> str | None:
    return a[a.index(flag) + 1] if flag in a and a.index(flag) + 1 < len(a) else None


def _inbox() -> int:
    from rich.console import Console
    from rich.table import Table
    from .store import db
    rows = db.list_open(_db())
    t = Table(title=f"{len(rows)} open proposal(s)")
    for c in ("id", "priority", "verdict", "experiment", "feature", "status", "created"):
        t.add_column(c, no_wrap=True)
    for r in rows:
        t.add_row(r["proposal_id"], r["priority"], r["verdict"], str(r["experiment_id"]), r["feature_name"], r["status"],
                  r["created_at"][:19])
    Console().print(t)
    return 0


def _setup(a: list[str]) -> int:
    """`guardian setup`. The agent never asks for a key: the PERSON runs this in their terminal."""
    from .channels.cli import CliChannel
    from .setup.config import load as load_config
    from .setup.probes import live_probes
    from .setup.store import SECRET_NAMES, SecretStore, tail
    from .setup.wizard import Wizard

    store = SecretStore(path=ROOT / ".env", use_keyring="--keyring" in a)
    cfg = load_config(root=ROOT, for_setup=True)

    if "--check" in a:                                      # validate without prompting for anything
        print(f"profile: {cfg.profile}")
        print(f"setup complete: {cfg.setup_complete}")
        print("secrets present (names only): " + (", ".join(store.names_present()) or "none"))
        missing = [n for n in SECRET_NAMES if not store.get(n)]
        print("not set: " + (", ".join(missing) or "none"))
        return 0

    rotate = _arg(a, "--rotate")
    if rotate:
        if rotate not in SECRET_NAMES:
            print(f"unknown secret {rotate!r}; known: {', '.join(SECRET_NAMES)}")
            return 2
        ch = CliChannel()
        value = (ch.ask_secret(f"New value for {rotate}") or "").strip()
        if not value:
            print("nothing entered; unchanged")
            return 1
        where = store.set(rotate, value)
        print(f"{rotate} replaced in {where} ({tail(value)})")
        return 0

    probes = live_probes(cfg.flagsmith.mcp_url, cfg.flagsmith.api_url)
    w = Wizard(CliChannel(), store, probes, root=ROOT, config=cfg)
    return w.run(only=_arg(a, "--only"), profile=_arg(a, "--profile"))


def _report(a: list[str]) -> int:
    """Read-only. Prints the raw Flagsmith numbers and reaches NO verdict (plan I3)."""
    from datetime import datetime, timezone

    from . import report as rp
    from .gateway.mcp_client import FixtureTransport, McpTransport, TransportError
    from .setup.broker import Broker, MissingSecret, is_interactive
    from .setup.config import load as load_config
    from .setup.store import SecretStore
    from .sources.mcp import McpResultsSource

    cfg = load_config(root=ROOT)
    project = int(_arg(a, "--project") or 0) or cfg.flagsmith.project_id
    env_id = int(_arg(a, "--environment") or 0) or None
    offline = "--offline" in a

    if offline:
        transport = FixtureTransport()
    else:
        broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
        try:
            key = broker.require("FLAGSMITH_API_KEY", "read experiments for the report")
        except MissingSecret as e:
            print(f"{e}")
            print("Or run `guardian report --offline` to read the recorded payloads.")
            return 2
        try:
            transport = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url, key)
        except TransportError as e:
            print(f"could not reach the MCP server: {e}")
            return 1

    try:
        src = McpResultsSource(transport=transport, project_id=project)
        now = datetime.now(timezone.utc).isoformat()
        summaries = src.discover_experiments(project, environment_id=env_id)
        snapshots = []
        for s in summaries:
            snap, _ = src.snapshot(s, now=now)
            snapshots.append(snap)
    finally:
        transport.close()

    if "--json-only" not in a:
        print(rp.render(snapshots, src.errors))
    path = rp.write_json(snapshots, src.errors, project_id=project)
    print(f"JSON report: {path}")
    return 0 if not src.errors else 1


def _sim(a: list[str]) -> int:
    """Synthetic traffic for a real experiment. DRY RUN unless --send is given."""
    from .setup.broker import Broker, MissingSecret, is_interactive
    from .setup.config import load as load_config
    from .setup.store import SecretStore
    from .sim.traffic import SimError, TrafficSimulator

    if "--list-metrics" in a:
        from .sim.traffic import list_metrics, render_metrics
        cfg = load_config(root=ROOT)
        broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
        try:
            master = broker.require("FLAGSMITH_API_KEY", "list the experiment metrics")
            client = broker.require("FLAGSMITH_CLIENT_ENV_KEY", "identify the environment")
        except MissingSecret as e:
            print(e)
            return 2
        try:
            rows = list_metrics(cfg.flagsmith.api_url or "https://api.flagsmith.com", client, master)
        except SimError as e:
            print(e)
            return 1
        print(render_metrics(rows))
        return 0

    feature, event = _arg(a, "--feature"), _arg(a, "--event")
    if not feature or not event:
        print("sim needs --feature <flag name> and --event <the metric's definition.event>")
        print("find the event name with: guardian sim --list-metrics")
        return 2
    users = int(_arg(a, "--users") or 200)
    rates: dict[str, float] = {}
    for i, x in enumerate(a):
        if x == "--rate" and i + 1 < len(a) and "=" in a[i + 1]:
            arm, _, r = a[i + 1].partition("=")
            rates[arm] = float(r)
    if not rates:
        print("sim needs at least one --rate <arm>=<probability>, e.g. --rate control=0.10")
        return 2

    cfg = load_config(root=ROOT)
    broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
    try:
        client_key = broker.require("FLAGSMITH_CLIENT_ENV_KEY", "send synthetic traffic")
    except MissingSecret as e:
        print(e)
        return 2
    try:
        sim = TrafficSimulator(client_key=client_key,
                               api_url=cfg.flagsmith.api_url or "https://api.flagsmith.com",
                               seed=int(_arg(a, "--seed") or 1),
                               timestamp_unit=_arg(a, "--timestamp-unit") or "seconds")
    except SimError as e:
        print(e)
        return 2

    print(sim.plan(feature_name=feature, event_name=event, users=users, rates=rates))
    print()
    if "--probe" in a:
        print("PROBE: evaluating a few identities to show arm assignment.")
        print("Note: an evaluation IS an exposure, so this adds exposures to the experiment.")
        res = sim.probe(feature_name=feature, users=int(_arg(a, "--probe") or 5))
        print(res.summary())
        return 1 if res.errors else 0
    if "--send" not in a:
        print("DRY RUN: no call is made at all (an identity evaluation would itself be an "
              "exposure). Add --send to run it, or --probe N to inspect arm assignment.")
        return 0
    res = sim.run(feature_name=feature, event_name=event, users=users, rates=rates, send=True)
    print(res.summary())
    return 1 if res.errors else 0


def _live_evidence(a: list[str]) -> tuple[dict, int] | None:
    """Fetch the evidence for every live experiment, once, for the verdict commands (I5).

    Read-only. Shares `_report`'s construction deliberately: a verdict must be reached on exactly
    the evidence `guardian report` shows, or the two commands could disagree and nobody would know
    which to trust. Returns None and prints the reason when credentials or the transport are
    missing, so the caller just exits.
    """
    from datetime import datetime, timezone

    from .gateway.mcp_client import McpTransport, TransportError
    from .setup.broker import Broker, MissingSecret, is_interactive
    from .setup.config import load as load_config
    from .setup.store import SecretStore
    from .sources.mcp import McpResultsSource

    cfg = load_config(root=ROOT)
    project = int(_arg(a, "--project") or 0) or cfg.flagsmith.project_id
    env_id = int(_arg(a, "--environment") or 0) or None
    broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
    try:
        key = broker.require("FLAGSMITH_API_KEY", "read experiments for the verdict table")
    except MissingSecret as e:
        print(f"{e}")
        print("Or run `guardian verdicts` with no --live to read the recorded payloads.")
        return None
    try:
        transport = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url, key)
    except TransportError as e:
        print(f"could not reach the MCP server: {e}")
        return None
    try:
        src = McpResultsSource(transport=transport, project_id=project)
        now = datetime.now(timezone.utc).isoformat()
        evidence = {}
        for s in src.discover_experiments(project, environment_id=env_id):
            evidence[int(s.experiment_id)] = src.fetch_evidence(s, now=now)
    finally:
        transport.close()
    for e in src.errors:
        print(f"error  {e.message}  (experiment {e.experiment_id})")
    if src.errors:
        print("A read that timed out is not a finding - re-run. One failure never stops the others.")
    return evidence, project


def _watch(a: list[str]) -> int:
    """The monitor. `--live` reads real Flagsmith, read-only (I6); otherwise the fixture world."""
    from . import app, soak
    from .graphs.monitor import run_monitor
    from .setup.broker import MissingSecret
    live = os.environ.get("RESULTS_SOURCE") == "mcp"
    try:
        rt = app.build_runtime(max_cycles=int(_arg(a, "--cycles") or 1), advance_clock="--advance" in a)
    except (app.NotWired, MissingSecret) as e:
        print(e)
        return 2
    try:
        state = run_monitor(rt)
    finally:
        close = getattr(getattr(rt.source, "transport", None), "close", None)
        if close:
            close()
    print("cycle summary:", json.dumps(state["totals"]))
    if live:
        rep = soak.check(rt.conn, state["run_id"])
        print(rep.render())
        return 0 if rep.ok else 1
    return 0


def _refresh(a: list[str]) -> int:
    """Ask Flagsmith to recompute an experiment's results from the warehouse, so a verdict is not DATA_UNTRUSTED
    on `stale_results` while events are in fact arriving (I8). Changes nothing that is served."""
    from .gateway.mcp_client import McpTransport, TransportError
    from .policy import load as load_policy
    from .refresh import RefreshRefused, request_recompute
    from .setup.broker import Broker, MissingSecret, is_interactive
    from .setup.config import load as load_config
    from .setup.store import SecretStore
    from .sources.mcp import McpResultsSource
    from .store import db as dbmod

    cfg, policy = load_config(root=ROOT), load_policy(ROOT / "policy.yaml")
    env_id = int(_arg(a, "--environment") or 0) or (cfg.flagsmith.sandbox_environment.id or 0)
    wanted = [int(x) for x in a[1:] if x.isdigit()]
    broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
    try:
        key = broker.require("FLAGSMITH_API_KEY", "request a results recompute")
    except MissingSecret as e:
        print(e)
        return 2
    try:
        transport = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url, key)
    except TransportError as e:
        print(f"could not reach the MCP server: {e}  (a timeout is not a finding - re-run)")
        return 1
    try:
        src = McpResultsSource(transport=transport, project_id=cfg.flagsmith.project_id)
        env = next((e for e in src.environments() if e.id == env_id), None)
        if env is None or not env.api_key:
            print(f"environment {env_id} was not found in project {cfg.flagsmith.project_id}")
            return 1
        ids = wanted or [int(s.experiment_id) for s in src.discover_experiments(environment_id=env_id)]
        if not ids:
            print("no experiments to refresh")
            return 1
        try:
            rep = request_recompute(api_base=cfg.flagsmith.api_url, api_key=key, environment_key=env.api_key,
                                    environment_id=env_id, experiment_ids=ids,
                                    allowed_environments=tuple(policy.allowed_environments),
                                    conn=dbmod.open_db(os.environ.get("GUARDIAN_DB_PATH") or ".guardian/live.db"),
                                    kill_switch=Path(policy.kill_switch_file))
        except RefreshRefused as e:
            print(f"refused: {e}")
            return 2
    finally:
        transport.close()
    print(rep.render())
    return 0 if rep.ok else 1


def _web_channel(a: list[str]):
    """`--web` (I11): take the approval gates in a browser instead of this terminal.

    Returns (channel, stop). The channel is a plain InteractionPort, so the graphs are unchanged and the gate
    still mints its token the normal way - the browser only supplies what a person can know (`D-I11-02`).
    """
    if "--web" not in a:
        return None, (lambda: None)
    from .web.channel import WebChannel, serve
    port = int(_arg(a, "--port") or 8765)
    ch = WebChannel()
    server, thread = serve(ch, port=port)
    print(f"approval page: http://127.0.0.1:{port}/   (localhost only - leave it open until the run finishes)")

    def stop() -> None:
        server.should_exit = True
        thread.join(timeout=5)

    return ch, stop


def _review(a: list[str]) -> int:
    from . import app
    from .review import run_review
    from .setup.broker import MissingSecret
    pid = next((x for x in a[1:] if not x.startswith("--")), None)
    if not pid:
        print("review needs a proposal id (see `guardian inbox`)")
        return 2
    channel, stop = _web_channel(a)
    try:
        rt = app.build_runtime(channel=channel)
    except (app.NotWired, MissingSecret) as e:
        stop()
        print(e)
        return 2
    # Say plainly what this run can do before the gate: in live mode an approval writes to real Flagsmith.
    source = "live Flagsmith" if os.environ.get("RESULTS_SOURCE") == "mcp" else "fixtures"
    if os.environ.get("GUARDIAN_REPLAY_DIR"):
        source = "a recording of live Flagsmith"
    print(f"mode {rt.gateway.mode}  ·  evidence from {source}  ·  "
          + ("APPROVING WILL WRITE TO FLAGSMITH" if rt.gateway.mode == "live" else "nothing will be written"))
    try:
        res = run_review(rt, pid, checkpoint_path=os.environ.get("CHECKPOINT_DB_PATH", ".guardian/checkpoints.db"))
    finally:
        stop()
    print(f"outcome: {res.get('outcome')}  {res.get('reason') or ''}")
    return 0 if res.get("outcome") in ("approved", "verified", "approved_no_preview", "rejected", "deferred", "aborted", "superseded", "voided") else 1


def _cleanup(a: list[str]) -> int:
    from . import app
    from .review import run_cleanup
    pid = next((x for x in a[1:] if not x.startswith("--")), None)
    if not pid:
        print("cleanup needs the id of a VERIFIED proposal (see `guardian inbox`)")
        return 2
    channel, stop = _web_channel(a)
    try:
        rt = app.build_runtime(channel=channel)
        res = run_cleanup(rt, pid, checkpoint_path=os.environ.get("CHECKPOINT_DB_PATH", ".guardian/checkpoints.db"))
    finally:
        stop()
    print(f"outcome: {res.get('outcome')}  {res.get('reason') or ''}")
    return 0 if res.get("outcome") in ("pr_approved", "rejected", "deferred", "aborted", "dry_run_preview", "no_references") else 1


def _finish(a: list[str]) -> int:
    from . import app
    from .review import run_finish
    pid = next((x for x in a[1:] if not x.startswith("--")), None)
    if not pid:
        print("finish needs the id of a proposal whose PR was raised")
        return 2
    channel, stop = _web_channel(a)
    try:
        rt = app.build_runtime(channel=channel)
        res = run_finish(rt, pid, checkpoint_path=os.environ.get("CHECKPOINT_DB_PATH", ".guardian/checkpoints.db"))
    finally:
        stop()
    print(f"outcome: {res.get('outcome')}  {res.get('reason') or ''}")
    return 0 if res.get("outcome") in ("deleted", "already_deleted", "rejected", "deferred", "aborted", "dry_run_preview", "not_merged") else 1


def _github(a: list[str]) -> int:
    """seed-base: push the local base branch once. status: what the port sees. fake-merge: stands in for YOU merging (fake mode only)."""
    from . import app
    from .adapters.github import FakeGithub, GithubError, seed_base
    rt = app.build_runtime()
    gh, sub = rt.github, (a[1] if len(a) > 1 else "")
    if sub == "seed-base":
        try:
            # The configured base, not a hardcoded "main": it is the branch a PR will actually open
            # against, so seeding anything else leaves the remote without the one branch that matters.
            base = getattr(gh, "base_branch", None) or "main"
            token = os.environ.get("GITHUB_TOKEN") if not isinstance(gh, FakeGithub) else None
            print(f"{gh.repo}: base branch {base} {seed_base(gh, rt.repo_path, base, token)}")
        except (GithubError, Exception) as e:  # noqa: BLE001
            print(f"seed-base failed: {e}")
            return 1
        return 0
    if sub == "status":
        print(f"{'FAKE' if isinstance(gh, FakeGithub) else 'REAL'} github {gh.repo}, remote {gh.remote_url}, main at {str(gh.branch_sha('main'))[:10]}")
        return 0
    if sub == "fake-merge" and isinstance(gh, FakeGithub) and len(a) > 2:
        pr = gh.fake_merge(int(a[2]))
        print(f"fake PR {pr['number']} merged (this stands in for you merging on GitHub): {pr['base']} is now {pr['merge_sha'][:10]}")
        return 0
    print("usage: guardian github seed-base | status | fake-merge <n> (fake mode only)")
    return 2


def _demo(a: list[str]) -> int:
    from .adapters import git
    if a[1:2] == ["run"]:
        from . import scenarios
        return scenarios.run(a[2:])
    if a[1:2] == ["chaos"]:
        from . import chaos
        return chaos.run(a[2:])
    if a[1:2] != ["init-repo"]:
        print("usage: guardian demo init-repo | demo run <S1..S14|name|all|list> [--interactive] | demo chaos [--runs N] [--seed S]")
        return 2
    dest = git.init_demo_repo(ROOT / "fixtures" / "demo_app", os.environ.get("TARGET_REPO_PATH", ".guardian/demo_repo"))
    if os.environ.get("GITHUB_MODE", "fake") == "fake":                    # the fake remote gets the base branch, like a real one would have
        from .adapters.github import FakeGithub, seed_base
        gh = FakeGithub(os.environ.get("FAKE_GITHUB_PATH", ".guardian/fake_github.json"), os.environ.get("FAKE_REMOTE_PATH", ".guardian/fake_remote.git"))
        print(f"fake remote base branch: {seed_base(gh, dest)}")
    print(f"demo repository ready at {dest} (a git repository of its own; set TARGET_REPO_PATH to use another)")
    return 0


def _sandbox(a: list[str]) -> int:
    """Throwaway flags in Development only (slice section 2). Run by a person; never by a graph."""
    from .adapters import sandbox as sb
    from .adapters.mcp_client import McpClient
    from .policy import load
    from .sources import FixtureResultsSource
    sub = a[1] if len(a) > 1 else ""
    path = os.environ.get("SANDBOX_MAP_PATH", sb.MAP_FILE)
    policy = load(ROOT / "policy.yaml")
    env_id = policy.allowed_environments[0]
    if sub == "status":
        m = sb.SandboxMap.load(path)
        for dummy, info in m.features.items():
            print(f"dummy feature {dummy:>7} -> flag {info['name']} (id {info['feature_id']}), options {info['options']}")
        return 0
    key = os.environ.get("FLAGSMITH_API_KEY", "")
    if sub == "seed":
        wanted = tuple(int(x) for x in (_arg(a, "--experiments") or "9001,9003,9004,9006").split(","))
        src = FixtureResultsSource()
        project_id = src.call("list_projects_in_organization", {"id": src.call("list_organizations", {}).data["results"][0]["id"]}).data["result"][0]["id"]
        print(f"seeding {len(wanted)} throwaway flag(s) in project {project_id}, environment {env_id} (Development). Production is not touched.")
        smap = sb.seed(McpClient(os.environ.get("FLAGSMITH_MCP_URL", ""), key), src.docs, project_id=project_id,
                       environment_id=env_id, experiments=wanted)
        smap.save(path)
        print(f"map saved to {path}")
        return 0
    if sub == "teardown":
        m = sb.SandboxMap.load(path)
        from rich.prompt import Confirm
        n = sb.teardown(m, key, confirm=lambda q: Confirm.ask(q, default=False))
        print(f"{n} flag(s) deleted")
        return 0
    print("usage: guardian sandbox seed [--experiments 9001,9003,...] | status | teardown")
    return 2


def _flags_stale(a: list[str]) -> int:
    from . import app, flagscan
    rt = app.build_runtime()
    org = rt.gateway.read("list_organizations", {})["results"][0]
    project = rt.gateway.read("list_projects_in_organization", {"id": org["id"]})["result"][0]
    for r in flagscan.stale_flags(rt.conn, rt.gateway, _arg(a, "--repo"), project["id"]):
        print(f"{'STALE' if r['stale'] else 'clean':5} {r['feature']:22} {r['proposal_id']} {r['status']:20} "
              f"mcp_refs={r['mcp_references']} local_hits={len(r['local_hits'])}")
        for h in r["local_hits"][:10]:
            print(f"        {h['path']}:{h['line']}  ({h['form']})")
    print("(read-only report: nothing was edited)")
    return 0


SOURCE_FLAG_COMMANDS = ("watch", "review", "inbox", "audit", "flags", "run")
SOURCE_FLAGS = ("--replay", "--live", "--dry-run")


def apply_source_flags(cmd: str, a: list[str]) -> list[str]:
    """Read `--replay` / `--live` / `--dry-run` into the environment; return the args without them.

    `--live` used to switch READS only, leaving GUARDIAN_MODE at its dry_run default. So
    `guardian run --live` printed "mode DRY_RUN", and an approved proposal stopped at the preview
    with nothing on screen to say the flag had not done what its name says. A flag that means half
    of live is worse than one that means neither, so it now means both: live reads and live writes.
    `--dry-run` is the explicit way back to the old pairing, for watching live data without arming
    anything. A replay never sets a mode - `preflight` refuses a replay in live mode, and this must
    not manufacture that clash.

    Separate from `main` because testing it through `main` means dispatching the command, and for
    `run` that starts a real server against the real project.
    """
    if cmd not in SOURCE_FLAG_COMMANDS:
        return a
    if "--replay" in a:                                             # recorded live payloads, no network (D-I7-01)
        os.environ["RESULTS_SOURCE"] = "mcp"
        os.environ["GUARDIAN_REPLAY_DIR"] = os.environ.get("GUARDIAN_REPLAY_DIR") or "fixtures/replay_661"
    elif "--live" in a:
        os.environ["RESULTS_SOURCE"] = "mcp"
        os.environ["GUARDIAN_MODE"] = "dry_run" if "--dry-run" in a else "live"
    return a if cmd == "watch" else [x for x in a if x not in SOURCE_FLAGS]


def main(argv: list[str] | None = None) -> int:
    if not os.environ.get("GUARDIAN_NO_DOTENV"):                    # scenario runs must not pick up real settings from a local .env
        load_dotenv(ROOT / ".env")
    a = list(sys.argv[1:] if argv is None else argv)
    if not a:
        print(USAGE)
        return 2
    cmd = a[0]
    a = apply_source_flags(cmd, a)
    if cmd == "doctor":
        return doctor.run(a[1:])
    if cmd in ("verdicts", "verdicts-detail"):
        from . import verdicts
        detail = cmd == "verdicts-detail" or "--detail" in a
        if "--live" not in a:
            print(verdicts.detail() if detail else verdicts.render(verdicts.table()))
            return 0
        got = _live_evidence(a)
        if got is None:
            return 2
        evidence, project = got
        if not evidence:
            print(f"no experiments found in project {project}")
            return 1
        print(verdicts.live_detail(evidence) if detail
              else verdicts.render(verdicts.live_rows(evidence)))
        return 0
    if cmd == "run":
        from .runner.service import run_service
        poll = _arg(a, "--poll-seconds")
        mode = "none" if "--no-auth" in a else _arg(a, "--auth")
        return run_service(host=_arg(a, "--host") or "127.0.0.1", port=int(_arg(a, "--port") or 8765),
                           poll_interval=float(poll) if poll else None, auth_mode=mode, base_url=_arg(a, "--base-url"))
    if cmd == "watch":
        return _watch(a)
    if cmd == "setup":
        return _setup(a)
    if cmd == "refresh":
        return _refresh(a)
    if cmd == "report":
        return _report(a)
    if cmd == "sim":
        return _sim(a)
    if cmd == "review":
        return _review(a)
    if cmd == "sandbox":
        return _sandbox(a)
    if cmd == "cleanup":
        return _cleanup(a)
    if cmd == "demo":
        return _demo(a)
    if cmd == "finish":
        return _finish(a)
    if cmd == "github":
        return _github(a)
    if cmd == "inbox":
        return _inbox()
    if cmd == "flags" and a[1:2] == ["stale"]:
        return _flags_stale(a)
    if cmd == "audit" and len(a) > 1:
        from .store import audit
        conn = _db()
        if a[1] == "verify":
            res = audit.verify(conn)
            print(res)
            return 0 if res.ok else 1
        if a[1] == "show":
            pid, eid = _arg(a, "--proposal"), _arg(a, "--experiment")
            if not (pid or eid):
                print("audit show needs --proposal <id> or --experiment <id>")
                return 2
            for e in (audit.show(conn, pid) if pid else audit.show_experiment(conn, int(eid))):
                print(f"{e['ts']}  {e['kind']:6} {e['type']:34} {e['actor']:10} {json.dumps(e['detail'], default=str)}")
            return 0
    if cmd == "fixtures" and len(a) > 1 and a[1] in ("advance", "reset"):
        from .sources import FixtureClock
        clock = FixtureClock(CLOCK_FILE)
        if a[1] == "reset":                                  # the fake flag world goes back to its starting state too
            Path(os.environ.get("FAKE_STORE_PATH", ".guardian/fake_flagstore.json")).unlink(missing_ok=True)
        print("fixture clock step:", clock.advance() if a[1] == "advance" else (clock.reset() or 0))
        return 0
    print(f"unknown command: {' '.join(a)}\n{USAGE}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
