"""Pending asks: the gates, as rows. A graph that needs a person records an ask and pauses; the UI answers it.

The row holds exactly what the person is shown (the graph's ApprovalRequest). Answering it never mints anything: it
builds the same channel-neutral ApprovalDecision the terminal would, and the gate in the graph mints the token as always.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from ..channels.base import Abort, Message
from ..store import audit, db
from ..web.channel import DecisionRefused, build_decision

# The proposal states in which a gate is legitimately open. An ask whose proposal is anywhere else is withdrawn.
# A2 is asked while the proposal is VERIFIED or CLEANUP_OFFERED (the graph moves it on the way), A3 while it is
# CLEANUP_RUNNING or PR_PENDING_APPROVAL.
GATE_STATES = {"A1": ("PENDING_APPROVAL",), "A2": ("VERIFIED", "CLEANUP_OFFERED"),
               "A3": ("CLEANUP_RUNNING", "PR_PENDING_APPROVAL"), "A4": ("PR_MERGED",)}
KINDS = {"A2": "worktree", "A3": "pr", "A4": "delete"}


def current_approver(request: Any = None) -> str:
    """Who is answering: the GitHub login the web layer verified, or the local stub when login is off (localhost only)."""
    user = getattr(getattr(request, "state", None), "user", None)
    return str(user) if user else "local-operator"


def kind_of(req: dict) -> str:
    if req["gate"] == "A1":
        return "rollback" if req.get("kind") == "ROLLBACK" else "rollout"
    return KINDS.get(req["gate"], "rollout")


def plan_digest(req: dict) -> str:
    return hashlib.sha256(json.dumps(req.get("plan_hashes") or {}, sort_keys=True).encode()).hexdigest()


class Waiting(Abort):
    """The graph asked and nobody has answered yet. Raised through the existing `Abort` path, so nothing is decided."""


class AskRefused(Exception):
    """The answer cannot be accepted. The ask stays open (unless it was withdrawn); the message is shown to the person."""


@dataclass
class Answer:
    ok: bool
    message: str
    duplicate: bool = False


class AskStore:
    """`outbox` and `notices` are optional, and the web UI builds an `AskStore` without them: answering
    an ask sends nothing. Only the runner, which is what *opens* asks, notifies."""

    def __init__(self, conn: sqlite3.Connection, scrub=None, *, outbox=None, notices=None):
        self.conn = conn
        self.scrub = scrub or (lambda s: s)
        self.outbox = outbox
        self.notices = notices

    # ------------------------------------------------------------------ reads
    def get(self, ask_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM pending_asks WHERE id=?", (ask_id,)).fetchone()

    def open_asks(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM pending_asks WHERE status='open' ORDER BY id").fetchall()

    def active(self, proposal_id: str, gate: str | None = None) -> sqlite3.Row | None:
        """The open ask, or an answered one the graph has not taken yet."""
        q = "SELECT * FROM pending_asks WHERE proposal_id=? AND (status='open' OR (status='answered' AND consumed_at IS NULL))"
        a: list = [proposal_id]
        if gate:
            q, a = q + " AND gate=?", a + [gate]
        return self.conn.execute(q + " ORDER BY id DESC LIMIT 1", a).fetchone()

    def for_proposal(self, proposal_id: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM pending_asks WHERE proposal_id=? ORDER BY id", (proposal_id,)).fetchall()

    # ------------------------------------------------------------------ writes by the runner
    def open(self, req: dict, note: str | None = None) -> int:
        payload = self.scrub(json.dumps(req, sort_keys=True, default=str))
        with db.txn(self.conn):
            cur = self.conn.execute(
                "INSERT INTO pending_asks(proposal_id,gate,kind,payload_json,plan_hash,evidence_hash,status,created_at,note)"
                " VALUES (?,?,?,?,?,?,'open',?,?)",
                (req["proposal_id"], req["gate"], kind_of(req), payload, plan_digest(req), req["evidence_hash"], db.now_iso(), note))
            audit.append(self.conn, "ASK_OPENED", "runner", proposal_id=req["proposal_id"],
                         payload={"ask_id": cur.lastrowid, "gate": req["gate"], "kind": kind_of(req),
                                  "plan_hash": plan_digest(req)[:16], "evidence_hash": str(req["evidence_hash"])[:16]})
            # Queued inside the ask's own transaction, so a notice can never outlive an ask that rolled
            # back. It is only a local INSERT: the send happens later, in the runner's drain, which is
            # what keeps a Slack outage from stopping the system asking a person (K1).
            self._notify_open(cur.lastrowid, req)
        return cur.lastrowid

    def _notify_open(self, ask_id: int, req: dict) -> None:
        if self.outbox is None or self.notices is None:
            return
        from ..notify import slack
        self.outbox.enqueue("ask", str(ask_id),
                            slack.ask_text(req, ask_id, public_url=self.notices.public_url, mode=req.get("mode")),
                            proposal_id=req["proposal_id"])

    def withdraw(self, ask_id: int, reason: str) -> bool:
        with db.txn(self.conn):
            cur = self.conn.execute("UPDATE pending_asks SET status='withdrawn', note=? WHERE id=? AND status='open'", (reason, ask_id))
            if cur.rowcount:
                row = self.get(ask_id)
                audit.append(self.conn, "ASK_WITHDRAWN", "runner", proposal_id=row["proposal_id"],
                             payload={"ask_id": ask_id, "gate": row["gate"], "reason": reason})
                self._notify_withdrawn(row, reason)
            return bool(cur.rowcount)

    def _notify_withdrawn(self, row: sqlite3.Row, reason: str) -> None:
        """A reply under the notice that announced the ask.

        Without it the channel holds a link to a page with no question on it, and the reader cannot
        tell whether they missed their chance or something broke. It rides the `ask` kind rather than
        `info`, because it is part of the same question's life, not a nice-to-know.
        """
        if self.outbox is None or self.notices is None:
            return
        from ..notify import slack
        req = json.loads(row["payload_json"])
        self.outbox.enqueue("ask", f"{row['id']}:withdrawn",
                            slack.withdrawn_text(req, row["id"], reason),
                            proposal_id=row["proposal_id"], thread_ref=("ask", str(row["id"])))

    def consume(self, ask_id: int) -> None:
        self.conn.execute("UPDATE pending_asks SET consumed_at=? WHERE id=? AND consumed_at IS NULL", (db.now_iso(), ask_id))

    def answerable(self) -> list[sqlite3.Row]:
        """Every ask `active()` can return: open, or answered and not yet taken by a graph."""
        return self.conn.execute(
            "SELECT * FROM pending_asks WHERE status='open' OR (status='answered' AND consumed_at IS NULL) "
            "ORDER BY id").fetchall()

    def withdraw_orphans(self) -> int:
        """An ask whose proposal left the gate's state must not stay answerable - nor keep being offered
        to the runner.

        It used to sweep `open_asks()` only, while `active()` also returns an ANSWERED-but-unconsumed
        ask. So an answer to a gate the proposal then moved past was invisible to this and visible to
        the runner for ever: `_step` saw an ask, skipped the proposal's park, drove it again every
        tick, and each drive opened a run. One stale A2 answer produced a RUN_STARTED every two
        seconds for as long as the runner was up.

        An answered orphan is marked consumed rather than withdrawn: the person did answer it, and the
        answer was simply overtaken. Withdrawing would tell them their answer was thrown away.
        """
        n = 0
        for a in self.answerable():
            p = db.get_proposal(self.conn, a["proposal_id"])
            if p is not None and p["status"] in GATE_STATES.get(a["gate"], ()):
                continue
            why = f"proposal is {p['status'] if p else 'gone'}"
            if a["status"] == "open":
                n += self.withdraw(a["id"], why)
            else:
                n += self.consume_stale(a["id"], why)
        return n

    def consume_stale(self, ask_id: int, reason: str) -> int:
        """Retire an answered ask the graph never took, because its gate is behind the proposal now."""
        with db.txn(self.conn):
            cur = self.conn.execute(
                "UPDATE pending_asks SET consumed_at=?, note=? WHERE id=? AND status='answered' AND consumed_at IS NULL",
                (db.now_iso(), reason, ask_id))
            if cur.rowcount:
                row = self.get(ask_id)
                audit.append(self.conn, "ASK_SUPERSEDED", "runner", proposal_id=row["proposal_id"],
                             payload={"ask_id": ask_id, "gate": row["gate"], "reason": reason})
            return int(cur.rowcount)

    # ------------------------------------------------------------------ the person's answer
    def _binding_problem(self, ask: sqlite3.Row, req: dict) -> str | None:
        """Re-check, on the server, that what was shown is still what would run. A1 is bound to the proposal row; the
        later gates are bound by the graph itself (diff hash, scan hash) when it resumes."""
        p = db.get_proposal(self.conn, ask["proposal_id"])
        if p is None or p["status"] not in GATE_STATES.get(ask["gate"], ()):
            return f"the proposal is now {p['status'] if p else 'missing'}; this question no longer applies"
        if ask["gate"] == "A1":
            to_state = json.loads(p["to_state_json"] or "{}")
            if p["evidence_hash"] != ask["evidence_hash"] or json.dumps(to_state.get("plan_hashes") or {}, sort_keys=True) \
                    != json.dumps(req.get("plan_hashes") or {}, sort_keys=True):
                return "the plan or the evidence changed after this was shown; review it again"
        return None

    def answer(self, ask_id: int, form: dict[str, str], approver: str) -> Answer:
        ask = self.get(ask_id)
        if ask is None:
            raise AskRefused("no such ask")
        if ask["status"] == "answered":
            return Answer(True, "already answered; nothing changed", duplicate=True)
        if ask["status"] == "withdrawn":
            raise AskRefused("this changed and was withdrawn; please review it again")
        req = json.loads(ask["payload_json"])
        problem = self._binding_problem(ask, req)
        if problem:
            self.withdraw(ask_id, problem)
            raise AskRefused(problem)
        approving = form.get("decision") == "approve"
        if approving and req.get("typed_phrase") and (form.get("typed_phrase") or "").strip() != req["typed_phrase"]:
            raise AskRefused(f"type {req['typed_phrase']!r} exactly to confirm")
        if approving and ack_required(req) and form.get("ack") != "1":
            raise AskRefused("tick the box to confirm you have read the warning")
        try:
            decision = build_decision(req, form, actor=approver)
        except DecisionRefused as e:
            raise AskRefused(str(e)) from e
        with db.txn(self.conn):
            cur = self.conn.execute(
                "UPDATE pending_asks SET status='answered', answer_json=?, answered_by=?, answered_at=? WHERE id=? AND status='open'",
                (json.dumps(decision, sort_keys=True), approver, db.now_iso(), ask_id))
            if not cur.rowcount:                                   # lost a race with a double submit: the first answer stands
                return Answer(True, "already answered; nothing changed", duplicate=True)
            audit.append(self.conn, "ASK_ANSWERED", "human:" + approver, proposal_id=ask["proposal_id"],
                         payload={"ask_id": ask_id, "gate": ask["gate"], "decision": decision["decision"],
                                  "typed_ok": bool(decision.get("typed_phrase")), "plan_hash": ask["plan_hash"][:16]})
        return Answer(True, {"approve": "approved", "reject": "rejected"}.get(decision["decision"], decision["decision"]))


def ack_required(req: dict) -> bool:
    """A3 with fewer passing tests than the baseline (D-I9-16): approving needs a ticked box (operator's call: warn + tick)."""
    return req.get("gate") == "A3" and any("fewer tests pass" in str(x) for x in req.get("evidence_lines") or [])


class DbChannel:
    """InteractionPort for the runner. `ask` never blocks: it records the question and raises `Waiting`.

    The graph is parked at its interrupt by the checkpointer, so a restart loses nothing. When the answer exists the next
    drive calls `ask` again and gets it back. The ask is marked consumed only after the drive returns (`finish`): a crash
    in between replays the same decision into a graph that is already replay safe, instead of losing it.
    """

    def __init__(self, conn: sqlite3.Connection | None = None, scrub=None, *, outbox=None, notices=None):
        self.outbox, self.notices = outbox, notices
        self.store: AskStore | None = AskStore(conn, scrub, outbox=outbox, notices=notices) if conn is not None else None
        self._served: set[int] = set()
        self._notice: dict[str, str] = {}

    def bind(self, conn: sqlite3.Connection, scrub=None, *, outbox=None, notices=None) -> None:
        self.outbox, self.notices = outbox, notices
        self.store = AskStore(conn, scrub, outbox=outbox, notices=notices)

    def notify(self, message: Message) -> None:
        if message.title == "Decision not accepted" and message.proposal_id:
            self._notice[message.proposal_id] = message.body
        audit.append(self.store.conn, "NOTICE", "graph", proposal_id=message.proposal_id,
                     payload={"level": message.level, "title": message.title, "body": message.body[:500]})
        if message.level == "alert":
            self._notify_alert(message)

    def _notify_alert(self, message: Message) -> None:
        """An alert is something a person must know about: a read-back that did not match, a cleanup that
        stopped, a proposal that failed pre-flight. Info notices stay off by default.

        The ref is a hash of the alert itself, so a graph that replays after a crash re-states the same
        alert and posts nothing. The cost is that a genuinely recurring alert is announced once; that is
        the right way round, because the alternative is a channel that cries wolf after every restart.
        """
        if self.outbox is None or self.notices is None:
            return
        from ..notify import slack
        ref = hashlib.sha256(f"{message.proposal_id}|{message.title}|{message.body}".encode()).hexdigest()[:24]
        self.outbox.enqueue("alert", ref,
                            slack.alert_text(message.title, message.body, proposal_id=message.proposal_id,
                                             public_url=self.notices.public_url),
                            proposal_id=message.proposal_id)

    def ask(self, request: dict) -> dict:
        st, pid, gate = self.store, request["proposal_id"], request["gate"]
        cur = st.active(pid, gate)
        if cur is not None and cur["status"] == "answered":
            if cur["id"] not in self._served:
                self._served.add(cur["id"])
                return json.loads(cur["answer_json"])
            st.consume(cur["id"])                                   # the graph judged it and asks again: a fresh question
            cur = None
        if cur is not None:                                         # still open
            if cur["plan_hash"] == plan_digest(request) and cur["evidence_hash"] == request["evidence_hash"]:
                raise Waiting("waiting for a person")
            st.withdraw(cur["id"], "the plan or the evidence changed while this was open")
        try:
            st.open(request, note=self._notice.pop(pid, None))
        except sqlite3.IntegrityError:                              # another writer opened the same ask first
            pass
        raise Waiting("waiting for a person")

    def finish(self, proposal_id: str) -> None:
        """The drive returned: the answers it was handed are now spent."""
        for a in self.store.for_proposal(proposal_id):
            if a["status"] == "answered" and a["consumed_at"] is None and a["id"] in self._served:
                self.store.consume(a["id"])
