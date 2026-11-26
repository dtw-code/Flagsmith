"""S13 for the live path (fake flag store, B6): kill the process at every node boundary of P1 to P9 and around the write
itself, resume in a new process, and check: no lost approval, no double write, the end state is verified."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from guardian.graphs.monitor import run_monitor
from guardian.graphs.proposal import NODES_LIVE
from guardian.store import audit, db
from tests.helpers import actions
from tests.live_helpers import make_live

ROOT = Path(__file__).resolve().parent.parent.parent
POINTS = [f"{n}:{w}" for n in NODES_LIVE for w in ("before", "after")]


def drive(tmp_path, pid, decisions, crash=None, crash_call=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path), "DRIVE_PID": pid, "DRIVE_DECISIONS": json.dumps(decisions), "DRIVE_LIVE": "1"}
    env.pop("GUARDIAN_CRASH_AT", None)
    env.pop("DRIVE_CRASH_CALL", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    if crash_call:
        env["DRIVE_CRASH_CALL"] = crash_call
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_review.py")], env=env, capture_output=True, text=True,
                          cwd=ROOT, timeout=120)


def prepare(tmp_path, exp):
    rt, conn, _, _ = make_live(tmp_path, store_path=tmp_path / "store.json")
    run_monitor(rt)
    return conn, conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=?", (exp,)).fetchone()[0]


def effects(tmp_path):
    return json.loads((tmp_path / "store.json").read_text())["effects"]


def check_verified(conn, pid, tmp_path, expect_effects):
    assert db.get_proposal(conn, pid)["status"] == "VERIFIED"
    assert [r["decision"] for r in conn.execute("SELECT decision FROM approvals WHERE proposal_id=?", (pid,))] == ["APPROVED"]
    assert effects(tmp_path) == expect_effects                                  # each write took effect exactly once
    succeeded = [a["step_no"] for a in actions(conn) if a["idempotency_key"].startswith(pid) and a["status"] == "SUCCEEDED"]
    assert sorted(succeeded) == list(range(1, len(expect_effects) + 1))        # one recorded outcome per step, none missing
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE proposal_id=? AND event_type='STATE_VERIFIED'", (pid,)).fetchone()[0] == 1
    assert audit.verify(conn).ok


@pytest.mark.parametrize("point", POINTS)
def test_kill_at_every_boundary_then_resume_live(tmp_path, point):
    conn, pid = prepare(tmp_path, 9001)
    decisions = [{"decision": "approve", "typed_phrase": "END 9001"}] * 2
    first = drive(tmp_path, pid, decisions, crash=point)
    assert first.returncode == 137, (first.returncode, first.stdout, first.stderr[-800:])
    second = drive(tmp_path, pid, decisions)
    assert second.returncode == 0, second.stderr[-1500:]
    assert json.loads(second.stdout.strip().splitlines()[-1])["outcome"] == "verified"
    check_verified(conn, pid, tmp_path, {"experiment_complete": 1})
    third = drive(tmp_path, pid, decisions)                                     # reviewing a verified proposal changes nothing
    assert json.loads(third.stdout.strip().splitlines()[-1])["outcome"] in ("verified", "not_pending")
    check_verified(conn, pid, tmp_path, {"experiment_complete": 1})


@pytest.mark.parametrize("call", ["experiment_complete:before", "experiment_complete:after"])
def test_process_dies_around_the_write_itself(tmp_path, call):
    conn, pid = prepare(tmp_path, 9001)
    decisions = [{"decision": "approve", "typed_phrase": "END 9001"}] * 2
    assert drive(tmp_path, pid, decisions, crash_call=call).returncode == 137
    assert db.get_proposal(conn, pid)["status"] == "SHIFTING"
    assert [a["status"] for a in actions(conn) if a["idempotency_key"] == f"{pid}:1"] == ["STARTED"]
    second = drive(tmp_path, pid, decisions)
    assert second.returncode == 0, second.stderr[-1500:]
    check_verified(conn, pid, tmp_path, {"experiment_complete": 1})


@pytest.mark.parametrize("call", ["experiment_complete:before", "experiment_complete:after"])
def test_two_step_rollback_dies_between_contain_and_complete(tmp_path, call):
    conn, pid = prepare(tmp_path, 9004)
    decisions = [{"decision": "approve", "typed_phrase": "END 9004"}] * 2
    assert drive(tmp_path, pid, decisions, crash_call=call).returncode == 137
    assert effects(tmp_path).get("experiment_rollout") == 1                     # contain had already happened
    second = drive(tmp_path, pid, decisions)
    assert second.returncode == 0, second.stderr[-1500:]
    check_verified(conn, pid, tmp_path, {"experiment_rollout": 1, "experiment_complete": 1})
