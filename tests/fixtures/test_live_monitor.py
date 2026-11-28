"""The monitor over `McpResultsSource` (plan I6), driven offline with the recorded payloads.

What matters: the SAME graph runs on the live source, many cycles in a row produce no duplicate
records, and nothing but reads reaches the action log.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from guardian import doctor, soak
from guardian.channels.base import RecordingChannel
from guardian.gateway import Gateway
from guardian.gateway.mcp_client import FixtureTransport
from guardian.gateway.redact import Redactor
from guardian.graphs.monitor import Runtime, run_monitor
from guardian.policy import load
from guardian.sources.base import err
from guardian.sources.mcp import McpResultsSource
from guardian.store import db

ROOT = Path(__file__).resolve().parent.parent.parent
from tests.helpers import REPLAY_ENV_ID

REAL = ROOT / "fixtures" / "real"


def _runtime(tmp_path, *, transport=None, cycles=3, mode="dry_run"):
    # The recorded world's own environment, not whichever live project this install points at:
    # `allowed_environments` follows the operator's Flagsmith account, and a replay must not.
    policy = replace(load(ROOT / "policy.yaml"), allowed_environments=(REPLAY_ENV_ID,),
                     max_results_age_minutes=10**9)               # recorded payloads are old; age has its own tests
    conn = db.open_db(tmp_path / "live.db", synchronous="NORMAL")
    source = McpResultsSource(transport=transport or FixtureTransport(REAL), project_id=55611)
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()}, results_source=source,
                 backends={}, mode=mode, hmac_secret=None, redactor=Redactor(), env_keys={},
                 kill_switch_path=tmp_path / ".guardian_stop", sleep=lambda s: None)
    chan = RecordingChannel()
    rt = Runtime(policy=policy, conn=conn, gateway=gw, channel=chan, source=source, evidence_dir=tmp_path / "evidence",
                 sleep=lambda s: None, wait_between_cycles=False, max_cycles=cycles)
    return rt, conn, chan


def test_the_monitor_runs_many_cycles_on_the_live_source_without_duplicates(tmp_path):
    rt, conn, _ = _runtime(tmp_path, cycles=5)
    state = run_monitor(rt)
    t = state["totals"]
    assert t["errors"] == 0 and t["evaluated"] >= 1
    assert t["unchanged"] >= t["evaluated"] * 4, "cycles 2-5 see identical evidence and must not re-record it"
    rep = soak.check(conn, state["run_id"])
    assert rep.ok, rep.render()
    assert rep.cycles == 5


def test_only_reads_reach_the_action_log(tmp_path):
    rt, conn, _ = _runtime(tmp_path, cycles=2)
    run_monitor(rt)
    tools = {r["tool"] for r in conn.execute("SELECT tool FROM action_log")}
    assert tools <= {"list_organizations", "list_projects_in_organization", "list_project_environments",
                     "list_experiments", "get_experiment", "get_experiment_results", "get_experiment_exposures"}


def test_one_failing_experiment_does_not_stop_the_others(tmp_path):
    class Flaky(FixtureTransport):
        def call(self, tool, args, timeout=30.0):
            if tool == "get_experiment_results" and args.get("experiment_id") == 438:
                return err(504, "Gateway Timeout", "slow")
            return super().call(tool, args, timeout)
    rt, conn, _ = _runtime(tmp_path, transport=Flaky(REAL), cycles=1)
    state = run_monitor(rt)
    assert state["totals"]["errors"] >= 1
    assert state["totals"]["evaluated"] + state["totals"]["errors"] >= 2     # 410 was still handled
    assert soak.check(conn, state["run_id"]).ok


def test_the_kill_switch_stops_within_one_cycle(tmp_path):
    rt, conn, _ = _runtime(tmp_path, cycles=50)
    (tmp_path / ".guardian_stop").write_text("stop")
    state = run_monitor(rt)
    assert state["totals"]["evaluated"] == 0 and state.get("cycle", 0) == 0


def test_soak_check_flags_a_write(tmp_path):
    rt, conn, _ = _runtime(tmp_path, cycles=1)
    state = run_monitor(rt)
    db.log_action(conn, proposal_id=None, step_no=None, actor="system", tool="experiment_complete", target=None,
                  args_redacted={}, idempotency_key="x", status="SUCCEEDED", dry_run=False)
    assert not soak.check(conn, state["run_id"]).ok


def test_a_dry_run_has_no_write_backend_at_all(tmp_path):
    """I6/I7's real guarantee, kept after I8 gave live mode its backends (`D-I8-04`): in dry_run there is
    nothing a write could even reach, so a soak cannot write by misconfiguration."""
    rt, _, _ = _runtime(tmp_path, cycles=1)
    assert rt.gateway.mode == "dry_run" and rt.gateway.backends == {} and rt.prober is None


def test_the_real_dry_run_runtime_also_has_no_write_backend(monkeypatch, tmp_path):
    """The same property through `app.build_runtime`, which I9 gave git and gh backends for cleanup (`D-I9-02`)."""
    from guardian import app
    monkeypatch.setenv("RESULTS_SOURCE", "mcp")
    monkeypatch.setenv("GUARDIAN_MODE", "dry_run")
    monkeypatch.setenv("GUARDIAN_REPLAY_DIR", str(REAL.parent / "replay_661"))
    monkeypatch.setenv("GUARDIAN_DB_PATH", str(tmp_path / "x.db"))
    rt = app.build_runtime()
    assert rt.gateway.backends == {} and rt.prober is None


def test_an_unknown_mode_is_refused(monkeypatch, tmp_path):
    from guardian import app
    monkeypatch.setenv("RESULTS_SOURCE", "mcp")
    monkeypatch.setenv("GUARDIAN_MODE", "yolo")
    monkeypatch.setenv("GUARDIAN_DB_PATH", str(tmp_path / "x.db"))
    with pytest.raises(app.NotWired, match="dry_run or live"):
        app.build_runtime()


def test_a_results_refresh_does_not_make_a_soak_a_writing_run(tmp_path):
    """`guardian refresh` logs into the same live database. It recomputes analytics and changes nothing served
    (`D-I8-09`), so it must be a note, while a real write still fails the check."""
    rt, conn, _ = _runtime(tmp_path, cycles=1)
    state = run_monitor(rt)
    db.log_action(conn, proposal_id=None, step_no=None, actor="system", tool="mgmt:results_refresh", target="661",
                  args_redacted={}, idempotency_key="refresh:1", status="SUCCEEDED", dry_run=False)
    rep = soak.check(conn, state["run_id"])
    assert rep.ok, rep.render()
    assert any("recompute only" in n for n in rep.notes)


def test_the_soak_check_only_judges_its_own_run(tmp_path):
    """The live database outlives one soak: an earlier command's write is not this run's doing."""
    rt, conn, _ = _runtime(tmp_path, cycles=1)
    db.log_action(conn, proposal_id=None, step_no=None, actor="system", tool="experiment_complete", target=None,
                  args_redacted={}, idempotency_key="old", status="SUCCEEDED", dry_run=False)
    state = run_monitor(rt)
    assert soak.check(conn, state["run_id"]).ok
