"""`guardian/mapping.py`: the payload boundary.

Re-pointed from Mini-Graph 1's `tests/test_b1.py` mapping cases when `_import/` was emptied at I3
(X3). Its gateway allow-list and retry cases are not carried over: Phase 2b's `test_gateway.py`
already covers both with 40 tests, and 2b's retry policy supersedes Mini-Graph 1's (`D-I3-06`).
"""
from __future__ import annotations

import json
from pathlib import Path

from guardian import mapping

ROOT = Path(__file__).resolve().parent.parent.parent
REAL = ROOT / "fixtures" / "real"


def _sc(name: str):
    doc = json.loads((REAL / name).read_text(encoding="utf-8"))
    return doc.get("structured_content", doc)


def _snap(exp_id: int):
    details = _sc(f"call_get_experiment_{exp_id}.json")
    summary = mapping.to_experiment_summary(details, environment_id=119158, environment_name="Development")
    return mapping.to_snapshot(summary, details,
                               _sc(f"call_get_experiment_exposures_{exp_id}.json"),
                               _sc(f"call_get_experiment_results_{exp_id}.json"),
                               fetched_at="2026-11-25T00:00:00Z")


def test_computed_results_are_mapped_to_the_recorded_numbers():
    """B0 Q5: control n=502 sum=271, Variant_2 n=500 sum=282, lift 0.04475 relative."""
    snap = _snap(438)
    assert snap.results_computed is True
    assert snap.experiment.feature_name == "payments"
    m = snap.metrics[0]
    assert m.aggregation == "occurrence" and m.expected_direction == "increase"
    ctrl, var = m.control, m.treatments[0]
    assert (ctrl.n, ctrl.total) == (502, 271)
    assert (var.n, var.total) == (500, 282)
    assert abs(var.metric_value - 282 / 500) < 1e-12
    assert abs(ctrl.metric_value - 271 / 502) < 1e-12
    assert abs(var.lift - 0.04475) < 1e-4
    assert abs(var.win_probability - 0.7738) < 1e-3
    assert ctrl.is_control is True and var.is_control is False


def test_null_results_are_reported_not_fabricated():
    """B0 Q6: a `created` experiment returns `{"results": null}`."""
    snap = _snap(410)
    assert snap.results_computed is False
    assert snap.metrics == []
    assert any("not computed yet" in n for n in snap.notes)
    assert snap.results_as_of is None


def test_missing_fields_become_none_with_a_note_and_are_never_invented():
    summary = mapping.to_experiment_summary({"id": 1, "status": "running"})
    snap = mapping.to_snapshot(summary, {"id": 1}, None, None, fetched_at="t")
    assert snap.excluded_identities is None
    assert snap.results_computed is False
    assert any("exposures null" in n for n in snap.notes)


def test_a_metric_in_results_but_not_in_the_details_is_flagged():
    details = {"id": 9, "status": "running", "metrics": []}
    results = {"results": {"as_of": "t", "payload": {"metrics": [
        {"metric_id": 77, "variants": {"control": {"n": 10, "sum": 5}}, "inference": {}}]}}}
    snap = mapping.to_snapshot(mapping.to_experiment_summary(details), details, None, results, fetched_at="t")
    assert snap.metrics[0].matched_in_details is False
    assert any("no matching metric" in n for n in snap.notes)


def test_both_envelope_forms_are_accepted():
    """The live tools return `{"results": {...}}`; the store keeps the inner block (D-I3-05)."""
    inner = {"as_of": "t", "payload": {"metrics": [
        {"metric_id": 1, "variants": {"control": {"n": 4, "sum": 2}}, "inference": {}}], "srm_p_value": None}}
    details = {"id": 1, "status": "running",
               "metrics": [{"metric": 1, "metric_name": "m", "aggregation": "occurrence",
                            "expected_direction": "increase"}]}
    s_outer = mapping.to_snapshot(mapping.to_experiment_summary(details), details, None,
                                  {"results": inner}, fetched_at="t")
    s_inner = mapping.to_snapshot(mapping.to_experiment_summary(details), details, None,
                                  inner, fetched_at="t")
    assert s_outer.results_computed and s_inner.results_computed
    assert s_outer.metrics[0].arms[0].n == s_inner.metrics[0].arms[0].n == 4


def test_a_present_but_null_results_key_is_not_mistaken_for_an_inner_block():
    details = {"id": 1, "status": "created"}
    snap = mapping.to_snapshot(mapping.to_experiment_summary(details), details, None,
                               {"results": None}, fetched_at="t")
    assert snap.results_computed is False


def test_exposure_totals_are_summed_across_buckets():
    exposures = {"exposures": {"as_of": "t", "payload": {"timeseries": {"points": [
        {"bucket": "b1", "new_identities": {"control": 3, "v": 4}},
        {"bucket": "b2", "new_identities": {"control": 5, "v": 6}}]},
        "excluded_identities": 2}}}
    details = {"id": 1, "status": "running",
               "metrics": [{"metric": 1, "aggregation": "occurrence", "expected_direction": "increase"}]}
    results = {"results": {"as_of": "t", "payload": {"metrics": [
        {"metric_id": 1, "variants": {"control": {"n": 8, "sum": 1}, "v": {"n": 10, "sum": 2}},
         "inference": {}}]}}}
    snap = mapping.to_snapshot(mapping.to_experiment_summary(details), details, exposures, results, "t")
    assert snap.excluded_identities == 2
    assert snap.metrics[0].arm("control").exposures == 8      # 3 + 5
    assert snap.metrics[0].arm("v").exposures == 10           # 4 + 6


def test_the_client_side_key_is_read_from_the_environment_row():
    rows = mapping.environment_rows(_sc("call_list_project_environments.json"))
    assert rows and all(mapping.environment_api_key(r) for r in rows)
    for r in rows:
        assert not mapping.environment_api_key(r).startswith("ser."), "must be the client-side key"


def test_experiment_rows_handles_both_result_and_results_wrappers():
    assert len(mapping.experiment_rows({"results": [{"id": 1}]})) == 1
    assert len(mapping.experiment_rows({"result": [{"id": 1}, {"id": 2}]})) == 2
    assert mapping.experiment_rows({"nothing": 1}) == []
    assert mapping.experiment_rows([{"id": 3}]) == [{"id": 3}]


def test_the_recorded_fixtures_hold_no_real_master_key(master_key):
    """Carried over from Mini-Graph 1's deleted test file, so the coverage is not lost with it.

    Skips unless FLAGSMITH_API_KEY is in the environment: this build never reads `.env` (rule 6),
    so the canary only runs when a person exports the value to check it.
    """
    for path in sorted(REAL.rglob("*")):
        if path.is_file():
            assert master_key not in path.read_text(encoding="utf-8", errors="ignore"), \
                f"the real master key is in {path.name}"


def test_no_recorded_fixture_holds_a_server_side_key():
    """A `ser.`-prefixed key is a secret; the client-side key in these payloads is not (D-I2-13).

    The pattern has to be precise: a bare `"ser."` substring also matches ordinary prose such as
    "user." in the recorded OpenAPI document, which is not a key. A real server-side key is `ser.`
    followed by a long run of key characters.
    """
    import re
    pattern = re.compile(r"\bser\.[A-Za-z0-9_-]{16,}")
    for path in sorted(REAL.rglob("*.json")):
        hits = pattern.findall(path.read_text(encoding="utf-8", errors="ignore"))
        assert not hits, f"possible server-side key in {path.name}: {[h[:10] + '...' for h in hits]}"
