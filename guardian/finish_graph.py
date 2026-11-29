"""Finish graph (Phase 2, last step): delete the Flagsmith flag, and only after everything else is done.

    load -> check_merged -> scan_base -> request_a4 -> await_a4 (interrupt) -> check_a4 -> delete_flag -> END

Order of operations (rule 6): shift traffic, clean code, merge and deploy, delete the flag LAST. So this refuses until
 * the pull request was merged (by you: there is no merge call anywhere in this code), and
 * the merged base branch has no code that still reads the flag.
Deleting a flag also removes its evaluation data and cannot be undone, so it needs gate A4 and a typed `DELETE <flag>`.
The deletion is confirmed by listing the project's features afterwards; "the call succeeded" is not enough.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import approvals, cleanup as cl
from .adapters import git
from .adapters.github import GithubError
from .gateway import GatewayError, NeedsReconcile, Refused
from .graphs.monitor import Runtime
from .graphs.proposal import _audit_once, _crash_hook, issue_token, messages_alert, messages_info
from .store import audit, db

NODES = ("load", "check_merged", "scan_base", "request_a4", "await_a4", "check_a4", "delete_flag")
A4_STEPS = (301,)


class FinishState(TypedDict, total=False):
    proposal_id: str
    run_id: str
    outcome: str | None
    reason: str | None
    request: dict | None
    decision: dict | None


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def a4_plan(project_id: int, feature_id: int, flag: str) -> list[dict]:
    return [{"n": A4_STEPS[0], "backend": "mgmt", "tool": "feature_delete", "reversible": False,
             "description": f"Delete the flag {flag} from the Flagsmith project, with its experiment history and evaluation data (cannot be undone)",
             "args": {"project_pk": project_id, "id": feature_id}}]


def typed_phrase(flag: str) -> str:
    return f"DELETE {flag}"


def build_finish_graph(rt: Runtime, checkpointer):
    gw, conn, policy = rt.gateway, rt.conn, rt.policy

    def guarded(name, fn):
        def run(state: FinishState) -> dict:
            _crash_hook(name, "before")
            out = fn(state)
            _crash_hook(name, "after")
            return out
        return run

    def prow(pid: str) -> dict:
        return dict(db.get_proposal(conn, pid))

    def jrow(pid: str) -> dict:
        return dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())

    def prr(pid: str) -> dict | None:
        r = conn.execute("SELECT * FROM pull_requests WHERE job_id=?", (f"job_{pid}",)).fetchone()
        return dict(r) if r else None

    def project_id() -> int:
        """The configured project, not "the first project of the first organization": that ordering is not guaranteed and
        names the wrong project the moment a second one exists, which here would aim an irreversible delete (`D-I10-01`)."""
        pk = getattr(rt.source, "project_id", None)
        if pk:
            return int(pk)
        org = gw.read("list_organizations", {})["results"][0]
        return gw.read("list_projects_in_organization", {"id": org["id"]})["result"][0]["id"]

    def listed(flag: str, pk: int) -> list[dict]:
        res = gw.read("list_project_features", {"project_pk": pk, "search": flag})
        return [f for f in res.get("results", []) if f["name"] == flag]

    def attempted(pid: str) -> bool:
        """Step 301 already ran or started. A crash can leave the flag legitimately gone, and the reconcile path below
        is what reads that correctly, so the target check must not speak for it (`D-I10-05`)."""
        return bool(conn.execute("SELECT 1 FROM action_log WHERE idempotency_key=? AND status IN ('STARTED','SUCCEEDED')",
                                 (f"{pid}:{A4_STEPS[0]}",)).fetchone())

    def target_ok(flag: str, feature_id: int, pk: int) -> str | None:
        """The flag the plan names must really be that project's flag under that id. Returns why not, or None."""
        found = listed(flag, pk)
        if not found:
            return f"project {pk} lists no flag named {flag}"
        ids = [f["id"] for f in found]
        if feature_id not in ids:
            return f"{flag} in project {pk} has id {ids[0]}, not the recorded {feature_id}; it was recreated"
        return None

    def end_or(nxt: str):
        return lambda state: END if state.get("outcome") else nxt

    # ---- 1. is it ready?
    def load(state: FinishState) -> dict:
        row = db.get_proposal(conn, state["proposal_id"])
        if row is None:
            return {"outcome": "not_found", "reason": f"no proposal {state['proposal_id']}"}
        st = row["status"]
        if st == "FLAG_DELETED":
            return {"outcome": "already_deleted", "reason": f"the flag {row['feature_name']} was already deleted"}
        if st not in ("PR_RAISED", "PR_MERGED"):
            return {"outcome": "not_ready", "reason": f"finish needs a proposal whose PR was raised; this one is {st}"}
        return {}

    # ---- 2. merged by a person?
    def check_merged(state: FinishState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = prow(pid)
        if row["status"] == "PR_MERGED":
            return {}
        pr = prr(pid)
        try:
            live = rt.github.get_pr(pr["pr_number"])
        except GithubError as e:
            return {"outcome": "github_error", "reason": str(e)[:200]}
        if not live["merged"]:
            if live["state"] == "closed":
                # Record the closure, so this cleanup stops holding the repository's pull-request lane
                # (`cleanup_lane`). The proposal stays PR_RAISED: whether to reopen or redo it is a
                # person's call, but no other cleanup should wait on a decision already taken.
                with db.txn(conn):
                    conn.execute("UPDATE pull_requests SET status='CLOSED' WHERE job_id=?", (pr["job_id"],))
                    audit.append(conn, "PR_CLOSED", "system", run_id=run_id, proposal_id=pid, node="check_merged",
                                 payload={"pr_url": live["url"], "pr_number": live["number"]})
                return {"outcome": "pr_closed", "reason": f"the PR was closed without merging ({live['url']}); the flag stays"}
            return {"outcome": "not_merged", "reason": f"the PR is not merged yet ({live['url']}). Merge it yourself, deploy, then run finish again. The flag stays."}
        db.transition(conn, pid, "PR_MERGED", actor="system", node="check_merged", run_id=run_id,
                      payload={"pr_url": live["url"], "pr_number": live["number"], "merge_sha": live.get("merge_sha")})
        with db.txn(conn):
            conn.execute("UPDATE pull_requests SET status='MERGED' WHERE job_id=?", (pr["job_id"],))
        return {}

    # ---- 3. the merged code must no longer read the flag
    def scan_base(state: FinishState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row, job, pr = prow(pid), jrow(pid), prr(pid)
        base = json.loads(conn.execute("SELECT payload_json FROM audit_events WHERE proposal_id=? AND event_type='STATE_PR_RAISED' ORDER BY event_id DESC LIMIT 1",
                                       (pid,)).fetchone()[0])["base"]
        try:
            git.run(["fetch", "--no-tags", "-q", rt.github.remote_url, f"+refs/heads/{base}:refs/guardian/merged-base"], job["repo"], timeout=300,
                    env=git.auth_env(rt.github.remote_url, getattr(rt.github, "token", None) or getattr(rt.github, "_token", None)))
            files = cl.filter_tree(git.read_tree_at(job["repo"], "refs/guardian/merged-base"), cl.Config.load(job["repo"]))
        except git.GitError as e:
            return {"outcome": "scan_failed", "reason": f"could not read the merged {base} branch: {e}"[:300]}
        refs = cl.find_references(files, row["feature_name"])
        code = [r for r in refs if r["kind"] == "code"]
        text = [r for r in refs if r["kind"] != "code"]
        sha = git.run(["rev-parse", "refs/guardian/merged-base"], job["repo"])
        audit.append(conn, "BASE_SCANNED", "system", run_id=run_id, proposal_id=pid, node="scan_base",
                     payload={"base": base, "sha": sha, "code_references": len(code), "text_mentions": len(text)})
        if code:
            first = code[0]
            return {"outcome": "still_referenced",
                    "reason": f"{len(code)} code reference(s) to {row['feature_name']} remain on {base} (first: {first['path']}:{first['line']}). "
                              "Deleting the flag now would break them. The flag stays."}
        rt.scratch["base_scan"] = {"base": base, "sha": sha, "text_mentions": len(text)}
        return {}

    # ---- 4. gate A4
    def _evidence(pid: str, scan: dict) -> str:
        pr = prr(pid)
        return _sha({"pr": pr["pr_number"], "base": scan["base"], "sha": scan["sha"], "feature": prow(pid)["feature_id"]})

    def _scan(pid: str) -> dict:
        s = rt.scratch.get("base_scan")
        if s:
            return s
        e = json.loads(conn.execute("SELECT payload_json FROM audit_events WHERE proposal_id=? AND event_type='BASE_SCANNED' ORDER BY event_id DESC LIMIT 1", (pid,)).fetchone()[0])
        return {"base": e["base"], "sha": e["sha"], "text_mentions": e["text_mentions"]}

    def request_a4(state: FinishState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row, pr, scan = prow(pid), prr(pid), _scan(pid)
        pk = project_id()
        why = None if attempted(pid) else target_ok(row["feature_name"], row["feature_id"], pk)
        if why is not None:
            return {"outcome": "target_mismatch", "reason": f"not asking to delete anything: {why}"}
        plan = a4_plan(pk, row["feature_id"], row["feature_name"])
        ehash = _evidence(pid, scan)
        lines = [f"Pull request {pr['pr_url']} was merged. The {scan['base']} branch ({scan['sha'][:10]}) has no code that reads {row['feature_name']}.",
                 f"Mentions left in comments or docs: {scan['text_mentions']} (harmless).",
                 "",
                 f"WARNING: deleting the flag {row['feature_name']} also deletes its experiment history and evaluation data in Flagsmith. This cannot be undone.",
                 "Make sure the merged code is deployed everywhere first: an old version that still reads the flag will fall back to its default."]
        steps = [{"n": s["n"], "text": s["description"], "reversible": False, "simulated": False} for s in plan]
        req = {"proposal_id": pid, "gate": "A4", "kind": "FLAG_DELETE", "headline": f"Delete flag {row['feature_name']}", "priority": "NORMAL", "alert": False,
               "verdict": row["verdict"], "experiment_id": row["experiment_id"], "experiment_name": row["feature_name"], "feature_name": row["feature_name"],
               "environment_id": row["environment_id"], "mode": gw.mode, "evidence_hash": ehash, "evidence_lines": lines, "candidates": ["delete"],
               "choose_required": False, "plan_hashes": {"delete": approvals.plan_hash(plan)}, "typed_phrase": typed_phrase(row["feature_name"]),
               "steps": steps, "steps_by_candidate": {"delete": steps}, "ttl_minutes": policy.approval_ttl_minutes}
        _audit_once(conn, "APPROVAL_REQUESTED", pid, "A4" + ehash, "system", {"gate": "A4", "plan_hash": req["plan_hashes"]["delete"], "evidence_hash": ehash},
                    run_id=run_id, node="request_a4")
        return {"request": req}

    def await_a4(state: FinishState) -> dict:
        return {"decision": interrupt(state["request"])}

    def a4_approved(pid: str) -> bool:
        return bool(conn.execute("SELECT 1 FROM approvals WHERE proposal_id=? AND gate='A4' AND decision='APPROVED'", (pid,)).fetchone())

    def check_a4(state: FinishState) -> dict:
        pid, run_id, d = state["proposal_id"], state["run_id"], state.get("decision") or {}
        row = prow(pid)
        if row["status"] != "PR_MERGED":
            return {"outcome": "not_ready", "reason": f"proposal is {row['status']}"}
        if a4_approved(pid):
            return {}
        pk = project_id()
        plan = a4_plan(pk, row["feature_id"], row["feature_name"])
        ehash = _evidence(pid, _scan(pid))

        def bad(code, text):
            audit.append(conn, "DECISION_INVALID", "system", run_id=run_id, proposal_id=pid, node="check_a4", payload={"gate": "A4", "code": code, "text": text})
            return {"outcome": "invalid", "reason": f"{code}: {text}"}
        if d.get("proposal_id") != pid or d.get("gate") != "A4":
            return bad("wrong_target", "decision names another proposal or gate")
        if d.get("decision") not in ("approve", "reject", "defer"):
            return bad("bad_decision", f"decision must be approve, reject or defer, got {d.get('decision')!r}")
        actor = str(d.get("actor") or "")
        if not actor.startswith("human:") or len(actor) <= 6:
            return bad("no_actor", "the decision must name a person as 'human:<name>'")
        if d.get("evidence_hash") != ehash:
            return bad("evidence_changed", "what was shown has changed since; ask again")
        if d["decision"] == "defer":
            audit.append(conn, "DECISION_DEFERRED", actor, run_id=run_id, proposal_id=pid, node="check_a4", payload={"gate": "A4"})
            return {"outcome": "deferred", "reason": "left pending; the flag stays"}
        if d["decision"] == "reject":
            db.record_approval(conn, proposal_id=pid, gate="A4", decision="REJECTED", actor=actor, comment=d.get("comment"), run_id=run_id)
            return {"outcome": "rejected", "reason": "the flag stays"}
        if d.get("plan_hash") != approvals.plan_hash(plan):
            return bad("plan_hash_mismatch", "the plan you approved is not the plan stored")
        if str(d.get("typed_phrase") or "").strip() != typed_phrase(row["feature_name"]):
            return bad("typed_phrase", f"type {typed_phrase(row['feature_name'])!r} exactly to confirm")
        try:
            approvals._check_secret(gw.secret)
        except approvals.ApprovalError as e:
            return bad(e.code, e.message)
        token = issue_token(rt, proposal_id=pid, gate="A4", plan=plan, evidence_hash=ehash, actor=actor)
        db.record_approval(conn, proposal_id=pid, gate="A4", decision="APPROVED", actor=actor, comment=d.get("comment"),
                           token_hash=approvals.token_hash(token), issued_at=db.now_iso(), typed_ok=True, run_id=run_id)
        rt.scratch["token_A4"] = token
        return {}

    # ---- 5. delete, then look
    def delete_flag(state: FinishState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = prow(pid)
        if row["status"] == "FLAG_DELETED":
            return {"outcome": "deleted", "reason": "already deleted"}
        pk = project_id()
        why = None if attempted(pid) else target_ok(row["feature_name"], row["feature_id"], pk)
        if why is not None:                                               # re-read live right before the irreversible call
            return {"outcome": "target_mismatch", "reason": f"nothing was deleted: {why}"}
        plan = a4_plan(pk, row["feature_id"], row["feature_name"])
        ehash = _evidence(pid, _scan(pid))
        token = rt.scratch.pop("token_A4", None)
        if token is None:
            ap = conn.execute("SELECT * FROM approvals WHERE proposal_id=? AND gate='A4' AND decision='APPROVED' ORDER BY approval_id DESC LIMIT 1", (pid,)).fetchone()
            if ap is None or (gw.now() - datetime.fromisoformat(ap["issued_at"])).total_seconds() / 60 > policy.approval_ttl_minutes:
                return {"outcome": "approval_expired", "reason": "the A4 approval is missing or older than approval_ttl_minutes; ask again"}
            token = issue_token(rt, proposal_id=pid, gate="A4", plan=plan, evidence_hash=ehash, actor=ap["actor"])
            audit.append(conn, "TOKEN_REISSUED", "system", proposal_id=pid, payload={"gate": "A4", "token_hash": approvals.token_hash(token)})
        kw = dict(plan=plan, step_no=A4_STEPS[0], token=token, proposal_id=pid, evidence_hash=ehash, run_id=run_id)
        if gw.mode != "live":
            res = gw.write(**kw)
            audit.append(conn, "DRY_RUN_PREVIEW", "system", run_id=run_id, proposal_id=pid, node="delete_flag", payload={"steps": [{"n": A4_STEPS[0], "status": res.status}]})
            return {"outcome": "dry_run_preview", "reason": "dry-run: the flag was not deleted"}
        try:
            try:
                gw.write(**kw)
            except NeedsReconcile:
                if not listed(row["feature_name"], pk):                       # the delete went through before the crash
                    gw.reconcile(proposal_id=pid, step_no=A4_STEPS[0], tool_name="mgmt:feature_delete", note="the flag is already gone")
                    gw.write(**kw)
                else:
                    gw.write(**kw, resume=True)
        except (Refused, GatewayError) as e:
            # The call may have taken effect and lost its answer. Trust the read-back, not the error (`D-I12-01`):
            # a 500 after the delete left the flag really gone, and returning "failed" here stranded the proposal at
            # PR_MERGED for good, because a retry then deletes nothing and fails again. Found by chaos, not by a test.
            if listed(row["feature_name"], pk):
                return {"outcome": "delete_failed", "reason": f"{e.code}: {e.message}"[:300]}
            gw.reconcile(proposal_id=pid, step_no=A4_STEPS[0], tool_name="mgmt:feature_delete",
                         note=f"the call answered {e.code} but the flag is gone: the response was lost, not the delete")
            audit.append(conn, "DELETE_RECONCILED", "system", run_id=run_id, proposal_id=pid, node="delete_flag",
                         payload={"error": f"{e.code}: {e.message}"[:200], "confirmed_by": "list_project_features returned no match"})
        still = listed(row["feature_name"], pk)
        if still:
            rt.channel.notify(messages_alert(row, f"Flag {row['feature_name']} still listed", "The delete call succeeded but the flag is still in the project's feature list. Check Flagsmith."))
            return {"outcome": "delete_unconfirmed", "reason": "the flag is still listed after the delete"}
        db.transition(conn, pid, "FLAG_DELETED", actor="system", node="delete_flag", run_id=run_id,
                      payload={"flag": row["feature_name"], "confirmed_by": "list_project_features returned no match"})
        rt.channel.notify(messages_info(row, f"Flag {row['feature_name']} deleted", "Confirmed: it is no longer in the project's feature list."))
        return {"outcome": "deleted", "reason": "confirmed absent from the feature list"}

    g = StateGraph(FinishState)
    for name, fn in [("load", load), ("check_merged", check_merged), ("scan_base", scan_base), ("request_a4", request_a4),
                     ("await_a4", await_a4), ("check_a4", check_a4), ("delete_flag", delete_flag)]:
        g.add_node(name, guarded(name, fn))
    g.add_edge(START, "load")
    g.add_conditional_edges("load", end_or("check_merged"), ["check_merged", END])
    g.add_conditional_edges("check_merged", end_or("scan_base"), ["scan_base", END])
    g.add_conditional_edges("scan_base", end_or("request_a4"), ["request_a4", END])
    g.add_conditional_edges("request_a4", end_or("await_a4"), ["await_a4", END])   # request_a4 can now refuse (`D-I10-01`)
    g.add_edge("await_a4", "check_a4")
    g.add_conditional_edges("check_a4", end_or("delete_flag"), ["delete_flag", END])
    g.add_edge("delete_flag", END)
    return g.compile(checkpointer=checkpointer)
