"""S13 (proposal graph part, B5): kill the process at every node boundary of P1 to P5, resume in a new process, and
check there is no lost approval, no double approval and no write."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from guardian.graphs.monitor import run_monitor
from guardian.graphs.proposal import NODES
from guardian.store import audit, db
from tests.helpers import actions, make_runtime

ROOT = Path(__file__).resolve().parent.parent.parent
POINTS = [f"{n}:{w}" for n in NODES for w in ("before", "after")]


def drive(tmp_path, pid, decisions, crash=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path), "DRIVE_PID": pid, "DRIVE_DECISIONS": json.dumps(decisions)}
    env.pop("GUARDIAN_CRASH_AT", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_review.py")], env=env, capture_output=True, text=True,
                          cwd=ROOT, timeout=120)


def prepare(tmp_path, exp):
    rt, _, conn, _, _ = make_runtime(tmp_path)
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=?", (exp,)).fetchone()[0]
    return conn, pid


def check_end_state(conn, pid, steps):
    assert db.get_proposal(conn, pid)["status"] == "APPROVED"
    aps = conn.execute("SELECT decision FROM approvals WHERE proposal_id=?", (pid,)).fetchall()
    assert [a["decision"] for a in aps] == ["APPROVED"]                                     # exactly one, none lost
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE proposal_id=? AND event_type='STATE_APPROVED'", (pid,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE proposal_id=? AND event_type='DRY_RUN_PREVIEW'", (pid,)).fetchone()[0] == 1
    writes = [a for a in actions(conn) if a["idempotency_key"].startswith(pid)]
    assert not [w for w in writes if w["status"] in ("STARTED", "SUCCEEDED")]               # dry-run: never a real write
    assert sorted({w["step_no"] for w in writes if w["status"] == "PLANNED"}) == list(range(1, steps + 1))
    assert audit.verify(conn).ok


@pytest.mark.parametrize("point", POINTS)
def test_kill_at_every_boundary_then_resume(tmp_path, point):
    conn, pid = prepare(tmp_path, 9001)
    decisions = [{"decision": "approve", "typed_phrase": "END 9001"}] * 2
    first = drive(tmp_path, pid, decisions, crash=point)
    assert first.returncode == 137, (first.returncode, first.stdout, first.stderr[-800:])      # it really died there
    second = drive(tmp_path, pid, decisions)
    assert second.returncode == 0, second.stderr[-1500:]
    assert json.loads(second.stdout.strip().splitlines()[-1])["outcome"] == "approved"
    check_end_state(conn, pid, steps=1)
    third = drive(tmp_path, pid, decisions)                                                  # a later review changes nothing
    assert json.loads(third.stdout.strip().splitlines()[-1])["outcome"] == "not_pending"
    check_end_state(conn, pid, steps=1)


@pytest.mark.parametrize("point", ["check_decision:after", "dry_run_preview:before", "await_decision:before"])
def test_kill_during_a_critical_rollback_with_two_steps(tmp_path, point):
    conn, pid = prepare(tmp_path, 9004)
    decisions = [{"decision": "approve", "typed_phrase": "END 9004"}] * 2
    assert drive(tmp_path, pid, decisions, crash=point).returncode == 137
    second = drive(tmp_path, pid, decisions)
    assert second.returncode == 0, second.stderr[-1500:]
    check_end_state(conn, pid, steps=2)


def test_a_person_who_rejected_is_not_overridden_by_a_replay(tmp_path):
    conn, pid = prepare(tmp_path, 9001)
    reject = [{"decision": "reject", "comment": "no"}]
    assert drive(tmp_path, pid, reject, crash="check_decision:after").returncode == 137
    assert drive(tmp_path, pid, reject).returncode == 0
    assert db.get_proposal(conn, pid)["status"] == "REJECTED"
    assert [r["decision"] for r in conn.execute("SELECT decision FROM approvals WHERE proposal_id=?", (pid,))] == ["REJECTED"]
    assert not [a for a in actions(conn) if a["idempotency_key"].startswith(pid)]
