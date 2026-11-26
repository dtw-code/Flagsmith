"""Hash-chained, append-only audit log. hash = sha256(prev_hash || canonical(event)).

SQLite triggers reject UPDATE and DELETE. Someone with file access could drop the triggers, so `verify`
re-computes the whole chain and reports the first broken link: the chain detects tampering, the triggers prevent
accidents.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

GENESIS = "0" * 64


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def canonical(event: dict) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, event: dict) -> str:
    return hashlib.sha256((prev_hash + canonical(event)).encode("utf-8")).hexdigest()


def _event_dict(ts, run_id, proposal_id, node, event_type, actor, payload_json) -> dict:
    return {"ts": ts, "run_id": run_id, "proposal_id": proposal_id, "node": node, "event_type": event_type,
            "actor": actor, "payload_json": payload_json}


def append(conn, event_type: str, actor: str, *, run_id: str | None = None, proposal_id: str | None = None,
           node: str | None = None, payload: Any = None, ts: str | None = None) -> int:
    """Append one event. Call inside a transaction (db.txn) so the chain head read and the insert are atomic."""
    from . import db  # local import: db imports audit
    with db.txn(conn):
        last = conn.execute("SELECT hash FROM audit_events ORDER BY event_id DESC LIMIT 1").fetchone()
        prev = last["hash"] if last else GENESIS
        ts = ts or _now()
        payload_json = None if payload is None else json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        h = compute_hash(prev, _event_dict(ts, run_id, proposal_id, node, event_type, actor, payload_json))
        cur = conn.execute(
            "INSERT INTO audit_events(ts,run_id,proposal_id,node,event_type,actor,payload_json,prev_hash,hash)"
            " VALUES (?,?,?,?,?,?,?,?,?)", (ts, run_id, proposal_id, node, event_type, actor, payload_json, prev, h))
        return cur.lastrowid


@dataclass
class VerifyResult:
    ok: bool
    checked: int
    first_bad_event_id: int | None = None
    reason: str = ""

    def __str__(self) -> str:
        return (f"audit chain OK ({self.checked} events)" if self.ok
                else f"audit chain BROKEN at event {self.first_bad_event_id}: {self.reason} (after {self.checked} good events)")


def verify(conn) -> VerifyResult:
    prev = GENESIS
    checked = 0
    last_id = 0
    for row in conn.execute("SELECT * FROM audit_events ORDER BY event_id"):
        if row["event_id"] != last_id + 1:
            return VerifyResult(False, checked, last_id + 1, "missing event (gap in ids)")
        if row["prev_hash"] != prev:
            return VerifyResult(False, checked, row["event_id"], "prev_hash does not match the previous event")
        expected = compute_hash(prev, _event_dict(row["ts"], row["run_id"], row["proposal_id"], row["node"],
                                                  row["event_type"], row["actor"], row["payload_json"]))
        if row["hash"] != expected:
            return VerifyResult(False, checked, row["event_id"], "hash mismatch: event content was changed")
        prev, last_id, checked = row["hash"], row["event_id"], checked + 1
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='audit_events'").fetchone()
    if seq and seq["seq"] > last_id:
        return VerifyResult(False, checked, last_id + 1, "events were removed from the end of the log")
    return VerifyResult(True, checked)


def head(conn) -> tuple[int, str]:
    row = conn.execute("SELECT event_id, hash FROM audit_events ORDER BY event_id DESC LIMIT 1").fetchone()
    return (row["event_id"], row["hash"]) if row else (0, GENESIS)


def show(conn, proposal_id: str) -> list[dict]:
    """Everything recorded about one proposal in order: audit events, action-log rows and approvals."""
    out: list[dict] = []
    for r in conn.execute("SELECT * FROM audit_events WHERE proposal_id=? ORDER BY event_id", (proposal_id,)):
        out.append({"ts": r["ts"], "kind": "event", "type": r["event_type"], "actor": r["actor"], "node": r["node"],
                    "detail": json.loads(r["payload_json"]) if r["payload_json"] else None})
    for r in conn.execute("SELECT * FROM action_log WHERE proposal_id=? ORDER BY action_id", (proposal_id,)):
        out.append({"ts": r["ts"], "kind": "action", "type": f"{r['tool']} {r['status']}", "actor": r["actor"],
                    "node": None, "detail": {"step": r["step_no"], "target": r["target"], "dry_run": bool(r["dry_run"]),
                                             "args": json.loads(r["args_redacted_json"]) if r["args_redacted_json"] else None,
                                             "error": r["error"], "result_ref": r["result_ref"]}})
    out.sort(key=lambda e: e["ts"])
    return out


def show_experiment(conn, experiment_id: int) -> list[dict]:
    """Every audit event about an experiment (evaluations, no-decision reasons, notifications), in order."""
    out = []
    for r in conn.execute("SELECT * FROM audit_events WHERE json_extract(payload_json,'$.experiment_id')=? ORDER BY event_id",
                          (experiment_id,)):
        out.append({"ts": r["ts"], "kind": "event", "type": r["event_type"], "actor": r["actor"], "node": r["node"],
                    "proposal_id": r["proposal_id"], "detail": json.loads(r["payload_json"]) if r["payload_json"] else None})
    return out
