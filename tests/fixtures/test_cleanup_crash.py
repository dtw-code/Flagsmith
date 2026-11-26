"""Crash safety of the cleanup graph (S13 for A2/A3): kill the process at node boundaries, resume in a new process, and check
one working copy, one commit, one approval per gate, and a green end state."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from guardian.adapters import git
from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import audit, db
from tests.live_helpers import make_cleanup

ROOT = Path(__file__).resolve().parent.parent.parent
POINTS = ["find_references:after", "request_a2:after", "await_a2:before", "check_a2:after", "create_worktree:before", "create_worktree:after",
          "baseline:after", "generate_edits:before", "generate_edits:after", "verify:after", "commit:before", "commit:after",
          "request_a3:after", "await_a3:before", "check_a3:before", "check_a3:after", "push_branch:before", "push_branch:after",
          "open_pr:before", "open_pr:after", "verify_pr:before", "verify_pr:after"]


def drive(tmp_path, pid, crash=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path), "DRIVE_PID": pid, "DRIVE_DECISIONS": json.dumps([{"decision": "approve"}] * 3)}
    env.pop("GUARDIAN_CRASH_AT", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_cleanup.py")], env=env, capture_output=True, text=True, cwd=ROOT, timeout=300)


def prepare(tmp_path):
    rt, conn, _, _, repo = make_cleanup(tmp_path, store_path=tmp_path / "store.json")
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    rt.channel = ScriptedChannel([{"decision": "approve", "typed_phrase": "END 9001"}])
    assert run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")["outcome"] == "verified"
    return conn, pid, repo


@pytest.mark.parametrize("point", POINTS)
def test_kill_then_resume_cleanup(tmp_path, point):
    conn, pid, repo = prepare(tmp_path)
    first = drive(tmp_path, pid, crash=point)
    assert first.returncode == 137, (point, first.returncode, first.stdout, first.stderr[-600:])
    second = drive(tmp_path, pid)
    assert second.returncode == 0, second.stderr[-1500:]
    assert json.loads(second.stdout.strip().splitlines()[-1])["outcome"] == "pr_raised"
    row = dict(db.get_proposal(conn, pid))
    job = dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())
    assert row["status"] == "PR_RAISED"
    gates = [(r["gate"], r["decision"]) for r in conn.execute("SELECT gate, decision FROM approvals WHERE proposal_id=? ORDER BY approval_id", (pid,))]
    assert gates == [("A1", "APPROVED"), ("A2", "APPROVED"), ("A3", "APPROVED")]            # one per gate, none lost, none doubled
    wt = Path(job["worktree_path"])
    assert git.run(["worktree", "list"], repo).count("\n") == 1                                # the main copy plus exactly one working copy
    assert git.run(["rev-list", "--count", f"{job['base_sha']}..HEAD"], wt) == "1"            # exactly one commit
    assert git.head_sha(repo) == job["base_sha"] and git.is_clean(repo)
    assert 'return "Buy now"' in (wt / "shop.py").read_text()
    head = git.head_sha(wt)
    rt, _, _, _, _ = make_cleanup(tmp_path, store_path=tmp_path / "store.json")
    assert rt.github.branch_sha(job["branch"]) == head                                         # the remote holds exactly the approved commit
    prs = json.loads((tmp_path / "gh.json").read_text())["prs"]
    assert len(prs) == 1 and prs["1"]["head_sha"] == head and prs["1"]["merged"] is False       # one PR, never merged
    assert conn.execute("SELECT COUNT(*) FROM action_log WHERE tool='gh:pr_create' AND status='SUCCEEDED'").fetchone()[0] == 1
    assert audit.verify(conn).ok
    third = drive(tmp_path, pid)                                                              # asking again changes nothing
    assert json.loads(third.stdout.strip().splitlines()[-1])["outcome"] == "not_ready"
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=? AND gate='A3'", (pid,)).fetchone()[0] == 1
