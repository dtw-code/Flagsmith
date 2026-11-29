"""Monitor graph (Phase 2 section 7.1): discover, fetch evidence, evaluate, write proposals. It never waits for a person (I14).

    START -> init_run -> bootstrap_clients -> discover_experiments -> select_next
    select_next -> fetch_evidence (queue not empty) | wrap_up_cycle (queue empty or kill switch)
    fetch_evidence -> evaluate -> reconcile_open_proposal -> create_rollout_proposal | create_rollback_proposal
                                                             | notify_only | record_no_decision | select_next (unchanged)
    create_*_proposal -> notify_inbox -> select_next;  notify_only / record_no_decision -> select_next
    wrap_up_cycle -> wait_and_loop -> discover_experiments | END

Graph state is channel-neutral JSON without secrets or large payloads. Environment API keys, the gateway and the
evidence of the experiment being processed live in the Runtime object, never in state.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from .. import messages, stats
from ..channels.base import InteractionPort, Message
from ..gateway import Gateway, GatewayError
from ..policy import Policy
from ..store import audit, db

RECURSION_LIMIT = 1_000_000          # one hop per node per experiment per cycle; loops are bounded by max_cycles
COUNTERS = ("evaluated", "unchanged", "proposals_created", "superseded", "notified", "no_decision", "errors", "skipped")


@dataclass
class Runtime:
    policy: Policy
    conn: Any
    gateway: Gateway
    channel: InteractionPort
    source: Any = None                                  # ResultsSource, used for its clock in fixture mode
    github: Any = None                                  # GitHub port (guardian.adapters.github): fake or real
    coder: Any = None                                   # proposes cleanup edits (guardian.coder)
    repo_path: str | None = None                        # the target repository (a git top level of its own)
    worktree_root: str = ".guardian/worktrees"
    cleanup_dir: str = ".guardian/cleanup"
    shift_v2: bool = False                              # sandbox: also serve the target through a real flag version
    probe_attempts: int = 1                             # the real flag may take a few seconds to show a change
    probe_wait: float = 3.0
    readback_attempts: int = 1                          # P8 against a real server: poll before calling it a mismatch (I8)
    readback_wait: float = 5.0
    prober: Any = None                                  # identity probe: serve(proposal_row, identity) -> variation key or "control"
    notices: Any = None                                 # notify.setup.Notices: the one-way Slack sink, or a disabled one
    recompute: Any = None                               # refresh.recompute_port: ask Flagsmith to recompute before reading
    evidence_dir: Path = Path(".guardian/evidence")
    sleep: Callable[[float], None] = time.sleep
    advance_clock: bool = False                         # fixtures: one clock step per cycle
    wait_between_cycles: bool = True
    max_cycles: int = 1
    scratch: dict = field(default_factory=dict)         # evidence of the current experiment (not graph state)

    def now(self) -> str:
        if self.source is not None and hasattr(self.source, "now"):
            return self.source.now()
        return datetime.now(timezone.utc).isoformat()

    def killed(self) -> bool:
        return self.gateway.kill_switch.exists()


class MonitorState(TypedDict, total=False):
    run_id: str
    cycle: int
    queue: list[dict]
    current: dict | None
    verdict: dict | None
    evidence: dict | None          # {evidence_id, evidence_hash, as_of}
    prev_verdict: str | None
    unchanged: bool
    skip_create: bool
    discovery_failed: bool
    stop: bool
    totals: dict
    environments: list[dict]


def _was_stale(row) -> bool:
    """Did the stored verdict already account for gate G1? The reasons are the record; the verdict alone is not."""
    try:
        return any(r.get("code") == stats.STALE_RESULTS for r in json.loads(row["reasons_json"] or "[]"))
    except (TypeError, ValueError, IndexError, KeyError):
        return False


def _bump(state: MonitorState, **inc: int) -> dict:
    t = dict(state.get("totals") or {k: 0 for k in COUNTERS})
    for k, n in inc.items():
        t[k] = t.get(k, 0) + n
    return t


def build_monitor_graph(rt: Runtime):
    gw, conn, policy = rt.gateway, rt.conn, rt.policy

    # ------------------------------------------------------------------ nodes
    def init_run(state: MonitorState) -> dict:
        if state.get("run_id"):
            return {}
        run_id = db.record_run(conn, mode=gw.mode, policy_version=policy.policy_version, policy_hash=policy.policy_hash())
        return {"run_id": run_id, "cycle": 0, "totals": {k: 0 for k in COUNTERS}, "stop": rt.killed()}

    def bootstrap_clients(state: MonitorState) -> dict:
        """Tools must exist and be annotated (checked by doctor); the environment registry is built in discover."""
        return {}

    def _walk(run_id: str) -> tuple[list, list, int]:
        """The read-only walk itself. It raises GatewayError; `discover_experiments` decides what that means."""
        queue, envs, skipped = [], [], 0
        for org in gw.read("list_organizations", {}, run_id=run_id)["results"]:
            for proj in gw.read("list_projects_in_organization", {"id": org["id"]}, run_id=run_id)["result"]:
                for env in gw.read("list_project_environments", {"id": proj["id"]}, run_id=run_id)["result"]:
                    gw.env_keys[env["api_key"]] = env["id"]                     # known to the gateway, kept out of state
                    if env["id"] not in policy.allowed_environments:
                        envs.append({"id": env["id"], "name": env["name"], "monitored": False})
                        continue
                    envs.append({"id": env["id"], "name": env["name"], "monitored": True})
                    rt.scratch.setdefault("env_keys", {})[env["id"]] = env["api_key"]
                    for item in gw.read_all("list_experiments", {"environment_api_key": env["api_key"]}):
                        if item["status"] == "completed":
                            skipped += 1
                            audit.append(conn, "SKIPPED_COMPLETED", "system", run_id=run_id,
                                         payload={"experiment_id": item["id"], "reason": "already ended"})
                            continue
                        queue.append({"experiment_id": item["id"], "environment_id": env["id"], "project_id": proj["id"],
                                      "name": item["name"], "status": item["status"]})
        return queue, envs, skipped

    def discover_experiments(state: MonitorState) -> dict:
        """Walk organisation, project, environment, then experiments per environment (B0 finding 1).

        Two ways this used to go wrong, both of which ended in a cycle that said nothing useful:

        * Every `gw.read` in the walk was unguarded, so one transport blip escaped the node and killed
          the whole cycle - every experiment lost, not just the one that failed, which is the opposite
          of how `fetch_evidence` treats the identical error. A failed walk now ends the cycle with
          `errors` raised and is recorded as a FAILURE, never as an empty queue: "discovery broke" and
          "there is nothing to monitor" must not look alike.
        * A walk that succeeds and still queues nothing is the other silent case. It means every
          environment the credentials can see was filtered out by `allowed_environments` - which is
          what a fresh Flagsmith project does, since it gets new environment ids while policy.yaml
          still names the old ones. That now says so instead of reporting all-zero totals and no error.
        """
        run_id = state["run_id"]
        try:
            queue, envs, skipped = _walk(run_id)
        except GatewayError as e:
            audit.append(conn, "DISCOVERY_FAILED", "system", run_id=run_id,
                         payload={"code": e.code, "message": e.message[:300]})
            return {"queue": [], "environments": state.get("environments") or [], "current": None,
                    "discovery_failed": True, "totals": _bump(state, errors=1)}
        if envs and not any(e["monitored"] for e in envs):
            audit.append(conn, "NO_MONITORED_ENVIRONMENT", "system", run_id=run_id,
                         payload={"found": [e["id"] for e in envs],
                                  "allowed_environments": list(policy.allowed_environments)})
        return {"queue": queue, "environments": envs, "current": None, "discovery_failed": False,
                "totals": _bump(state, skipped=skipped)}

    def select_next(state: MonitorState) -> dict:
        if rt.killed():
            return {"queue": [], "current": None, "stop": True}
        q = list(state.get("queue") or [])
        return {"current": q.pop(0) if q else None, "queue": q, "verdict": None, "evidence": None, "unchanged": False,
                "skip_create": False, "prev_verdict": None}

    def route_select(state: MonitorState) -> str:
        return "fetch_evidence" if state.get("current") else "wrap_up_cycle"

    def fetch_evidence(state: MonitorState) -> dict:
        cur = state["current"]
        key = rt.scratch["env_keys"][cur["environment_id"]]
        a = {"environment_api_key": key, "experiment_id": cur["experiment_id"]}
        try:
            ev = {"experiment": gw.read("get_experiment", a), "results": gw.read("get_experiment_results", a)["results"],
                  "exposures": gw.read("get_experiment_exposures", a)["exposures"], "now": rt.now()}
        except GatewayError as e:
            rt.scratch["evidence"] = None
            audit.append(conn, "FETCH_FAILED", "system", run_id=state["run_id"],
                         payload={"experiment_id": cur["experiment_id"], "code": e.code, "message": e.message[:300]})
            return {"verdict": {"verdict": "ERROR", "next_node": "record_no_decision", "error": e.code},
                    "totals": _bump(state, errors=1)}
        rt.scratch["evidence"] = ev
        return {}

    def evaluate(state: MonitorState) -> dict:
        if (state.get("verdict") or {}).get("verdict") == "ERROR":
            return {}
        cur, run_id = state["current"], state["run_id"]
        ev = rt.scratch["evidence"]
        eh = stats.evidence_hash(ev)
        evidence_id = "ev_" + eh[:16]
        last = db.last_evaluation(conn, cur["experiment_id"])
        phash = policy.policy_hash()
        # Gate G1 is the one reason that moves with the clock rather than with the payloads, so an unchanged
        # snapshot can still cross `max_results_age_minutes`. Ask it separately, or a snapshot that stops
        # advancing - the very case `guardian refresh` exists for - would keep its last trusted verdict for
        # ever and never be re-judged as stale (D-I8-09).
        stale_now = stats.results_stale(ev, policy)
        if (last and last["evidence_id"] == evidence_id and last["policy_hash"] == phash
                and stale_now == _was_stale(last)):
            return {"unchanged": True, "totals": _bump(state, unchanged=1)}        # same snapshot, same policy, same age verdict
        same_evidence = bool(last and last["evidence_id"] == evidence_id)
        prior = (last["prior_consecutive"] if same_evidence else last["consecutive_count"]) if last else 0
        v = stats.evaluate(ev, policy, prior_consecutive=prior,
                           prior_excluded_share=None)
        count = prior + 1 if v.winner_seen else 0
        stored = db.save_evidence(conn, ev, v.evidence_hash, evidence_dir=rt.evidence_dir, srm_warning=v.srm_warning)
        db.save_evaluation(conn, run_id=run_id, experiment_id=cur["experiment_id"], evidence_id=stored, verdict=v.verdict,
                           priority=v.priority, reasons=v.reasons, thresholds=v.thresholds,
                           policy_version=policy.policy_version, consecutive_count=count, prior_consecutive=prior,
                           winner_seen=v.winner_seen, policy_hash=phash,
                           notes={"environment_id": cur["environment_id"], "name": cur["name"], "next_node": v.next_node,
                                  "rows": v.rows})
        return {"verdict": v.to_dict(), "evidence": {"evidence_id": stored, "evidence_hash": v.evidence_hash,
                                                      "as_of": (ev["results"] or {}).get("as_of")},
                "prev_verdict": last["verdict"] if last else None, "totals": _bump(state, evaluated=1)}

    def route_evaluate(state: MonitorState) -> str:
        return "select_next" if state.get("unchanged") else "reconcile_open_proposal"

    def reconcile_open_proposal(state: MonitorState) -> dict:
        """One open proposal per experiment. A changed verdict supersedes the old proposal (a row, never a delete)."""
        cur, v = state["current"], state["verdict"]
        if v.get("verdict") == "ERROR":
            return {}
        open_ = db.open_proposal_for(conn, cur["experiment_id"])
        if not open_:
            return {}
        if open_["verdict"] == v["verdict"]:
            return {"skip_create": True}
        if open_["status"] == "PENDING_APPROVAL":
            db.transition(conn, open_["proposal_id"], "SUPERSEDED", actor="system", node="reconcile_open_proposal",
                          run_id=state["run_id"], payload={"experiment_id": cur["experiment_id"], "old_verdict": open_["verdict"],
                                                           "new_verdict": v["verdict"], "reasons": [r["code"] for r in v["reasons"]]})
            return {"totals": _bump(state, superseded=1)}
        audit.append(conn, "VERDICT_CHANGED_WHILE_ACTIVE", "system", run_id=state["run_id"], proposal_id=open_["proposal_id"],
                     payload={"experiment_id": cur["experiment_id"], "status": open_["status"], "old_verdict": open_["verdict"],
                              "new_verdict": v["verdict"]})
        return {"skip_create": True}

    def route_verdict(state: MonitorState) -> str:
        v = state["verdict"]
        node = v.get("next_node", "record_no_decision")
        if node in ("create_rollout_proposal", "create_rollback_proposal") and state.get("skip_create"):
            return "select_next"
        return node

    def _create(state: MonitorState, kind: str) -> dict:
        cur, v, evid, run_id = state["current"], state["verdict"], state["evidence"], state["run_id"]
        exp = rt.scratch["evidence"]["experiment"]
        vv = stats.Verdict(**{k: v[k] for k in v if k in stats.Verdict.__dataclass_fields__})
        safe = vv.safe_state
        to_state = ({"decision": "variant", "candidates": vv.candidates} if kind == "ROLLOUT_WINNER"
                    else {"decision": "control" if safe == stats.CONTROL else "variant", "target": safe,
                          "harmful_arms": vv.harmful_arms})
        try:
            pid = db.create_proposal(
                conn, kind=kind, experiment_id=cur["experiment_id"], environment_id=cur["environment_id"],
                feature_id=exp["feature"]["id"], feature_name=exp["feature"]["name"], verdict=vv.verdict, priority=vv.priority,
                candidates=vv.candidates or None, from_state=exp.get("experiment_rollout"), to_state=to_state,
                evidence_id=evid["evidence_id"], evidence_hash=evid["evidence_hash"],
                dedupe_key=f"{cur['experiment_id']}|{vv.verdict}|{evid['as_of']}", run_id=run_id)
        except db.DuplicateProposal:
            return {}
        if vv.alert:                                              # immediately, before anyone opens the inbox (slice section 3)
            title, body = messages.alert_text(vv, pid, cur["name"])
            rt.channel.notify(Message("alert", title, body, pid, cur["experiment_id"]))
        rt.scratch["new_proposal"] = {"proposal_id": pid, "alert": vv.alert, "title": f"{vv.verdict} in {cur['name']}",
                                      "priority": vv.priority}
        return {"totals": _bump(state, proposals_created=1)}

    def create_rollout_proposal(state: MonitorState) -> dict:
        return _create(state, "ROLLOUT_WINNER")

    def create_rollback_proposal(state: MonitorState) -> dict:
        return _create(state, "ROLLBACK")

    def notify_inbox(state: MonitorState) -> dict:
        info = rt.scratch.pop("new_proposal", None)
        if not info:
            return {}
        audit.append(conn, "INBOX_ENTRY", "system", run_id=state["run_id"], proposal_id=info["proposal_id"],
                     payload={"experiment_id": state["current"]["experiment_id"], "priority": info["priority"], "alert": info["alert"]})
        if not info["alert"]:
            rt.channel.notify(Message("info", f"New proposal: {info['title']}", f"Run `guardian review {info['proposal_id']}`.",
                                      info["proposal_id"], state["current"]["experiment_id"]))
        return {"totals": _bump(state, notified=1)}

    def notify_only(state: MonitorState) -> dict:
        cur, v = state["current"], state["verdict"]
        if state.get("prev_verdict") == v["verdict"]:
            return {}                                              # already told the person about this verdict
        vv = stats.Verdict(**{k: v[k] for k in v if k in stats.Verdict.__dataclass_fields__})
        title, body = messages.alert_text(vv, None, cur["name"])
        rt.channel.notify(Message("alert" if vv.alert else "info", title, body, None, cur["experiment_id"]))
        audit.append(conn, "NOTIFIED", "system", run_id=state["run_id"],
                     payload={"experiment_id": cur["experiment_id"], "verdict": vv.verdict, "alert": vv.alert,
                              "critical_metrics": vv.critical_metrics})
        return {"totals": _bump(state, notified=1)}

    def record_no_decision(state: MonitorState) -> dict:
        return {"totals": _bump(state, no_decision=1)}              # reasons and numbers are already in the EVALUATED event

    def wrap_up_cycle(state: MonitorState) -> dict:
        audit.append(conn, "CYCLE_DONE", "system", run_id=state["run_id"],
                     payload={"cycle": state.get("cycle", 0), "totals": state.get("totals"), "stopped": bool(state.get("stop")),
                              "discovery_failed": bool(state.get("discovery_failed"))})
        return {}

    def wait_and_loop(state: MonitorState) -> dict:
        nxt = state.get("cycle", 0) + 1
        if state.get("stop") or rt.killed() or nxt >= rt.max_cycles:
            return {"stop": True}
        if rt.wait_between_cycles:
            rt.sleep(policy.poll_interval_seconds)                  # live results refresh at most every 5 minutes
        if rt.advance_clock and rt.source is not None and hasattr(rt.source, "clock"):
            rt.source.clock.advance()
        return {"cycle": nxt}

    def route_loop(state: MonitorState) -> str:
        return END if state.get("stop") else "discover_experiments"

    # ------------------------------------------------------------------ wiring
    g = StateGraph(MonitorState)
    for name, fn in [("init_run", init_run), ("bootstrap_clients", bootstrap_clients),
                     ("discover_experiments", discover_experiments), ("select_next", select_next),
                     ("fetch_evidence", fetch_evidence), ("evaluate", evaluate),
                     ("reconcile_open_proposal", reconcile_open_proposal),
                     ("create_rollout_proposal", create_rollout_proposal),
                     ("create_rollback_proposal", create_rollback_proposal), ("notify_inbox", notify_inbox),
                     ("notify_only", notify_only), ("record_no_decision", record_no_decision),
                     ("wrap_up_cycle", wrap_up_cycle), ("wait_and_loop", wait_and_loop)]:
        g.add_node(name, fn)
    g.add_edge(START, "init_run")
    g.add_edge("init_run", "bootstrap_clients")
    g.add_edge("bootstrap_clients", "discover_experiments")
    g.add_edge("discover_experiments", "select_next")
    g.add_conditional_edges("select_next", route_select, ["fetch_evidence", "wrap_up_cycle"])
    g.add_edge("fetch_evidence", "evaluate")
    g.add_conditional_edges("evaluate", route_evaluate, ["reconcile_open_proposal", "select_next"])
    g.add_conditional_edges("reconcile_open_proposal", route_verdict,
                            ["create_rollout_proposal", "create_rollback_proposal", "notify_only", "record_no_decision", "select_next"])
    g.add_edge("create_rollout_proposal", "notify_inbox")
    g.add_edge("create_rollback_proposal", "notify_inbox")
    g.add_edge("notify_inbox", "select_next")
    g.add_edge("notify_only", "select_next")
    g.add_edge("record_no_decision", "select_next")
    g.add_edge("wrap_up_cycle", "wait_and_loop")
    g.add_conditional_edges("wait_and_loop", route_loop, ["discover_experiments", END])
    return g.compile()


def run_monitor(rt: Runtime, *, max_cycles: int | None = None) -> MonitorState:
    """Run the graph: one cycle by default, or `max_cycles` cycles spaced by the poll interval."""
    if max_cycles is not None:
        rt.max_cycles = max_cycles
    app = build_monitor_graph(rt)
    return app.invoke({}, {"recursion_limit": RECURSION_LIMIT})
