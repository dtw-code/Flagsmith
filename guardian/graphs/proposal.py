"""Proposal graph, P1 to P5 (Phase 2 section 7.2), with gate A1.

    START -> load_proposal (P1) -> revalidate_evidence (P2) -> preflight_build_plan (P3) -> request_approval (P4)
          -> await_decision (interrupt) -> check_decision (P5)
          -> dry_run_preview -> END                                   (GUARDIAN_MODE=dry_run)
          -> apply_plan (P6/P7) -> read_back (P8) -> probe_verify (P9) -> END   (GUARDIAN_MODE=live)
    Any node may end the run early by setting `outcome` (superseded, failed_preflight, rejected, invalid, ...).

Rules that matter here:
 * Nothing is written to Flagsmith before check_decision has validated a human decision (I1). P1 to P4 only read.
 * check_decision is the ONLY place a token is minted (`_issue_token`); a grep test enforces it.
 * The token is never put in graph state or the database (only its sha256 is stored): it lives in `rt.scratch`.
 * Every node can run twice (crash and resume) without a second effect: the store is the source of truth and the
   checkpointer only says where to continue.
 * Graph state is channel neutral JSON without secrets.
P6/P7 are one node because the end-experiment call also serves the target (DECISIONS 6). In dry-run the graph ends with a
gateway DRY_RUN preview, which exercises the token and plan-hash path without a write. Live runs execute the approved
plan step by step, stop at the first failure (I8), and verify by read-back and by probing identities (I9).
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .. import approvals, messages, plans as planlib, stats
from ..gateway import GatewayError, NeedsReconcile, Refused
from .monitor import Runtime
from ..sources import FixtureResultsSource
from ..store import audit, db

GATE = "A1"
NODES_COMMON = ("load_proposal", "revalidate_evidence", "preflight_build_plan", "request_approval", "await_decision", "check_decision")
NODES_DRY = (*NODES_COMMON, "dry_run_preview")
NODES_LIVE = (*NODES_COMMON, "apply_plan", "read_back", "probe_verify")
NODES = NODES_DRY
PREVIEW_RUN_LIMIT = 100


class ProposalState(TypedDict, total=False):
    proposal_id: str
    run_id: str
    outcome: str | None            # set when this run ends early or finishes: see OUTCOMES
    reason: str | None
    verdict: dict | None
    request: dict | None
    decision: dict | None


OUTCOMES = ("verified", "partial", "failed", "voided_before_apply", "approval_expired", "applied_unverified", "not_found", "not_pending", "superseded", "revalidation_failed", "failed_preflight", "invalid", "deferred",
            "rejected", "voided", "approved", "approved_no_preview")


# --------------------------------------------------------------------------------------------------- helpers
def _crash_hook(name: str, when: str) -> None:
    """Test hook: GUARDIAN_CRASH_AT=<node>:<before|after> kills the process without cleanup (like kill -9)."""
    if os.environ.get("GUARDIAN_CRASH_AT") == f"{name}:{when}":
        os._exit(137)


def _verdict(d: dict) -> stats.Verdict:
    return stats.Verdict(**{k: d[k] for k in d if k in stats.Verdict.__dataclass_fields__})


def _env_key(rt: Runtime, env_id: int, run_id: str | None) -> str:
    gw = rt.gateway
    for key, eid in gw.env_keys.items():
        if eid == env_id:
            return key
    for org in gw.read("list_organizations", {}, run_id=run_id)["results"]:             # discovery, as the monitor does
        for proj in gw.read("list_projects_in_organization", {"id": org["id"]}, run_id=run_id)["result"]:
            for env in gw.read("list_project_environments", {"id": proj["id"]}, run_id=run_id)["result"]:
                gw.env_keys[env["api_key"]] = env["id"]
                if env["id"] == env_id:
                    return env["api_key"]
    raise GatewayError("NOT_FOUND", f"no client key known for environment {env_id}")


def _fetch_experiment(rt: Runtime, row, run_id: str | None) -> dict:
    return rt.gateway.read("get_experiment", {"environment_api_key": _env_key(rt, row["environment_id"], run_id),
                                              "experiment_id": row["experiment_id"]}, run_id=run_id)


def _fetch_evidence(rt: Runtime, row, run_id: str | None) -> dict:
    a = {"environment_api_key": _env_key(rt, row["environment_id"], run_id), "experiment_id": row["experiment_id"]}
    gw = rt.gateway
    return {"experiment": gw.read("get_experiment", a, run_id=run_id), "results": gw.read("get_experiment_results", a, run_id=run_id)["results"],
            "exposures": gw.read("get_experiment_exposures", a, run_id=run_id)["exposures"], "now": rt.now()}


def _evaluate(rt: Runtime, evidence: dict) -> stats.Verdict:
    """Re-validation accepts a `completed` experiment too (an already ended one is handled at the end step)."""
    return stats.evaluate(evidence, rt.policy, prior_consecutive=rt.policy.confirmation_cycles,
                          allowed_statuses=("running", "completed"))


def _same_decision(row, v: stats.Verdict) -> bool:
    """Same verdict AND same thing proposed: the winners that qualify, or the safe state."""
    if row["verdict"] != v.verdict:
        return False
    if row["kind"] == "ROLLOUT_WINNER":
        return sorted(json.loads(row["candidates_json"] or "[]")) == sorted(v.candidates)
    return (json.loads(row["to_state_json"] or "{}").get("target")) == v.safe_state


def _audit_once(conn, event_type: str, proposal_id: str, once_key: str, actor: str, payload: dict, *, run_id=None, node=None) -> bool:
    """Append an audit event unless one with the same once_key already exists (a node replayed after a crash)."""
    hit = conn.execute("SELECT 1 FROM audit_events WHERE proposal_id=? AND event_type=? AND payload_json LIKE ? LIMIT 1",
                       (proposal_id, event_type, f'%"once_key":"{once_key}"%')).fetchone()
    if hit:
        return False
    audit.append(conn, event_type, actor, run_id=run_id, proposal_id=proposal_id, node=node, payload={**payload, "once_key": once_key})
    return True


def _preview_done(conn, proposal_id: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM audit_events WHERE proposal_id=? AND event_type='DRY_RUN_PREVIEW' LIMIT 1",
                             (proposal_id,)).fetchone())


def _row(conn, proposal_id: str) -> dict | None:
    r = db.get_proposal(conn, proposal_id)
    return dict(r) if r else None


def _approval_row(conn, proposal_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM approvals WHERE proposal_id=? AND gate=? AND decision='APPROVED' ORDER BY approval_id DESC LIMIT 1",
                     (proposal_id, GATE)).fetchone()
    return dict(r) if r else None


# --------------------------------------------------------------------------------------------------- the one place a token is minted
def issue_token(rt: Runtime, *, proposal_id: str, gate: str, plan: list[dict], evidence_hash: str, actor: str) -> str:
    """The only place a token is minted. Callers are the decision nodes of the graphs (A1 here, A2 and A3 in cleanup_graph)
    and their resume paths. Binds the token to the approved plan and to the evidence the person was shown."""
    return approvals.mint(rt.gateway.secret or "", proposal_id=proposal_id, gate=gate, plan_hash=approvals.plan_hash(plan),
                          evidence_hash=evidence_hash, actor=actor, scope=[s["n"] for s in plan],
                          ttl_minutes=rt.policy.approval_ttl_minutes)


def _issue_token(rt: Runtime, row: dict, *, actor: str, plan: list[dict]) -> str:
    """A1 token for the approved rollout plan."""
    return issue_token(rt, proposal_id=row["proposal_id"], gate=GATE, plan=plan, evidence_hash=row["evidence_hash"], actor=actor)


# --------------------------------------------------------------------------------------------------- graph
def build_proposal_graph(rt: Runtime, checkpointer):
    gw, conn, policy = rt.gateway, rt.conn, rt.policy

    def guarded(name, fn):
        def run(state: ProposalState) -> dict:
            _crash_hook(name, "before")
            out = fn(state)
            _crash_hook(name, "after")
            return out
        return run

    # ---- P1
    def load_proposal(state: ProposalState) -> dict:
        row = _row(conn, state["proposal_id"])
        if row is None:
            return {"outcome": "not_found", "reason": f"no proposal {state['proposal_id']}"}
        live = gw.mode == "live"
        if live and row["status"] in ("APPROVED", "SHIFTING", "PARTIAL", "APPLIED") and _approval_row(conn, row["proposal_id"]):
            return {"outcome": None, "reason": "resume_apply"}               # approved earlier, not finished: carry on (I7)
        if not live and row["status"] == "APPROVED" and _approval_row(conn, row["proposal_id"]) and not _preview_done(conn, row["proposal_id"]):
            return {"outcome": None, "reason": "already_approved"}            # crash after the decision was recorded: finish up
        if row["status"] != "PENDING_APPROVAL":
            return {"outcome": "not_pending", "reason": f"proposal is {row['status']}"}
        return {}

    def route_load(state: ProposalState) -> str:
        if state.get("outcome"):
            return END
        if state.get("reason") == "resume_apply":
            return "apply_plan"
        return "dry_run_preview" if state.get("reason") == "already_approved" else "revalidate_evidence"

    # ---- P2
    def revalidate_evidence(state: ProposalState) -> dict:
        """Fresh numbers before anyone is asked. If the verdict moved, the proposal is superseded and nobody is asked."""
        row, run_id, pid = _row(conn, state["proposal_id"]), state["run_id"], state["proposal_id"]
        try:
            ev = _fetch_evidence(rt, row, run_id)
        except GatewayError as e:
            audit.append(conn, "REVALIDATION_FAILED", "system", run_id=run_id, proposal_id=pid, node="revalidate_evidence",
                         payload={"code": e.code, "message": e.message[:300]})
            return {"outcome": "revalidation_failed", "reason": f"{e.code}: {e.message[:120]}"}
        v = _evaluate(rt, ev)
        if not _same_decision(row, v):
            why = [r["code"] for r in v.reasons]
            db.transition(conn, pid, "SUPERSEDED", actor="system", node="revalidate_evidence", run_id=run_id,
                          payload={"old_verdict": row["verdict"], "new_verdict": v.verdict, "reasons": why, "at": "revalidation",
                                   "explanation": f"evidence changed before approval: {row['verdict']} is now {v.verdict}"})
            rt.channel.notify(messages_info(row, f"Proposal {pid} superseded",
                                            f"The evidence changed before approval: {row['verdict']} is now {v.verdict} "
                                            f"({', '.join(why) or 'no blocking reason'}). No approval was requested."))
            return {"outcome": "superseded", "reason": f"{row['verdict']} -> {v.verdict}"}
        evidence_id = db.save_evidence(conn, ev, v.evidence_hash, evidence_dir=rt.evidence_dir, srm_warning=v.srm_warning)
        if row["evidence_hash"] != v.evidence_hash:
            db.update_proposal_fields(conn, pid, evidence_id=evidence_id, evidence_hash=v.evidence_hash)
            _audit_once(conn, "EVIDENCE_REFRESHED", pid, v.evidence_hash, "system",
                        {"old": row["evidence_hash"], "new": v.evidence_hash, "verdict": v.verdict}, run_id=run_id, node="revalidate_evidence")
        return {"verdict": v.to_dict()}

    def route_end_or(nxt: str):
        return lambda state: END if state.get("outcome") else nxt

    # ---- P3
    def preflight_build_plan(state: ProposalState) -> dict:
        row, run_id, pid = _row(conn, state["proposal_id"]), state["run_id"], state["proposal_id"]
        try:
            exp = _fetch_experiment(rt, row, run_id)
        except GatewayError as e:
            audit.append(conn, "REVALIDATION_FAILED", "system", run_id=run_id, proposal_id=pid, node="preflight_build_plan",
                         payload={"code": e.code, "message": e.message[:300]})
            return {"outcome": "revalidation_failed", "reason": f"{e.code}: {e.message[:120]}"}
        to_state = json.loads(row["to_state_json"] or "{}")
        if row["kind"] == "ROLLOUT_WINNER":
            to_state["candidates"] = json.loads(row["candidates_json"] or "[]")
        fails = planlib.preflight(row, to_state, exp, policy)
        if fails:
            db.transition(conn, pid, "FAILED", actor="system", node="preflight_build_plan", run_id=run_id,
                          payload={"stage": "FAILED_PREFLIGHT", "failures": [f.to_dict() for f in fails]})
            rt.channel.notify(messages_info(row, f"Proposal {pid} failed pre-flight", "; ".join(f.text for f in fails)))
            return {"outcome": "failed_preflight", "reason": "; ".join(f.code for f in fails)}
        built = planlib.build_plans(row, to_state, exp, with_v2=rt.shift_v2)
        hashes = planlib.hashes(built)
        stored = {**to_state, "plans": built, "plan_hashes": hashes, "experiment_name": exp.get("name")}
        single = next(iter(built)) if len(built) == 1 else None
        fields: dict[str, Any] = {"from_state_json": db._j(exp["experiment_rollout"]), "to_state_json": db._j(stored)}
        if single:
            fields["plan_json"], fields["plan_hash"] = db._j(built[single]), hashes[single]
        if (row["from_state_json"], row["to_state_json"], row["plan_hash"]) != (fields["from_state_json"], fields["to_state_json"],
                                                                                 fields.get("plan_hash", row["plan_hash"])):
            db.update_proposal_fields(conn, pid, **fields)
            _audit_once(conn, "PLAN_BUILT", pid, json.dumps(hashes, sort_keys=True), "system",
                        {"plan_hashes": hashes, "steps": {k: [s["n"] for s in v] for k, v in built.items()}},
                        run_id=run_id, node="preflight_build_plan")
        return {}

    # ---- P4
    def request_approval(state: ProposalState) -> dict:
        row, pid, run_id = _row(conn, state["proposal_id"]), state["proposal_id"], state["run_id"]
        v = _verdict(state["verdict"])
        to_state = json.loads(row["to_state_json"])
        simulated = isinstance(rt.source, FixtureResultsSource)
        candidates = list(to_state["plans"].keys())

        def _step_view(s: dict) -> dict:
            """What the person sees per step, including the real tool and arguments (I7: nothing hidden behind prose)."""
            return {"n": s["n"], "text": s["description"], "reversible": s["reversible"],
                    "simulated": simulated and s["tool"] == "experiment_complete",
                    "tool": s["tool"], "args": s.get("args"), "executed": gw.mode == "live"}
        steps_for = to_state["plans"][candidates[0]]
        lines = messages.winner_lines(v, policy.min_identities_per_variation) if row["kind"] == "ROLLOUT_WINNER" else messages.harm_lines(v)
        req = {"proposal_id": pid, "gate": GATE, "kind": row["kind"], "headline": messages.headline(v),
               "priority": row["priority"], "alert": bool(v.alert), "verdict": row["verdict"],
               "experiment_id": row["experiment_id"], "experiment_name": to_state.get("experiment_name") or str(row["experiment_id"]),
               "feature_name": row["feature_name"], "environment_id": row["environment_id"], "mode": gw.mode,
               "evidence_hash": row["evidence_hash"], "evidence_lines": lines, "candidates": candidates,
               "choose_required": row["kind"] == "ROLLOUT_WINNER" and len(candidates) > 1,
               "plan_hashes": to_state["plan_hashes"], "typed_phrase": planlib.typed_phrase(row),
               "steps": [_step_view(s) for s in steps_for],
               "steps_by_candidate": {k: [_step_view(s) for s in p] for k, p in to_state["plans"].items()},
               "ttl_minutes": policy.approval_ttl_minutes}
        _audit_once(conn, "APPROVAL_REQUESTED", pid, row["evidence_hash"] + json.dumps(to_state["plan_hashes"], sort_keys=True), "system",
                    {"gate": GATE, "candidates": candidates, "plan_hashes": to_state["plan_hashes"],
                     "evidence_hash": row["evidence_hash"], "simulated_end": simulated}, run_id=run_id, node="request_approval")
        return {"request": req}

    # ---- the gate: the run stops here until a decision arrives (state survives a crash in the checkpointer)
    def await_decision(state: ProposalState) -> dict:
        return {"decision": interrupt(state["request"])}

    # ---- P5
    def _invalid(pid: str, run_id: str, code: str, text: str, decision: dict | None) -> dict:
        audit.append(conn, "DECISION_INVALID", "system", run_id=run_id, proposal_id=pid, node="check_decision",
                     payload={"code": code, "text": text, "actor": (decision or {}).get("actor")})
        return {"outcome": "invalid", "reason": f"{code}: {text}"}

    def check_decision(state: ProposalState) -> dict:
        pid, run_id, d = state["proposal_id"], state["run_id"], state.get("decision") or {}
        row = _row(conn, pid)
        if row["status"] == "APPROVED":                                         # replay after the commit: nothing to redo
            return {}
        if row["status"] != "PENDING_APPROVAL":
            return {"outcome": "not_pending", "reason": f"proposal is {row['status']}"}
        # --- shape and binding: the decision must be about exactly what was shown
        if d.get("proposal_id") != pid or d.get("gate") != GATE:
            return _invalid(pid, run_id, "wrong_target", "decision names another proposal or gate", d)
        if d.get("decision") not in ("approve", "reject", "defer"):
            return _invalid(pid, run_id, "bad_decision", f"decision must be approve, reject or defer, got {d.get('decision')!r}", d)
        actor = str(d.get("actor") or "")
        if not actor.startswith("human:") or len(actor) <= len("human:"):
            return _invalid(pid, run_id, "no_actor", "the decision must name a person as 'human:<name>'", d)
        if d.get("evidence_hash") != row["evidence_hash"]:
            return _invalid(pid, run_id, "evidence_changed", "the evidence changed since the request was shown; ask again", d)
        if d["decision"] == "defer":
            audit.append(conn, "DECISION_DEFERRED", actor, run_id=run_id, proposal_id=pid, node="check_decision",
                         payload={"comment": d.get("comment")})
            return {"outcome": "deferred", "reason": "left pending"}
        if d["decision"] == "reject":
            with db.txn(conn):
                db.record_approval(conn, proposal_id=pid, gate=GATE, decision="REJECTED", actor=actor, comment=d.get("comment"), run_id=run_id)
                db.transition(conn, pid, "REJECTED", actor=actor, node="check_decision", run_id=run_id,
                              payload={"gate": GATE, "comment": d.get("comment")})
            return {"outcome": "rejected", "reason": d.get("comment")}
        # --- approve
        to_state = json.loads(row["to_state_json"])
        keys = list(to_state["plans"])
        chosen = d.get("chosen_variation")
        if len(keys) > 1:
            if chosen not in keys:
                return _invalid(pid, run_id, "choice_required", f"choose one of {keys}", d)
        elif chosen not in (None, keys[0]):
            return _invalid(pid, run_id, "bad_choice", f"{chosen!r} is not what was proposed ({keys[0]!r})", d)
        key = chosen or keys[0]
        plan = to_state["plans"][key]
        if d.get("plan_hash") != approvals.plan_hash(plan):
            return _invalid(pid, run_id, "plan_hash_mismatch", "the plan you approved is not the plan stored", d)
        typed_ok = str(d.get("typed_phrase") or "").strip() == planlib.typed_phrase(row)
        if not typed_ok:
            return _invalid(pid, run_id, "typed_phrase", f"type {planlib.typed_phrase(row)!r} exactly to confirm an irreversible step", d)
        try:
            approvals._check_secret(gw.secret)
        except approvals.ApprovalError as e:
            return _invalid(pid, run_id, e.code, e.message, d)
        # --- one more look at the evidence: an approval is void if the decision it rested on no longer stands
        try:
            v_now = _evaluate(rt, _fetch_evidence(rt, row, run_id))
        except GatewayError as e:
            return _invalid(pid, run_id, "revalidation_failed", f"{e.code}: could not re-check the evidence; nothing was approved", d)
        if not _same_decision(row, v_now):
            why = [r["code"] for r in v_now.reasons]
            db.transition(conn, pid, "SUPERSEDED", actor="system", node="check_decision", run_id=run_id,
                          payload={"old_verdict": row["verdict"], "new_verdict": v_now.verdict, "reasons": why, "at": "approval",
                                   "explanation": "approval voided: the evidence changed while the request was open"})
            audit.append(conn, "APPROVAL_VOIDED", "system", run_id=run_id, proposal_id=pid, node="check_decision",
                         payload={"by": actor, "old_verdict": row["verdict"], "new_verdict": v_now.verdict, "reasons": why})
            rt.channel.notify(messages_info(row, f"Approval voided for {pid}",
                                            f"{row['verdict']} is now {v_now.verdict} ({', '.join(why) or 'no blocking reason'}). "
                                            "Nothing was changed."))
            return {"outcome": "voided", "reason": f"{row['verdict']} -> {v_now.verdict}"}
        # --- commit: token minted, approval and state change in one transaction
        token = _issue_token(rt, row, actor=actor, plan=plan)
        with db.txn(conn):
            db.update_proposal_fields(conn, pid, chosen_variation=key, plan_json=db._j(plan), plan_hash=approvals.plan_hash(plan))
            db.record_approval(conn, proposal_id=pid, gate=GATE, decision="APPROVED", actor=actor, comment=d.get("comment"),
                               token_hash=approvals.token_hash(token), issued_at=db.now_iso(), typed_ok=True, run_id=run_id)
            db.transition(conn, pid, "APPROVED", actor=actor, node="check_decision", run_id=run_id,
                          payload={"gate": GATE, "chosen_variation": key, "plan_hash": approvals.plan_hash(plan),
                                   "evidence_hash": row["evidence_hash"], "scope": [s["n"] for s in plan]})
        rt.scratch["token"] = token
        return {}

    def route_check(state: ProposalState) -> str:
        if state.get("outcome"):
            return END
        return "apply_plan" if gw.mode == "live" else "dry_run_preview"

    # ---- end of B5: in dry-run, show that the approved plan passes the gateway without writing anything
    def dry_run_preview(state: ProposalState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = _row(conn, pid)
        if row["status"] != "APPROVED":
            return {"outcome": "not_pending", "reason": f"proposal is {row['status']}"}
        if _preview_done(conn, pid):                                            # replay after the preview was logged
            return {"outcome": "approved", "reason": "preview already done"}
        if gw.mode != "dry_run":
            return {"outcome": "approved_no_preview", "reason": "live execution (P6 to P9) arrives in B6"}
        plan = json.loads(row["plan_json"])
        token = rt.scratch.pop("token", None)
        if token is None:                                                       # resumed in a new process: re-issue from the record
            ap = _approval_row(conn, pid)
            token = _issue_token(rt, row, actor=ap["actor"], plan=plan)
            audit.append(conn, "TOKEN_REISSUED", "system", run_id=run_id, proposal_id=pid, node="dry_run_preview",
                         payload={"token_hash": approvals.token_hash(token), "from_approval": ap["approval_id"]})
        results = []
        for s in plan:
            try:
                r = gw.write(plan=plan, step_no=s["n"], token=token, proposal_id=pid, evidence_hash=row["evidence_hash"], run_id=run_id)
                results.append({"n": s["n"], "status": r.status, "would_call": (r.data or {}).get("would_call")})
            except Refused as e:
                results.append({"n": s["n"], "status": "REFUSED", "code": e.code})
                break
        audit.append(conn, "DRY_RUN_PREVIEW", "system", run_id=run_id, proposal_id=pid, node="dry_run_preview", payload={"steps": results})
        return {"outcome": "approved", "reason": json.dumps(results)}

    # ---- P6/P7: execute the approved plan, one step at a time, stop at the first failure
    def _token_for(row: dict, plan: list[dict]) -> str | None:
        token = rt.scratch.pop("token", None)
        if token:
            return token
        ap = _approval_row(conn, row["proposal_id"])
        age_min = (gw.now() - datetime.fromisoformat(ap["issued_at"])).total_seconds() / 60
        if age_min > rt.policy.approval_ttl_minutes:
            return None                                                     # an old approval is not reused
        token = _issue_token(rt, row, actor=ap["actor"], plan=plan)
        audit.append(conn, "TOKEN_REISSUED", "system", proposal_id=row["proposal_id"], node="apply_plan",
                     payload={"token_hash": approvals.token_hash(token), "from_approval": ap["approval_id"], "age_minutes": round(age_min, 1)})
        return token

    def _bindings(pid: str) -> dict:
        out: dict = {}
        for r in conn.execute("SELECT payload_json FROM audit_events WHERE proposal_id=? AND event_type='STEP_BINDING' ORDER BY event_id", (pid,)):
            out.update(json.loads(r["payload_json"])["bindings"])
        return out

    def _state_bindings(row: dict, bindings: dict, run_id: str) -> dict:
        """Read the draft's state so the update names real ids and keeps the current value (no guessing)."""
        res = gw.read("get_environment_feature_version_states",
                      {"environment_pk": row["environment_id"], "feature_pk": row["feature_id"],
                       "environment_feature_version_pk": bindings["version_uuid"]}, run_id=run_id)["result"]
        base = next(x for x in res if x.get("feature_segment") is None)
        out = {**bindings, "state_id": base["id"], "enabled": base["enabled"], "feature_state_value": base["feature_state_value"]}
        for m in base["multivariate_feature_state_values"]:
            out[f"mv_id.{m['multivariate_feature_option']}"] = m["id"]
        return out

    def _effect_present(row: dict, step: dict, run_id: str) -> bool:
        """Read live state to decide whether a step that never recorded an outcome did take effect."""
        if step["backend"] != "mgmt":
            return False                                                    # draft versions: re-running is harmless
        exp = _fetch_experiment(rt, row, run_id)
        body = step["args"]["body"]
        if step["tool"] == "experiment_complete":
            return exp["status"] == "completed" and exp.get("rollout_decision") == body["rollout_decision"] \
                and exp.get("rollout_variant") == body.get("rollout_variant")
        if step["tool"] == "experiment_rollout":
            return (exp.get("experiment_rollout") or {}).get("rollout_percentage") == body["rollout_percentage"]
        return False

    def _stop(row: dict, plan: list[dict], step: dict, code: str, message: str, run_id: str) -> dict:
        pid = row["proposal_id"]
        done = [s["n"] for s in plan if db.idempotency_state(conn, f"{pid}:{s['n']}")["succeeded"]]
        target = "PARTIAL" if done else "FAILED"
        db.transition(conn, pid, target, actor="system", node="apply_plan", run_id=run_id,
                      payload={"failed_step": step["n"], "code": code, "message": message[:300], "completed_steps": done})
        what = (f"Steps {done} were applied, step {step['n']} failed" if done else f"Step {step['n']} failed before anything changed")
        rt.channel.notify(messages_alert(row, f"Proposal {pid} {target.lower()}: {code}",
                                         f"{what} ({message[:200]}). Nothing further was done. "
                                         + ("Run `guardian review` again to retry the rest, or fix it by hand." if done else "A new proposal is needed.")))
        return {"outcome": "partial" if done else "failed", "reason": f"step {step['n']}: {code}"}

    def apply_plan(state: ProposalState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = _row(conn, pid)
        if row["status"] in ("APPLIED", "VERIFIED"):
            return {}
        if row["status"] not in ("APPROVED", "SHIFTING", "PARTIAL"):
            return {"outcome": "not_pending", "reason": f"proposal is {row['status']}"}
        plan = json.loads(row["plan_json"])
        simulated = isinstance(rt.source, FixtureResultsSource)
        token = _token_for(row, plan)                                         # first: an expired approval must not change any state
        if token is None:
            if row["status"] == "SHIFTING":                                   # died mid-apply and the approval is now too old: never leave it half way
                done = [s["n"] for s in plan if db.idempotency_state(conn, f"{pid}:{s['n']}")["succeeded"]]
                db.transition(conn, pid, "PARTIAL" if done else "FAILED", actor="system", node="apply_plan", run_id=run_id,
                              payload={"stage": "APPROVAL_EXPIRED", "completed_steps": done})
            rt.channel.notify(messages_alert(row, f"Proposal {pid}: the approval has expired",
                                             "The approval is older than approval_ttl_minutes, so nothing more will be written. "
                                             "Reject this proposal (or let the monitor propose again) and approve afresh."))
            return {"outcome": "approval_expired", "reason": "the approval is older than approval_ttl_minutes; reject it or propose again"}
        if row["status"] == "APPROVED":
            if policy.revalidate_before_apply:                              # the data may have moved since the person said yes
                try:
                    v_now = _evaluate(rt, _fetch_evidence(rt, row, run_id))
                except GatewayError as e:
                    return {"outcome": "revalidation_failed", "reason": f"{e.code}: could not re-check before applying; nothing was changed"}
                if not _same_decision(row, v_now):
                    why = [r["code"] for r in v_now.reasons]
                    db.transition(conn, pid, "FAILED", actor="system", node="apply_plan", run_id=run_id,
                                  payload={"stage": "VOIDED_BEFORE_APPLY", "old_verdict": row["verdict"], "new_verdict": v_now.verdict, "reasons": why})
                    audit.append(conn, "APPROVAL_VOIDED", "system", run_id=run_id, proposal_id=pid, node="apply_plan",
                                 payload={"old_verdict": row["verdict"], "new_verdict": v_now.verdict, "reasons": why})
                    rt.channel.notify(messages_info(row, f"Approval voided for {pid}", f"{row['verdict']} is now {v_now.verdict}. Nothing was changed."))
                    return {"outcome": "voided_before_apply", "reason": f"{row['verdict']} -> {v_now.verdict}"}
            db.transition(conn, pid, "SHIFTING", actor="system", node="apply_plan", run_id=run_id,
                          payload={"steps": [s["n"] for s in plan], "simulated_end": simulated})
        elif row["status"] == "PARTIAL":
            db.transition(conn, pid, "SHIFTING", actor="system", node="apply_plan", run_id=run_id, payload={"retry": True})
        bindings = _bindings(pid)
        for step in plan:
            if step["tool"] == "update_environment_feature_version_state":
                bindings = _state_bindings(row, bindings, run_id)
            kw = dict(plan=plan, step_no=step["n"], token=token, proposal_id=pid, evidence_hash=row["evidence_hash"], run_id=run_id,
                      bindings=bindings)
            try:
                try:
                    res = gw.write(**kw)
                except NeedsReconcile:
                    if _effect_present(row, step, run_id):
                        gw.reconcile(proposal_id=pid, step_no=step["n"], tool_name=f"{step['backend']}:{step['tool']}",
                                     note="live state already shows this step's effect")
                        res = gw.write(**kw)                                # now SKIPPED
                    else:
                        res = gw.write(**kw, resume=True)
            except (Refused, GatewayError) as e:
                if not isinstance(e, Refused):                              # the answer was an error; did the call take effect anyway?
                    try:
                        took_effect = _effect_present(row, step, run_id)
                    except GatewayError:
                        took_effect = False
                    if took_effect:
                        gw.reconcile(proposal_id=pid, step_no=step["n"], tool_name=f"{step['backend']}:{step['tool']}",
                                     note=f"the call answered {e.code} but live state shows its effect")
                        continue
                return _stop(row, plan, step, e.code, e.message, run_id)
            if step["tool"] == "create_environment_feature_version" and res.data:
                bindings = {**bindings, "version_uuid": res.data["uuid"]}
                audit.append(conn, "STEP_BINDING", "system", run_id=run_id, proposal_id=pid, node="apply_plan",
                             payload={"step": step["n"], "bindings": {"version_uuid": res.data["uuid"]}})
        db.transition(conn, pid, "APPLIED", actor="system", node="apply_plan", run_id=run_id,
                      payload={"steps": [s["n"] for s in plan], "simulated_end": simulated})
        return {}

    def route_end_or_next(nxt: str):
        return lambda state: END if state.get("outcome") else nxt

    # ---- P8: read the state back and compare it with what the approved plan said it would be
    def read_back(state: ProposalState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = _row(conn, pid)
        if row["status"] == "VERIFIED":
            return {}
        if row["status"] != "APPLIED":
            return {"outcome": "not_pending", "reason": f"proposal is {row['status']}"}
        plan = json.loads(row["plan_json"])

        def _mismatches() -> list[str]:
            """Only what the server says counts: the plan's intent is never assumed to have taken effect."""
            found: list[str] = []
            done = next((s for s in plan if s["tool"] == "experiment_complete"), None)
            if done:
                exp = _fetch_experiment(rt, row, run_id)
                body = done["args"]["body"]
                if exp["status"] != "completed":
                    found.append(f"experiment status is {exp['status']!r}, expected 'completed'")
                if exp.get("rollout_decision") != body["rollout_decision"] or exp.get("rollout_variant") != body.get("rollout_variant"):
                    found.append(f"experiment decision is {exp.get('rollout_decision')!r}/{exp.get('rollout_variant')!r}, "
                                 f"expected {body['rollout_decision']!r}/{body.get('rollout_variant')!r}")
            upd = next((s for s in plan if s["tool"] == "update_environment_feature_version_state"), None)
            if upd:
                states = gw.read("get_environment_feature_version_states",
                                 {"environment_pk": row["environment_id"], "feature_pk": row["feature_id"],
                                  "environment_feature_version_pk": _bindings(pid)["version_uuid"]}, run_id=run_id)["result"]
                have = {m["multivariate_feature_option"]: m["percentage_allocation"] for m in states[0]["multivariate_feature_state_values"]}
                want = {m["multivariate_feature_option"]: m["percentage_allocation"] for m in upd["args"]["multivariate_feature_state_values"]}
                if have != want:
                    found.append(f"flag allocation is {have}, expected {want}")
            return found

        # A real server can take seconds to show an irreversible call's effect, so a single read would report a
        # successful rollback as PARTIAL and alert a person for nothing. Bounded, and 1 attempt in fixture mode (I8).
        problems = _mismatches()
        for attempt in range(1, max(1, rt.readback_attempts)):
            if not problems:
                break
            rt.sleep(rt.readback_wait)
            problems = _mismatches()
            audit.append(conn, "READBACK_RETRIED", "system", run_id=run_id, proposal_id=pid, node="read_back",
                         payload={"attempt": attempt + 1, "remaining_problems": problems})
        if problems:
            db.transition(conn, pid, "PARTIAL", actor="system", node="read_back", run_id=run_id,
                          payload={"stage": "READBACK_MISMATCH", "problems": problems})
            rt.channel.notify(messages_alert(row, f"Proposal {pid}: read-back does not match", "; ".join(problems)))
            return {"outcome": "partial", "reason": "; ".join(problems)}
        _audit_once(conn, "READBACK_OK", pid, "rb", "system", {"steps": [s["n"] for s in plan]}, run_id=run_id, node="read_back")
        return {}

    # ---- P9: ask the real thing: do identities get what was approved?
    def probe_verify(state: ProposalState) -> dict:
        pid, run_id = state["proposal_id"], state["run_id"]
        row = _row(conn, pid)
        if row["status"] == "VERIFIED":
            return {"outcome": "verified", "reason": "already verified"}
        if rt.prober is None:
            _audit_once(conn, "PROBE_SKIPPED", pid, "ps", "system", {"reason": "no prober configured"}, run_id=run_id, node="probe_verify")
            return {"outcome": "applied_unverified", "reason": "no identity probe is configured; the state is applied but not verified"}
        expected = row["chosen_variation"] or CONTROL_KEY
        idents = [f"guardian-probe-{i}" for i in range(rt.policy.probe_identities)]
        for attempt in range(max(1, rt.probe_attempts)):                    # a real flag can take seconds to show a change
            got = {i: rt.prober.serve(row, i) for i in idents}
            wrong = {i: g for i, g in got.items() if g != expected}
            if not wrong:
                break
            if attempt + 1 < rt.probe_attempts:
                rt.sleep(rt.probe_wait)
        payload = {"expected": expected, "identities": len(idents), "matching": len(idents) - len(wrong), "wrong_sample": dict(list(wrong.items())[:3])}
        if wrong:
            db.transition(conn, pid, "PARTIAL", actor="system", node="probe_verify", run_id=run_id, payload={"stage": "PROBE_MISMATCH", **payload})
            rt.channel.notify(messages_alert(row, f"Proposal {pid}: probe does not match",
                                             f"{payload['matching']} of {len(idents)} identities got {expected!r}; the state may be only partly applied."))
            return {"outcome": "partial", "reason": f"probe: {payload['matching']}/{len(idents)} got {expected!r}"}
        db.transition(conn, pid, "VERIFIED", actor="system", node="probe_verify", run_id=run_id, payload={"stage": "PROBE_OK", **payload})
        rt.channel.notify(messages_info(row, f"Proposal {pid} verified",
                                        f"All {len(idents)} probed identities are served {expected!r}."
                                        + (" (SIMULATED end of the dummy experiment)" if isinstance(rt.source, FixtureResultsSource) else "")))
        return {"outcome": "verified", "reason": f"{len(idents)}/{len(idents)} got {expected!r}"}

    g = StateGraph(ProposalState)
    for name, fn in [("load_proposal", load_proposal), ("revalidate_evidence", revalidate_evidence),
                     ("preflight_build_plan", preflight_build_plan), ("request_approval", request_approval),
                     ("await_decision", await_decision), ("check_decision", check_decision), ("dry_run_preview", dry_run_preview),
                     ("apply_plan", apply_plan), ("read_back", read_back), ("probe_verify", probe_verify)]:
        g.add_node(name, guarded(name, fn))
    g.add_edge(START, "load_proposal")
    g.add_conditional_edges("load_proposal", route_load, ["revalidate_evidence", "dry_run_preview", "apply_plan", END])
    g.add_conditional_edges("revalidate_evidence", route_end_or("preflight_build_plan"), ["preflight_build_plan", END])
    g.add_conditional_edges("preflight_build_plan", route_end_or("request_approval"), ["request_approval", END])
    g.add_edge("request_approval", "await_decision")
    g.add_edge("await_decision", "check_decision")
    g.add_conditional_edges("check_decision", route_check, ["dry_run_preview", "apply_plan", END])
    g.add_edge("dry_run_preview", END)
    g.add_conditional_edges("apply_plan", route_end_or_next("read_back"), ["read_back", END])
    g.add_conditional_edges("read_back", route_end_or_next("probe_verify"), ["probe_verify", END])
    g.add_edge("probe_verify", END)
    return g.compile(checkpointer=checkpointer)


CONTROL_KEY = "control"


def messages_alert(row: dict, title: str, body: str):
    from ..channels.base import Message
    return Message("alert", title, body, row["proposal_id"], row["experiment_id"])


def messages_info(row: dict, title: str, body: str):
    from ..channels.base import Message
    return Message("info", title, body, row["proposal_id"], row["experiment_id"])
