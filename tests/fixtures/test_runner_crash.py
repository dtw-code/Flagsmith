"""Kill the runner at each point around the first gate and the apply, resume in a new process.

Invariants (plan phase 4): no duplicate asks, no duplicate writes, no approval consumed twice, the chain verifies.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from guardian.store import audit, db

ROOT = Path(__file__).resolve().parent.parent.parent
POINTS = ["request_approval:after", "await_decision:before", "check_decision:before", "check_decision:after",
          "apply_plan:before", "apply_plan:after", "read_back:after", "probe_verify:after"]


def drive(tmp_path, crash=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path)}
    env.pop("GUARDIAN_CRASH_AT", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_runner.py")], env=env, capture_output=True, text=True,
                          cwd=ROOT, timeout=300)


@pytest.mark.parametrize("point", POINTS)
def test_kill_the_runner_then_resume(tmp_path, point):
    first = drive(tmp_path, crash=point)
    assert first.returncode == 137, (point, first.returncode, first.stdout[-300:], first.stderr[-600:])
    last = None
    for _ in range(3):                                           # a person restarting `guardian run`
        second = drive(tmp_path)
        assert second.returncode == 0, second.stderr[-800:]
        last = json.loads(second.stdout.strip().splitlines()[-1])
        if last["status"] == "CLEANUP_OFFERED":
            break
    assert last["status"] == "CLEANUP_OFFERED", last
    conn = db.open_db(tmp_path / "guardian.db")
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    ends = conn.execute("SELECT status FROM action_log WHERE proposal_id=? AND tool LIKE '%experiment_complete'", (pid,)).fetchall()
    assert [r["status"] for r in ends].count("SUCCEEDED") == 1, [r["status"] for r in ends]          # one write, never two
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=? AND gate='A1' AND decision='APPROVED'", (pid,)).fetchone()[0] == 1
    open_dupes = conn.execute("SELECT proposal_id, gate, COUNT(*) n FROM pending_asks WHERE status='open' GROUP BY 1,2 HAVING n>1").fetchall()
    assert not open_dupes
    a1 = conn.execute("SELECT status FROM pending_asks WHERE proposal_id=? AND gate='A1'", (pid,)).fetchall()
    assert all(r["status"] in ("answered", "withdrawn") for r in a1) and [r["status"] for r in a1].count("answered") == 1
    assert audit.verify(conn).ok
