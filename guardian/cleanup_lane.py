"""One cleanup reaches a pull request at a time, per target repository.

Two experiments can cross A3 in the same tick. Nothing in the cleanup graph knew that, and what it
produced was two pull requests that each looked green and were not:

 * both jobs branch from the SAME commit, because `load_job` takes `git.head_sha` of the target repo
   and the guardian never moves it;
 * each baseline, each verification, each diff and each residual-reference list therefore describes
   the pre-merge tree, so the "N tests passed" a person reads at A3 is evidence about branch + base,
   never about branch + base + the OTHER cleanup;
 * once the first pull request lands, the second one's whole A3 evidence is about a tree that no
   longer exists, and where the two flags' locality bands meet in one file the two branches conflict
   on top of that.

Locality and `touches_other_flag` in `cleanup.validate` already stop one cleanup from deleting
another flag's code, so this was never silent corruption of each other's reads. It was an
unverified COMBINATION presented as two verified changes.

So A3 is a queue, not a race. The first cleanup to reach the gate holds the lane for its repository;
every other cleanup for that repository waits, visibly, and is rebuilt on the new base once the
first one lands. Nothing is auto-approved and nothing is merged here: the lane only decides which
cleanup is allowed to ask.
"""
from __future__ import annotations

from .adapters import git

# A proposal in one of these states owns its repository's pull-request lane: the A3 question is open,
# or the branch is pushed and the pull request is waiting for a person to merge it. PR_MERGED does not
# hold the lane - the code is in the base branch by then, so the next cleanup can honestly build on it
# while the flag deletion (A4) runs on its own.
LANE_STATES = ("PR_PENDING_APPROVAL", "PR_RAISED")


def holder(conn, repo: str, exclude_pid: str | None = None) -> dict | None:
    """The cleanup that holds `repo`'s pull-request lane, or None. Oldest proposal first, as the runner steps them."""
    rows = conn.execute(
        "SELECT j.proposal_id, j.job_id, j.branch, p.feature_name, p.status, p.experiment_id, p.created_at, "
        "  (SELECT pr_number FROM pull_requests WHERE job_id=j.job_id ORDER BY rowid DESC LIMIT 1) AS pr_number, "
        "  (SELECT pr_url    FROM pull_requests WHERE job_id=j.job_id ORDER BY rowid DESC LIMIT 1) AS pr_url, "
        "  (SELECT status    FROM pull_requests WHERE job_id=j.job_id ORDER BY rowid DESC LIMIT 1) AS pr_status "
        "FROM cleanup_jobs j JOIN proposals p ON p.proposal_id = j.proposal_id "
        f"WHERE j.repo = ? AND p.status IN ({','.join('?' * len(LANE_STATES))}) "
        "ORDER BY p.created_at, p.proposal_id", (repo, *LANE_STATES)).fetchall()
    for r in rows:
        # A pull request closed without merging must not hold the repository for ever: its proposal
        # stays PR_RAISED, because reopening or retrying it is a person's call, but nothing else on
        # that repository should wait on a decision that has already been made. `finish_graph` is what
        # records the closure.
        if r["proposal_id"] != exclude_pid and r["pr_status"] != "CLOSED":
            return dict(r)
    return None


def queued_behind(conn, repo: str, exclude_pid: str | None = None) -> list[dict]:
    """Cleanups for `repo` that have a committed branch and are waiting for the lane. For the A3 evidence lines."""
    rows = conn.execute(
        "SELECT j.proposal_id, p.feature_name FROM cleanup_jobs j JOIN proposals p ON p.proposal_id = j.proposal_id "
        "WHERE j.repo = ? AND p.status = 'CLEANUP_RUNNING' AND j.status = 'COMMITTED' "
        "ORDER BY p.created_at, p.proposal_id", (repo,)).fetchall()
    return [dict(r) for r in rows if r["proposal_id"] != exclude_pid]


def waiting_text(held: dict) -> str:
    """Why this cleanup is not asking yet. Says what it is waiting for and what will happen next."""
    what = (f"pull request #{held['pr_number']} is open" if held.get("pr_number")
            else "its A3 approval is still open")
    return (f"the cleanup of {held['feature_name']} ({held['proposal_id']}) holds this repository: {what}. "
            "Two cleanups branched from the same commit are each verified without the other, so this one waits "
            "rather than offer a pull request whose tests were run against a tree that is about to change. "
            "When that one lands it is rebuilt on the new base and asks then.")


def base_tip(repo: str, base_branch: str) -> str | None:
    """What a cleanup would branch from locally. None when the repository cannot say.

    The local base branch, or the checked-out HEAD when there is no such ref - which is exactly what
    `load_job` reads. This is only half the answer: see `remote_tip`.
    """
    # OSError as well as GitError: a repo path that is gone makes subprocess raise before git runs at
    # all (NotADirectoryError on Windows), and a cleanup must hold at its gate in that case, not crash.
    try:
        return git.run(["rev-parse", f"refs/heads/{base_branch}"], repo)
    except (git.GitError, OSError):
        pass
    try:
        return git.head_sha(repo)
    except (git.GitError, OSError):
        return None


def remote_ref(base_branch: str) -> str:
    return f"refs/guardian/base-{base_branch}"


def remote_tip(repo: str, base_branch: str, remote_url: str | None, token: str | None = None) -> str | None:
    """What the pull request would really merge into: the base branch ON THE REMOTE. None if it cannot be read.

    This is the half that matters and the half the first version of this module got wrong. A pull
    request is merged on GitHub, which does not move the operator's checkout, so the local base branch
    can sit on the commit the cleanup was built on for ever while the remote has moved on. That is not
    a corner case - it is what normally happens, and on 2026-11-29 it is exactly what happened here:
    `experiment_lab` local main stayed at 75db9d0875 while the remote went to cdcb7e8121 with pull
    request 1's merge, so the quiz_timer cleanup was verified against a tree that was already gone and
    pull request 2 landed in a conflict on `tests/test_flags_client.py`.

    Fetched into a ref of guardian's own (`refs/guardian/base-<branch>`), never into the operator's
    branches: nothing they have checked out is touched, and the commit's objects are then in the
    repository so a rebuild can reset onto it without them pulling anything. Read-only and best
    effort - a network that is not there leaves the local answer, which is what this did before.
    """
    if not remote_url:
        return None
    ref = remote_ref(base_branch)
    try:
        git.run(["fetch", "--no-tags", "-q", remote_url, f"+refs/heads/{base_branch}:{ref}"], repo,
                timeout=300, env=git.auth_env(remote_url, token))
        return git.run(["rev-parse", ref], repo)
    except (git.GitError, OSError):
        return None


def is_ancestor(repo: str, older: str, newer: str) -> bool:
    try:
        git.run(["merge-base", "--is-ancestor", older, newer], repo)
        return True
    except (git.GitError, OSError):
        return False


def base_moved(repo: str, base_sha: str, base_branch: str, remote: str | None = None) -> str | None:
    """The commit this cleanup was built and verified on is no longer the tip of its base. Returns the new tip.

    The remote is preferred, because that is what the pull request merges into; the local branch is the
    fallback for a repository with no remote to ask. A candidate is only accepted when the old base is
    an ANCESTOR of it: a base that has diverged is `cleanup_graph.unrelated_base`'s business and must
    never be quietly rebuilt onto, and a remote that is BEHIND a local branch with unpushed commits is
    not a move either.

    It terminates: a rebuild resets onto the commit returned here and records it as the new `base_sha`,
    so the next call compares that commit with itself and answers None.
    """
    for cand in (remote, base_tip(repo, base_branch)):
        if cand and cand != base_sha and is_ancestor(repo, base_sha, cand):
            return cand
    return None


def ahead_of(repo: str, base_sha: str, tip: str) -> int:
    """How many commits the new tip adds. For the message only; 0 when git cannot say."""
    try:
        return int(git.run(["rev-list", "--count", f"{base_sha}..{tip}"], repo) or 0)
    except (git.GitError, OSError, ValueError):
        return 0
