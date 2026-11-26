"""Scenario runner: `guardian demo run <scenario>` (slice section 5.2 and 7).

Every scenario builds its OWN world in `.guardian/demo/<scenario>/` (fresh database, fake flag store, fake GitHub with a local
bare remote, a throwaway git repository of the demo app) and drives the same graphs and gateway as the real commands. Decisions
are scripted by default and use the same ApprovalDecision JSON a person produces, so tokens are minted the normal way: there is
no bypass. With `--interactive` the prompts are yours (the pass conditions are then checked against what you decided).

Nothing here can reach Flagsmith, GitHub or a model: the run clears their keys from the environment and forces the fake adapters.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .setup.config import DEMO_PROJECT_ID
from . import app
from .adapters import git
from .adapters.github import FakeGithub, seed_base
from .channels.base import Message
from .channels.cli import CliChannel
from .channels.scripted import ScriptedChannel
from .coder import DEMO_SCRIPT, ScriptedCoder
from .graphs.monitor import run_monitor
from .review import run_cleanup, run_finish, run_review
from .store import audit, db

ROOT = Path(__file__).resolve().parent.parent
DEMO_ROOT = ".guardian/demo"
SECRET = "demo-scenario-secret-not-a-real-key"
IDENTS = [f"guardian-probe-{i}" for i in range(20)]
APPROVE = {"decision": "approve"}


def approve(exp: int, **kw) -> dict:
    return {"decision": "approve", "typed_phrase": f"END {exp}", **kw}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Result:
    id: str
    title: str
    checks: list[Check] = field(default_factory=list)
    seconds: float = 0.0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.checks) and all(c.ok for c in self.checks)


class Ctx:
    """Handed to every scenario: builds runtimes in the current world and records checks."""

    def __init__(self, interactive: bool):
        self.interactive, self.checks = interactive, []

    def check(self, name: str, cond, detail: str = "") -> bool:
        self.checks.append(Check(name, bool(cond), detail))
        return bool(cond)

    def runtime(self, decisions=(), *, cycles: int = 1, advance: bool = False, mode: str | None = None):
        chan = CliChannel() if self.interactive else ScriptedChannel(list(decisions))
        if mode:
            os.environ["GUARDIAN_MODE"] = mode
        rt = app.build_runtime(max_cycles=cycles, advance_clock=advance, channel=chan)
        return rt, chan

    @staticmethod
    def conn():
        return db.open_db(os.environ["GUARDIAN_DB_PATH"])

    @staticmethod
    def pid(conn, exp: int) -> str:
        r = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=? ORDER BY created_at DESC", (exp,)).fetchone()
        return r[0] if r else ""

    @staticmethod
    def status(conn, pid: str) -> str:
        return db.get_proposal(conn, pid)["status"]

    @staticmethod
    def served(rt, exp: int) -> set[str]:
        return {rt.prober.store.served(exp, i) for i in IDENTS}


@contextmanager
def world(name: str, *, repo: bool = False, root: str | Path | None = None):
    """A private working folder with every path pointing inside it. Real services are made unreachable."""
    base = Path(root or ROOT / DEMO_ROOT).resolve() / name
    if base.exists():
        import gc
        gc.collect()                                                     # let go of database handles from an earlier run (Windows)
        shutil.rmtree(base, onerror=git._force)
    base.mkdir(parents=True)
    old_cwd, old_env = os.getcwd(), dict(os.environ)
    for k in ("FLAGSMITH_API_KEY", "FLAGSMITH_MCP_URL", "FLAGSMITH_CLIENT_ENV_KEY", "GITHUB_TOKEN", "GITHUB_REPO", "OPENROUTER_API_KEY",
              "LLM_MODEL_CODER", "ALLOW_SOURCE_TO_LLM", "GITHUB_REMOTE_URL", "GUARDIAN_CRASH_AT"):
        os.environ.pop(k, None)
    os.environ.update({"GUARDIAN_MODE": "live", "RESULTS_SOURCE": "fixtures", "FLAG_BACKEND": "fake", "GITHUB_MODE": "fake", "CODER": "scripted",
                       "APPROVAL_HMAC_SECRET": SECRET, "GUARDIAN_NO_DOTENV": "1", "GUARDIAN_DB_PATH": ".guardian/guardian.db", "CHECKPOINT_DB_PATH": ".guardian/checkpoints.db",
                       "FAKE_STORE_PATH": ".guardian/fake_flagstore.json", "FAKE_GITHUB_PATH": ".guardian/fake_github.json",
                       "FAKE_REMOTE_PATH": ".guardian/fake_remote.git", "WORKTREE_ROOT": ".guardian/worktrees", "TARGET_REPO_PATH": ".guardian/demo_repo"})
    os.chdir(base)
    try:
        if repo:
            git.init_demo_repo(ROOT / "fixtures" / "demo_app", ".guardian/demo_repo")
            seed_base(FakeGithub(os.environ["FAKE_GITHUB_PATH"], os.environ["FAKE_REMOTE_PATH"]), ".guardian/demo_repo")
        yield base
    finally:
        os.chdir(old_cwd)
        os.environ.clear()
        os.environ.update(old_env)


def _monitor(c: Ctx, **kw):
    rt, chan = c.runtime(**kw)
    state = run_monitor(rt)
    return rt, chan, state


def _review(rt, pid: str):
    return run_review(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])


def _writes(conn, pid: str):
    return [a for a in conn.execute("SELECT * FROM action_log WHERE idempotency_key LIKE ? AND status IN ('STARTED','SUCCEEDED')", (pid + ":%",))]


# ==================================================================================================== scenarios
def s1(c: Ctx):
    with world("S1"):
        rt, chan, _ = _monitor(c)
        conn = c.conn(); pid = c.pid(conn, 9001)
        c.check("WINNER proposal and inbox entry", pid and db.get_proposal(conn, pid)["verdict"] == "WINNER" and
                any(e["type"] == "INBOX_ENTRY" for e in audit.show(conn, pid)))
        rt, chan = c.runtime([approve(9001)])
        before = rt.prober.store.calls
        c.check("nothing changes before approval", not before and c.served(rt, 9001) == {"control", "buy_now"}, f"split before: {sorted(c.served(rt, 9001))}")
        res = _review(rt, pid)
        c.check("after A1 the flag serves buy_now to everyone", res["outcome"] == "verified" and c.served(rt, 9001) == {"buy_now"}, res.get("reason") or "")
        c.check("read-back and probe passed", c.status(conn, pid) == "VERIFIED" and any(e["type"] == "READBACK_OK" for e in audit.show(conn, pid)))
        steps = chan.requests[0]["steps"] if chan.requests else []
        c.check("the end step is shown as SIMULATED", steps and steps[0]["simulated"], "")


def s2(c: Ctx):
    with world("S2"):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9003)
        rt, chan = c.runtime([approve(9003), approve(9003, chosen_variation="C")])
        res = _review(rt, pid)
        req = chan.requests[0] if chan.requests else {}
        c.check("the request lists both candidates and the person must choose", req.get("candidates") == ["B", "C"] and req.get("choose_required"))
        c.check("an answer without a choice is not accepted", any(e["type"] == "DECISION_INVALID" for e in audit.show(conn, pid)))
        row = db.get_proposal(conn, pid)
        c.check("the chosen variation is in the approval", row["chosen_variation"] == "C" and row["plan_hash"] == req.get("plan_hashes", {}).get("C"))
        c.check("everyone is served C", res["outcome"] == "verified" and c.served(rt, 9003) == {"C"})


def s3(c: Ctx):
    with world("S3"):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9006)
        rt, chan = c.runtime([approve(9006)])
        res = _review(rt, pid)
        req = chan.requests[0] if chan.requests else {}
        c.check("direction normalised: WINNER on a lower-is-better metric", db.get_proposal(conn, pid)["kind"] == "ROLLOUT_WINNER")
        c.check('wording says the error rate "went down"', any("went down" in l for l in req.get("evidence_lines", [])))
        c.check("applied and verified", res["outcome"] == "verified" and c.served(rt, 9006) == {"fix_v1"})


def s4(c: Ctx):
    with world("S4"):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9004)
        alerts = [m for m in chan.messages if m.level == "alert"] if hasattr(chan, "messages") else []
        row = db.get_proposal(conn, pid)
        c.check("alert shown immediately, before anyone opens the inbox", alerts and "CRITICAL metric: payment_failure" in alerts[0].title)
        c.check("SEVERE_HARM, priority HIGH, rollback proposal", (row["verdict"], row["priority"], row["kind"]) == ("SEVERE_HARM", "HIGH", "ROLLBACK"))
        rt, chan = c.runtime([approve(9004)])
        res = _review(rt, pid)
        c.check("after A1 control is served to everyone (contain, then end on control)", res["outcome"] == "verified" and c.served(rt, 9004) == {"control"})
        c.check("verification passed", c.status(conn, pid) == "VERIFIED")


def s5(c: Ctx):
    with world("S5"):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9005)
        row = db.get_proposal(conn, pid)
        c.check("HARMFUL_VARIANT, priority NORMAL", (row["verdict"], row["priority"]) == ("HARMFUL_VARIANT", "NORMAL"))
        c.check("no alert-style message", not [m for m in chan.messages if m.level == "alert" and m.experiment_id == 9005])


def s6(c: Ctx):
    with world("S6"):
        rt, chan, _ = _monitor(c); conn = c.conn()
        c.check("no proposal of any kind", c.pid(conn, 9009) == "")
        c.check("notify only: an alert was sent", [m for m in chan.messages if m.experiment_id == 9009 and m.level == "alert"])


def s7(c: Ctx):
    with world("S7"):
        rt, chan, _ = _monitor(c); conn = c.conn()
        names = {9002: "E2 inconclusive", 9007: "E7 sample ratio", 9008: "E8 collecting data", 9010: "E10 null results", 9011: "E11 guardrail warning",
                 9012: "E12 direction semantics", 9013: "E13 unknown direction"}
        for exp, label in names.items():
            ev = [e for e in audit.show_experiment(conn, exp) if e["type"] == "EVALUATED"]
            reasons = ev[-1]["detail"].get("reasons") if ev else None
            c.check(f"{label}: no proposal, reason recorded with its numbers", c.pid(conn, exp) == "" and bool(reasons) and all("numbers" in r for r in reasons),
                    ", ".join(r["code"] for r in reasons or []))


def s8(c: Ctx):
    with world("S8_A1"):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
        rt, chan = c.runtime([{"decision": "reject", "comment": "no"}])
        res = _review(rt, pid)
        c.check("A1 reject: no flag state change", res["outcome"] == "rejected" and not rt.prober.store.calls and c.served(rt, 9001) == {"control", "buy_now"})
    with world("S8_A2", repo=True):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
        rt, chan = c.runtime([approve(9001)]); _review(rt, pid)
        rt, chan = c.runtime([{"decision": "reject"}])
        res = run_cleanup(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        c.check("A2 reject: no worktree", res["outcome"] == "rejected" and not Path(".guardian/worktrees").exists())
    with world("S8_A3", repo=True):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
        rt, chan = c.runtime([approve(9001)]); _review(rt, pid)
        rt, chan = c.runtime([APPROVE, {"decision": "reject"}])
        res = run_cleanup(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        job = dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())
        c.check("A3 reject: nothing pushed, no PR", res["outcome"] == "rejected" and rt.github.branch_sha(job["branch"]) is None and rt.github.find_pr(job["branch"]) is None)


def s9(c: Ctx):
    with world("S9"):
        rt, chan, _ = _monitor(c, cycles=2, advance=True); conn = c.conn(); pid = c.pid(conn, 9014)
        c.check("proposal created after 2 stable cycles", c.status(conn, pid) == "PENDING_APPROVAL")
        rt, chan = c.runtime([approve(9014)])
        rt.source.clock.advance()                                       # cycle 3 data arrives before the person looks
        res = _review(rt, pid)
        why = [e for e in audit.show(conn, pid) if e["type"] == "STATE_SUPERSEDED"]
        c.check("stale evidence: SUPERSEDED before anyone is asked, and explained",
                res["outcome"] == "superseded" and why and "evidence changed" in why[0]["detail"]["explanation"] and not chan.requests)
    with world("S9_voided"):
        rt, chan, _ = _monitor(c, cycles=2, advance=True); conn = c.conn(); pid = c.pid(conn, 9014)
        holder = {}

        def decide(req):
            holder["rt"].source.clock.advance()                          # the data moves while the person reads
            return approve(9014)
        rt, chan = c.runtime([decide]); holder["rt"] = rt
        res = _review(rt, pid)
        c.check("approval voided when the evidence moves during review", res["outcome"] == "voided" and c.status(conn, pid) == "SUPERSEDED"
                and any(e["type"] == "APPROVAL_VOIDED" for e in audit.show(conn, pid)))


def _through_pr(c: Ctx, *, a3_probe: dict | None = None):
    """S1, then cleanup to a raised PR. Returns (conn, pid, rt)."""
    rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
    rt, chan = c.runtime([approve(9001)]); _review(rt, pid)
    if c.interactive:
        rt, chan = c.runtime()
    else:
        def a3(req):
            if a3_probe is not None:
                job = dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())
                a3_probe["branch_on_remote_at_a3"] = rt.github.branch_sha(job["branch"])
                a3_probe["diff_shown"] = req.get("diff", "")
            return APPROVE
        rt, chan = c.runtime([APPROVE, a3])
    res = run_cleanup(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
    return conn, pid, rt, res


def s10(c: Ctx):
    with world("S10", repo=True):
        probe: dict = {}
        conn, pid, rt, res = _through_pr(c, a3_probe=probe)
        job = dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())
        wt = Path(job["worktree_path"])
        shop = (wt / "shop.py").read_text(encoding="utf-8") if wt.exists() else ""
        refs = {r["kind"] for r in conn.execute("SELECT kind FROM code_references WHERE job_id=?", (job["job_id"],))}
        c.check("redundant flag found by scan (alias included)", "code" in refs and conn.execute("SELECT COUNT(*) FROM code_references WHERE job_id=? AND path='constants.py'", (job["job_id"],)).fetchone()[0] == 1)
        c.check("edits applied in a worktree, main repo untouched", wt.exists() and git.is_clean(".guardian/demo_repo") and git.head_sha(".guardian/demo_repo") == job["base_sha"])
        runs = {r["kind"]: r["exit_code"] for r in conn.execute("SELECT kind, exit_code FROM verification_runs WHERE job_id=?", (job["job_id"],))}
        c.check("lint, build and tests green against the baseline", runs and all(v == 0 for v in runs.values()) and len(runs) == 6, str(runs))
        c.check("the PR approval showed the diff", "track_exposure" in probe.get("diff_shown", "") and probe.get("diff_shown", "").startswith("diff --git"))
        c.check("PR raised only after A3 (no branch on the remote when A3 was asked)", probe.get("branch_on_remote_at_a3") is None and res["outcome"] == "pr_raised" and rt.github.find_pr(job["branch"]))
        c.check("decoys untouched, conversion trackEvent kept", 'is_feature_enabled("checkout_cta_v2")' in shop and 'track_event("purchase"' in shop and
                (wt / "legacy/old_shop.py").read_text() == Path(".guardian/demo_repo/legacy/old_shop.py").read_text())
        c.check("nothing merged", not json.loads(Path(os.environ["FAKE_GITHUB_PATH"]).read_text())["prs"]["1"]["merged"])


def s11(c: Ctx):
    with world("S11", repo=True):
        rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
        rt, chan = c.runtime([approve(9001)]); _review(rt, pid)
        bad = json.loads(json.dumps(DEMO_SCRIPT[("checkout_cta", "buy_now")]))
        bad[2]["new"] = '    return "Buy now!!"\n'                      # parses and passes every validator, but the behaviour changed
        rt, chan = c.runtime([APPROVE, APPROVE])
        rt.coder = ScriptedCoder([bad])
        res = run_cleanup(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        job = dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())
        c.check("red tests: verification failed, no PR offered", res["outcome"] == "verification_failed" and len(chan.requests) == 1)
        c.check("worktree kept for you, nothing committed", Path(job["worktree_path"]).exists() and
                git.run(["rev-list", "--count", f"{job['base_sha']}..HEAD"], job["worktree_path"]) == "0")


def s12(c: Ctx):
    with world("S12", repo=True):
        conn, pid, rt, res = _through_pr(c)
        rt, chan = c.runtime([{**approve(9001), "typed_phrase": "DELETE checkout_cta"}])
        early = run_finish(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        c.check("finish refuses until the PR is merged (by you)", early["outcome"] == "not_merged" and not rt.prober.store.deleted)
        rt.github.fake_merge(1)                                          # stands in for YOU merging on GitHub
        rt, chan = c.runtime([{"decision": "approve", "typed_phrase": "DELETE"}, {"decision": "approve", "typed_phrase": "DELETE checkout_cta"}])
        res = run_finish(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        req = chan.requests[0] if chan.requests else {}
        c.check("warns about evaluation data and needs DELETE <flag_name>", any("evaluation data" in l for l in req.get("evidence_lines", [])) and req.get("typed_phrase") == "DELETE checkout_cta")
        c.check("the wrong phrase did not delete", any(e["type"] == "DECISION_INVALID" for e in audit.show(conn, pid)))
        gone = [f for f in rt.gateway.read("list_project_features", {"project_pk": DEMO_PROJECT_ID, "search": "checkout_cta"})["results"] if f["name"] == "checkout_cta"]
        c.check("deleted via the verified route and confirmed by listing features", res["outcome"] == "deleted" and not gone and c.status(conn, pid) == "FLAG_DELETED")


def s13(c: Ctx):
    """kill -9 through the REAL command line: the process dies at a node boundary, the next command resumes."""
    points = ["load_proposal:after", "revalidate_evidence:after", "preflight_build_plan:after", "request_approval:after", "check_decision:after",
              "apply_plan:before", "apply_plan:after", "read_back:after", "probe_verify:before"]
    for point in points:
        with world("S13_" + point.replace(":", "_")):
            rt, chan, _ = _monitor(c); conn = c.conn(); pid = c.pid(conn, 9001)
            answers = "tester\napprove\nEND 9001\n" * 2
            env = {**os.environ, "PYTHONPATH": str(ROOT)}
            first = subprocess.run([sys.executable, "-m", "guardian", "review", pid], input=answers, env={**env, "GUARDIAN_CRASH_AT": point},
                                   capture_output=True, text=True, timeout=300)
            second = subprocess.run([sys.executable, "-m", "guardian", "review", pid], input=answers, env=env, capture_output=True, text=True, timeout=300)
            store = json.loads(Path(os.environ["FAKE_STORE_PATH"]).read_text())
            appr = [r[0] for r in conn.execute("SELECT decision FROM approvals WHERE proposal_id=?", (pid,))]
            c.check(f"kill -9 at {point}: resumed, verified, one approval, one write",
                    first.returncode == 137 and second.returncode == 0 and c.status(conn, pid) == "VERIFIED" and appr == ["APPROVED"]
                    and store["effects"].get("experiment_complete") == 1, f"first rc {first.returncode}, second rc {second.returncode}")
    with world("S13_finish", repo=True):
        conn, pid, rt, res = _through_pr(c)
        rt.github.fake_merge(1)
        answers = "tester\napprove\nDELETE checkout_cta\n" * 2
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        first = subprocess.run([sys.executable, "-m", "guardian", "finish", pid], input=answers, env={**env, "GUARDIAN_CRASH_AT": "delete_flag:after"}, capture_output=True, text=True, timeout=300)
        second = subprocess.run([sys.executable, "-m", "guardian", "finish", pid], input=answers, env=env, capture_output=True, text=True, timeout=300)
        store = json.loads(Path(os.environ["FAKE_STORE_PATH"]).read_text())
        c.check("kill -9 around the flag deletion: deleted exactly once, nothing lost",
                first.returncode == 137 and second.returncode == 0 and c.status(conn, pid) == "FLAG_DELETED" and store["effects"].get("feature_delete") == 1)


def s14(c: Ctx):
    with world("S14", repo=True):
        conn, pid, rt, res = _through_pr(c)
        rt.github.fake_merge(1)
        rt, chan = c.runtime([{"decision": "approve", "typed_phrase": "DELETE checkout_cta"}])
        run_finish(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])
        t = [e["type"] for e in audit.show(conn, pid)]
        story = ["PROPOSAL_CREATED", "APPROVAL_REQUESTED", "STATE_APPROVED", "STATE_VERIFIED", "REFERENCES_FOUND", "VERIFICATION_DONE", "PR_APPROVED",
                 "STATE_PR_RAISED", "STATE_PR_MERGED", "STATE_FLAG_DELETED"]
        pos = [t.index(x) if x in t else -1 for x in story]
        c.check("audit show: evidence, approval, actions, verification, PR link, deletion in order", -1 not in pos and pos == sorted(pos), str(pos))
        pr = next((e for e in audit.show(conn, pid) if e["type"] == "STATE_PR_RAISED"), None)
        c.check("the PR link and head sha are in the audit", bool(pr) and pr["detail"]["pr_url"] and len(pr["detail"]["head_sha"]) == 40)
        c.check("audit verify passes", audit.verify(conn).ok)
        # tamper evidence: rewrite one event in a COPY (with the append-only trigger dropped) and the chain must break
        import sqlite3
        t2 = sqlite3.connect("tampered.db"); t2.row_factory = sqlite3.Row
        conn.backup(t2)                                                   # a consistent copy (the live database is in WAL mode)
        t2.execute("DROP TRIGGER audit_no_update")
        t2.execute("UPDATE audit_events SET payload_json = replace(payload_json, 'WINNER', 'LOSER') WHERE event_type='PROPOSAL_CREATED'")
        t2.commit()
        c.check("a rewritten event is detected by audit verify", not audit.verify(t2).ok)
        t2.close()


SCENARIOS: dict[str, tuple[str, str, Callable[[Ctx], None]]] = {
    "S1": ("higher_better_win", "Higher is better, a variant wins: ask, roll out, verify", s1),
    "S2": ("two_winners", "Two variants qualify: the person chooses", s2),
    "S3": ("lower_better_win", "Lower is better, a variant wins: direction normalised", s3),
    "S4": ("critical_rollback", "Critical metric, very bad variant: alert, then move everyone to control", s4),
    "S5": ("harm_noncritical", "Non-critical harm: proposal, no alert", s5),
    "S6": ("systemic_failure", "Systemic failure: notify only", s6),
    "S7": ("no_proposal_cases", "Seven cases that must NOT produce a proposal", s7),
    "S8": ("rejections", "Rejection at A1, A2 and A3 changes nothing", s8),
    "S9": ("stale_evidence", "Stale evidence supersedes or voids an approval", s9),
    "S10": ("cleanup_then_pr", "Find the redundant flag, clean it up, raise the PR", s10),
    "S11": ("red_tests", "Red tests: no PR is offered", s11),
    "S12": ("flag_deletion", "Delete the flag only after the merge, with a typed phrase", s12),
    "S13": ("crash_safety", "kill -9 through the real command line, then resume", s13),
    "S14": ("audit", "One audit story, and tampering is detected", s14),
}
ALIASES = {v[0]: k for k, v in SCENARIOS.items()}


def resolve(name: str) -> str | None:
    n = name.strip()
    return n.upper() if n.upper() in SCENARIOS else ALIASES.get(n.lower())


def run_scenario(sid: str, *, interactive: bool = False) -> Result:
    title, fn = SCENARIOS[sid][1], SCENARIOS[sid][2]
    c, t0, err = Ctx(interactive), time.monotonic(), None
    try:
        fn(c)
    except Exception as e:  # noqa: BLE001 - a crashing scenario is a failing scenario, with the reason
        err = f"{type(e).__name__}: {str(e)[:300]}"
    return Result(sid, title, c.checks, round(time.monotonic() - t0, 1), err)


def render(results: list[Result]) -> str:
    from rich.console import Console
    from rich.table import Table
    con = Console(record=True, width=130)
    t = Table(title="Scenarios (fake world: no Flagsmith, GitHub or model is reachable)")
    for col in ("id", "scenario", "checks", "result", "s"):
        t.add_column(col, no_wrap=col != "scenario")
    for r in results:
        passed = sum(ch.ok for ch in r.checks)
        t.add_row(r.id, SCENARIOS[r.id][0], f"{passed}/{len(r.checks)}", "[green]PASS[/]" if r.ok else "[red]FAIL[/]", str(r.seconds))
    con.print(t)
    for r in results:
        for ch in r.checks:
            if not ch.ok:
                con.print(f"[red]{r.id} FAILED[/]: {ch.name} {('(' + ch.detail + ')') if ch.detail else ''}")
        if r.error:
            con.print(f"[red]{r.id} ERROR[/]: {r.error}")
    con.print("[bold green]all scenarios pass[/]" if all(r.ok for r in results) else "[bold red]some scenarios failed[/]")
    return con.export_text()


def run(args: list[str]) -> int:
    interactive = "--interactive" in args
    names = [a for a in args if not a.startswith("--")]
    if not names or names == ["list"]:
        for sid, (name, title, _) in SCENARIOS.items():
            print(f"{sid:4} {name:20} {title}")
        print("\nusage: guardian demo run <S1..S14 | name | all> [--interactive]")
        return 0
    ids = list(SCENARIOS) if names == ["all"] else [resolve(n) for n in names]
    if None in ids:
        print(f"unknown scenario in {names}; try `guardian demo run list`")
        return 2
    results = []
    for sid in ids:
        print(f"running {sid} {SCENARIOS[sid][0]} ...", flush=True)
        results.append(run_scenario(sid, interactive=interactive))
    render(results)
    return 0 if all(r.ok for r in results) else 1
