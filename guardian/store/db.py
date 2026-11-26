"""SQLite access for the guardian store. Standard library only, parameterised queries only.

Every proposal state transition writes its audit event in the same transaction as the proposals update.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from . import audit

SCHEMA = Path(__file__).with_name("schema.sql")
BUSY_TIMEOUT_MS = 5000

STATES = (
    "PENDING_APPROVAL", "APPROVED", "ENDING", "SHIFTING", "APPLIED", "VERIFIED", "PARTIAL", "FAILED", "REJECTED",
    "EXPIRED", "SUPERSEDED", "CLEANUP_OFFERED", "CLEANUP_RUNNING", "CLEANUP_FAILED", "PR_PENDING_APPROVAL",
    "PR_RAISED", "PR_MERGED", "FLAG_DELETED",
)
# Statuses in which a proposal is "open": the monitor skips the experiment and creates no second proposal (7.1).
OPEN_STATES = (
    "PENDING_APPROVAL", "APPROVED", "ENDING", "SHIFTING", "APPLIED", "VERIFIED", "PARTIAL", "CLEANUP_OFFERED",
    "CLEANUP_RUNNING", "CLEANUP_FAILED", "PR_PENDING_APPROVAL",   # a cleanup to retry is still open work (`D-I9-09`)
)
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "PENDING_APPROVAL": ("APPROVED", "REJECTED", "EXPIRED", "SUPERSEDED", "FAILED"),
    "APPROVED": ("ENDING", "SHIFTING", "FAILED"),
    "ENDING": ("SHIFTING", "FAILED"),
    "SHIFTING": ("APPLIED", "PARTIAL", "FAILED"),
    "APPLIED": ("VERIFIED", "PARTIAL", "FAILED"),
    "PARTIAL": ("SHIFTING", "VERIFIED", "FAILED"),
    "VERIFIED": ("CLEANUP_OFFERED",),
    # A failed CODE cleanup is retryable: the traffic shift is already VERIFIED and the flag already serves the safe
    # state, so a bad worktree path, a red baseline or a model that returned nothing must not permanently block the
    # flag from ever being cleaned up. `FAILED` stays terminal for a failed ROLLOUT, which must never reach cleanup
    # (`D-I9-09`). Push and PR still need A3, deletion still needs A4.
    "CLEANUP_OFFERED": ("CLEANUP_RUNNING", "REJECTED", "CLEANUP_FAILED"),
    "CLEANUP_RUNNING": ("PR_PENDING_APPROVAL", "CLEANUP_FAILED"),
    "CLEANUP_FAILED": ("CLEANUP_OFFERED",),
    "PR_PENDING_APPROVAL": ("PR_RAISED", "CLEANUP_RUNNING", "REJECTED", "CLEANUP_FAILED"),
    "PR_RAISED": ("PR_MERGED",),
    "PR_MERGED": ("FLAG_DELETED",),
}


class StoreError(Exception):
    pass


class InvalidTransition(StoreError):
    pass


class DuplicateProposal(StoreError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(path: str | Path, synchronous: str = "FULL") -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA synchronous={synchronous}")   # FULL by default: every commit survives an OS crash
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def open_db(path: str | Path, synchronous: str = "FULL") -> sqlite3.Connection:
    return init(connect(path, synchronous))


@contextmanager
def txn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE (serialises writers); a savepoint when already inside a transaction."""
    if conn.in_transaction:
        name = "sp_" + uuid.uuid4().hex[:8]
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        conn.execute(f"RELEASE {name}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _j(obj: Any) -> str | None:
    return None if obj is None else json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


# ------------------------------------------------------------------ runs, evidence, evaluations
def record_run(conn, *, mode: str, policy_version: int, policy_hash: str, run_id: str | None = None) -> str:
    run_id = run_id or "run_" + uuid.uuid4().hex[:12]
    with txn(conn):
        conn.execute("INSERT INTO runs(run_id,started_at,mode,policy_version,policy_hash) VALUES (?,?,?,?,?)",
                     (run_id, now_iso(), mode, policy_version, policy_hash))
        audit.append(conn, "RUN_STARTED", "system", run_id=run_id, payload={"mode": mode, "policy_hash": policy_hash})
    return run_id


def save_evidence(conn, evidence: dict, evidence_hash: str, *, evidence_dir: str | Path, srm_warning: bool | None) -> str:
    """Store the snapshot file and its index row. The file holds experiment, results and exposures (no keys)."""
    evidence_id = "ev_" + evidence_hash[:16]
    d = Path(evidence_dir)
    d.mkdir(parents=True, exist_ok=True)
    ref = d / f"{evidence_hash}.json"
    body = {k: evidence.get(k) for k in ("experiment", "results", "exposures")}
    if not ref.exists():
        ref.write_text(json.dumps(body, sort_keys=True, indent=1), encoding="utf-8")
    res = evidence.get("results") or {}
    with txn(conn):
        conn.execute(
            "INSERT OR IGNORE INTO evidence_snapshots(evidence_id,experiment_id,fetched_at,results_as_of,evidence_hash,srm_warning,raw_ref)"
            " VALUES (?,?,?,?,?,?,?)",
            (evidence_id, (evidence.get("experiment") or {}).get("id"), now_iso(), res.get("as_of"), evidence_hash,
             None if srm_warning is None else int(srm_warning), str(ref)))
    return evidence_id


def save_evaluation(conn, *, run_id: str | None, experiment_id: int, evidence_id: str | None, verdict: str, priority: str,
                    reasons: list, thresholds: dict, policy_version: int, consecutive_count: int,
                    prior_consecutive: int = 0, winner_seen: bool = False, policy_hash: str | None = None,
                    notes: dict | None = None) -> int:
    with txn(conn):
        cur = conn.execute(
            "INSERT INTO evaluations(run_id,experiment_id,evidence_id,verdict,priority,reasons_json,thresholds_json,"
            "policy_version,consecutive_count,created_at,prior_consecutive,winner_seen,policy_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, experiment_id, evidence_id, verdict, priority, _j(reasons), _j(thresholds), policy_version,
             consecutive_count, now_iso(), prior_consecutive, int(winner_seen), policy_hash))
        audit.append(conn, "EVALUATED", "system", run_id=run_id,
                     payload={"experiment_id": experiment_id, "verdict": verdict, "priority": priority,
                              "reasons": reasons, "evidence_id": evidence_id, "consecutive_count": consecutive_count,
                              **(notes or {})})
        return cur.lastrowid


def last_evaluation(conn, experiment_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM evaluations WHERE experiment_id=? ORDER BY eval_id DESC LIMIT 1",
                        (experiment_id,)).fetchone()


# ------------------------------------------------------------------ proposals
def create_proposal(conn, *, kind: str, experiment_id: int, environment_id: int, feature_id: int, feature_name: str,
                    verdict: str, priority: str, candidates: list | None = None, from_state: dict | None = None,
                    to_state: dict | None = None, plan: list | None = None, plan_hash: str | None = None,
                    evidence_id: str | None = None, evidence_hash: str | None = None, dedupe_key: str | None = None,
                    expires_at: str | None = None, actor: str = "system", run_id: str | None = None,
                    proposal_id: str | None = None) -> str:
    proposal_id = proposal_id or "prop_" + uuid.uuid4().hex[:12]
    ts = now_iso()
    try:
        with txn(conn):
            conn.execute(
                "INSERT INTO proposals(proposal_id,kind,experiment_id,environment_id,feature_id,feature_name,verdict,priority,"
                "status,candidates_json,from_state_json,to_state_json,plan_json,plan_hash,evidence_id,evidence_hash,dedupe_key,"
                "created_at,updated_at,expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (proposal_id, kind, experiment_id, environment_id, feature_id, feature_name, verdict, priority,
                 "PENDING_APPROVAL", _j(candidates), _j(from_state), _j(to_state), _j(plan), plan_hash, evidence_id,
                 evidence_hash, dedupe_key, ts, ts, expires_at))
            audit.append(conn, "PROPOSAL_CREATED", actor, run_id=run_id, proposal_id=proposal_id,
                         payload={"kind": kind, "experiment_id": experiment_id, "verdict": verdict, "priority": priority,
                                  "dedupe_key": dedupe_key, "evidence_hash": evidence_hash})
    except sqlite3.IntegrityError as e:
        if "dedupe_key" in str(e):
            raise DuplicateProposal(dedupe_key) from e
        raise
    return proposal_id


def get_proposal(conn, proposal_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()


def open_proposal_for(conn, experiment_id: int) -> sqlite3.Row | None:
    marks = ",".join("?" * len(OPEN_STATES))
    return conn.execute(f"SELECT * FROM proposals WHERE experiment_id=? AND status IN ({marks}) ORDER BY created_at DESC LIMIT 1",
                        (experiment_id, *OPEN_STATES)).fetchone()


def list_open(conn) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(OPEN_STATES))
    return conn.execute(f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY "
                        "CASE priority WHEN 'HIGH' THEN 0 ELSE 1 END, created_at", OPEN_STATES).fetchall()


def update_proposal_fields(conn, proposal_id: str, **fields: Any) -> None:
    allowed = {"chosen_variation", "from_state_json", "to_state_json", "plan_json", "plan_hash", "evidence_id",
               "evidence_hash", "expires_at"}
    bad = set(fields) - allowed
    if bad:
        raise StoreError(f"cannot update fields {sorted(bad)}")
    sets = ",".join(f"{k}=?" for k in fields)
    with txn(conn):
        conn.execute(f"UPDATE proposals SET {sets}, updated_at=? WHERE proposal_id=?",
                     (*fields.values(), now_iso(), proposal_id))


def transition(conn, proposal_id: str, new_status: str, *, actor: str, node: str | None = None,
               payload: dict | None = None, run_id: str | None = None) -> None:
    """State change plus its audit event, atomically."""
    if new_status not in STATES:
        raise InvalidTransition(f"unknown status {new_status}")
    with txn(conn):
        row = get_proposal(conn, proposal_id)
        if row is None:
            raise StoreError(f"no proposal {proposal_id}")
        old = row["status"]
        if new_status not in TRANSITIONS.get(old, ()):
            raise InvalidTransition(f"{old} -> {new_status} is not allowed")
        conn.execute("UPDATE proposals SET status=?, updated_at=? WHERE proposal_id=?", (new_status, now_iso(), proposal_id))
        audit.append(conn, f"STATE_{new_status}", actor, run_id=run_id, proposal_id=proposal_id, node=node,
                     payload={"from": old, "to": new_status, **(payload or {})})


# ------------------------------------------------------------------ approvals
def record_approval(conn, *, proposal_id: str, gate: str, decision: str, actor: str, comment: str | None = None,
                    token_hash: str | None = None, issued_at: str | None = None, expires_at: str | None = None,
                    typed_ok: bool | None = None, run_id: str | None = None) -> int:
    with txn(conn):
        cur = conn.execute(
            "INSERT INTO approvals(proposal_id,gate,decision,actor,comment,token_hash,issued_at,expires_at,typed_ok)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (proposal_id, gate, decision, actor, comment, token_hash, issued_at, expires_at,
             None if typed_ok is None else int(typed_ok)))
        audit.append(conn, "APPROVAL_DECISION", actor, run_id=run_id, proposal_id=proposal_id,
                     payload={"gate": gate, "decision": decision, "token_hash": token_hash, "typed_ok": typed_ok})
        return cur.lastrowid


# ------------------------------------------------------------------ action log
def log_action(conn, *, proposal_id: str | None, step_no: int | None, actor: str, tool: str, target: str | None,
               args_redacted: Any, idempotency_key: str, status: str, dry_run: bool, result_ref: str | None = None,
               error: str | None = None, duration_ms: int | None = None) -> int:
    with txn(conn):
        cur = conn.execute(
            "INSERT INTO action_log(ts,proposal_id,step_no,actor,tool,target,args_redacted_json,idempotency_key,status,"
            "dry_run,result_ref,error,duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now_iso(), proposal_id, step_no, actor, tool, target, _j(args_redacted), idempotency_key, status,
             int(dry_run), result_ref, error, duration_ms))
        return cur.lastrowid


def idempotency_state(conn, key: str) -> dict:
    """succeeded: an outcome SUCCEEDED exists. unresolved: the last row is STARTED (crash mid-call)."""
    rows = conn.execute("SELECT status, result_ref FROM action_log WHERE idempotency_key=? ORDER BY action_id", (key,)).fetchall()
    succeeded = [r for r in rows if r["status"] == "SUCCEEDED"]
    return {"succeeded": bool(succeeded), "result_ref": succeeded[-1]["result_ref"] if succeeded else None,
            "unresolved": bool(rows) and rows[-1]["status"] == "STARTED", "rows": len(rows)}
