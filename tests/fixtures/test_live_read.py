"""`McpResultsSource` and `guardian report`: the live read path, driven offline.

Re-pointed from Mini-Graph 1's `tests/test_b2.py` (discovery) when `_import/` was emptied at I3
(X3). The behaviour that matters here is the one plan I3 names explicitly: **one failing call must
never stop the other experiments.**
"""
from __future__ import annotations

from pathlib import Path

from guardian import report as rp
from guardian.gateway.mcp_client import FixtureTransport
from guardian.sources.base import err
from guardian.sources.mcp import McpResultsSource

ROOT = Path(__file__).resolve().parent.parent.parent
REAL = ROOT / "fixtures" / "real"
PROJECT = 55611
NOW = "2026-11-25T00:00:00Z"


def _src(**kw) -> McpResultsSource:
    return McpResultsSource(transport=FixtureTransport(REAL), project_id=PROJECT, **kw)


# --------------------------------------------------------------------------- discovery
def test_discovery_walks_project_to_environments_to_experiments():
    src = _src()
    envs = src.environments()
    assert {e.name for e in envs} == {"Production", "Development"}
    assert all(e.usable for e in envs)
    found = src.discover_experiments(PROJECT)
    assert {s.experiment_id for s in found} == {438, 410}
    assert all(s.environment_name == "Development" for s in found), \
        "only the environment whose key matches has experiments (B0)"
    assert not src.errors


def test_only_one_environment_has_experiments_and_the_other_is_not_an_error():
    src = _src()
    src.discover_experiments(PROJECT)
    assert not src.errors, "an empty page is not a failure"


def test_discovery_can_be_limited_to_one_environment():
    src = _src()
    assert src.discover_experiments(PROJECT, environment_id=119157) == []
    assert len(src.discover_experiments(PROJECT, environment_id=119158)) == 2


def test_the_status_filter_is_applied_client_side():
    """B0 Q2: the docs say the server wants UPPERCASE while payloads are lowercase, and which the
    filter accepts is UNVERIFIED, so it is filtered here."""
    src = _src()
    running = src.discover_experiments(PROJECT, statuses=("running",))
    assert [s.experiment_id for s in running] == [438]
    created = src.discover_experiments(PROJECT, statuses=("CREATED",))      # case-insensitive
    assert [s.experiment_id for s in created] == [410]


def test_no_project_id_is_reported_not_crashed():
    src = McpResultsSource(transport=FixtureTransport(REAL))
    assert src.environments() == []
    assert any("no project id" in e.message for e in src.errors)


# --------------------------------------------------------------------------- per-experiment isolation
def test_one_failing_experiment_does_not_stop_the_others():
    """The rule plan I3 states outright."""
    class HalfBroken(FixtureTransport):
        def call(self, tool, args=None, timeout=30.0):
            if tool == "get_experiment_results" and (args or {}).get("experiment_id") == 438:
                return err(500, "Internal Server Error", "boom")
            return super().call(tool, args, timeout)

    src = McpResultsSource(transport=HalfBroken(REAL), project_id=PROJECT)
    summaries = src.discover_experiments(PROJECT)
    snaps = [src.snapshot(s, now=NOW)[0] for s in summaries]
    assert len(snaps) == 2, "both experiments were still read"
    broken = next(s for s in snaps if s.experiment_id == 438)
    assert broken.results_computed is False, "the failed call leaves results absent, not invented"
    assert any(e.experiment_id == 438 for e in src.errors)
    assert all(e.experiment_id != 410 for e in src.errors), "410 must be unaffected"


def test_a_failed_call_is_never_turned_into_fabricated_data():
    class AllBroken(FixtureTransport):
        def call(self, tool, args=None, timeout=30.0):
            if tool.startswith("get_experiment"):
                return err(404, "Not Found", "gone")
            return super().call(tool, args, timeout)

    src = McpResultsSource(transport=AllBroken(REAL), project_id=PROJECT)
    s = src.discover_experiments(PROJECT)[0]
    ev = src.fetch_evidence(s, now=NOW)
    assert ev["results"] is None and ev["exposures"] is None
    assert len(src.errors) >= 2


def test_a_transport_exception_becomes_a_failed_read_not_a_crash():
    class Exploding:
        def call(self, tool, args=None):
            raise RuntimeError("socket died")

    src = McpResultsSource(transport=Exploding(), project_id=PROJECT)
    res = src.call("list_organizations", {})
    assert res.ok is False and res.code


# --------------------------------------------------------------------------- the results cache
def test_results_are_reused_within_the_cache_window():
    """Mini-Graph 1's 300 s reuse, so one monitor cycle does not refetch the same results."""
    clock = [1000.0]
    src = McpResultsSource(transport=FixtureTransport(REAL), project_id=PROJECT,
                           clock=lambda: clock[0])
    s = src.discover_experiments(PROJECT)[0]
    src.call("get_experiment_results", {"environment_api_key": "k", "experiment_id": s.experiment_id})
    before = len(src.transport.calls)
    src.call("get_experiment_results", {"environment_api_key": "k", "experiment_id": s.experiment_id})
    assert len(src.transport.calls) == before, "a second read inside the window must be served from cache"

    clock[0] += 301.0
    src.call("get_experiment_results", {"environment_api_key": "k", "experiment_id": s.experiment_id})
    assert len(src.transport.calls) == before + 1, "after the window it must refetch"


def test_experiment_details_are_not_cached():
    """Only results and exposures are; details can change under us (status, rollout)."""
    src = _src()
    s = src.discover_experiments(PROJECT)[0]
    args = {"environment_api_key": "k", "experiment_id": s.experiment_id}
    src.call("get_experiment", args)
    before = len(src.transport.calls)
    src.call("get_experiment", args)
    assert len(src.transport.calls) == before + 1


def test_env_keys_are_exposed_so_the_redactor_can_scrub_them():
    src = _src()
    src.environments()
    assert src.env_keys and all(isinstance(k, str) for k in src.env_keys)


# --------------------------------------------------------------------------- the report
def test_the_report_prints_raw_numbers_and_reaches_no_verdict():
    src = _src()
    snaps = [src.snapshot(s, now=NOW)[0] for s in src.discover_experiments(PROJECT)]
    text = rp.render(snaps, src.errors)
    assert "reaches no verdict" in text
    assert "n=502" in text and "0.7738" in text, "the recorded numbers must appear unrounded"
    for word in ("WINNER", "HARMFUL", "verdict:", "recommend"):
        assert word not in text, f"the report must not judge, found {word!r}"


def test_a_null_results_experiment_says_not_computed_yet():
    """Plan I3's definition of done, in as many words."""
    src = _src()
    snaps = [src.snapshot(s, now=NOW)[0] for s in src.discover_experiments(PROJECT)]
    s410 = next(s for s in snaps if s.experiment_id == 410)
    assert rp.NOT_COMPUTED in "\n".join(rp.experiment_lines(s410))


def test_the_report_writes_json_without_a_verdict_field(tmp_path):
    import json
    src = _src()
    snaps = [src.snapshot(s, now=NOW)[0] for s in src.discover_experiments(PROJECT)]
    path = rp.write_json(snaps, src.errors, out_dir=tmp_path, project_id=PROJECT)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["verdicts"] is None and doc["project_id"] == PROJECT
    assert len(doc["experiments"]) == 2


def test_failures_are_listed_in_the_report_rather_than_hidden():
    class Broken(FixtureTransport):
        def call(self, tool, args=None, timeout=30.0):
            if tool == "get_experiment_results":
                return err(500, "Internal Server Error", "boom")
            return super().call(tool, args, timeout)

    src = McpResultsSource(transport=Broken(REAL), project_id=PROJECT)
    snaps = [src.snapshot(s, now=NOW)[0] for s in src.discover_experiments(PROJECT)]
    text = rp.render(snaps, src.errors)
    assert "Failures" in text and "each one isolated" in text


# --------------------------------------------------------------------------- the live verdict path
# `guardian verdicts --live` (I5). The ladder is the same one the fixtures exercise; what is new is
# only that the evidence arrives from Flagsmith. These run offline on the recorded payloads.
def _live_evidence() -> dict[int, dict]:
    import json
    out = {}
    for eid in (661, 657):
        out[eid] = json.loads((REAL / f"i4_s3_evidence_{eid}.json").read_text(encoding="utf-8"))
    return out


def test_live_rows_reach_the_same_verdicts_as_evaluating_directly():
    """The source of the evidence must not change the verdict (rule 4)."""
    from guardian import stats, verdicts
    from guardian.policy import load

    policy = load(ROOT / "policy.yaml")
    evidence = _live_evidence()
    rows = verdicts.live_rows(evidence, policy)
    assert [r["id"] for r in rows] == ["live-657", "live-661"], "sorted by experiment id"
    assert all(r["source"] == "live" for r in rows)
    for r in rows:
        eid = int(r["id"].split("-")[1])
        assert r["verdict"] == stats.evaluate(evidence[eid], policy).verdict


def test_an_experiment_with_no_results_is_reported_not_dropped():
    """Silently skipping it would hide exactly the case a person needs to see."""
    from guardian import verdicts

    rows = verdicts.live_rows({410: {"experiment": {"id": 410, "status": "created"},
                                     "results": None, "exposures": None, "now": NOW}})
    assert len(rows) == 1
    assert rows[0]["verdict"] == "DATA_UNTRUSTED"
    assert "null_results" in rows[0]["reasons"]


def test_the_review_view_shows_the_numbers_a_person_has_to_approve():
    """`verdicts --live --detail` is the threshold-review artefact, so it must print the comparison.

    A reviewer cannot approve a ceiling they cannot see being applied, so the Wilson bounds and the
    ceiling appear next to the rate they are compared against.
    """
    from guardian import verdicts

    text = verdicts.live_detail(_live_evidence())
    assert "experiment 661: SEVERE_HARM" in text and "create_rollback_proposal" in text
    assert "ALERT" in text, "metric 381 is critical, so the harm finding alerts"
    assert "ceiling=0.600" in text and "wilson_arm=0.8013" in text and "BREACH" in text
    assert "primary metric: 643" in text, "the I5 map is resolved and shown"
    assert "severe_harm: arm Variant_1 looks worse" in text


def test_a_missing_inference_is_named_as_a_reason_and_no_number_is_invented():
    """The ladder's integrity gates stop before any row is built, which is the stronger behaviour.

    `explain` does carry an "inference not computed yet" branch, but it is defensive: on this path
    `missing_inference` blocks first and the verdict is DATA_UNTRUSTED with no rows at all. What a
    reader must never see is a plausible-looking lift for an arm Flagsmith computed nothing for.
    """
    from guardian import stats, verdicts
    from guardian.policy import load

    ev = {"experiment": {"id": 9, "status": "running",
                         "metrics": [{"metric": 1, "aggregation": "occurrence",
                                      "expected_direction": "increase"}]},
          "results": {"results": {"as_of": NOW, "payload": {"metrics": [
              {"metric_id": 1, "variants": {"control": {"n": 80, "sum": 40},
                                            "v": {"n": 80, "sum": 44}},
               "inference": {}}]}}},
          "exposures": None, "now": NOW}
    v = stats.evaluate(ev, load(ROOT / "policy.yaml"))
    lines = verdicts.explain("x", v)
    assert v.verdict == "DATA_UNTRUSTED" and "missing_inference" in v.codes()
    assert any("missing_inference" in l for l in lines), "the reason is shown, not swallowed"
    assert not any("lift=" in l or "chance=" in l for l in lines), \
        "never print a number Flagsmith did not compute"
