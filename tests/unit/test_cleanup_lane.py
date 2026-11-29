"""`cleanup_lane`: one cleanup reaches a pull request at a time, per target repository.

Unit level - the queries and the git questions on their own. The graph wiring is in
`tests/fixtures/test_cleanup_lane_graph.py`.
"""
from guardian import cleanup_lane as lane
from guardian.adapters import git
from guardian.store import db

REPO = "C:/repo/app"


def conn(tmp_path):
    return db.open_db(str(tmp_path / "lane.db"))


def proposal(c, flag, status, *, repo=REPO, job_status="COMMITTED", pr=None, eid=1):
    pid = db.create_proposal(c, kind="ROLLOUT", experiment_id=eid, environment_id=1, feature_id=1, feature_name=flag,
                             verdict="WINNER", priority="NORMAL")
    c.execute("UPDATE proposals SET status=? WHERE proposal_id=?", (status, pid))
    c.execute("INSERT INTO cleanup_jobs(job_id,proposal_id,repo,base_sha,branch,worktree_path,retained_variation,status) "
              "VALUES (?,?,?,?,?,?,?,?)",
              (f"job_{pid}", pid, repo, "a" * 40, f"guardian/cleanup-{flag}", f"/wt/job_{pid}", "control", job_status))
    if pr is not None:
        c.execute("INSERT INTO pull_requests(job_id,branch,head_sha,pr_number,pr_url,status) VALUES (?,?,?,?,?,?)",
                  (f"job_{pid}", f"guardian/cleanup-{flag}", "b" * 40, pr, f"https://x/pull/{pr}", "OPEN"))
    c.commit()
    return pid


# ------------------------------------------------------------------ who holds the lane
def test_no_cleanup_in_flight_means_a_free_lane(tmp_path):
    c = conn(tmp_path)
    proposal(c, "flag_a", "CLEANUP_RUNNING")
    assert lane.holder(c, REPO) is None


def test_an_open_a3_question_holds_the_lane(tmp_path):
    """The lane is taken when the FIRST cleanup asks, not when it pushes.

    Otherwise two cleanups that cross A3 in the same tick are both asked, and a person who answers
    both in a row gets two pull requests built on the same commit - the whole case this exists for.
    """
    c = conn(tmp_path)
    first = proposal(c, "flag_a", "PR_PENDING_APPROVAL")
    second = proposal(c, "flag_b", "CLEANUP_RUNNING", eid=2)
    held = lane.holder(c, REPO, exclude_pid=second)
    assert held["proposal_id"] == first and held["pr_number"] is None
    assert "its A3 approval is still open" in lane.waiting_text(held)


def test_a_raised_pull_request_holds_the_lane_and_is_named(tmp_path):
    c = conn(tmp_path)
    first = proposal(c, "flag_a", "PR_RAISED", pr=7)
    held = lane.holder(c, REPO, exclude_pid=proposal(c, "flag_b", "CLEANUP_RUNNING", eid=2))
    assert held["proposal_id"] == first and held["pr_number"] == 7
    assert "pull request #7 is open" in lane.waiting_text(held)
    assert "flag_a" in lane.waiting_text(held)


def test_a_merged_pull_request_frees_the_lane(tmp_path):
    """PR_MERGED is in the base branch already, so the next cleanup can honestly build on it. The
    flag deletion (A4) runs on its own and must not block another repository-wide cleanup."""
    c = conn(tmp_path)
    proposal(c, "flag_a", "PR_MERGED", pr=7)
    assert lane.holder(c, REPO) is None


def test_the_holder_never_blocks_itself(tmp_path):
    c = conn(tmp_path)
    pid = proposal(c, "flag_a", "PR_PENDING_APPROVAL")
    assert lane.holder(c, REPO, exclude_pid=pid) is None


def test_another_repository_is_a_lane_of_its_own(tmp_path):
    c = conn(tmp_path)
    proposal(c, "flag_a", "PR_RAISED", pr=7)
    other = proposal(c, "flag_b", "CLEANUP_RUNNING", repo="C:/repo/other", eid=2)
    assert lane.holder(c, "C:/repo/other", exclude_pid=other) is None


def test_the_oldest_proposal_holds_the_lane(tmp_path):
    c = conn(tmp_path)
    first = proposal(c, "flag_a", "PR_PENDING_APPROVAL")
    proposal(c, "flag_b", "PR_PENDING_APPROVAL", eid=2)
    assert lane.holder(c, REPO)["proposal_id"] == first


def test_queued_behind_lists_only_committed_waiting_cleanups(tmp_path):
    c = conn(tmp_path)
    holder = proposal(c, "flag_a", "PR_PENDING_APPROVAL")
    proposal(c, "flag_b", "CLEANUP_RUNNING", eid=2)                       # committed, waiting for the lane
    proposal(c, "flag_c", "CLEANUP_RUNNING", job_status="BASELINED", eid=3)   # still being built: not queued yet
    proposal(c, "flag_d", "CLEANUP_OFFERED", eid=4)                       # has not been approved at A2
    assert [b["feature_name"] for b in lane.queued_behind(c, REPO, exclude_pid=holder)] == ["flag_b"]


# ------------------------------------------------------------------ has the base moved?
def repo_with_two_commits(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git.run(["init", "-q", "-b", "main"], repo)
    (repo / "a.txt").write_text("one", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "one"], repo)
    first = git.head_sha(repo)
    (repo / "b.txt").write_text("two", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "two"], repo)
    return repo, first, git.head_sha(repo)


def test_base_has_not_moved(tmp_path):
    repo, _, tip = repo_with_two_commits(tmp_path)
    assert lane.base_moved(str(repo), tip, "main") is None


def test_base_moved_returns_the_new_tip(tmp_path):
    repo, first, tip = repo_with_two_commits(tmp_path)
    assert lane.base_moved(str(repo), first, "main") == tip
    assert lane.ahead_of(str(repo), first, tip) == 1


def test_a_diverged_base_is_not_rebuilt_onto(tmp_path):
    """A base that is not an ancestor is `unrelated_base`'s business: refusing is right there, and
    silently rebuilding onto an unrelated line would be worse than either."""
    repo, first, tip = repo_with_two_commits(tmp_path)
    git.run(["checkout", "-q", "-b", "side", first], repo)
    (repo / "c.txt").write_text("three", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "three"], repo)
    side = git.head_sha(repo)
    assert lane.base_moved(str(repo), side, "main") is None


def test_an_unknown_base_branch_falls_back_to_the_checked_out_head(tmp_path):
    """What `load_job` would branch from if it started now, which is the only comparison that terminates."""
    repo, first, tip = repo_with_two_commits(tmp_path)
    assert lane.base_tip(str(repo), "no-such-branch") == tip
    assert lane.base_moved(str(repo), first, "no-such-branch") == tip


def test_a_folder_that_is_not_a_repository_never_claims_the_base_moved(tmp_path):
    assert lane.base_tip(str(tmp_path / "nope"), "main") is None
    assert lane.base_moved(str(tmp_path / "nope"), "a" * 40, "main") is None


# ------------------------------------------------------------------ the remote is what the PR merges into
def repo_with_remote(tmp_path):
    """A repository whose `main` was pushed to a bare remote, as the target repo's is."""
    remote = tmp_path / "remote.git"
    git.run(["init", "-q", "--bare", "-b", "main"], _mk(remote))
    repo, first, tip = repo_with_two_commits(tmp_path)
    git.run(["push", "-q", str(remote), "refs/heads/main:refs/heads/main"], repo)
    return repo, remote, tip


def _mk(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


def advance_remote_only(repo, remote, tmp_path):
    """Somebody merges a pull request on the host: the remote moves, the checkout does not.

    This is the normal case, not a corner one - and the one the first version of `base_moved` missed.
    """
    clone = tmp_path / "theirs"
    git.run(["clone", "-q", str(remote), str(clone)], tmp_path)
    (clone / "merged.txt").write_text("from the merged PR\n", encoding="utf-8")
    git.run(["add", "-A"], clone)
    git.run([*git.IDENT, "commit", "-q", "-m", "merge the first cleanup"], clone)
    git.run(["push", "-q", "origin", "main"], clone)
    return git.head_sha(clone)


def test_a_merge_on_the_remote_moves_the_base_even_though_the_checkout_did_not(tmp_path):
    """experiment_lab, 2026-11-29: local main stayed at 75db9d0875 while the remote went to cdcb7e8121
    with pull request 1's merge, so the second cleanup was verified against a tree that was gone."""
    repo, remote, tip = repo_with_remote(tmp_path)
    landed = advance_remote_only(repo, remote, tmp_path)
    assert git.head_sha(repo) == tip                              # the operator pulled nothing
    assert lane.base_moved(str(repo), tip, "main") is None        # the local answer: "nothing moved"
    got = lane.remote_tip(str(repo), "main", str(remote))
    assert got == landed
    assert lane.base_moved(str(repo), tip, "main", remote=got) == landed


def test_the_fetched_base_is_guardians_own_ref_and_no_branch_is_touched(tmp_path):
    repo, remote, tip = repo_with_remote(tmp_path)
    landed = advance_remote_only(repo, remote, tmp_path)
    lane.remote_tip(str(repo), "main", str(remote))
    assert git.run(["rev-parse", lane.remote_ref("main")], repo) == landed
    assert git.run(["rev-parse", "refs/heads/main"], repo) == tip  # the operator's branch is untouched
    assert git.head_sha(repo) == tip


def test_rebuilding_onto_the_remote_tip_terminates(tmp_path):
    """A rebuild records the commit it reset onto, so the next check compares it with itself."""
    repo, remote, tip = repo_with_remote(tmp_path)
    landed = advance_remote_only(repo, remote, tmp_path)
    got = lane.remote_tip(str(repo), "main", str(remote))
    assert lane.base_moved(str(repo), landed, "main", remote=got) is None


def test_a_remote_behind_a_local_branch_is_not_a_move(tmp_path):
    """Unpushed local commits must not make every cleanup rebuild backwards for ever."""
    repo, remote, tip = repo_with_remote(tmp_path)
    (repo / "local_only.txt").write_text("not pushed\n", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "local only"], repo)
    ahead = git.head_sha(repo)
    got = lane.remote_tip(str(repo), "main", str(remote))
    assert got == tip and lane.base_moved(str(repo), ahead, "main", remote=got) is None


def test_an_unreachable_remote_leaves_the_local_answer(tmp_path):
    repo, first, tip = repo_with_two_commits(tmp_path)
    assert lane.remote_tip(str(repo), "main", str(tmp_path / "no-such-remote.git")) is None
    assert lane.remote_tip(str(repo), "main", None) is None
    assert lane.base_moved(str(repo), first, "main", remote=None) == tip
