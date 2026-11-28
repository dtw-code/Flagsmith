"""Decision engine: the only place a verdict is made (Phase 2 section 6, slice section 1).

Pure functions. No I/O, no LLM, no clock (``now`` comes in with the evidence). No threshold literals:
every number comes from the Policy (a test enforces this with the AST).

Evidence (plain dict, channel neutral):
    {"experiment": <get_experiment payload>,
     "results":    <the object under "results" of get_experiment_results, or None>,
     "exposures":  <the object under "exposures" of get_experiment_exposures, or None>,
     "now":        ISO timestamp}
Payload facts used (all recorded in fixtures/real): control arm is keyed "control"; inference has no control
entry; lift is relative; metric value is sum/n for every aggregation; direction comes from
experiment.metrics[].expected_direction matched by metric == results metric_id.

Two metric FAMILIES reach the same ladder (D-N-01). Both read the per-identity value as sum/n; they
differ only in what that value is allowed to be, and therefore in the arithmetic around it:

    proportion  aggregation `occurrence`         value is a rate in [0, 1]
                                                 interval: Wilson; volume floor: conversions
    mean        aggregations `count`/`sum`/`mean` value is in the metric's own units, unbounded
                                                 interval: `aggregates` on sum_squares; floor: min_sum_mean

The ladder itself - every gate, every threshold, every verdict - is identical for both. That is the
point: a family is a reading of the numbers, not a second set of rules. `policy.supported_aggregations`
decides which families are judged at all, and defaults to proportion alone, so nothing here changes a
verdict until a person widens it.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from . import aggregates, mapping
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

PROPORTION, MEAN = "proportion", "mean"
# aggregation -> family. Covers every aggregation Flagsmith's create_metric schema declares; an
# aggregation absent from this map is one we have never seen and is refused by name.
FAMILIES: dict[str, str] = {"occurrence": PROPORTION, "count": MEAN, "sum": MEAN, "mean": MEAN}

FLAGSMITH, COMPUTED = "flagsmith", "guardian"   # who produced a row's inference
CEILING_ABSOLUTE = "absolute"                   # MetricPolicy.ceiling_unit a mean metric needs
# A refusal from `aggregates` -> the text the verdict carries. The codes are that module's.
COMPUTE_REFUSALS = {
    aggregates.MISSING: "the payload does not carry n, sum and sum_squares for this arm",
    aggregates.TOO_FEW: "fewer than two identities, so a variance cannot be formed",
    aggregates.NEGATIVE_VARIANCE: "sum_squares contradicts sum for this arm",
    aggregates.DEGENERATE: "every identity reported the same value, so no honest interval exists",
    aggregates.BASELINE: "a mean at or below zero leaves a relative lift undefined",
}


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


STALE_RESULTS = "stale_results"


def results_stale(evidence: dict, policy: Policy) -> bool:
    """Gate G1 asked on its own: is the snapshot older than the allowed age at `evidence["now"]`?

    Every other reason in `evaluate` is a function of the three payloads, so an unchanged snapshot
    gives an unchanged verdict. This one moves with the clock while the snapshot stands still, which
    is exactly the case `guardian refresh` exists for - so the monitor's unchanged short-circuit has
    to re-ask it each cycle instead of trusting the stored verdict (D-I8-09).
    """
    snap = mapping.to_evidence_snapshot(evidence)
    if not snap.results_computed or not snap.results_as_of:
        return False                      # `null_results` already blocks; staleness would add nothing
    age = parse_ts(evidence["now"]) - parse_ts(snap.results_as_of)
    return age > timedelta(minutes=policy.max_results_age_minutes)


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


def normalise(lift: float, lo: float, hi: float, win: float, sign: int, semantics: str) -> dict:
    """Make positive always mean better (section 6.2).

    Takes the four numbers rather than a raw inference dict, so that no Flagsmith field name
    appears in this module (acceptance test X2, D-I3-03).
    """
    lift, lo, hi, win = float(lift), float(lo), float(hi), float(win)
    lo_n, hi_n = (lo, hi) if sign > 0 else (-hi, -lo)
    win_n = win if (semantics == "good_direction" or sign > 0) else 1 - win
    return {"lift_n": sign * lift, "ci_low_n": lo_n, "ci_high_n": hi_n, "win_n": win_n}


def _report_win(p_higher: float, sign: int, semantics: str) -> float:
    """A computed P(arm value is higher) expressed in whatever semantics the policy declares.

    `aggregates.inference` answers the raw question "is the arm's value higher?". A Flagsmith
    `chance_to_win` answers "is the arm better?" under `good_direction`. Putting our number into the
    declared convention here means `normalise` below treats both sources identically and the row's
    `chance_to_win` means the same thing whoever produced it.
    """
    return p_higher if (semantics == "metric_higher" or sign > 0) else 1 - p_higher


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
    # One normalised reading of the three payloads. From here on this module names no raw
    # Flagsmith field (X2, D-I3-03); `evidence_hash` is still taken over the RAW evidence, so
    # every stored hash and every approval token keeps its meaning (D-I3-02).
    snap = mapping.to_evidence_snapshot(evidence)
    now = parse_ts(evidence["now"])
    exp_id = snap.experiment.experiment_id if snap.experiment.experiment_id != -1 else None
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
    status = snap.status
    if status not in allowed_statuses:
        add("status_not_actionable", f"experiment status is {status or 'unknown'!r}", status=status)
    if not snap.results_computed:
        add("null_results", "results are null (not computed yet)")
        return finish("DATA_UNTRUSTED")

    as_of = parse_ts(snap.results_as_of)
    age = now - as_of
    if age > timedelta(minutes=policy.max_results_age_minutes):
        add(STALE_RESULTS, "results are older than the allowed age (gate G1)",
            age_minutes=age / timedelta(minutes=1), max_age_minutes=policy.max_results_age_minutes)

    parsed: list[dict] = []
    for m in snap.metrics:
        mid = str(m.metric_id)
        if not m.matched_in_details:
            add("metric_unmatched", f"results metric {mid} is not among the experiment's metrics", metric=mid)
            continue
        agg = str(m.aggregation or "")
        if agg not in policy.supported_aggregations:
            # Covers both an aggregation nobody has approved and one we have never heard of: an
            # unknown name cannot be in the list, because the loader validates the list by name.
            add("unsupported_aggregation", f"metric {mid} uses aggregation {m.aggregation!r}",
                metric=mid, aggregation=m.aggregation, supported=list(policy.supported_aggregations))
            continue
        family = FAMILIES[agg]
        dname = str(m.expected_direction or "").lower()
        if dname not in DIRECTIONS:
            add("unknown_direction", f"metric {mid} has unrecognised expected_direction {dname!r}",
                metric=mid, expected_direction=dname)
            continue
        if m.control is None:
            add("no_control_arm", f"metric {mid} has no control arm", metric=mid)
            continue
        zero = [a.variation for a in m.arms if not a.n]
        if zero:
            add("zero_exposure", f"arm(s) {sorted(zero)} have zero exposures", metric=mid, arms=sorted(zero))
            continue
        sign, role = DIRECTIONS[dname]
        parsed.append({"mid": mid, "name": m.metric_name, "direction": dname, "sign": sign, "role": role,
                       "metric": m, "family": family, "agg": agg})

    # `policy.metric()` hands back a default MetricPolicy for a metric nobody listed, so an undeclared
    # metric is judged as standard/standard with no absolute ceiling and leaves no trace of having been
    # a default rather than a decision. D-L-08 accepted not surveying metrics during setup precisely
    # because "the cost of not asking is visible in the place that would make someone ask" - but the
    # only thing ever visible was `no_primary_metric`, which says nothing about kind or criticality and
    # no longer fires at all for a single-goal experiment.
    #
    # It sits HERE, straight after parsing, rather than beside the rows it affects: everything below is
    # behind `blocked()`, so on a DATA_UNTRUSTED experiment the note would never appear - and that is
    # precisely the experiment someone is looking at when they want to know what policy says about it.
    # It changes no verdict; it stops a default passing for a judgement.
    undeclared = sorted({str(pm["mid"]) for pm in parsed if str(pm["mid"]) not in policy.metrics})
    if undeclared:
        add("metric_undeclared",
            f"metric(s) {', '.join(undeclared)} have no entry in policy.yaml `metrics`: judged as standard "
            f"with no absolute ceiling and normal priority, which is a default and not an approved choice",
            "info", experiment_id=exp_id, metrics=undeclared)

    total = sum(a.n for a in parsed[0]["metric"].arms if a.n is not None) if parsed else 0
    srm_p = snap.srm_p_value
    if srm_p is None:
        ctx["srm"] = None
        add("srm_unknown", "srm_p_value is null: sample ratio mismatch is unknown", "block" if not policy.allow_unknown_srm else "info")
    elif total >= policy.srm_min_identities and srm_p < policy.srm_p_threshold:
        ctx["srm"] = True
        add("srm_warning", "sample ratio mismatch (gate G2): do not act", srm_p_value=srm_p,
            threshold=policy.srm_p_threshold, identities=total)
    else:
        ctx["srm"] = False

    if snap.excluded_identities is not None:
        excluded = snap.excluded_identities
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
        # The volume floor is the one gate that reads the summed value, so it is the one gate that
        # has to know the family: 5 "conversions" and 5 milliseconds of latency are not the same
        # claim about how much evidence there is. Reusing the conversion floor for a mean metric
        # would pass every time and quietly stop this gate protecting it at all.
        conv = pm["family"] == PROPORTION
        floor = policy.min_conversions_occurrence if conv else policy.min_sum_mean
        for a in pm["metric"].arms:
            arm = a.variation
            if a.n < policy.min_identities_per_variation:
                add("collecting_identities", f"arm {arm} has {a.n} of {policy.min_identities_per_variation} identities",
                    metric=pm["mid"], arm=arm, n=a.n, floor=policy.min_identities_per_variation)
            elif a.total < floor:
                add("collecting_conversions" if conv else "collecting_sum",
                    f"arm {arm} has {a.total:g} of {floor:g} {'conversions' if conv else 'summed value'}",
                    metric=pm["mid"], arm=arm, sum=a.total, floor=floor)
    if policy.min_runtime_hours > 0:
        started = snap.experiment.started_at
        if not started or now - parse_ts(started) < timedelta(hours=policy.min_runtime_hours):
            add("min_runtime", f"experiment has not run for {policy.min_runtime_hours:g} hours",
                min_runtime_hours=policy.min_runtime_hours, started_at=started)
    if blocked():
        return finish("COLLECTING_DATA")

    # ---- per metric and treatment rows, then gate G5 -------------------------------------------------------
    for pm in parsed:
        m = pm["metric"]
        ctrl = m.control
        mp = policy.metric(pm["mid"])
        mean_family = pm["family"] == MEAN
        ceiling = mp.abs_ceiling if mp.kind == "failure_rate" else None
        if ceiling is not None and mean_family and mp.ceiling_unit != CEILING_ABSOLUTE:
            # A rate ceiling is validated into (0, 1), so against a mean in real units it is breached
            # the moment the metric exceeds 1 - and a control-side breach is SYSTEMIC_FAILURE, which
            # outranks everything below. Refusing beats quietly declaring a disaster.
            add("ceiling_unit_mismatch",
                f"metric {pm['mid']} aggregates by {pm['agg']!r} but its ceiling is declared "
                f"in {mp.ceiling_unit!r}: set `ceiling_unit: absolute` to compare it against the metric's own units",
                metric=pm["mid"], aggregation=pm["agg"], ceiling=ceiling, ceiling_unit=mp.ceiling_unit)
            continue

        # Both families read the per-identity value as sum/n; only the interval around it differs.
        stats_for: dict[str, aggregates.MeanStats | None] = {}
        bound_for: dict[str, float | None] = {}
        err_for: dict[str, str | None] = {}
        for a in [ctrl, *m.treatments]:
            if mean_family:
                stats_for[a.variation], err_for[a.variation] = aggregates.mean_stats(a.n, a.total, a.sum_squares)
                bound_for[a.variation] = (aggregates.mean_lower_bound(stats_for[a.variation], policy.mean_z)
                                          if err_for[a.variation] is None else None)
            else:
                stats_for[a.variation], err_for[a.variation] = None, None
                bound_for[a.variation] = wilson_lower(a.total, a.n, policy.wilson_z)

        def moments_missing(arm_name: str, why: str) -> bool:
            """A mean arm whose moments will not reduce - reported only where the number is needed.

            Absent `sum_squares` costs nothing when Flagsmith sent an inference and no ceiling is
            declared, so this is asked at the two points that genuinely need a variance rather than
            up front, where it would refuse metrics the ladder could have judged perfectly well.
            """
            err = err_for.get(arm_name)
            if err is None:
                return False
            add("degenerate_moments", f"metric {pm['mid']} arm {arm_name}: {COMPUTE_REFUSALS[err]} ({why})",
                metric=pm["mid"], arm=arm_name, refusal=err)
            return True

        rate_c = ctrl.total / ctrl.n
        if ceiling is not None and moments_missing(ctrl.variation, "an absolute ceiling needs a bound"):
            continue
        l_c = bound_for[ctrl.variation]
        for v in m.treatments:
            arm = v.variation
            ctx["comparisons"] += 1
            source = FLAGSMITH
            if any(x is None for x in (v.lift, v.ci_low, v.ci_high, v.win_probability)):
                # Flagsmith supplies no inference for this arm. For a mean metric we hold the moments
                # that would let us form one ourselves - but only on an explicit policy opt-in, and
                # the row records that the numbers are ours (D-N-04).
                if not mean_family:
                    add("missing_inference", f"no inference for arm {arm} on metric {pm['mid']}", metric=pm["mid"], arm=arm)
                    continue
                if not policy.allow_computed_inference:
                    add("computed_inference_disabled",
                        f"metric {pm['mid']} arm {arm} has no inference from Flagsmith; the engine could compute one "
                        f"from n/sum/sum_squares, but `allow_computed_inference` is off", "info",
                        metric=pm["mid"], arm=arm)
                    add("missing_inference", f"no inference for arm {arm} on metric {pm['mid']}", metric=pm["mid"], arm=arm)
                    continue
                if moments_missing(ctrl.variation, "a computed inference needs control's moments") or \
                        moments_missing(arm, "a computed inference needs this arm's moments"):
                    continue
                own, err = aggregates.inference(stats_for[ctrl.variation], stats_for[arm], policy.mean_z,
                                                policy.zero_baseline_tolerance)
                if err is not None:
                    add("computed_inference_refused", f"metric {pm['mid']} arm {arm}: {COMPUTE_REFUSALS[err]}",
                        metric=pm["mid"], arm=arm, refusal=err)
                    continue
                source = COMPUTED
                lift, lo, hi = own["lift"], own["ci_low"], own["ci_high"]
                win = _report_win(own["p_higher"], pm["sign"], policy.win_probability_semantics)
                add("inference_computed",
                    f"metric {pm['mid']} arm {arm}: lift, interval and win probability were computed by the engine "
                    f"from n/sum/sum_squares, not reported by Flagsmith", "info",
                    metric=pm["mid"], arm=arm, aggregation=pm["agg"], z=policy.mean_z)
            else:
                lift, lo, hi, win = float(v.lift), float(v.ci_low), float(v.ci_high), float(v.win_probability)
            nrm = normalise(lift, lo, hi, win, pm["sign"], policy.win_probability_semantics)
            tol = policy.g5_tolerance
            if not (lo - tol <= lift <= hi + tol) or not (0 <= win <= 1):
                add("inconsistent_payload", f"interval or probability is inconsistent for arm {arm}",
                    metric=pm["mid"], arm=arm, lift=lift, ci_low=lo, ci_high=hi, chance_to_win=win)
            mid_n = (nrm["ci_low_n"] + nrm["ci_high_n"]) / 2
            if (mid_n > tol and nrm["win_n"] < 0.5) or (mid_n < -tol and nrm["win_n"] > 0.5):
                add("direction_semantics", "interval and win probability disagree about which way is better (gate G5)",
                    metric=pm["mid"], arm=arm, interval_midpoint_n=mid_n, win_n=nrm["win_n"],
                    semantics=policy.win_probability_semantics)
            rate_t = v.total / v.n
            if ceiling is not None and moments_missing(arm, "an absolute ceiling needs a bound"):
                continue
            l_t = bound_for[arm]
            ctx["rows"].append({
                "metric": pm["mid"], "metric_name": pm["name"], "direction": pm["direction"], "role": pm["role"],
                "arm": arm, "n_control": ctrl.n, "n_arm": v.n, "sum_control": ctrl.total, "sum_arm": v.total,
                # `rate_*` is the per-identity value, sum/n. It is a RATE only when family is
                # "proportion"; for the mean family it is in the metric's own units, which is why
                # anything that formats it has to read `family` first.
                "rate_control": rate_c, "rate_arm": rate_t, "lift": lift, "ci_low": lo, "ci_high": hi,
                "chance_to_win": win, **nrm, "ceiling": ceiling,
                "family": pm["family"], "aggregation": pm["agg"], "inference_source": source,
                "ceiling_unit": mp.ceiling_unit if ceiling is not None else None,
                # `bound_*` is the conservative end of the arm's value, whatever method produced it.
                # `wilson_low_*` is kept for the proportion family, where that is what it is, and is
                # None for a mean - a Wilson interval on an unbounded value would be a lie.
                "bound_control": l_c, "bound_arm": l_t,
                "wilson_low_control": l_c if pm["family"] == PROPORTION else None,
                "wilson_low_arm": l_t if pm["family"] == PROPORTION else None,
                "breach_control": ceiling is not None and l_c > ceiling,
                "breach_arm": ceiling is not None and l_t > ceiling,
                "critical": mp.criticality == "critical", "failure_rate": mp.kind == "failure_rate",
                "declared": str(pm["mid"]) in policy.metrics,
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
    inferred = False
    if primary is None:
        # Flagsmith sends no `is_primary` (UNVERIFIED in every report), so the map is how a person says
        # which of several metrics decides a winner. With exactly one goal metric there is nothing to
        # say: `guardian setup` already takes the sole metric as primary rather than ask a question whose
        # answer cannot differ (D-L-06). Not doing the same here left every single-metric experiment
        # permanently INCONCLUSIVE however strong its numbers, while the wizard called the same metric
        # primary. The map keeps its real job - disambiguating a multi-metric experiment - and a winner
        # still only becomes a proposal, which a person approves.
        goals = {r["metric"] for r in rows if r["role"] == "goal"}
        if len(goals) == 1:
            primary, inferred = goals.pop(), True
    ctx["primary"] = primary
    prows = [r for r in rows if r["metric"] == primary and r["role"] == "goal"] if primary else []
    if not prows:
        add("no_primary_metric", "no primary goal metric is configured for this experiment: no winner can be produced",
            "info", experiment_id=exp_id, primary_metric=primary)
    elif inferred:
        add("primary_metric_inferred", "the experiment's only goal metric is taken as primary: no policy entry is needed",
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
