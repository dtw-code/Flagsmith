import pytest
import yaml
from pathlib import Path

from guardian import policy as pol

ROOT = Path(__file__).resolve().parent.parent.parent


def base():
    return yaml.safe_load((ROOT / "policy.yaml").read_text())


def test_loads_repo_policy():
    p = pol.load(ROOT / "policy.yaml")
    # project 56888 Development. Production (121708) is never listed; neither is the previous
    # account's 119158, which `guardian setup` replaced via policy.draft.yaml.
    assert p.allowed_environments == (121707,) and 121708 not in p.allowed_environments
    assert p.metric("9104").criticality == "critical" and p.metric("9104").abs_ceiling == 0.02
    assert p.metric("unknown").kind == "standard"
    assert p.primary_metric_map["9001"] == "9101"


def test_unknown_key_refused():
    d = base(); d["surprise"] = 1
    with pytest.raises(pol.PolicyError, match="unknown policy keys"):
        pol.from_dict(d)


def test_unknown_metric_key_refused():
    d = base(); d["metrics"]["9104"]["colour"] = "red"
    with pytest.raises(pol.PolicyError, match="unknown keys"):
        pol.from_dict(d)


@pytest.mark.parametrize("key,val", [
    ("winner_min_win_probability", 1.5), ("harm_max_win_probability", -0.1), ("winner_rule", "maybe"),
    ("win_probability_semantics", "other"), ("min_identities_per_variation", "fifty"),
    ("allow_unknown_srm", "yes"), ("confirmation_cycles", 0), ("min_runtime_hours", -1),
    ("allowed_environments", ["119158"]), ("policy_version", 1), ("min_conversions_occurrence", True),
])
def test_bad_values_refused(key, val):
    d = base(); d[key] = val
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)


def test_bad_ceiling_and_kind_refused():
    d = base(); d["metrics"]["9104"]["abs_ceiling"] = 2
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)
    d = base(); d["metrics"]["9104"]["kind"] = "ratio"
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)


def test_live_mode_needs_environments():
    d = base(); d["allowed_environments"] = []
    p = pol.from_dict(d)
    p.validate_for_mode("dry_run")
    with pytest.raises(pol.PolicyError):
        p.validate_for_mode("live")


def test_hash_is_stable_and_sensitive():
    a, b = pol.load(ROOT / "policy.yaml"), pol.load(ROOT / "policy.yaml")
    assert a.policy_hash() == b.policy_hash()
    d = base(); d["winner_min_win_probability"] = 0.975
    assert pol.from_dict(d).policy_hash() != a.policy_hash()


# ---------------------------------------------------------------- mean family (K)
def test_the_library_default_judges_occurrence_only():
    """A fresh install judges the one family ever verified against a real payload, and computes no
    inference of its own. THIS repo's policy.yaml has since approved `mean` (see the next test), so
    the invariant has to be asserted on the dataclass default rather than on the loaded file."""
    assert pol.Policy().supported_aggregations == ("occurrence",)
    assert pol.Policy().allow_computed_inference is False


def test_the_approved_policy_enables_mean_for_metric_1613():
    """Approved 2026-11-28 after experiment 1542 was judged live (D-N-08).

    Pinned here because it is a threshold decision: `mean` in this list is what lets experiment 1542
    reach a verdict at all, and it should not come or go without someone changing this test too.
    """
    p = pol.load(ROOT / "policy.yaml")
    assert p.supported_aggregations == ("occurrence", "mean")
    assert p.metric("1613") == pol.MetricPolicy(kind="standard", criticality="standard")
    assert p.primary_metric_map["1542"] == "1613"
    # Still off: Flagsmith reports an inference for 1613, so nothing needs the computed path.
    assert p.allow_computed_inference is False


def test_supported_aggregations_accepts_the_four_flagsmith_declares():
    d = base(); d["supported_aggregations"] = list(pol.AGGREGATIONS)
    assert pol.from_dict(d).supported_aggregations == pol.AGGREGATIONS


@pytest.mark.parametrize("val", [["median"], ["occurrence", "p95"], "mean", [1], []])
def test_supported_aggregations_refuses_anything_else(val):
    """An aggregation we have never seen a payload for cannot be approved by typing its name."""
    d = base(); d["supported_aggregations"] = val
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)


def test_an_absolute_ceiling_may_exceed_one():
    d = base(); d["metrics"]["9104"].update(abs_ceiling=250, ceiling_unit="absolute")
    assert pol.from_dict(d).metric("9104").abs_ceiling == 250


def test_a_rate_ceiling_still_has_to_be_a_rate():
    """The (0,1) check is what catches `60` typed for `0.60`, so `absolute` must be deliberate."""
    d = base(); d["metrics"]["9104"]["abs_ceiling"] = 250
    with pytest.raises(pol.PolicyError, match="ceiling_unit: rate"):
        pol.from_dict(d)


@pytest.mark.parametrize("key,val", [
    ("ceiling_unit", "millis"), ("abs_ceiling", 0),
])
def test_bad_absolute_ceiling_refused(key, val):
    d = base(); d["metrics"]["9104"].update(ceiling_unit="absolute", abs_ceiling=250)
    d["metrics"]["9104"][key] = val
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)


@pytest.mark.parametrize("key,val", [
    ("min_sum_mean", -1), ("mean_z", -0.1), ("zero_baseline_tolerance", -1e-9),
    ("allow_computed_inference", "yes"), ("min_sum_mean", "lots"),
])
def test_bad_mean_family_values_refused(key, val):
    d = base(); d[key] = val
    with pytest.raises(pol.PolicyError):
        pol.from_dict(d)


# ------------------------------------------- production_environments: the last-resort write guard
def test_production_environments_is_read_as_ids(tmp_path):
    d = base()
    d["production_environments"] = [121708]
    assert pol.from_dict(d).production_environments == (121708,)


def test_the_repo_policy_declares_this_project_s_production():
    """The module constant is the PREVIOUS account's id, so without this the guard checks nothing."""
    p = pol.load(ROOT / "policy.yaml")
    assert p.production_environments == (121708,)
    assert not set(p.production_environments) & set(p.allowed_environments)


def test_an_environment_cannot_be_production_and_allowed_at_once(tmp_path):
    """Checked in every mode, not only live: the clash is a mistake whatever is running."""
    d = base()
    d["allowed_environments"] = [121707, 121708]
    d["production_environments"] = [121708]
    with pytest.raises(pol.PolicyError, match="production AND allowed"):
        pol.from_dict(d).validate_for_mode("live")


def test_production_environments_refuses_a_non_integer(tmp_path):
    d = base()
    d["production_environments"] = ["121708"]
    with pytest.raises(pol.PolicyError, match="production_environments"):
        pol.from_dict(d)


def test_the_clash_is_refused_in_dry_run_too(tmp_path):
    d = base()
    d["allowed_environments"] = [121708]
    d["production_environments"] = [121708]
    with pytest.raises(pol.PolicyError, match="production AND allowed"):
        pol.from_dict(d).validate_for_mode("dry_run")
