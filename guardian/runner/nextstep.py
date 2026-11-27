"""What the runner does with a proposal in each state. Only existing graph entry points: no business logic here.

A state missing from this table is a bug, and `tests/unit/test_runner.py` fails on it: a new state must make someone decide
what the runner does with it.
"""
from __future__ import annotations

from ..store import db

REVIEW, CLEANUP, FINISH = "review", "cleanup", "finish"

NEXT_STEP: dict[str, str | None] = {
    "PENDING_APPROVAL": REVIEW,          # A1 ask
    "APPROVED": REVIEW,                  # crash recovery: resume apply / dry-run preview
    "ENDING": REVIEW,
    "SHIFTING": REVIEW,
    "APPLIED": REVIEW,
    "PARTIAL": REVIEW,                   # resumes the approved plan; never a new write without the stored approval
    "VERIFIED": CLEANUP,                 # offers cleanup: A2 ask
    "CLEANUP_OFFERED": CLEANUP,          # A2 ask
    "CLEANUP_RUNNING": CLEANUP,          # worktree edits, then the A3 ask
    "PR_PENDING_APPROVAL": CLEANUP,      # A3 ask
    "PR_RAISED": FINISH,                 # read-only poll for the merge a person does on GitHub; moves to PR_MERGED
    "PR_MERGED": FINISH,                 # A4 ask
    # Nothing to run. CLEANUP_FAILED is retryable by design but a retry is a person's call, never a loop.
    "CLEANUP_FAILED": None, "FAILED": None, "REJECTED": None, "EXPIRED": None, "SUPERSEDED": None, "FLAG_DELETED": None,
}

# What each state is waiting for, for the proposals view.
WAITING_FOR = {
    "PENDING_APPROVAL": "your decision (A1)", "VERIFIED": "the runner (offering cleanup)",
    "CLEANUP_OFFERED": "your decision (A2)", "CLEANUP_RUNNING": "the runner (editing in a worktree)",
    "PR_PENDING_APPROVAL": "your decision (A3)", "PR_RAISED": "you to merge the pull request on GitHub",
    "PR_MERGED": "your decision (A4)", "CLEANUP_FAILED": "you: the cleanup failed and needs a look",
    "APPROVED": "the runner", "ENDING": "the runner", "SHIFTING": "the runner", "APPLIED": "the runner",
    "PARTIAL": "the runner (retrying the approved plan)",
}
TERMINAL = ("FAILED", "REJECTED", "EXPIRED", "SUPERSEDED", "FLAG_DELETED")


def missing_states() -> list[str]:
    return [s for s in db.STATES if s not in NEXT_STEP]
