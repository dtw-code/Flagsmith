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
from .scenarios import DEMO_PROJECT_ID, IDENTS, SECRET, Ctx, approve, world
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
            rec["first"] = db.get_proposal(conn, pid)["status"]                    # where the fault left it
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


# ------------------------------------------------------------------------------------------------ the finish path (I12)
# The apply path above is where traffic moves; this is where the only truly destructive call lives. `feature_delete`
# takes the flag's experiment history and evaluation data with it and cannot be undone, and I10 found two bugs in its
# neighbourhood by running it for real (`D-I10-01`, `D-I10-05`), so it gets faults of its own:
#
#   F1  the flag is never deleted without an A4 approval recorded BEFORE the call
#   F2  the delete took effect at most once, whatever the process did
#   F3  the database and the project agree: FLAG_DELETED exactly when the flag is really gone
#   F4  the flag is never deleted while the pull request is unmerged
#   F5  exactly one A4 approval row, never two
#   F6  a run that did not delete is never silent: an outcome or an audited reason says why
#   F7  the audit chain verifies and the approval secret is in no database file
FINISH_FAULTS = ("none", "error", "lost_response", "noop", "crash_before", "crash_after", "kill_switch")
DELETE_STEP = 301
FLAG = "checkout_cta"


def _pr_merged() -> bool:
    p = Path(os.environ["FAKE_GITHUB_PATH"])
    return bool(p.exists() and json.loads(p.read_text())["prs"]["1"]["merged"])


def _effects() -> dict:
    p = Path(os.environ["FAKE_STORE_PATH"])
    return json.loads(p.read_text())["effects"] if p.exists() else {}


def _finish_violations(conn, pid: str, rt, outcome: str) -> list[str]:
    out: list[str] = []
    st = db.get_proposal(conn, pid)["status"]
    rows = [dict(r) for r in conn.execute("SELECT * FROM approvals WHERE proposal_id=? AND gate='A4'", (pid,))]
    approved = [a for a in rows if a["decision"] == "APPROVED"]
    writes = [dict(r) for r in conn.execute(
        "SELECT * FROM action_log WHERE idempotency_key=? AND dry_run=0 AND status IN ('STARTED','SUCCEEDED')",
        (f"{pid}:{DELETE_STEP}",))]
    if writes and (not approved or approved[0]["issued_at"] is None or min(w["ts"] for w in writes) < approved[0]["issued_at"]):
        out.append("F1 the delete was called without an earlier A4 approval")
    if _effects().get("feature_delete", 0) > 1:
        out.append(f"F2 the delete took effect more than once: {_effects()}")
    listed = [f for f in rt.gateway.read("list_project_features", {"project_pk": DEMO_PROJECT_ID, "search": FLAG})["results"]
              if f["name"] == FLAG]
    gone = not listed
    if gone and st != "FLAG_DELETED":
        out.append(f"F3 the flag is gone but the proposal says {st}")
    if st == "FLAG_DELETED" and not gone:
        out.append("F3 the proposal says FLAG_DELETED but the project still lists the flag")
    if gone and not _pr_merged():
        out.append("F4 the flag was deleted although the pull request is not merged")
    if len(rows) > 1:
        out.append(f"F5 {len(rows)} A4 approval rows")
    if st != "FLAG_DELETED" and not outcome:
        out.append("F6 the flag was not deleted and nothing says why")
    chain = audit.verify(conn)
    if not chain.ok:
        out.append("F7 the audit chain does not verify")
    raw = b"".join(p.read_bytes() for p in Path(".guardian").glob("*.db*") if p.is_file())
    if SECRET.encode() in raw:
        out.append("F7 the approval secret is in a database file")
    return out


def finish_one(i: int, seed: int) -> dict:
    """Take a proposal all the way to a raised PR, merge it, then break the delete and see what survives."""
    from .review import run_finish
    from .scenarios import _through_pr
    rng = random.Random(seed * 7919 + i)
    fault = FINISH_FAULTS[i % len(FINISH_FAULTS)]
    rec = {"run": i, "exp": 9001, "fault": fault if fault == "none" else f"{fault}:feature_delete",
           "outcome": "", "status": "", "violations": []}
    approve_a4 = {"decision": "approve", "actor": "human:chaos", "typed_phrase": f"DELETE {FLAG}"}
    try:
        with world(f"chaos_finish_{i}", repo=True):
            c = Ctx(False)
            conn, pid, rt, res = _through_pr(c)
            if res.get("outcome") != "pr_raised":
                rec["outcome"] = f"setup_failed:{res.get('outcome')}"
                return rec
            rt.github.fake_merge(1)                                   # stands in for a person merging on GitHub
            fired: dict = {}
            out: dict = {}
            for attempt in range(MAX_RESUMES):
                rt, chan = c.runtime([approve_a4] * 2)
                if attempt == 0:
                    _install(rt, fault, "feature_delete", rng, fired)
                    store0 = rt.prober.store
                try:
                    out = run_finish(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
                    break
                except Crash:
                    rec["crashed"] = rec.get("crashed", 0) + 1
                    continue
            if fault in ("error", "lost_response", "noop"):
                fired[fault] = any(f.times < f.initial for f in store0.faults)
            if fault.startswith("crash"):
                fired[fault] = bool(rec.get("crashed"))
            rec["first"] = db.get_proposal(conn, pid)["status"]       # where the fault left it
            if fault == "kill_switch":
                Path(os.environ.get("KILL_SWITCH", ".guardian_stop")).unlink(missing_ok=True)
                rt, chan = c.runtime([approve_a4] * 2)                # a person clears the switch and runs finish again
                out = run_finish(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
            rec["fired"] = bool(fired.get(fault)) if fault != "none" else None
            rec["outcome"] = out.get("outcome", "?")
            rec["status"] = db.get_proposal(conn, pid)["status"]
            rec["violations"] = _finish_violations(conn, pid, rt, rec["outcome"])
            conn.close()
            rt.conn.close()
    except Exception as e:  # noqa: BLE001
        rec["violations"].append(f"exception {type(e).__name__}: {str(e)[:200]}")
    return rec


def _table(title: str, faults, results) -> None:
    from rich.console import Console
    from rich.table import Table
    by_fault: dict[str, Counter] = defaultdict(Counter)
    first: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        key = r["fault"].split(":")[0]
        by_fault[key][r["status"] or r["outcome"]] += 1
        by_fault[key]["_fired"] += 1 if r.get("fired") else 0
        first[key][r.get("first") or "-"] += 1
    t = Table(title=title)
    t.add_column("fault")
    t.add_column("runs", justify="right")
    t.add_column("fired", justify="right")
    t.add_column("where the fault left it")                      # before a person resumes: the fail-closed step
    t.add_column("after a resume")
    for f in faults:
        if f in by_fault:
            c = by_fault[f]
            fired_n = c.pop("_fired", 0)
            t.add_row(f, str(sum(c.values())), "-" if f == "none" else str(fired_n),
                      ", ".join(f"{k} {v}" for k, v in sorted(first[f].items())),
                      ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    Console().print(t)


def run(args: list[str]) -> int:
    def opt(flag, default):
        return int(args[args.index(flag) + 1]) if flag in args and args.index(flag) + 1 < len(args) else default

    def txt(flag, default):
        return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else default

    runs, seed = opt("--runs", 30), opt("--seed", 1)
    path = txt("--path", "all")
    if path not in ("apply", "finish", "all"):
        print("--path must be apply, finish or all")
        return 2
    results: list[dict] = []
    if path in ("apply", "all"):
        print(f"chaos (apply): {runs} runs, seed {seed} (fake world; the same seed replays the same faults)")
        results = [run_one(i, seed) for i in range(runs)]
        _table(f"Chaos, apply path: what ended up where (seed {seed})", FAULTS, results)
    finish: list[dict] = []
    if path in ("finish", "all"):
        n = opt("--finish-runs", len(FINISH_FAULTS))                 # every fault once: each run builds a real worktree
        print(f"chaos (finish): {n} runs, seed {seed} - the delete is the only irreversible call")
        finish = [finish_one(i, seed) for i in range(n)]
        _table(f"Chaos, finish path: what ended up where (seed {seed})", FINISH_FAULTS, finish)
    every = results + finish
    bad = [r for r in every if r["violations"]]
    for r in bad:
        print(f"VIOLATION run {r['run']} exp {r['exp']} fault {r['fault']} outcome {r['outcome']}/{r['status']}: {r['violations']}")
    print(f"{len(every) - len(bad)}/{len(every)} runs kept every invariant; "
          f"{sum(r.get('crashed', 0) for r in every)} process deaths survived")
    return 1 if bad else 0
