"""Decision engine: the only place a verdict is made (Phase 2 section 6, slice section 1).

Pure functions. No I/O, no LLM, no clock (``now`` comes in with the evidence). No threshold literals:
every number comes from the Policy (a test enforces this with the AST).

Evidence (plain dict, channel neutral):
    {"experiment": <get_experiment payload>,
     "results":    <the object under "results" of get_experiment_results, or None>,
     "exposures":  <the object under "exposures" of get_experiment_exposures, or None>,
     "now":        ISO timestamp}
Payload facts used (all recorded in fixtures/real): control arm is keyed "control"; inference has no control
entry; lift is relative; metric value is sum/n for aggregation "occurrence"; direction comes from
experiment.metrics[].expected_direction matched by metric == results metric_id.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .policy import Policy

# expected_direction (verified in B1 from the create_experiment schema) -> (sign, role)
DIRECTIONS: dict[str, tuple[int, str]] = {
    "increase": (1, "goal"),
    "decrease": (-1, "goal"),
    "not_decrease": (1, "guardrail"),
    "not_increase": (-1, "guardrail"),
}

NEXT_NODE = {
    "WINNER": "create_rollout_proposal",
    "SEVERE_HARM": "create_rollback_proposal",
    "HARMFUL_VARIANT": "create_rollback_proposal",
    "SYSTEMIC_FAILURE": "notify_only",
    "GUARDRAIL_WARNING": "notify_only",
}
DEFAULT_NEXT = "record_no_decision"
CONTROL = "control"
SUPPORTED_AGGREGATION = "occurrence"


@dataclass
class Verdict:
    verdict: str
    priority: str
    next_node: str
    candidates: list[str] = field(default_factory=list)
    harmful_arms: list[str] = field(default_factory=list)
    safe_state: str | None = None
    alert: bool = False
    critical_metrics: list[str] = field(default_factory=list)
    reasons: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    thresholds: dict = field(default_factory=dict)
    evidence_hash: str = ""
    srm_warning: bool | None = None
    comparisons: int = 0
    primary_metric: str | None = None
    winner_seen: bool = False   # a winner stood this cycle (even if held back for confirmation); caller counts consecutive cycles

    def to_dict(self) -> dict:
        return asdict(self)

    def codes(self) -> list[str]:
        return [r["code"] for r in self.reasons]


def parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def evidence_hash(evidence: dict) -> str:
    body = {k: evidence.get(k) for k in ("experiment", "results", "exposures")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def wilson_lower(failures: float, n: float, z: float) -> float:
    """Lower bound of the Wilson interval for a proportion (Phase 2 section 6.6)."""
    p = failures / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return centre - half


def normalise(inference: dict, sign: int, semantics: str) -> dict:
    """Make positive always mean better (section 6.2)."""
    lift, lo, hi, win = (float(inference[k]) for k in ("lift", "ci_low", "ci_high", "chance_to_win"))
    lo_n, hi_n = (lo, hi) if sign > 0 else (-hi, -lo)
    win_n = win if (semantics == "good_direction" or sign > 0) else 1 - win
    return {"lift_n": sign * lift, "ci_low_n": lo_n, "ci_high_n": hi_n, "win_n": win_n}


def _thresholds(policy: Policy) -> dict:
    d = policy.as_dict()
    d["policy_hash"] = policy.policy_hash()
    return d


def evaluate(
    evidence: dict,
    policy: Policy,
    *,
    prior_consecutive: int = 0,
    prior_excluded_share: float | None = None,
    allowed_statuses: tuple[str, ...] = ("running",),
) -> Verdict:
    exp = evidence.get("experiment") or {}
    res = evidence.get("results")
    expo = evidence.get("exposures")
    now = parse_ts(evidence["now"])
    exp_id = exp.get("id")
    reasons: list[dict] = []
    ctx: dict[str, Any] = {"rows": [], "srm": None, "comparisons": 0, "primary": None}

    def add(code: str, text: str, level: str = "block", **numbers: Any) -> None:
        reasons.append({"code": code, "level": level, "text": text, "numbers": numbers})

    def blocked() -> bool:
        return any(r["level"] == "block" for r in reasons)

    def finish(verdict: str, priority: str = "NORMAL", **kw: Any) -> Verdict:
        return Verdict(
            verdict=verdict, priority=priority, next_node=kw.pop("next_node", NEXT_NODE.get(verdict, DEFAULT_NEXT)),
            reasons=reasons, rows=ctx["rows"], thresholds=_thresholds(policy), evidence_hash=evidence_hash(evidence),
            srm_warning=ctx["srm"], comparisons=ctx["comparisons"], primary_metric=ctx["primary"], **kw,
        )

    # ---- row 1: DATA_UNTRUSTED (integrity before effect size) ------------------------------------------------
    status = str(exp.get("status", "")).lower()
    if status not in allowed_statuses:
        add("status_not_actionable", f"experiment status is {status or 'unknown'!r}", status=status)
    if not isinstance(res, dict) or not res.get("payload"):
        add("null_results", "results are null (not computed yet)")
        return finish("DATA_UNTRUSTED")

    as_of = parse_ts(res["as_of"])
    age = now - as_of
    if age > timedelta(minutes=policy.max_results_age_minutes):
        add("stale_results", "results are older than the allowed age (gate G1)",
            age_minutes=age / timedelta(minutes=1), max_age_minutes=policy.max_results_age_minutes)

    payload = res["payload"]
    exp_metrics = {str(m.get("metric")): m for m in exp.get("metrics", [])}
    parsed: list[dict] = []
    for mr in payload.get("metrics", []):
        mid = str(mr.get("metric_id"))
        em = exp_metrics.get(mid)
        if em is None:
            add("metric_unmatched", f"results metric {mid} is not among the experiment's metrics", metric=mid)
            continue
        if em.get("aggregation") != SUPPORTED_AGGREGATION:
            add("unsupported_aggregation", f"metric {mid} uses aggregation {em.get('aggregation')!r}",
                metric=mid, aggregation=em.get("aggregation"))
            continue
        dname = str(em.get("expected_direction", "")).lower()
        if dname not in DIRECTIONS:
            add("unknown_direction", f"metric {mid} has unrecognised expected_direction {dname!r}",
                metric=mid, expected_direction=dname)
            continue
        variants = mr.get("variants") or {}
        if CONTROL not in variants:
            add("no_control_arm", f"metric {mid} has no control arm", metric=mid)
            continue
        zero = [a for a, v in variants.items() if not v.get("n")]
        if zero:
            add("zero_exposure", f"arm(s) {sorted(zero)} have zero exposures", metric=mid, arms=sorted(zero))
            continue
        sign, role = DIRECTIONS[dname]
        parsed.append({"mid": mid, "name": em.get("metric_name"), "direction": dname, "sign": sign, "role": role,
                       "variants": variants, "inference": mr.get("inference") or {}})

    total = sum(v["n"] for v in parsed[0]["variants"].values()) if parsed else 0
    srm_p = payload.get("srm_p_value")
    if srm_p is None:
        ctx["srm"] = None
        add("srm_unknown", "srm_p_value is null: sample ratio mismatch is unknown", "block" if not policy.allow_unknown_srm else "info")
    elif total >= policy.srm_min_identities and srm_p < policy.srm_p_threshold:
        ctx["srm"] = True
        add("srm_warning", "sample ratio mismatch (gate G2): do not act", srm_p_value=srm_p,
            threshold=policy.srm_p_threshold, identities=total)
    else:
        ctx["srm"] = False

    if isinstance(expo, dict) and isinstance(expo.get("payload"), dict) and expo["payload"].get("excluded_identities") is not None:
        excluded = expo["payload"]["excluded_identities"]
        share = excluded / (total + excluded) if (total + excluded) else 0
        ctx["excluded_share"] = share
        if share > policy.max_excluded_identity_share:
            add("excluded_share_high", "too many identities were seen in several variations (gate G4)",
                excluded=excluded, share=share, max_share=policy.max_excluded_identity_share)
        elif prior_excluded_share is not None and share - prior_excluded_share > policy.excluded_growth_tolerance:
            add("excluded_share_growing", "excluded identities are growing (gate G4)",
                share=share, previous=prior_excluded_share)

    if blocked():
        return finish("DATA_UNTRUSTED")

    # ---- row 2: COLLECTING_DATA ----------------------------------------------------------------------------
    for pm in parsed:
        for arm, v in pm["variants"].items():
            if v["n"] < policy.min_identities_per_variation:
                add("collecting_identities", f"arm {arm} has {v['n']} of {policy.min_identities_per_variation} identities",
                    metric=pm["mid"], arm=arm, n=v["n"], floor=policy.min_identities_per_variation)
            elif v["sum"] < policy.min_conversions_occurrence:
                add("collecting_conversions", f"arm {arm} has {v['sum']:g} of {policy.min_conversions_occurrence} conversions",
                    metric=pm["mid"], arm=arm, sum=v["sum"], floor=policy.min_conversions_occurrence)
    if policy.min_runtime_hours > 0:
        started = exp.get("started_at")
        if not started or now - parse_ts(started) < timedelta(hours=policy.min_runtime_hours):
            add("min_runtime", f"experiment has not run for {policy.min_runtime_hours:g} hours",
                min_runtime_hours=policy.min_runtime_hours, started_at=started)
    if blocked():
        return finish("COLLECTING_DATA")

    # ---- per metric and treatment rows, then gate G5 -------------------------------------------------------
    for pm in parsed:
        ctrl = pm["variants"][CONTROL]
        mp = policy.metric(pm["mid"])
        ceiling = mp.abs_ceiling if mp.kind == "failure_rate" else None
        rate_c = ctrl["sum"] / ctrl["n"]
        l_c = wilson_lower(ctrl["sum"], ctrl["n"], policy.wilson_z)
        for arm, v in pm["variants"].items():
            if arm == CONTROL:
                continue
            ctx["comparisons"] += 1
            inf = pm["inference"].get(arm)
            if not isinstance(inf, dict) or any(inf.get(k) is None for k in ("lift", "ci_low", "ci_high", "chance_to_win")):
                add("missing_inference", f"no inference for arm {arm} on metric {pm['mid']}", metric=pm["mid"], arm=arm)
                continue
            nrm = normalise(inf, pm["sign"], policy.win_probability_semantics)
            lift, lo, hi, win = (float(inf[k]) for k in ("lift", "ci_low", "ci_high", "chance_to_win"))
            tol = policy.g5_tolerance
            if not (lo - tol <= lift <= hi + tol) or not (0 <= win <= 1):
                add("inconsistent_payload", f"interval or probability is inconsistent for arm {arm}",
                    metric=pm["mid"], arm=arm, lift=lift, ci_low=lo, ci_high=hi, chance_to_win=win)
            mid_n = (nrm["ci_low_n"] + nrm["ci_high_n"]) / 2
            if (mid_n > tol and nrm["win_n"] < 0.5) or (mid_n < -tol and nrm["win_n"] > 0.5):
                add("direction_semantics", "interval and win probability disagree about which way is better (gate G5)",
                    metric=pm["mid"], arm=arm, interval_midpoint_n=mid_n, win_n=nrm["win_n"],
                    semantics=policy.win_probability_semantics)
            rate_t = v["sum"] / v["n"]
            l_t = wilson_lower(v["sum"], v["n"], policy.wilson_z)
            ctx["rows"].append({
                "metric": pm["mid"], "metric_name": pm["name"], "direction": pm["direction"], "role": pm["role"],
                "arm": arm, "n_control": ctrl["n"], "n_arm": v["n"], "sum_control": ctrl["sum"], "sum_arm": v["sum"],
                "rate_control": rate_c, "rate_arm": rate_t, "lift": lift, "ci_low": lo, "ci_high": hi,
                "chance_to_win": win, **nrm, "ceiling": ceiling, "wilson_low_control": l_c, "wilson_low_arm": l_t,
                "breach_control": ceiling is not None and l_c > ceiling,
                "breach_arm": ceiling is not None and l_t > ceiling,
                "critical": mp.criticality == "critical", "failure_rate": mp.kind == "failure_rate",
            })
    if blocked():
        return finish("DATA_UNTRUSTED")
    rows = ctx["rows"]

    # ---- row 3: SYSTEMIC_FAILURE (control itself breaches an absolute ceiling) ------------------------------
    sysrows = [r for r in rows if r["breach_control"]]
    if sysrows:
        for r in sysrows:
            add("systemic_failure", f"control breaches the ceiling on metric {r['metric']}: a rollback would not help",
                level="decision", metric=r["metric"], rate_control=r["rate_control"], wilson_low=r["wilson_low_control"], ceiling=r["ceiling"])
        crit = sorted({r["metric"] for r in sysrows if r["critical"]})
        return finish("SYSTEMIC_FAILURE", "HIGH" if crit else "NORMAL", critical_metrics=crit, alert=bool(crit))

    # ---- rows 4 and 5: harm (every metric is evaluated, goal or guardrail) ---------------------------------
    severe, harmful = [], []
    for r in rows:
        worsening = -r["lift_n"]
        ci_ok = r["ci_high_n"] < 0 or not policy.severe_requires_ci_below_zero
        if r["win_n"] <= policy.harm_max_win_probability and ci_ok and (
                worsening >= policy.severe_min_relative_worsening or r["breach_arm"]):
            severe.append(r)
        elif r["win_n"] <= policy.harm_max_win_probability or (r["breach_arm"] and not r["breach_control"]):
            harmful.append(r)
    if severe or harmful:
        hit = severe + harmful
        for r in hit:
            add("severe_harm" if r in severe else "harmful_variant",
                f"arm {r['arm']} looks worse than control on metric {r['metric']}", level="decision",
                metric=r["metric"], arm=r["arm"], rate_control=r["rate_control"], rate_arm=r["rate_arm"], lift=r["lift"],
                ci_low=r["ci_low"], ci_high=r["ci_high"], win_n=r["win_n"], ceiling=r["ceiling"],
                breach_arm=r["breach_arm"], wilson_low_arm=r["wilson_low_arm"])
        harmful_arms = sorted({r["arm"] for r in hit})
        harmed_metrics = {r["metric"] for r in hit}
        crit = sorted({r["metric"] for r in hit if r["critical"]})
        arms = sorted({r["arm"] for r in rows})
        safe = CONTROL
        for cand in arms:
            if cand in harmful_arms:
                continue
            mine = [r for r in rows if r["arm"] == cand]
            if all(r["win_n"] > policy.harm_max_win_probability for r in mine) and all(
                    r["win_n"] >= policy.winner_min_win_probability for r in mine if r["metric"] in harmed_metrics):
                safe = cand
                break
        verdict = "SEVERE_HARM" if severe else "HARMFUL_VARIANT"
        high = bool(severe) or any(r["critical"] or r["failure_rate"] or r["role"] == "guardrail" for r in hit)
        return finish(verdict, "HIGH" if high else "NORMAL", harmful_arms=harmful_arms, safe_state=safe,
                      critical_metrics=crit, alert=bool(crit))

    # ---- row 6: GUARDRAIL_WARNING --------------------------------------------------------------------------
    warn = [r for r in rows if r["role"] == "guardrail" and r["win_n"] <= policy.guardrail_warn_win_probability_max]
    if warn:
        for r in warn:
            add("guardrail_warning", f"guardrail {r['metric']} is trending worse on arm {r['arm']}", level="decision",
                metric=r["metric"], arm=r["arm"], win_n=r["win_n"], limit=policy.guardrail_warn_win_probability_max)
        crit = sorted({r["metric"] for r in warn if r["critical"]})
        return finish("GUARDRAIL_WARNING", "HIGH" if crit else "NORMAL", critical_metrics=crit, alert=bool(crit))

    # ---- rows 7 and 8: WINNER / WINNER_BORDERLINE (primary goal metric only) -------------------------------
    primary = policy.primary_metric_map.get(str(exp_id))
    ctx["primary"] = primary
    prows = [r for r in rows if r["metric"] == primary and r["role"] == "goal"] if primary else []
    if not prows:
        add("no_primary_metric", "no primary goal metric is configured for this experiment: no winner can be produced",
            "info", experiment_id=exp_id, primary_metric=primary)
    full, borderline = [], []
    for r in prows:
        if r["win_n"] >= policy.winner_min_win_probability:
            clear = r["ci_low_n"] > 0
            (full if (clear or policy.winner_rule != "both") else borderline).append(r)
    if full:
        if prior_consecutive + 1 < policy.confirmation_cycles:
            add("awaiting_confirmation", "winner seen but not yet stable across enough cycles", "info",
                cycles_seen=prior_consecutive + 1, cycles_needed=policy.confirmation_cycles)
            return finish("INCONCLUSIVE", winner_seen=True)
        full.sort(key=lambda r: -r["win_n"])
        for r in full:
            add("winner", f"arm {r['arm']} beat control on metric {r['metric']}", level="decision",
                metric=r["metric"], arm=r["arm"], rate_control=r["rate_control"], rate_arm=r["rate_arm"], lift=r["lift"],
                ci_low=r["ci_low"], ci_high=r["ci_high"], win_n=r["win_n"], comparisons=ctx["comparisons"])
        return finish("WINNER", candidates=[r["arm"] for r in full], winner_seen=True)
    if borderline:
        for r in borderline:
            add("winner_borderline", f"arm {r['arm']} has high win probability but its interval touches zero", level="decision",
                metric=r["metric"], arm=r["arm"], win_n=r["win_n"], ci_low_n=r["ci_low_n"])
        nxt = "create_rollout_proposal" if policy.allow_borderline_proposal else DEFAULT_NEXT
        return finish("WINNER_BORDERLINE", candidates=[r["arm"] for r in borderline], next_node=nxt)

    # ---- row 9 ---------------------------------------------------------------------------------------------
    add("inconclusive", "no arm clears the winner or harm thresholds", "info")
    return finish("INCONCLUSIVE")
