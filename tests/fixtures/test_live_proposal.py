"""Proposal graph P1-P5 over the live source, driven by a replay of real experiment 661 (plan I7).

Event storage is off on Development (D-I6-03), so 661 cannot be refreshed; its recorded payloads stand in. Everything
else is the live code path: `McpResultsSource`, the read gateway, the same graphs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from guardian.channels.cli import CliChannel
from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import audit, db
from tests.helpers import actions, make_replay_runtime

ROOT = Path(__file__).resolve().parent.parent.parent
APPROVE = {"decision": "approve", "typed_phrase": "END 661"}


def _proposal(tmp_path, **kw):
    rt, chan, conn = make_replay_runtime(tmp_path, **kw)
    run_monitor(rt)
    row = conn.execute("SELECT * FROM proposals WHERE experiment_id=661").fetchone()
    return rt, conn, row


def test_the_monitor_proposes_a_rollback_for_661_from_the_recording(tmp_path):
    _, conn, row = _proposal(tmp_path)
    assert (row["kind"], row["verdict"], row["priority"], row["status"]) == ("ROLLBACK", "SEVERE_HARM", "HIGH", "PENDING_APPROVAL")


def test_review_reaches_the_gate_and_previews_without_a_write(tmp_path):
    rt, conn, row = _proposal(tmp_path)
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "approved"
    req = rt.channel.requests[0]
    assert req["mode"] == "dry_run" and all(s["executed"] is False for s in req["steps"])
    assert all(s["tool"] and isinstance(s["args"], dict) for s in req["steps"])         # real tool names and arguments
    assert not [a for a in actions(conn) if a["status"] in ("STARTED", "SUCCEEDED") and a["idempotency_key"].startswith(row["proposal_id"])]
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='DRY_RUN_PREVIEW'").fetchone()[0] == 1
    assert audit.verify(conn).ok


def test_the_terminal_marks_every_step_not_executed(tmp_path):
    rt, conn, row = _proposal(tmp_path)
    buf = StringIO()
    chan = CliChannel(Console(file=buf, width=200, force_terminal=False))
    rt.channel = ScriptedChannel([APPROVE])
    run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    chan.show_request(rt.channel.requests[0])
    out = buf.getvalue()
    assert out.count("NOT EXECUTED") == len(rt.channel.requests[0]["steps"]) >= 1
    assert "experiment_complete(" in out


def test_stale_evidence_ends_superseded_and_nobody_is_asked(tmp_path):
    """Two hours after the recording the same payloads are stale -> DATA_UNTRUSTED, not SEVERE_HARM (D-I5-04)."""
    rt, conn, row = _proposal(tmp_path)
    rt.source.fixed_now = "2026-11-26T16:00:00+00:00"
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "superseded"
    assert rt.channel.requests == []
    assert db.get_proposal(conn, row["proposal_id"])["status"] == "SUPERSEDED"
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0


def test_a_second_cycle_does_not_duplicate_the_proposal(tmp_path):
    rt, conn, _ = _proposal(tmp_path)
    run_monitor(rt)
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


def _drive(tmp_path, pid, crash=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path), "DRIVE_PID": pid, "DRIVE_REPLAY": "1",
           "DRIVE_DECISIONS": json.dumps([APPROVE, APPROVE])}
    env.pop("GUARDIAN_CRASH_AT", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_review.py")], env=env, capture_output=True, text=True,
                          cwd=ROOT, timeout=120)


@pytest.mark.parametrize("point", ["await_decision:before", "check_decision:before", "check_decision:after", "dry_run_preview:before"])
def test_kill_at_the_gate_then_resume_on_the_live_source(tmp_path, point):
    _, conn, row = _proposal(tmp_path)
    pid = row["proposal_id"]
    assert _drive(tmp_path, pid, crash=point).returncode == 137
    second = _drive(tmp_path, pid)
    assert second.returncode == 0, second.stderr[-1500:]
    assert json.loads(second.stdout.strip().splitlines()[-1])["outcome"] == "approved"
    assert [a["decision"] for a in conn.execute("SELECT decision FROM approvals WHERE proposal_id=?", (pid,))] == ["APPROVED"]
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE proposal_id=? AND event_type='DRY_RUN_PREVIEW'", (pid,)).fetchone()[0] == 1
    assert not [a for a in actions(conn) if a["status"] in ("STARTED", "SUCCEEDED") and a["idempotency_key"].startswith(pid)]
    assert audit.verify(conn).ok
