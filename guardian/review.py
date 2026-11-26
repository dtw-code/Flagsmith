"""Drivers for the two interactive graphs: run to the gate, ask the channel, resume with the answer.

The checkpointer (SQLite file) holds where a graph stopped, so a crash or a closed terminal loses nothing: running the
command again continues from the last checkpoint. The proposals table stays the source of truth.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .channels.base import Abort
from .graphs.monitor import Runtime
from .graphs.proposal import build_proposal_graph
from .store import db

FRESH = {"outcome": None, "reason": None, "verdict": None, "request": None, "decision": None}
CLEANUP_FRESH = {"outcome": None, "reason": None, "stage": None, "request": None, "decision": None}
FINISH_FRESH = {"outcome": None, "reason": None, "request": None, "decision": None}
MAX_ATTEMPTS = 3          # invalid answers (wrong phrase, no choice) are asked again this many times


def open_checkpointer(path: str | Path) -> SqliteSaver:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    return SqliteSaver(conn)


def _drive(rt: Runtime, app, thread: str, proposal_id: str, fresh: dict, max_attempts: int) -> dict:
    try:
        return _drive_inner(rt, app, thread, proposal_id, fresh, max_attempts)
    finally:
        try:
            app.checkpointer.conn.close()                                  # release the file (Windows keeps it locked otherwise)
        except Exception:  # noqa: BLE001
            pass


def _drive_inner(rt: Runtime, app, thread: str, proposal_id: str, fresh: dict, max_attempts: int) -> dict:
    cfg = {"configurable": {"thread_id": thread}, "recursion_limit": 100}
    if app.get_state(cfg).next:                                    # a run was interrupted or crashed: continue it
        result = app.invoke(None, cfg, durability="sync")
    else:
        run_id = db.record_run(rt.conn, mode=rt.gateway.mode, policy_version=rt.policy.policy_version, policy_hash=rt.policy.policy_hash())
        result = app.invoke({"proposal_id": proposal_id, "run_id": run_id, **fresh}, cfg, durability="sync")
    attempts = 0
    while True:
        pending = result.get("__interrupt__")
        if pending:
            try:
                decision = rt.channel.ask(pending[0].value)
            except Abort:
                return {**app.get_state(cfg).values, "outcome": "aborted", "reason": "no decision given; proposal stays pending"}
            result = app.invoke(Command(resume=decision), cfg, durability="sync")
            continue
        if result.get("outcome") == "invalid" and attempts < max_attempts - 1:
            attempts += 1
            rt.channel.notify(_msg(proposal_id, "Decision not accepted", result.get("reason") or ""))
            result = app.invoke({"proposal_id": proposal_id, "run_id": result["run_id"], **fresh}, cfg, durability="sync")
            continue
        return result


def run_review(rt: Runtime, proposal_id: str, *, checkpoint_path: str | Path = ".guardian/checkpoints.db",
               max_attempts: int = MAX_ATTEMPTS) -> dict:
    """A1: rollout or rollback approval and execution. Returns the final graph state (outcome, reason)."""
    app = build_proposal_graph(rt, open_checkpointer(checkpoint_path))
    return _drive(rt, app, proposal_id, proposal_id, FRESH, max_attempts)


def run_cleanup(rt: Runtime, proposal_id: str, *, checkpoint_path: str | Path = ".guardian/checkpoints.db",
                max_attempts: int = MAX_ATTEMPTS) -> dict:
    """A2 and A3: flag cleanup in a working copy, then the PR approval."""
    from .cleanup_graph import build_cleanup_graph
    app = build_cleanup_graph(rt, open_checkpointer(checkpoint_path))
    return _drive(rt, app, f"cleanup:{proposal_id}", proposal_id, CLEANUP_FRESH, max_attempts)


def run_finish(rt: Runtime, proposal_id: str, *, checkpoint_path: str | Path = ".guardian/checkpoints.db",
               max_attempts: int = MAX_ATTEMPTS) -> dict:
    """A4: delete the Flagsmith flag, after the PR was merged by a person and the merged code no longer reads it."""
    from .finish_graph import build_finish_graph
    app = build_finish_graph(rt, open_checkpointer(checkpoint_path))
    return _drive(rt, app, f"finish:{proposal_id}", proposal_id, FINISH_FRESH, max_attempts)


def _msg(proposal_id: str, title: str, body: str):
    from .channels.base import Message
    return Message("info", title, body, proposal_id)
