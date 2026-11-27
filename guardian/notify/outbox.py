"""The outbox: a notice is a row, drained by the runner, never sent inline.

Why a table and not a call at the point the thing happened:

* **A send must never affect the work.** `AskStore.open` runs inside the transaction that records a
  gate. An HTTP call there could block the worker for a socket timeout, or fail and roll the ask back
  - so the system would be unable to ask a person because Slack was down. Enqueuing is a local write.
* **A restart must not send twice.** `(kind, ref)` is unique, so the second enqueue of the same ask is
  a no-op in SQLite rather than a judgement in Python. This is the same reasoning as the action log's
  idempotency key: the database, not the process, remembers.
* **A failure must be visible.** Attempts, the next try and the last error are columns, so the home
  page can say "3 sent, last failure 10:42" instead of the operator wondering.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

from ..store import audit, db

KINDS = ("ask", "alert", "reminder", "info")

# A transient failure is retried on this ladder (seconds), then given up on. Six tries spans ~15
# minutes, which covers a restart or a brief Slack outage; past that a person is better served by the
# home page's red line than by a message arriving an hour late.
BACKOFF = (30.0, 60.0, 120.0, 240.0, 480.0)
MAX_ATTEMPTS = len(BACKOFF) + 1
DRAIN_LIMIT = 20                    # per tick: a burst of notices must not starve the proposals
TEXT_LIMIT = 2800                   # Slack's own limit is 3000; leave room


class SendError(Exception):
    """The sink could not deliver this message, and trying again later may work (timeout, 5xx, 429)."""

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class PermanentError(SendError):
    """Trying again cannot help: a bad token, a channel that does not exist, a message Slack refuses."""


@dataclass
class Sent:
    """What a sink returns. `ts` is the message timestamp, which a later reply threads under."""
    ts: str | None = None


class Sink(Protocol):
    def send(self, text: str, *, thread_ts: str | None = None) -> Sent: ...


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Outbox:
    """Rows in, rows out. It knows nothing about Slack: a sink is anything with `send`.

    `kinds` is what the operator switched on. A notice of a kind that is off is dropped at enqueue
    rather than filtered at send, so the table only ever holds messages someone asked for.
    """

    def __init__(self, conn: sqlite3.Connection, *, kinds: tuple[str, ...] | list[str] = KINDS,
                 scrub: Callable[[str], str] | None = None, now: Callable[[], datetime] | None = None):
        self.conn = conn
        self.kinds = tuple(k for k in kinds if k in KINDS)
        self.scrub = scrub or (lambda s: s)
        self.now = now or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ enqueue
    def enabled(self, kind: str) -> bool:
        return kind in self.kinds

    def enqueue(self, kind: str, ref: str, text: str, *, proposal_id: str | None = None,
                thread_ref: tuple[str, str] | None = None) -> int | None:
        """Queue one notice. Returns None when the kind is off or the same `(kind, ref)` is already queued.

        Never raises on a duplicate: the caller is a graph or a gate recording that something happened,
        and it must not care whether a message was queued before.
        """
        if kind not in KINDS:
            raise ValueError(f"unknown notice kind {kind!r}; known: {list(KINDS)}")
        if not self.enabled(kind):
            return None
        body = self.scrub(str(text))[:TEXT_LIMIT]
        thread = f"{thread_ref[0]}:{thread_ref[1]}" if thread_ref else None
        now = _iso(self.now())
        try:
            with db.txn(self.conn):
                cur = self.conn.execute(
                    "INSERT INTO outbound_notices(kind,ref,proposal_id,text,thread_ref,status,attempts,created_at,next_try_at)"
                    " VALUES (?,?,?,?,?,'pending',0,?,?)",
                    (kind, str(ref), proposal_id, body, thread, now, now))
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:      # unique (kind, ref): already queued, by this process or a previous one
            return None

    # ------------------------------------------------------------------ reads
    def get(self, kind: str, ref: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM outbound_notices WHERE kind=? AND ref=?", (kind, str(ref))).fetchone()

    def due(self, limit: int = DRAIN_LIMIT) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM outbound_notices WHERE status='pending' AND (next_try_at IS NULL OR next_try_at<=?)"
            " ORDER BY id LIMIT ?", (_iso(self.now()), limit)).fetchall()

    def counts(self) -> dict[str, Any]:
        """What the home page shows: how many went out, how many wait, and the last thing that broke."""
        rows = self.conn.execute("SELECT status, COUNT(*) n FROM outbound_notices GROUP BY status").fetchall()
        out: dict[str, Any] = {"sent": 0, "pending": 0, "failed": 0}
        out.update({r["status"]: r["n"] for r in rows})
        last = self.conn.execute(
            "SELECT error, COALESCE(sent_at, next_try_at, created_at) at FROM outbound_notices"
            " WHERE error IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        # `last_error_time`, not `last_error_at`: that spelling is a Flagsmith payload key, and
        # `test_mapping_locality` rightly refuses to let a module outside `mapping.py` name one.
        out["last_error"], out["last_error_time"] = (last["error"], last["at"]) if last else (None, None)
        return out

    # ------------------------------------------------------------------ drain
    def _thread_ts(self, row: sqlite3.Row) -> str | None:
        """The parent's message timestamp, if it has one.

        A reply whose parent never made it out is sent on its own rather than held: the point of a
        withdrawal or a reminder is that a person reads it, and a thread is a nicety.
        """
        if not row["thread_ref"]:
            return None
        kind, _, ref = str(row["thread_ref"]).partition(":")
        parent = self.get(kind, ref)
        return parent["message_ts"] if parent and parent["status"] == "sent" else None

    def _sent(self, row: sqlite3.Row, ts: str | None) -> None:
        with db.txn(self.conn):
            self.conn.execute("UPDATE outbound_notices SET status='sent', sent_at=?, message_ts=?, attempts=attempts+1,"
                              " next_try_at=NULL, error=NULL WHERE id=?", (_iso(self.now()), ts, row["id"]))
            audit.append(self.conn, "NOTICE_SENT", "runner", proposal_id=row["proposal_id"],
                         payload={"id": row["id"], "kind": row["kind"], "ref": row["ref"], "threaded": ts is not None})

    def _failed(self, row: sqlite3.Row, err: SendError) -> str:
        """Record one failure. Permanent or out of tries -> `failed`; otherwise back off and stay pending."""
        attempts = int(row["attempts"]) + 1
        text = str(err)[:300]
        if isinstance(err, PermanentError) or attempts >= MAX_ATTEMPTS:
            with db.txn(self.conn):
                self.conn.execute("UPDATE outbound_notices SET status='failed', attempts=?, next_try_at=NULL, error=?"
                                  " WHERE id=?", (attempts, text, row["id"]))
                audit.append(self.conn, "NOTICE_FAILED", "runner", proposal_id=row["proposal_id"],
                             payload={"id": row["id"], "kind": row["kind"], "ref": row["ref"], "attempts": attempts,
                                      "permanent": isinstance(err, PermanentError), "error": text})
            return "failed"
        delay = err.retry_after if err.retry_after is not None else BACKOFF[min(attempts - 1, len(BACKOFF) - 1)]
        with db.txn(self.conn):
            self.conn.execute("UPDATE outbound_notices SET attempts=?, next_try_at=?, error=? WHERE id=?",
                              (attempts, _iso(self.now() + timedelta(seconds=float(delay))), text, row["id"]))
        return "deferred"

    def drain(self, sink: Sink | None, limit: int = DRAIN_LIMIT) -> dict[str, int]:
        """Send what is due. **Never raises**: the caller is the runner tick, and notifying must not break it.

        A sink that blows up in a way it did not declare is treated as transient, because the one thing
        worse than a late message is a runner that stops driving proposals because Slack misbehaved.
        """
        tally = {"sent": 0, "failed": 0, "deferred": 0}
        if sink is None:
            return tally
        for row in self.due(limit):
            try:
                result = sink.send(row["text"], thread_ts=self._thread_ts(row))
            except SendError as e:
                tally[self._failed(row, e)] += 1
                continue
            except Exception as e:  # noqa: BLE001  (an undeclared sink failure is transient by default)
                tally[self._failed(row, SendError(f"{type(e).__name__}: {e}"))] += 1
                continue
            try:
                self._sent(row, getattr(result, "ts", None))
                tally["sent"] += 1
            except sqlite3.Error as e:      # it went out; losing the record would resend it, so say so loudly
                audit.append(self.conn, "NOTICE_SENT_UNRECORDED", "runner", proposal_id=row["proposal_id"],
                             payload={"id": row["id"], "kind": row["kind"], "error": str(e)[:200]})
        return tally
