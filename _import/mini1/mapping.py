"""The ONLY module that knows raw Flagsmith field names. See SPIKE_FINDINGS.md.
Anything missing -> None plus a note. Nothing is fabricated."""
from __future__ import annotations
from .state import ArmResult, ExperimentSnapshot, ExperimentSummary, MetricResult

CONTROL_KEY = "control"  # UNVERIFIED convention: the control arm is keyed 'control'


def to_experiment_summary(raw: dict, environment_id: int | None = None,
                          environment_name: str | None = None) -> ExperimentSummary:
    feature = raw.get("feature") or {}
    return ExperimentSummary(
        experiment_id=raw["id"], name=raw.get("name"), status=raw.get("status"),
        feature_name=feature.get("name"), environment_id=environment_id,
        environment_name=environment_name, raw=raw)


def _block(raw: dict | None, key: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    b = raw.get(key)
    return b if isinstance(b, dict) else None


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _exposure_totals(exposures_payload: dict | None) -> dict[str, int]:
    totals: dict[str, int] = {}
    ts = (exposures_payload or {}).get("timeseries") or {}
    for pt in ts.get("points") or []:
        for arm, n in (pt.get("new_identities") or {}).items():
            totals[arm] = totals.get(arm, 0) + int(n)
    return totals


def to_snapshot(summary: ExperimentSummary, details: dict | None, exposures: dict | None,
                results: dict | None, fetched_at: str) -> ExperimentSnapshot:
    snap = ExperimentSnapshot(experiment=summary, fetched_at=fetched_at)
    notes = snap.notes

    exp_block = _block(exposures, "exposures")
    totals: dict[str, int] = {}
    if exp_block is None:
        notes.append("exposures null (not computed yet)")
    else:
        exp_payload = exp_block.get("payload") or {}
        totals = _exposure_totals(exp_payload)
        snap.excluded_identities = _num(exp_payload.get("excluded_identities"))
        if snap.excluded_identities is None:
            notes.append("excluded_identities missing (UNVERIFIED)")

    meta = {}
    for m in (details or {}).get("metrics") or []:
        meta[m.get("metric")] = m
    if details is None:
        notes.append("details missing")

    res_block = _block(results, "results")
    payload = (res_block or {}).get("payload")
    if res_block is None or payload is None:
        snap.results_computed = False
        notes.append("results null (not computed yet)")
        return snap
    snap.results_computed = True
    snap.results_as_of = res_block.get("as_of")
    if res_block.get("last_error_at"):
        notes.append(f"results last_error_at={res_block['last_error_at']}")
    srm_p = payload.get("srm_p_value")
    if srm_p is not None:
        notes.append(f"srm_p_value={srm_p} reported; SRM warning semantics UNVERIFIED")
    notes.append("srm_warning not provided as a flag (UNVERIFIED) -> unknown")
    notes.append("is_primary and collecting_data not in payload (UNVERIFIED) -> unknown")

    for m in payload.get("metrics") or []:
        mid = m.get("metric_id")
        md = meta.get(mid, {})
        if mid not in meta:
            notes.append(f"metric {mid}: no matching metric in experiment details")
        inference = m.get("inference") or {}
        arms = []
        for arm, v in (m.get("variants") or {}).items():
            n, s = _num(v.get("n")), _num(v.get("sum"))
            inf = inference.get(arm) or {}
            arms.append(ArmResult(
                variation=arm, is_control=(arm == CONTROL_KEY),
                exposures=totals.get(arm, int(n) if n is not None else None),
                metric_value=(s / n) if n and s is not None else None,
                lift=_num(inf.get("lift")), ci_low=_num(inf.get("ci_low")),
                ci_high=_num(inf.get("ci_high")),
                win_probability=_num(inf.get("chance_to_win")),
                raw={"variant": v, "inference": inf}))
        snap.metrics.append(MetricResult(
            metric_id=mid, metric_name=md.get("metric_name"),
            expected_direction=md.get("expected_direction"), arms=arms,
            raw={k: m[k] for k in m if k != "conversions_timeseries"}))
    return snap
