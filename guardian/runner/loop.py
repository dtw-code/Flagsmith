"""The runner: one worker, proposals one at a time oldest first, pausing only at the gates.

It adds no business logic. A tick runs the monitor when it is due, then looks each proposal's state up in NEXT_STEP and
calls the existing graph driver. A graph that reaches a gate records an ask (DbChannel) and the runner moves on; when a
person answers, the next tick resumes that graph from its checkpoint.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from ..coder import RateLimited
from ..notify import setup as notify_setup
from ..notify.outbox import Outbox
from ..store import audit, db
from .asks import AskStore, DbChannel
from .nextstep import CLEANUP, FINISH, NEXT_STEP, REVIEW

HOLD = {"not_pending", "not_ready", "deferred", "dry_run_preview", "approved_no_preview", "approved", "no_references",
        "rejected", "pr_approved", "already_deleted", "deleted", "superseded", "voided"}   # nothing to do until the state changes
POLL = {"not_merged": 120.0, "github_error": 300.0,
        # Waiting for another cleanup to land on the same repository: a cheap local check, so look often.
        "pr_in_flight": 120.0,
        # The base moved and the cleanup is being rebuilt on it. There is work to do right now, not later.
        "rebuilding": 0.0}                                                                # seconds between read-only polls
DEFAULT_PARK = 300.0
BACKOFF_FIRST, BACKOFF_CAP = 30.0, 900.0
PASSES = 10                                                                               # progress passes within one tick
LLM_ACTIONS = (CLEANUP,)                  # the only step that calls the model provider


def set_status(conn, **fields: Any) -> dict:
    row = conn.execute("SELECT value_json FROM runner_status WHERE key='runner'").fetchone()
    cur = json.loads(row["value_json"]) if row else {}
    cur.update(fields)
    conn.execute("INSERT INTO runner_status(key,value_json,updated_at) VALUES ('runner',?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                 (json.dumps(cur, default=str), db.now_iso()))
    return cur


def get_status(conn) -> dict:
    row = conn.execute("SELECT value_json, updated_at FROM runner_status WHERE key='runner'").fetchone()
    return {**json.loads(row["value_json"]), "updated_at": row["updated_at"]} if row else {}


class Runner:
    def __init__(self, build_runtime: Callable[[Any], Any], *, db_path: str, checkpoint_path: str | Path,
                 poll_interval: float | None = None, tick_seconds: float = 2.0, ask_ttl_minutes: float | None = None):
        self.build_runtime = build_runtime
        self.db_path = db_path
        self.checkpoint_path = checkpoint_path
        self.poll_interval = poll_interval
        self.tick_seconds = tick_seconds
        self.ask_ttl_minutes = ask_ttl_minutes
        self.rt = None
        self.channel = DbChannel()
        self.asks: AskStore | None = None
        self.outbox = None
        self.notices = None
        self.parked: dict[str, tuple[str, float]] = {}
        self.failures: dict[str, int] = {}
        self.last_note: dict[str, tuple] = {}
        self.last_ask: dict[str, int | None] = {}        # the ask each proposal was last driven with
        self.next_monitor = 0.0
        self.cycles = 0
        self.errors: list[dict] = []

    # ------------------------------------------------------------------ lifecycle
    def run(self, stop: threading.Event, wake: threading.Event) -> None:
        """The worker thread. Everything that touches SQLite is created here, in the thread that uses it."""
        from .. import app
        boot = db.open_db(self.db_path)
        set_status(boot, state="starting", started=db.now_iso(), pid=__import__("os").getpid())
        try:
            self.rt = self.build_runtime(self.channel)
            scrub = getattr(getattr(self.rt.gateway, "redactor", None), "text", None)
            self.notices = getattr(self.rt, "notices", None) or notify_setup.Notices()
            self.outbox = Outbox(self.rt.conn, kinds=self.notices.kinds, scrub=scrub)
            self.channel.bind(self.rt.conn, scrub, outbox=self.outbox, notices=self.notices)
            self.asks = self.channel.store
        except Exception as e:  # noqa: BLE001   (NotWired, MissingSecret, PolicyError ...: fail closed, say why, run nothing)
            set_status(boot, state="blocked", message=f"{type(e).__name__}: {e}"[:500])
            audit.append(boot, "RUNNER_BLOCKED", "runner", payload={"error": f"{type(e).__name__}: {e}"[:500]})
            while not stop.wait(1.0):
                pass
            return
        interval = self.poll_interval if self.poll_interval is not None else float(self.rt.policy.poll_interval_seconds)
        # The error banner belongs to the process that raised it. `self.errors` is in-memory and starts
        # empty, so a `last_error` left in the database by a PREVIOUS runner could never be retired by
        # the clean-cycle rule below - it simply sat there in red for ever, across restarts, which is
        # the bug that rule was added to fix. A process that has not failed yet has no current error.
        # The `errors` list and the RUNNER_ERROR audit rows keep the history.
        set_status(self.rt.conn, state="running", message=None, mode=self.rt.gateway.mode, poll_interval=interval,
                   notices=self.notices.state, notices_reason=self.notices.reason,
                   last_error=None, last_error_time=None, last_error_where=None)
        audit.append(self.rt.conn, "RUNNER_STARTED", "runner",
                     payload={"mode": self.rt.gateway.mode, "poll_interval": interval,
                              "notices": self.notices.state, "notices_reason": self.notices.reason})
        try:
            while not stop.is_set():
                try:
                    self.tick(interval)
                except Exception as e:  # noqa: BLE001
                    self._error("tick", e)
                wake.wait(self.tick_seconds)
                wake.clear()
        finally:
            try:
                set_status(self.rt.conn, state="stopped")
                audit.append(self.rt.conn, "RUNNER_STOPPED", "runner", payload={"cycles": self.cycles})
            except Exception:  # noqa: BLE001
                pass
            close = getattr(getattr(self.rt.source, "transport", None), "close", None)
            if close:
                close()

    # ------------------------------------------------------------------ one tick
    def tick(self, interval: float) -> None:
        rt, now = self.rt, time.monotonic()
        killed = rt.killed()
        set_status(rt.conn, last_tick=db.now_iso(), kill_switch=killed, state="killed" if killed else "running")
        if now >= self.next_monitor:
            self._monitor(interval)
        if killed:                                                  # reads are harmless; nothing is driven while the switch is on
            # Notices still go out while the switch is on. It refuses *writes to the experiment
            # system*; a notice is neither a write nor reversible harm, and the moment a person most
            # needs telling is the moment everything has stopped.
            self._drain()
            return
        self.asks.withdraw_orphans()
        for _ in range(PASSES):
            moved = False
            for row in self._proposals():
                moved |= self._step(row)
            if not moved:
                break
            self.asks.withdraw_orphans()
        self._remind()
        # Last, so a gate this tick opened is announced in the same tick. Draining earlier left an
        # ask's notice sitting until the next one, which is a needless delay on the one message the
        # whole feature exists to send.
        self._drain()

    def _recompute(self) -> None:
        """Ask Flagsmith to recompute results before the cycle reads them.

        Without this, `guardian run --live` against a real project monitors for ever and raises
        nothing: results carry an `as_of` from the last recompute only, so every experiment reads
        `stale_results`, every verdict is DATA_UNTRUSTED, and the chain never reaches its first alert.
        `guardian refresh` did this when a person typed it; a service has to do it itself.

        It changes nothing that is served, so it is allowed in dry_run too, and the route is rate
        limited per experiment (~120 s) and answers 429 when a recompute is already under way - which
        is what we wanted, so that is a note and not a failure. A recompute that cannot be asked for is
        never a reason to skip the cycle: the staleness gate is still there and says DATA_UNTRUSTED.
        """
        rt = self.rt
        if rt.recompute is None:
            return
        for env_id in rt.policy.allowed_environments:
            try:
                ids = [int(s.experiment_id) for s in rt.source.discover_experiments(environment_id=env_id)]
                if not ids:
                    continue
                rep = rt.recompute(env_id, ids)
            except Exception as e:  # noqa: BLE001 - never let the recompute stop the read it exists to help
                self._error("recompute", e)
                continue
            if rep.problems:
                audit.append(rt.conn, "RESULTS_REFRESH_PROBLEMS", "runner",
                             payload={"environment_id": int(env_id), "problems": rep.problems[:8]})

    def _monitor(self, interval: float) -> None:
        from ..graphs.monitor import run_monitor
        rt = self.rt
        self._recompute()
        try:
            state = run_monitor(rt, max_cycles=1)
            self.cycles += 1
            self.next_monitor = time.monotonic() + interval
            totals = state.get("totals") or {}
            fields = {"last_cycle": db.now_iso(), "cycles": self.cycles, "last_totals": totals,
                      "next_cycle_in": interval, "last_cycle_errors": int(totals.get("errors") or 0)}
            # `last_error` used to be written once and never cleared, so the dashboard showed a blip
            # from hours ago in red as though the runner were failing right now. A cycle that got
            # through with no errors is the evidence that the monitor is healthy again, so it retires
            # its own last error. Errors from elsewhere (notices, a proposal step) are left alone -
            # a clean monitor cycle says nothing about those.
            # Read where the standing error came from rather than trusting the in-memory list, which
            # does not survive a restart. A banner with no `last_error_where` predates that field, so
            # there is nothing to say it was somebody else's and a clean cycle may retire it.
            standing = get_status(rt.conn)
            came_from = standing.get("last_error_where")
            if standing.get("last_error") and came_from in ("monitor", None) and not fields["last_cycle_errors"]:
                fields.update(last_error=None, last_error_time=None, last_error_where=None)
            set_status(rt.conn, **fields)
        except Exception as e:  # noqa: BLE001
            self.next_monitor = time.monotonic() + min(interval, BACKOFF_FIRST)
            self._error("monitor", e)

    def _remind(self) -> None:
        """One reminder per ask that has waited longer than `remind_after_minutes`.

        The ref is the ask id, so this is once per question and never a nag loop. It exists because
        nothing is ever auto-approved: a gate nobody answers simply sits there, indefinitely, and the
        only thing that moves it is a person. The reminder is the one repeating-ish message, and it
        replies in the ask's own thread rather than starting a new one.

        Note that an unanswered **A1** rarely reaches this: `_refresh_if_old` withdraws it at its own
        ttl and the graph asks again with re-validated evidence, which is a new ask and a new notice.
        So A1 is effectively re-announced every ttl, and this mostly serves A2-A4, which do not expire.
        """
        if self.outbox is None or "reminder" not in self.notices.kinds:
            return
        after = float(self.notices.remind_after_minutes or 0)
        if after <= 0:
            return
        from ..notify import slack
        for a in self.asks.open_asks():
            waited = (time.time() - _parse(a["created_at"])) / 60
            if waited < after:
                continue
            self.outbox.enqueue("reminder", str(a["id"]),
                                slack.reminder_text(json.loads(a["payload_json"]), a["id"],
                                                    public_url=self.notices.public_url, waiting_minutes=waited),
                                proposal_id=a["proposal_id"], thread_ref=("ask", str(a["id"])))

    def _drain(self) -> None:
        """Send whatever is queued. Wrapped because a tick that fails to notify must still drive proposals."""
        if self.outbox is None or not self.notices.on:
            return
        try:
            tally = self.outbox.drain(self.notices.sink)
            if tally["sent"] or tally["failed"]:
                set_status(self.rt.conn, notices_counts=self.outbox.counts())
        except Exception as e:  # noqa: BLE001
            self._error("notices", e)

    def _proposals(self) -> list:
        marks = ",".join("?" * len(NEXT_STEP))
        rows = self.rt.conn.execute(f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY created_at, proposal_id",
                                    tuple(NEXT_STEP)).fetchall()
        return [r for r in rows if NEXT_STEP.get(r["status"])]

    # ------------------------------------------------------------------ one proposal
    def _step(self, row) -> bool:
        """Returns True when the proposal moved (so another pass may find more to do)."""
        pid, status, now = row["proposal_id"], row["status"], time.monotonic()
        action = NEXT_STEP[status]
        ask = self.asks.active(pid)
        if ask is not None and ask["status"] == "open":
            return self._refresh_if_old(ask, row)
        # A park set by an OUTCOME is skipped while an answer is waiting, so a freshly answered gate
        # is picked up at once instead of sitting out its poll interval. A park set by an ERROR must
        # not be: `asks.active` also returns an answered-but-unconsumed ask, so a step that crashes
        # after its gate was answered found `ask is not None` every tick, skipped its own backoff and
        # retried at tick speed - a crash loop every two seconds, with the backoff written and never
        # read. The reason for the park decides, not whether an answer happens to be pending.
        # A park set by an OUTCOME yields to a waiting answer, so a freshly answered gate is picked up
        # at once instead of sitting out its poll interval. It must yield to a NEW answer, though, not
        # to the same one on every tick: `asks.active` keeps returning an answered ask until a graph
        # consumes it, and a graph that never does left the park permanently bypassed. A park set by
        # an ERROR or a rate limit is honoured whatever is waiting.
        seen = ask is not None and self.last_ask.get(pid) == ask["id"]
        held = self.parked.get(pid)
        if held and held[0] == status and now < held[1] and (ask is None or seen or pid in self.failures):
            return False
        self.last_ask[pid] = ask["id"] if ask is not None else None
        waiting = self._llm_hold()
        if waiting and action in LLM_ACTIONS:
            # The model provider has already told us to wait. Driving this proposal would send a
            # request we know will be refused, and the previous behaviour - each proposal learning
            # about the limit by hitting it - is what turned three approvals into a flood.
            self.parked[pid] = (status, now + waiting)
            return False
        try:
            res = self._drive(action, pid)
        except RateLimited as e:
            # Not a failure of this proposal: the provider asked for time and said how much. Park
            # for exactly that rather than counting it towards the generic doubling backoff, which
            # would punish a proposal for arriving second. It still counts as a failure park, so the
            # hold is honoured while an answered gate is waiting to be consumed.
            self.failures.setdefault(pid, 0)
            self.parked[pid] = (status, now + e.retry_after)
            self._error(f"{action}:{pid}", e, proposal_id=pid)
            return False
        except Exception as e:  # noqa: BLE001
            n = self.failures[pid] = self.failures.get(pid, 0) + 1
            self.parked[pid] = (status, now + min(BACKOFF_CAP, BACKOFF_FIRST * 2 ** (n - 1)))
            self._error(f"{action}:{pid}", e, proposal_id=pid)
            return False
        self.failures.pop(pid, None)
        self.channel.finish(pid)
        outcome, reason = res.get("outcome"), res.get("reason")
        if outcome == "invalid":
            self.channel._notice[pid] = reason or "the answer was not accepted"
        new = db.get_proposal(self.rt.conn, pid)["status"]
        delay = 0.0 if outcome in (None, "aborted", "invalid") else POLL.get(outcome, DEFAULT_PARK if outcome not in HOLD else 10 ** 9)
        self.parked[pid] = (status, now + delay)                     # keyed by the state it was run in: a new state is never held
        if (status, new, outcome) != self.last_note.get(pid):
            self.last_note[pid] = (status, new, outcome)
            if outcome not in ("aborted", "not_merged", "not_pending"):
                audit.append(self.rt.conn, "RUNNER_STEP", "runner", proposal_id=pid,
                             payload={"action": action, "from": status, "to": new, "outcome": outcome, "reason": (reason or "")[:300]})
        return new != status or outcome == "invalid"

    def _llm_hold(self) -> float:
        """Seconds the model provider is still asking us to wait, or 0. One marker, every proposal."""
        ask = getattr(getattr(self.rt, "coder", None), "rate_limited_for", None)
        try:
            return float(ask()) if callable(ask) else 0.0
        except Exception:                                  # noqa: BLE001 - a coder is never a reason to stop
            return 0.0

    def _drive(self, action: str, pid: str) -> dict:
        from .. import review
        fn = {REVIEW: review.run_review, CLEANUP: review.run_cleanup, FINISH: review.run_finish}[action]
        return fn(self.rt, pid, checkpoint_path=self.checkpoint_path)

    def _refresh_if_old(self, ask, row) -> bool:
        """A1 shows live numbers that go stale. An ask older than its own ttl is withdrawn and its graph restarted, so
        the person is re-asked with fresh evidence instead of approving what was true an hour ago. Nothing is ever
        auto-approved: it waits at the gate for as long as it takes."""
        if ask["gate"] != "A1":
            return False
        req = json.loads(ask["payload_json"])
        ttl = self.ask_ttl_minutes if self.ask_ttl_minutes is not None else float(req.get("ttl_minutes") or 60)
        age = (time.time() - _parse(ask["created_at"])) / 60
        if age < ttl:
            return False
        self.asks.withdraw(ask["id"], f"older than {ttl:.0f} minutes: re-checking the evidence")
        self._reset_thread(row["proposal_id"])
        return True

    def _reset_thread(self, thread_id: str) -> None:
        from ..review import open_checkpointer
        cp = open_checkpointer(self.checkpoint_path)
        try:
            cp.delete_thread(thread_id)
        finally:
            cp.conn.close()

    # ------------------------------------------------------------------ errors
    def _error(self, where: str, e: Exception, proposal_id: str | None = None) -> None:
        msg, at = f"{type(e).__name__}: {e}"[:400], db.now_iso()
        self.errors = [*self.errors, {"at": at, "where": where, "error": msg}][-8:]
        try:
            audit.append(self.rt.conn, "RUNNER_ERROR", "runner", proposal_id=proposal_id,
                         payload={"where": where, "error": msg, "trace": traceback.format_exc()[-800:]})
            set_status(self.rt.conn, errors=self.errors, last_error=msg, last_error_time=at, last_error_where=where)
        except Exception:  # noqa: BLE001
            pass
        # A graph erroring is retried with a backoff, so the same error recurs every few minutes. The
        # ref is a hash of (where, message), so it is announced once rather than once per retry. The
        # `notices` error itself is excluded: a notifier that cannot send must not queue a notice
        # about not being able to send.
        if self.outbox is not None and where != "notices":
            try:
                from ..notify import slack
                ref = hashlib.sha256(f"{where}|{msg}".encode()).hexdigest()[:24]
                self.outbox.enqueue("alert", ref, slack.alert_text(f"Runner error in {where}", msg,
                                                                   proposal_id=proposal_id,
                                                                   public_url=self.notices.public_url),
                                    proposal_id=proposal_id)
            except Exception:  # noqa: BLE001
                pass


def _parse(iso: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(iso).timestamp()
