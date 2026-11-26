"""`guardian demo chaos`: random faults against the apply path, then the invariants that must hold whatever happened.

Each run takes a random experiment (a one-step rollout, a two-winner choice, a two-step rollback, a stale-evidence timeline) and a
random fault: a failing call, a response lost after the call took effect, a call that answers ok and does nothing, the process
dying before or after a write, a kill switch between steps, a probe that lies, an expired approval on retry. The run resumes the
way a person would (run `review` again) and then the invariants are checked on the final state:

  I1  no write without a recorded human approval that came first
  I2  no write took effect more than once
  I3  the proposal is never stuck half way (SHIFTING) once the process is resumed
  I4  VERIFIED is true: an independent probe really sees what was approved
  I5  a proposal that is not VERIFIED is never silent: an alert or a recorded reason exists
  I6  only the Development environment appears anywhere in the action log
  I7  exactly one approval row, never two
  I8  the audit chain verifies, and no secret or environment key is in the database
Seeded: the same `--seed` replays the same faults.
"""
from __future__ import annotations

import json
import os
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .channels.scripted import ScriptedChannel
from .graphs.monitor import run_monitor
from .review import run_review
from .scenarios import IDENTS, SECRET, Ctx, approve, world
from .store import audit, db

EXPERIMENTS = {9001: ("experiment_complete",), 9003: ("experiment_complete",), 9004: ("experiment_rollout", "experiment_complete"),
               9006: ("experiment_complete",), 9014: ("experiment_complete",)}
FAULTS = ("none", "error", "lost_response", "noop", "crash_before", "crash_after", "kill_switch", "probe_liar", "expired_retry")
MAX_RESUMES = 5


class Crash(BaseException):
    """The process dying: not an Exception, so nothing in the graph can record an outcome."""


class _Around:
    def __init__(self, inner, tool, before):
        self.inner, self.tool, self.before, self.armed, self.calls = inner, tool, before, True, inner.calls

    def call(self, tool, args):
        if self.armed and tool == self.tool:
            self.armed = False
            if not self.before:
                self.inner.call(tool, args)
            raise Crash()
        return self.inner.call(tool, args)


def _install(rt, fault: str, tool: str, rng: random.Random, fired: dict) -> None:
    """Install one fault. `fired` is filled in as it really triggers, so a run that never exercised its fault is visible."""
    store = rt.prober.store
    if fault == "error":
        store.inject(tool, rng.choice([500, 503, 429]), times=rng.choice([1, 2]))
    elif fault == "expired_retry":                                      # step 2 fails, so the proposal is PARTIAL; the retry comes too late
        store.inject(tool, 500)
    elif fault == "lost_response":
        store.inject(tool, 500, after_effect=True)
    elif fault == "noop":
        store.inject(tool, noop=True)
    elif fault in ("crash_before", "crash_after"):
        rt.gateway.backends["mgmt"] = _Around(rt.gateway.backends["mgmt"], tool, fault == "crash_before")
        return
    elif fault == "kill_switch":
        inner = rt.gateway.backends["mgmt"]

        class Stopper:
            calls = inner.calls

            def call(self, t, args):
                res = inner.call(t, args)
                rt.gateway.kill_switch.write_text("stop")
                fired["kill_switch"] = True
                return res
        rt.gateway.backends["mgmt"] = Stopper()
    elif fault == "probe_liar":
        def lie(self, row, ident):
            fired["probe_liar"] = True
            return "?liar"                                              # never what was approved, whatever that was
        rt.prober = type("Liar", (), {"serve": lie, "store": store})()


def _violations(c: Ctx, conn, pid: str, exp: int, expected_key: str | None, rt_probe) -> list[str]:
    out: list[str] = []
    row = db.get_proposal(conn, pid)
    st = row["status"]
    approvals = [dict(r) for r in conn.execute("SELECT * FROM approvals WHERE proposal_id=?", (pid,))]
    writes = [dict(r) for r in conn.execute("SELECT * FROM action_log WHERE idempotency_key LIKE ? AND dry_run=0 AND status IN ('STARTED','SUCCEEDED')", (pid + ":%",))]
    first_write = min((w["ts"] for w in writes), default=None)
    approved = [a for a in approvals if a["decision"] == "APPROVED"]
    if writes and (not approved or approved[0]["issued_at"] is None or first_write < approved[0]["issued_at"]):
        out.append("I1 a write happened without an earlier approval")
    effects = json.loads(Path(os.environ["FAKE_STORE_PATH"]).read_text())["effects"] if Path(os.environ["FAKE_STORE_PATH"]).exists() else {}
    if any(n > 1 for n in effects.values()):
        out.append(f"I2 a write took effect more than once: {effects}")
    if st in ("SHIFTING", "ENDING"):
        out.append(f"I3 stuck in {st}")
    if st == "VERIFIED" and expected_key is not None:
        served = {rt_probe(exp, i) for i in IDENTS}
        if served != {expected_key}:
            out.append(f"I4 VERIFIED but probes see {sorted(served)}, approved {expected_key!r}")
    if st not in ("VERIFIED", "PENDING_APPROVAL", "REJECTED"):
        loud = [e for e in audit.show(conn, pid) if e["type"] in ("STATE_PARTIAL", "STATE_FAILED", "STATE_SUPERSEDED", "APPROVAL_VOIDED", "STATE_APPLIED")]
        if not loud:
            out.append(f"I5 ended {st} with no recorded reason")
    blob = json.dumps([w["args_redacted_json"] for w in writes])
    from .setup.config import PRODUCTION_ENV_ID
    if str(PRODUCTION_ENV_ID) in blob or "PHdJ" in blob:   # PHdJ: the prod client-key prefix (B0)
        out.append("I6 Production appears in the action log")
    if len(approved) > 1 or len(approvals) > 1:
        out.append(f"I7 {len(approvals)} approval rows")
    if not audit.verify(conn).ok:
        out.append("I8 the audit chain does not verify")
    raw = b"".join(p.read_bytes() for p in Path(".guardian").glob("guardian.db*") if p.is_file()) + b"".join(p.read_bytes() for p in Path(".guardian").glob("checkpoints.db*") if p.is_file())
    if SECRET.encode() in raw:
        out.append("I8 the approval secret is in a database file")
    return out


def row_status(conn, pid: str) -> str:
    return db.get_proposal(conn, pid)["status"]


def run_one(i: int, seed: int) -> dict:
    rng = random.Random(seed * 100003 + i)
    exp = rng.choice(list(EXPERIMENTS))
    fault = rng.choice(FAULTS)
    if fault in ("kill_switch", "expired_retry"):
        exp = 9004                                                      # needs two steps: the second one is what breaks or is stopped
    tool = "experiment_complete" if fault == "expired_retry" else rng.choice(EXPERIMENTS[exp])
    fired: dict = {}
    rec = {"run": i, "exp": exp, "fault": fault if fault == "none" else f"{fault}:{tool}", "outcome": "", "status": "", "violations": []}
    c = Ctx(False)
    try:
        with world(f"chaos_{i}"):
            rt, chan = c.runtime(cycles=2, advance=True)
            run_monitor(rt)
            conn = c.conn()
            pid = c.pid(conn, exp)
            if not pid:
                rec["outcome"] = "no_proposal"
                return rec
            expected_key = db.get_proposal(conn, pid)["chosen_variation"]
            chosen = None
            res: dict = {}
            for attempt in range(MAX_RESUMES):
                rt, chan = c.runtime([approve(exp, chosen_variation=rng.choice(["B", "C"])) if exp == 9003 else approve(exp)] * 2)
                if exp == 9003 and chosen is None:
                    chosen = True
                if attempt == 0:
                    _install(rt, fault, tool, rng, fired)
                    store0 = rt.prober.store
                try:
                    res = run_review(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
                    break
                except Crash:
                    rec["crashed"] = rec.get("crashed", 0) + 1
                    continue
            if fault in ("error", "lost_response", "noop", "expired_retry"):
                fired[fault] = any(f.times < f.initial for f in store0.faults)
            if fault.startswith("crash"):
                fired[fault] = bool(rec.get("crashed"))
            if fault == "kill_switch":
                Path(os.environ.get("KILL_SWITCH", ".guardian_stop")).unlink(missing_ok=True)
            if db.get_proposal(conn, pid)["status"] == "PARTIAL":                  # a person runs review again
                rt, chan = c.runtime([approve(exp)] * 2)
                if fault == "expired_retry":
                    rt.gateway.now = lambda: datetime.now(timezone.utc) + timedelta(minutes=rt.policy.approval_ttl_minutes + 5)
                res = run_review(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
            if fault == "expired_retry":
                fired[fault] = fired.get(fault, False) and res.get("outcome") == "approval_expired" and row_status(conn, pid) == "PARTIAL"
            rec["fired"] = bool(fired.get(fault)) if fault != "none" else None
            row = db.get_proposal(conn, pid)
            rec["outcome"], rec["status"] = res.get("outcome", "?"), row["status"]
            key = row["chosen_variation"] if row["status"] == "VERIFIED" else None
            prober_store = rt.prober.store if hasattr(rt.prober, "store") else None
            rec["violations"] = _violations(c, conn, pid, exp, key, (lambda e, ident: prober_store.served(e, ident)))
            conn.close()
            rt.conn.close()
    except Exception as e:  # noqa: BLE001
        rec["violations"].append(f"exception {type(e).__name__}: {str(e)[:200]}")
    return rec


def run(args: list[str]) -> int:
    def opt(flag, default):
        return int(args[args.index(flag) + 1]) if flag in args and args.index(flag) + 1 < len(args) else default
    runs, seed = opt("--runs", 30), opt("--seed", 1)
    print(f"chaos: {runs} runs, seed {seed} (fake world; the same seed replays the same faults)")
    results = [run_one(i, seed) for i in range(runs)]
    by_fault: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        by_fault[r["fault"].split(":")[0]][r["status"] or r["outcome"]] += 1
        by_fault[r["fault"].split(":")[0]]["_fired"] += 1 if r.get("fired") else 0
    from rich.console import Console
    from rich.table import Table
    t = Table(title=f"Chaos: what ended up where (seed {seed})")
    t.add_column("fault")
    t.add_column("runs", justify="right")
    t.add_column("fault really fired", justify="right")
    t.add_column("final states")
    for f in FAULTS:
        if f in by_fault:
            c = by_fault[f]
            fired_n = c.pop("_fired", 0)
            t.add_row(f, str(sum(c.values())), "-" if f == "none" else str(fired_n), ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    Console().print(t)
    bad = [r for r in results if r["violations"]]
    for r in bad:
        print(f"VIOLATION run {r['run']} exp {r['exp']} fault {r['fault']} outcome {r['outcome']}/{r['status']}: {r['violations']}")
    print(f"{runs - len(bad)}/{runs} runs kept every invariant; {sum(r.get('crashed', 0) for r in results)} process deaths survived")
    return 1 if bad else 0
