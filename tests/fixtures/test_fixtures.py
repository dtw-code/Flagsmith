"""Dummy fixtures reach their intended verdicts; they share their shape with the real recorded payloads.

E1..E14 are the demo world, M15..M19 the mean family. Both go through the same ladder."""
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.conftest import ROOT, load_generator
from guardian import policy as pol, stats, verdicts

gen = load_generator()
POLICY = pol.load(ROOT / "policy.yaml")
FILES = verdicts.dummy_files()
DEMO = [p for p in FILES if p.stem.startswith("E")]
DYNAMIC = {"variants", "inference", "new_identities", "converted_identities"}   # keys are arm names


def shape(x, key=None):
    if isinstance(x, dict):
        if key in DYNAMIC:
            return {"*": shape(next(iter(x.values())))} if x else {"*": None}
        return {k: shape(v, k) for k, v in sorted(x.items())}
    if isinstance(x, list):
        return [shape(x[0])] if x else []
    return "num" if x is None or isinstance(x, (int, float)) and not isinstance(x, bool) else type(x).__name__


def real(name):
    return json.loads((ROOT / "fixtures" / "real" / name).read_text(encoding="utf-8"))["structured_content"]


def test_there_are_14_demo_scenarios_and_5_mean_ones():
    """The demo world is fixed at 14: `sources/fixture.py` serves it, so growing it would move the
    monitor tests, the soak and S1..S14. The mean scenarios are counted apart for that reason."""
    assert len(DEMO) == 14 and len(FILES) == 19


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_scenario_reaches_intended_verdict(path):
    prior = 0
    pol_ = verdicts.fixture_policy(path, POLICY)      # the fixture declares the policy it needs
    for sid, i, ev, exp in verdicts.dummy_steps(path):
        v = stats.evaluate(ev, pol_, prior_consecutive=prior)
        assert v.verdict == exp["verdict"], (sid, i, v.verdict, v.codes())
        for k in ("candidates", "priority", "alert", "safe_state"):
            if k in exp:
                assert getattr(v, k) == exp[k], (sid, k)
        for code in exp.get("codes", []):
            assert code in v.codes(), (sid, code)
        prior = prior + 1 if v.winner_seen else 0


def test_e14_timeline_with_single_cycle_policy_is_winner_twice():
    path = next(p for p in FILES if p.stem == "E14")
    got = [stats.evaluate(ev, POLICY).verdict for _, _, ev, _ in verdicts.dummy_steps(path)]
    assert got == ["WINNER", "WINNER", "INCONCLUSIVE"]


def test_timeline_as_of_increases():
    doc = json.loads(next(p for p in FILES if p.stem == "E14").read_text())
    ts = [s["results"]["results"]["as_of"] for s in doc["steps"]]
    assert ts == sorted(ts) and len(set(ts)) == 3


def test_fake_and_real_share_key_sets():
    doc = json.loads(next(p for p in FILES if p.stem == "E01").read_text())
    st = doc["steps"][0]
    assert shape(doc["get_experiment"]) == shape(real("call_get_experiment_438.json"))
    assert shape(st["results"]) == shape(real("call_get_experiment_results_438.json"))
    assert shape(st["exposures"]) == shape(real("call_get_experiment_exposures_438.json"))


def test_not_computed_fixture_matches_real_410():
    doc = json.loads(next(p for p in FILES if p.stem == "E10").read_text())
    st = doc["steps"][0]
    assert st["results"] == real("call_get_experiment_results_410.json")
    assert st["exposures"] == real("call_get_experiment_exposures_410.json")
    assert doc["get_experiment"]["status"] == real("call_get_experiment_410.json")["status"] == "created"


def test_generator_is_deterministic_and_matches_disk():
    built = gen.build()
    for key, doc in built.items():
        on_disk = json.loads((ROOT / "fixtures" / "dummy" / f"{key}.json").read_text())
        assert json.loads(json.dumps(doc)) == on_disk, key


def test_fixtures_cannot_contradict_their_counts():
    for path in FILES:
        doc = json.loads(path.read_text())
        for st in doc["steps"]:
            res = st["results"]["results"]
            if not res:
                continue
            aggs = {x["aggregation"] for x in doc["get_experiment"]["metrics"]}
            for m in res["payload"]["metrics"]:
                c = m["variants"]["control"]
                for arm, v in m["variants"].items():
                    if aggs == {"occurrence"}:
                        # An occurrence value is a 0/1 indicator, so squaring it changes nothing.
                        # That identity is what makes the equality a real check here - and what makes
                        # it meaningless for a mean metric, whose spread lives in `sum_squares`.
                        assert v["sum_squares"] == v["sum"], (path.stem, arm)
                    else:
                        back = (v["sum_squares"] - v["sum"] ** 2 / v["n"]) / (v["n"] - 1)
                        assert back >= 0, (path.stem, arm, "sum_squares contradicts sum")
                for arm, i in m["inference"].items():
                    v = m["variants"][arm]
                    expected = (v["sum"] / v["n"]) / (c["sum"] / c["n"]) - 1
                    if path.stem == "E12":      # deliberately contradictory chance_to_win only; lift still matches counts
                        pass
                    assert abs(i["lift"] - expected) < 1e-12, (path.stem, arm)


def test_real_fixtures_run_through_evaluate():
    rows = {r["id"]: r for r in verdicts.table(POLICY)}
    assert rows["real-438"]["verdict"] == "INCONCLUSIVE"      # Flagsmith shows 0.77 chance to win: nothing to act on
    assert rows["real-410"]["verdict"] == "DATA_UNTRUSTED"
    assert "null_results" in rows["real-410"]["reasons"]


def test_all_dummy_experiments_use_development_only():
    """Against the FIXTURE world's environments, not `policy.allowed_environments`.

    That key names a live environment and moves with the operator's Flagsmith account; the dummy
    files do not. Comparing them asserted something about the live project while claiming to check
    the fixtures, and broke the moment the account changed. `monitored_environments` applies the
    same production-name exclusion, so "Development only" is still what is being tested.
    """
    from guardian.sources import FixtureResultsSource
    from tests.helpers import PROD_ID
    dev = FixtureResultsSource().monitored_environments(POLICY)
    assert dev and PROD_ID not in dev, "the fixture world must still exclude Production"
    for path in FILES:
        assert json.loads(path.read_text())["environment_id"] in dev


def test_the_fixture_world_does_not_follow_the_live_allow_list():
    """Changing which Flagsmith project this install points at must not empty the fixture world.

    It did: `policy.allowed_environments` moved to the new account's id and every dummy experiment
    was filtered out of discovery, taking the scenarios, the demo and ~150 tests with it.
    """
    from dataclasses import replace
    from guardian.sources import FixtureResultsSource
    src = FixtureResultsSource()
    somewhere_else = replace(POLICY, allowed_environments=(999999,))
    assert src.monitored_environments(somewhere_else) == src.monitored_environments(POLICY)


def test_the_fixture_world_still_excludes_a_production_environment():
    """`monitored_environments` is not 'allow everything': it applies `prod_name_markers`."""
    from dataclasses import replace
    from guardian.sources import FixtureResultsSource
    from tests.helpers import PROD_ID
    src = FixtureResultsSource()
    assert PROD_ID not in src.monitored_environments(POLICY)
    wide = replace(POLICY, prod_name_markers=())                 # nothing marked production
    assert PROD_ID in src.monitored_environments(wide), "the markers are what excludes it, not a hard-coded id"
