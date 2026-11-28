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
