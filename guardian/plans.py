"""Plan builder and pre-flight checks (Phase 2 P3, shaped by B1 findings, DECISIONS 6).

A plan is a list of write steps. Plans name environments by id, never by key (the gateway injects keys). The same
plan, byte for byte, is what the person approves, what the token is bound to, and what the gateway executes (I5).

ROLLOUT_WINNER, one plan per candidate:
    1  experiment_complete  rollout_decision=variant, rollout_variant=<option id>   (ends the experiment AND serves it to all)
ROLLBACK, one plan for the safe state:
    1  experiment_rollout   contain: rollout_percentage 0, full body from the live state   (reversible)
    2  experiment_complete  rollout_decision=control (or variant when another treatment is the proven safe state)

Reads that verify the result (read-back, identity probe) are P8 and are not write steps.
An experiment that is already `completed` (or one whose end failed and is retried) gets the v2 fallback instead,
which serves the target to everyone through a new flag version (B1 S6):
    1 create_environment_feature_version   2 update_environment_feature_version_state   3 publish_environment_feature_version
The ids that only exist at run time (version uuid, state id, multivariate value ids, current value) are placeholders
`${version_uuid}`, `${state_id}`, `${enabled}`, `${feature_state_value}`, `${mv_id.<option id>}` that the executor fills
from reads; the allocations (100 for the target, 0 for the rest) are fixed in the approved plan.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

from . import approvals
from .policy import Policy

CONTROL = "control"
ROLLOUT_KEYS = ("enabled", "rollout_percentage", "feature_state_value", "multivariate_feature_state_values")


@dataclass
class PreflightFailure:
    code: str
    text: str

    def to_dict(self) -> dict:
        return {"code": self.code, "text": self.text}


def _options(exp: dict) -> dict[str, dict]:
    return {o["key"]: o for o in (exp.get("feature") or {}).get("multivariate_options", []) if o.get("key")}


def targets(kind: str, to_state: dict) -> list[str]:
    """Plan keys: the candidate variations of a winner, or the single safe state of a rollback."""
    if kind == "ROLLOUT_WINNER":
        return list(to_state.get("candidates") or [])
    return [to_state.get("target") or CONTROL]


def preflight(proposal: dict, to_state: dict, exp: dict, policy: Policy) -> list[PreflightFailure]:
    """Everything that can be known before asking a person. A failure stops the proposal; nothing is written."""
    out: list[PreflightFailure] = []
    if proposal["environment_id"] not in policy.allowed_environments:
        out.append(PreflightFailure("environment_not_allowed",
                                    f"environment {proposal['environment_id']} is not in allowed_environments"))
    status = str(exp.get("status", "")).lower()
    if status not in ("running", "completed"):
        out.append(PreflightFailure("status_not_running", f"experiment status is {status or 'unknown'!r}"))
    if (exp.get("feature") or {}).get("id") != proposal["feature_id"]:
        out.append(PreflightFailure("feature_mismatch", "the experiment's feature is not the one the proposal was made for"))
    rollout = exp.get("experiment_rollout")
    if status == "running" and (not isinstance(rollout, dict) or any(k not in rollout for k in ROLLOUT_KEYS)):
        out.append(PreflightFailure("no_rollout_state", "experiment_rollout is missing or incomplete, so the current state cannot be recorded"))
    opts = _options(exp)
    for key in targets(proposal["kind"], to_state):
        if key != CONTROL and key not in opts:
            out.append(PreflightFailure("variation_not_labelled",
                                        f"no multivariate option is labelled {key!r}, so its option id cannot be named safely"))
    return out


def _complete(n: int, proposal: dict, decision: str, option: dict | None, text: str) -> dict:
    body: dict = {"rollout_decision": decision}
    if option is not None:
        body["rollout_variant"] = option["id"]
    return {"n": n, "backend": "mgmt", "tool": "experiment_complete", "reversible": False, "description": text,
            "args": {"environment_id": proposal["environment_id"], "experiment_id": proposal["experiment_id"], "body": body}}


def v2_steps(proposal: dict, exp: dict, option: dict | None, start_n: int, label: str) -> list[dict]:
    env, feat = proposal["environment_id"], proposal["feature_id"]
    mv = [{"id": f"${{mv_id.{o['id']}}}", "multivariate_feature_option": o["id"],
           "percentage_allocation": 100.0 if option is not None and o["id"] == option["id"] else 0.0}
          for o in exp["feature"]["multivariate_options"]]
    n = start_n
    return [
        {"n": n, "backend": "mcp", "tool": "create_environment_feature_version", "reversible": True,
         "description": "Create a draft flag version (nothing is live yet)",
         "args": {"environment_pk": env, "feature_pk": feat, "description": f"guardian {proposal['proposal_id']}"}},
        {"n": n + 1, "backend": "mcp", "tool": "update_environment_feature_version_state", "reversible": True,
         "description": f"In the draft, set {label} to 100% and every other variation to 0%",
         "args": {"environment_pk": env, "feature_pk": feat, "environment_feature_version_pk": "${version_uuid}",
                  "id__path": "${state_id}", "id": "${state_id}", "feature": feat, "enabled": "${enabled}",
                  "feature_state_value": "${feature_state_value}", "multivariate_feature_state_values": mv}},
        {"n": n + 2, "backend": "mcp", "tool": "publish_environment_feature_version", "reversible": True,
         "description": "Publish the draft: everyone is served the new state (a later publish can undo it)",
         "args": {"environment_pk": env, "feature_pk": feat, "id": "${version_uuid}"}},
    ]


def build_plans(proposal: dict, to_state: dict, exp: dict, *, with_v2: bool = False) -> dict[str, list[dict]]:
    """One plan per target key. Caller has already passed preflight.

    `with_v2` (sandbox): the experiment is a simulated dummy, so after the end step the target is also served through a
    real flag version on the throwaway flag."""
    opts, rollout, plans = _options(exp), exp.get("experiment_rollout"), {}
    ended = str(exp.get("status", "")).lower() == "completed"
    for key in targets(proposal["kind"], to_state):
        option = None if key == CONTROL else opts[key]
        steps: list[dict] = []
        if ended:
            plans[key] = v2_steps(proposal, exp, option, 1, "control" if option is None else f"variation {key!r}")
            continue
        if proposal["kind"] == "ROLLBACK":
            steps.append({"n": 1, "backend": "mgmt", "tool": "experiment_rollout", "reversible": True,
                          "description": "Contain: stop the split now by setting the experiment rollout to 0% (reversible)",
                          "args": {"environment_id": proposal["environment_id"], "experiment_id": proposal["experiment_id"],
                                   "body": {"enabled": rollout["enabled"], "rollout_percentage": 0,
                                            "feature_state_value": copy.deepcopy(rollout["feature_state_value"]),
                                            "multivariate_feature_state_values":
                                                copy.deepcopy(rollout["multivariate_feature_state_values"])}}})
        n = len(steps) + 1
        if option is None:
            steps.append(_complete(n, proposal, "control", None,
                                   "End the experiment and serve the control (original) state to everyone (irreversible)"))
        else:
            steps.append(_complete(n, proposal, "variant", option,
                                   f"End the experiment and serve variation {key!r} (option {option['id']}) to everyone (irreversible)"))
        if with_v2:
            steps += v2_steps(proposal, exp, option, len(steps) + 1, "control" if option is None else f"variation {key!r}")
        plans[key] = steps
    return plans


def hashes(plans: dict[str, list[dict]]) -> dict[str, str]:
    return {k: approvals.plan_hash(v) for k, v in plans.items()}


def typed_phrase(proposal: dict) -> str:
    """The experiment is ended for good by the complete call, so a person types this to confirm (DECISIONS 6)."""
    return f"END {proposal['experiment_id']}"
