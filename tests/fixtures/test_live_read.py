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
