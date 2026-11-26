"""Kill the process around the flag deletion (the last irreversible step), resume in a new process: one approval, one delete."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_cleanup, run_review
from guardian.store import audit, db
from tests.live_helpers import make_cleanup

ROOT = Path(__file__).resolve().parent.parent.parent
POINTS = ["check_merged:after", "scan_base:after", "request_a4:after", "await_a4:before", "check_a4:after", "delete_flag:before", "delete_flag:after"]
DECISIONS = [{"decision": "approve", "typed_phrase": "DELETE checkout_cta"}] * 2


def drive(tmp_path, pid, crash=None):
    env = {**os.environ, "DRIVE_DIR": str(tmp_path), "DRIVE_PID": pid, "DRIVE_DECISIONS": json.dumps(DECISIONS)}
    env.pop("GUARDIAN_CRASH_AT", None)
    if crash:
        env["GUARDIAN_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(ROOT / "tests" / "drive_finish.py")], env=env, capture_output=True, text=True, cwd=ROOT, timeout=300)


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """One expensive world (verified, cleaned up, PR raised and merged); every case works on a copy of it."""
    import shutil
    tmp = tmp_path_factory.mktemp("finish_world")
    rt, conn, _, _, repo = make_cleanup(tmp, store_path=tmp / "store.json")
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    rt.channel = ScriptedChannel([{"decision": "approve", "typed_phrase": "END 9001"}])
    assert run_review(rt, pid, checkpoint_path=tmp / "cp.db")["outcome"] == "verified"
    rt.channel = ScriptedChannel([{"decision": "approve"}] * 2)
    assert run_cleanup(rt, pid, checkpoint_path=tmp / "cp.db")["outcome"] == "pr_raised"
    rt.github.fake_merge(1)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return tmp, pid


@pytest.mark.parametrize("point", POINTS)
def test_kill_then_resume_finish(tmp_path, template, point):
    import shutil
    src, pid = template
    work = tmp_path / "w"
    shutil.copytree(src, work, ignore=shutil.ignore_patterns("*.lock"))
    first = drive(work, pid, crash=point)
    assert first.returncode == 137, (point, first.returncode, first.stdout, first.stderr[-600:])
    second = drive(work, pid)
    assert second.returncode == 0, second.stderr[-1500:]
    assert json.loads(second.stdout.strip().splitlines()[-1])["outcome"] == "deleted"
    conn = db.open_db(work / "guardian.db", synchronous="NORMAL")
    assert db.get_proposal(conn, pid)["status"] == "FLAG_DELETED"
    assert [r["decision"] for r in conn.execute("SELECT decision FROM approvals WHERE proposal_id=? AND gate='A4'", (pid,))] == ["APPROVED"]
    assert json.loads((work / "store.json").read_text())["effects"].get("feature_delete") == 1          # deleted exactly once
    assert audit.verify(conn).ok
    assert json.loads(drive(work, pid).stdout.strip().splitlines()[-1])["outcome"] == "already_deleted"
