"""**The only module that knows raw Flagsmith field names.** Acceptance test X2 asserts it.

From Mini-Graph 1's `mapping.py` (`cc80666`), widened so `stats.py` can read a snapshot instead of
digging into payloads itself (`D-I1-01`). Every raw key used here is recorded in
`SPIKE_FINDINGS.md`; anything absent becomes `None` plus a note, and nothing is fabricated
(operating rule 1).

Exempt from X2, by the user's Q1 ruling (`D-I1-01`): `adapters/flagstore.py` and
`adapters/sandbox.py` model the Flagsmith *server*, not our evidence, so they legitimately speak
its field names. The grep test names that exclusion list explicitly so it cannot grow quietly.
"""
from __future__ import annotations

from typing import Any

from .models import ArmResult, ExperimentSnapshot, ExperimentSummary, MetricResult

# ----------------------------------------------------------------------- raw key names (B0)
CONTROL_KEY = "control"          # UNVERIFIED convention: the control arm is keyed 'control'

K_ID, K_NAME, K_STATUS = "id", "name", "status"
K_STARTED_AT, K_ENDED_AT = "started_at", "ended_at"
K_FEATURE, K_METRICS = "feature", "metrics"
K_METRIC, K_METRIC_ID, K_METRIC_NAME = "metric", "metric_id", "metric_name"
K_AGGREGATION, K_EXPECTED_DIRECTION = "aggregation", "expected_direction"
K_RESULTS, K_EXPOSURES, K_PAYLOAD = "results", "exposures", "payload"
K_AS_OF, K_LAST_ERROR_AT = "as_of", "last_error_at"
K_VARIANTS, K_INFERENCE = "variants", "inference"
K_N, K_SUM, K_SUM_SQUARES = "n", "sum", "sum_squares"
K_LIFT, K_CI_LOW, K_CI_HIGH, K_CHANCE_TO_WIN = "lift", "ci_low", "ci_high", "chance_to_win"
K_SRM_P_VALUE = "srm_p_value"
K_EXCLUDED_IDENTITIES = "excluded_identities"
K_TIMESERIES, K_POINTS, K_NEW_IDENTITIES = "timeseries", "points", "new_identities"
K_MULTIVARIATE_OPTIONS, K_STRING_VALUE, K_KEY = "multivariate_options", "string_value", "key"
K_INITIAL_VALUE = "initial_value"
CONTROL = "control"

# What a conversion-rate metric must aggregate by for the ladder to apply (2b).
OCCURRENCE = "occurrence"


def _block(raw: Any, key: str) -> dict | None:
    """Return the inner result block, accepting either envelope.

    The live tools return the OUTER envelope, `{"results": {as_of, payload, ...}}` (B0 Q4), but
    Phase 2b's store keeps the INNER block directly as `evidence["results"]`. Both are in use, so
    this unwraps one level when it is there and otherwise takes the dict as already unwrapped.
    Getting this wrong is silent - every metric simply disappears - which is how 47 stats tests
    caught it at I3.
    """
    if not isinstance(raw, dict):
        return None
    inner = raw.get(key)
    if isinstance(inner, dict):
        return inner
    if key in raw:                      # present but null: "not computed yet" (B0 Q6)
        return None
    return raw if (K_PAYLOAD in raw or K_AS_OF in raw or K_TIMESERIES in raw) else None


def _num(v: Any) -> float | int | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v: Any) -> int | None:
    n = _num(v)
    return int(n) if n is not None else None


# ----------------------------------------------------------------------- summaries
def to_experiment_summary(raw: dict, environment_id: int | None = None,
                          environment_name: str | None = None) -> ExperimentSummary:
    feature = raw.get(K_FEATURE) or {}
    return ExperimentSummary(
        experiment_id=raw[K_ID], name=raw.get(K_NAME), status=raw.get(K_STATUS),
        feature_id=feature.get(K_ID), feature_name=feature.get(K_NAME),
        environment_id=environment_id, environment_name=environment_name,
        started_at=raw.get(K_STARTED_AT), ended_at=raw.get(K_ENDED_AT), raw=raw)


def experiment_rows(payload: Any) -> list[dict]:
    """`list_experiments` is paginated: `results`. Plain lists come back under `result` (B0 Q1)."""
    if isinstance(payload, dict):
        for key in ("results", "result"):
            v = payload.get(key)
            if isinstance(v, list):
                return [r for r in v if isinstance(r, dict)]
    return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []


def environment_rows(payload: Any) -> list[dict]:
    return experiment_rows(payload)


def environment_api_key(env_row: dict) -> str | None:
    """The environment's CLIENT-side key, which is what every experiment tool takes (D-I2-13)."""
    v = env_row.get("api_key")
    return str(v) if v else None


def status_counts(payload: Any) -> dict[str, int]:
    c = (payload or {}).get("status_counts") if isinstance(payload, dict) else None
    return {str(k): int(v) for k, v in c.items()} if isinstance(c, dict) else {}


# ----------------------------------------------------------------------- the snapshot
def _exposure_totals(exposures_payload: dict | None) -> dict[str, int]:
    totals: dict[str, int] = {}
    ts = (exposures_payload or {}).get(K_TIMESERIES) or {}
    for pt in ts.get(K_POINTS) or []:
        for arm, n in (pt.get(K_NEW_IDENTITIES) or {}).items():
            totals[str(arm)] = totals.get(str(arm), 0) + int(n)
    return totals


def to_snapshot(summary: ExperimentSummary, details: dict | None, exposures: dict | None,
                results: dict | None, fetched_at: str) -> ExperimentSnapshot:
    """Three raw payloads -> one snapshot. The only place those payloads are read."""
    snap = ExperimentSnapshot(experiment=summary, fetched_at=fetched_at)
    notes = snap.notes

    exp_block = _block(exposures, K_EXPOSURES)
    totals: dict[str, int] = {}
    if exp_block is None:
        notes.append("exposures null (not computed yet)")
    else:
        exp_payload = exp_block.get(K_PAYLOAD) or {}
        totals = _exposure_totals(exp_payload)
        snap.excluded_identities = _int(exp_payload.get(K_EXCLUDED_IDENTITIES))
        if snap.excluded_identities is None:
            notes.append("excluded_identities missing (UNVERIFIED)")

    # direction and aggregation live on get_experiment, matched by `metric` == `metric_id` (B0 Q4)
    meta: dict[Any, dict] = {}
    for m in (details or {}).get(K_METRICS) or []:
        meta[str(m.get(K_METRIC))] = m
    if details is None:
        notes.append("details missing")

    res_block = _block(results, K_RESULTS)
    payload = (res_block or {}).get(K_PAYLOAD)
    if res_block is None or payload is None:
        snap.results_computed = False
        notes.append("results null (not computed yet)")
        return snap

    snap.results_computed = True
    snap.results_as_of = res_block.get(K_AS_OF)
    snap.last_error_at = res_block.get(K_LAST_ERROR_AT)
    if snap.last_error_at:
        notes.append(f"results last_error_at={snap.last_error_at}")
    snap.srm_p_value = _num(payload.get(K_SRM_P_VALUE))
    if snap.srm_p_value is None:
        notes.append("srm_p_value is null: sample ratio mismatch is unknown")
    notes.append("srm_warning is not provided as a flag (UNVERIFIED) -> unknown")
    notes.append("is_primary and collecting_data are not in the payload (UNVERIFIED) -> unknown")

    for m in payload.get(K_METRICS) or []:
        mid = m.get(K_METRIC_ID)
        md = meta.get(str(mid), {})
        if str(mid) not in meta:
            notes.append(f"metric {mid}: no matching metric in the experiment details")
        inference = m.get(K_INFERENCE) or {}
        arms: list[ArmResult] = []
        for arm, v in (m.get(K_VARIANTS) or {}).items():
            n, s = _num(v.get(K_N)), _num(v.get(K_SUM))
            inf = inference.get(arm) or {}
            arms.append(ArmResult(
                variation=str(arm), is_control=(arm == CONTROL_KEY),
                exposures=totals.get(str(arm), _int(n)),
                n=_int(n), total=s, sum_squares=_num(v.get(K_SUM_SQUARES)),
                metric_value=(s / n) if n and s is not None else None,
                lift=_num(inf.get(K_LIFT)), ci_low=_num(inf.get(K_CI_LOW)),
                ci_high=_num(inf.get(K_CI_HIGH)),
                win_probability=_num(inf.get(K_CHANCE_TO_WIN)),
                raw={"variant": v, "inference": inf}))
        snap.metrics.append(MetricResult(
            metric_id=mid, metric_name=md.get(K_METRIC_NAME),
            aggregation=md.get(K_AGGREGATION),
            expected_direction=md.get(K_EXPECTED_DIRECTION),
            matched_in_details=(str(mid) in meta), arms=arms,
            raw={k: m[k] for k in m if k != "conversions_timeseries"}))

    first = snap.metrics[0] if snap.metrics else None
    if first is not None:
        ns = [a.n for a in first.arms if a.n is not None]
        snap.total_identities = sum(ns) if ns else None
    return snap


def to_evidence_snapshot(evidence: dict, *, fetched_at: str | None = None) -> ExperimentSnapshot:
    """The form `stats.evaluate` consumes: one snapshot from an evidence dict.

    `evidence` is `{"experiment": <get_experiment>, "results": <get_experiment_results>,
    "exposures": <get_experiment_exposures>, "now": <iso>}` - the shape the store already keeps and
    that `evidence_hash` is computed over, which is why that hash is left alone (`D-I3-02`).
    """
    exp_raw = evidence.get("experiment") or {}
    summary = to_experiment_summary(exp_raw) if exp_raw.get(K_ID) is not None else ExperimentSummary(
        experiment_id=-1, status=exp_raw.get(K_STATUS), raw=exp_raw)
    return to_snapshot(summary, exp_raw or None, evidence.get("exposures"),
                       evidence.get("results"), fetched_at or str(evidence.get("now") or ""))


def variation_values(experiment: dict) -> dict[str, str | None]:
    """{variation key: the value Flagsmith serves for it}, for P9's identity probe (I8).

    Control is the feature's `initial_value`; each variation is its multivariate option's
    `string_value`. Read from the experiment payload so a renamed variation cannot quietly pass
    the probe, and kept here because this is the one place that may read those raw names (X2).
    """
    feat = experiment.get(K_FEATURE) or {}
    out: dict[str, str | None] = {CONTROL: feat.get(K_INITIAL_VALUE)}
    for opt in feat.get(K_MULTIVARIATE_OPTIONS) or []:
        if opt.get(K_KEY):
            out[opt[K_KEY]] = opt.get(K_STRING_VALUE)
    return out
