"""Two experiments crossing A3 at the same time: one pull request at a time, and a stale base is rebuilt.

The real cleanup graph over a real git repository, like `test_cleanup.py`, because the thing being
tested is exactly what git and the repository's own test run do.
"""
from pathlib import Path

from guardian import cleanup_lane as lane
from guardian.adapters import git
from guardian.channels.scripted import ScriptedChannel
from guardian.review import run_cleanup
from guardian.store import audit, db
from tests.fixtures.test_cleanup import APPROVE, job, status, verified_world

DEFER = {"decision": "defer"}


def clean(rt, pid, tmp_path):
    return run_cleanup(rt, pid, checkpoint_path=tmp_path / "cp.db")


def types(conn, pid):
    return [e["type"] for e in audit.show(conn, pid)]


def second_cleanup_waiting(conn, repo, *, flag="other_flag"):
    """A second cleanup for the same repository, committed and sitting at the gate.

    Written straight into the store rather than driven through the graph: what is under test is the
    lane rule, and a second real flag removal in the demo app would only make the fixture bigger.
    """
    pid = db.create_proposal(conn, kind="ROLLOUT", experiment_id=9002, environment_id=1, feature_id=2,
                             feature_name=flag, verdict="WINNER", priority="NORMAL")
    branch, path = f"guardian/cleanup-{flag}", Path(repo).parent / "wt" / f"job_{pid}"
    base = "0" * 40
    if (Path(repo) / ".git").exists():
        base = git.head_sha(repo)
        # A real working copy, because `load_job` sends a job whose copy has vanished back to the step
        # that creates one (`D-I9-14`) and it would never reach the gate under test.
        git.run(["worktree", "add", "-q", "-b", branch, str(path), base], repo)
    conn.execute("UPDATE proposals SET status='CLEANUP_RUNNING' WHERE proposal_id=?", (pid,))
    conn.execute("INSERT INTO cleanup_jobs(job_id,proposal_id,repo,base_sha,branch,worktree_path,retained_variation,status) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (f"job_{pid}", pid, str(repo), base, branch, str(path), "control", "COMMITTED"))
    conn.commit()
    return pid


def commit_on_main(repo, name="UNRELATED.md"):
    """Somebody else's commit lands on the base branch - which is what merging the cleanup ahead does."""
    (Path(repo) / name).write_text("landed\n", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", f"add {name}"], repo)
    return git.head_sha(repo)


# ------------------------------------------------------------------ the lane
def test_a_second_cleanup_does_not_ask_while_the_first_pull_request_is_open(tmp_path):
    """The case this exists for: two cleanups branched from the same commit, so the second one's
    'tests pass' is about a tree that the first pull request is about to change."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    assert status(conn, pid) == "PR_RAISED"

    other = second_cleanup_waiting(conn, repo)
    rt.channel = ScriptedChannel([])                                 # no decision available: it must not ask at all
    res = clean(rt, other, tmp_path)
    assert res["outcome"] == "pr_in_flight", res
    assert "checkout_cta" in res["reason"] and "pull request #" in res["reason"]
    assert status(conn, other) == "CLEANUP_RUNNING"                  # not moved to PR_PENDING_APPROVAL
    assert rt.channel.requests == []                                 # nobody was asked
    assert conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0] == 1


def test_an_open_a3_question_also_holds_the_lane(tmp_path):
    """Taken when the first cleanup ASKS, not when it pushes: otherwise a person answering two
    questions in a row still gets two pull requests on the same commit."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    assert clean(rt, pid, tmp_path)["outcome"] == "deferred"
    assert status(conn, pid) == "PR_PENDING_APPROVAL"

    other = second_cleanup_waiting(conn, repo)
    rt.channel = ScriptedChannel([])
    res = clean(rt, other, tmp_path)
    assert res["outcome"] == "pr_in_flight"
    assert "its A3 approval is still open" in res["reason"]


def test_the_first_cleanup_is_told_what_is_waiting_behind_it(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    clean(rt, pid, tmp_path)
    other = second_cleanup_waiting(conn, repo)
    rt.channel = ScriptedChannel([DEFER])
    clean(rt, pid, tmp_path)
    a3 = [r for r in rt.channel.requests if r["gate"] == "A3"][-1]
    behind = [l for l in a3["evidence_lines"] if "waiting for this one to land" in l]
    assert behind and other in behind[0] and "other_flag" in behind[0]
    assert any("the tip of main right now" in l for l in a3["evidence_lines"])


def test_a_cleanup_on_a_different_repository_is_never_held(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    other = second_cleanup_waiting(conn, tmp_path / "elsewhere")
    assert lane.holder(conn, str(tmp_path / "elsewhere"), exclude_pid=other) is None


# ------------------------------------------------------------------ a stale base is rebuilt
def test_a_moved_base_is_rebuilt_and_reaches_a_pull_request_on_the_new_base(tmp_path):
    """What happens to the cleanup that waited: the one ahead lands, main moves, and this one is
    thrown away and built again - so the diff and the test numbers at A3 are about the merged tree."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    assert clean(rt, pid, tmp_path)["outcome"] == "deferred"
    first_base = job(conn, pid)["base_sha"]
    edits_before = {r["path"] for r in conn.execute("SELECT path FROM file_edits WHERE job_id=?", (f"job_{pid}",))}
    assert edits_before

    landed = commit_on_main(repo)
    rt.channel = ScriptedChannel([])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "rebuilding", res
    assert rt.channel.requests == []                                        # the stale diff was never offered
    j = job(conn, pid)
    assert j["base_sha"] == landed != first_base and j["status"] == "A2_OK"
    assert conn.execute("SELECT COUNT(*) FROM file_edits WHERE job_id=?", (j["job_id"],)).fetchone()[0] == 0
    assert "CLEANUP_REBUILT" in types(conn, pid)
    rebuilt = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "CLEANUP_REBUILT"][-1]
    assert rebuilt["from_base"] == first_base and rebuilt["to_base"] == landed and rebuilt["commits_ahead"] == 1

    # and it goes on to a real pull request, on the new base, with its own fresh verification
    rt.channel = ScriptedChannel([APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "pr_raised", res
    assert status(conn, pid) == "PR_RAISED"
    wt = job(conn, pid)["worktree_path"]
    assert git.run(["rev-list", "--count", f"{landed}..HEAD"], wt) == "1"   # one commit, on top of what landed
    assert (Path(wt) / "UNRELATED.md").exists()                             # the branch really carries the new base
    assert "get_feature_value" not in (Path(wt) / "shop.py").read_text()    # and the cleanup was redone
    runs = {r["kind"] for r in conn.execute("SELECT kind FROM verification_runs WHERE job_id=?", (f"job_{pid}",))}
    assert runs == {f"{p}_{k}" for p in ("baseline", "after") for k in ("lint", "build", "test")}


def test_a_base_that_moves_while_the_question_is_open_is_not_pushed_on_an_approval(tmp_path):
    """The diff hash cannot catch this: neither the worktree nor its base pointer changed, so what
    the person approved still hashes the same while no longer being what would be merged."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    clean(rt, pid, tmp_path)
    landed = commit_on_main(repo)
    rt.channel = ScriptedChannel([APPROVE])                                 # answered, but the base has moved underneath
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "rebuilding", res
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=? AND gate='A3' AND decision='APPROVED'",
                        (pid,)).fetchone()[0] == 0                          # nothing was approved for the stale diff
    assert conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0] == 0
    assert job(conn, pid)["base_sha"] == landed


def test_nothing_is_rebuilt_when_the_base_has_not_moved(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    clean(rt, pid, tmp_path)
    base = job(conn, pid)["base_sha"]
    rt.channel = ScriptedChannel([APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    assert job(conn, pid)["base_sha"] == base
    assert "CLEANUP_REBUILT" not in types(conn, pid)


def test_an_answer_to_a_question_that_predates_the_lane_is_not_pushed(tmp_path):
    """A database written before the lane existed can hold two open A3 questions on one commit - the
    live state archived on 2026-11-29 did. An answer to one of them must not become a second pull
    request; it is asked again once the other lands."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    clean(rt, pid, tmp_path)
    assert status(conn, pid) == "PR_PENDING_APPROVAL"
    other = second_cleanup_waiting(conn, repo)
    conn.execute("UPDATE proposals SET status='PR_RAISED', created_at='2000-01-01T00:00:00+00:00' WHERE proposal_id=?", (other,))
    conn.execute("INSERT INTO pull_requests(job_id,branch,head_sha,pr_number,pr_url,status) VALUES (?,?,?,?,?,?)",
                 (f"job_{other}", f"guardian/cleanup-other_flag", "c" * 40, 99, "https://x/pull/99", "OPEN"))
    conn.commit()

    rt.channel = ScriptedChannel([APPROVE])
    res = clean(rt, pid, tmp_path)
    # Driven fresh, `request_a3` refuses before the question is even reopened, so the answer is not
    # consumed at all - better than consuming it. The guard in `check_a3` covers the other way in:
    # the runner resuming a graph that already has an answered A3 interrupt waiting.
    assert res["outcome"] == "pr_in_flight", res
    assert "#99" in res["reason"] and "other_flag" in res["reason"]
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=? AND gate='A3' AND decision='APPROVED'",
                        (pid,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0] == 1   # only the pre-existing one


def test_a_closed_pull_request_stops_holding_the_repository(tmp_path):
    """The lane must not turn a PR somebody closed into a permanent block on every other cleanup."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    other = second_cleanup_waiting(conn, repo)
    conn.execute("UPDATE proposals SET status='PR_RAISED' WHERE proposal_id=?", (other,))
    conn.execute("INSERT INTO pull_requests(job_id,branch,head_sha,pr_number,pr_url,status) VALUES (?,?,?,?,?,?)",
                 (f"job_{other}", "guardian/cleanup-other_flag", "c" * 40, 99, "https://x/pull/99", "OPEN"))
    conn.commit()
    assert lane.holder(conn, str(repo), exclude_pid=pid)["pr_number"] == 99
    conn.execute("UPDATE pull_requests SET status='CLOSED' WHERE job_id=?", (f"job_{other}",))
    conn.commit()
    assert lane.holder(conn, str(repo), exclude_pid=pid) is None


def merge_on_the_remote_only(repo, remote_url, tmp_path, name="MERGED.md"):
    """Somebody merges the pull request ahead of this one on the host.

    The remote moves; the operator's checkout does not, because merging on GitHub does not pull. This
    is what actually happens, and `commit_on_main` above (which moves the local branch) is the easier
    case. Distinguishing them matters: on 2026-11-29 `experiment_lab` local main sat at 75db9d0875
    while the remote was at cdcb7e8121, and the cleanup that did not notice opened a conflicting PR.
    """
    clone = tmp_path / "their_clone"
    git.run(["clone", "-q", str(remote_url), str(clone)], tmp_path)
    (clone / name).write_text("merged by a person on the host\n", encoding="utf-8")
    git.run(["add", "-A"], clone)
    git.run([*git.IDENT, "commit", "-q", "-m", f"merge a cleanup ({name})"], clone)
    git.run(["push", "-q", "origin", "main"], clone)
    return git.head_sha(clone)


def test_a_merge_on_the_remote_rebuilds_even_though_the_checkout_never_moved(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, DEFER])
    assert clean(rt, pid, tmp_path)["outcome"] == "deferred"
    first_base = job(conn, pid)["base_sha"]

    landed = merge_on_the_remote_only(repo, rt.github.remote_url, tmp_path)
    assert git.head_sha(repo) == first_base                         # nobody pulled: the checkout is where it was

    rt.channel = ScriptedChannel([])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "rebuilding", res
    assert job(conn, pid)["base_sha"] == landed
    assert git.head_sha(repo) == first_base                         # and it still has not been touched

    rt.channel = ScriptedChannel([APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    wt = job(conn, pid)["worktree_path"]
    assert (Path(wt) / "MERGED.md").exists()                        # the branch carries what was merged
    assert git.run(["rev-list", "--count", f"{landed}..HEAD"], wt) == "1"
    assert "get_feature_value" not in (Path(wt) / "shop.py").read_text()
