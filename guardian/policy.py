"""Policy loader (policy_version 2 plus Phase 2b slice keys).

The loader refuses unknown keys, wrong types and out-of-range values. All thresholds live here
(defaults) or in policy.yaml; stats.py contains no threshold literals.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

POLICY_VERSION = 2


class PolicyError(ValueError):
    pass


# Every aggregation Flagsmith's own create_metric schema declares (recorded in
# fixtures/replay_661/tools_list.json), and the family each one belongs to.
AGGREGATIONS = ("count", "sum", "mean", "occurrence")


@dataclass(frozen=True)
class MetricPolicy:
    kind: str = "standard"            # failure_rate | standard
    criticality: str = "standard"     # critical | standard
    abs_ceiling: float | None = None
    # What `abs_ceiling` is measured in. `rate` keeps the (0, 1) check, which is what catches a
    # ceiling typed as 60 when 0.60 was meant. `absolute` is for a ceiling in the metric's own units
    # (250 ms, 3 retries) and only makes sense on a mean-family metric.
    ceiling_unit: str = "rate"        # rate | absolute


@dataclass(frozen=True)
class Policy:
    policy_version: int = POLICY_VERSION
    # integrity gates
    min_identities_per_variation: int = 50
    min_conversions_occurrence: int = 5
    max_results_age_minutes: float = 30
    max_excluded_identity_share: float = 0.02
    excluded_growth_tolerance: float = 0.005
    min_runtime_hours: float = 0
    g5_tolerance: float = 1e-6
    wilson_z: float = 1.96
    # Which metric families the engine will judge at all. The default is the one family that has ever
    # been verified against a real payload, so adding mean support changes no verdict until a person
    # widens this list (D-N-03).
    supported_aggregations: tuple[str, ...] = ("occurrence",)
    # mean family: volume floor, interval width, and how close to zero a control mean may be before a
    # relative lift stops meaning anything.
    min_sum_mean: float = 0
    # The EXACT two-sided 95% normal quantile, not 1.96. Solved out of live experiment 1542: every
    # interval Flagsmith reported for its mean metric implies z = 1.959963985 to nine places, and
    # with it our computed interval matches theirs to floating point instead of ~1e-6 (D-N-07).
    mean_z: float = 1.959963985
    zero_baseline_tolerance: float = 1e-9
    # Whether the engine may supply its own inference for a mean-family metric when Flagsmith sends
    # none. Off by default: a computed number must be asked for, never assumed.
    allow_computed_inference: bool = False
    # sample ratio mismatch (slice finding 6)
    srm_p_threshold: float = 0.001
    srm_min_identities: int = 100
    allow_unknown_srm: bool = True
    # winner
    winner_min_win_probability: float = 0.95
    winner_rule: str = "both"         # both | win_probability_only
    allow_borderline_proposal: bool = False
    # harm
    harm_max_win_probability: float = 0.05
    severe_requires_ci_below_zero: bool = True
    severe_min_relative_worsening: float = 0.25
    guardrail_warn_win_probability_max: float = 0.20
    metrics: dict[str, MetricPolicy] = field(default_factory=dict)
    primary_metric_map: dict[str, str] = field(default_factory=dict)
    win_probability_semantics: str = "good_direction"   # S3 SETTLED at I4 by live exp 661; see policy.yaml
    # confirmation and autonomy
    confirmation_cycles: int = 1
    poll_interval_seconds: int = 300
    auto_rollback_severe: bool = False
    approval_ttl_minutes: int = 60
    revalidate_before_apply: bool = True
    allowed_environments: tuple[int, ...] = ()
    # The ids live writes refuse outright, whatever else says they may proceed. `adapters/live.py`
    # had only the module constant PRODUCTION_ENV_ID, which is one id from one Flagsmith account; a
    # different project's Production is a different number, so that last-resort tripwire silently
    # stopped covering anything the moment the install moved. The constant is still honoured, so a
    # policy that says nothing is no weaker than before.
    production_environments: tuple[int, ...] = ()
    prod_name_markers: tuple[str, ...] = ("prod",)
    probe_identities: int = 20
    kill_switch_file: str = ".guardian_stop"
    results_source: str = "fixtures"  # fixtures | mcp
    # Ask Flagsmith to recompute an experiment's results before each monitor cycle reads them. On a
    # real environment results carry an `as_of` from the last recompute only, so without this every
    # verdict is DATA_UNTRUSTED on `stale_results` and no alert is ever raised (`D-I5-04`, `D-I8-09`).
    # It changes nothing that is served and needs no approval; false is the way back to the old
    # behaviour, where a person ran `guardian refresh` by hand.
    refresh_before_cycle: bool = True

    def metric(self, metric_id: Any) -> MetricPolicy:
        return self.metrics.get(str(metric_id), MetricPolicy())

    def as_dict(self) -> dict:
        d = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name == "metrics":
                v = {k: vars(m) for k, m in sorted(v.items())}
            elif isinstance(v, tuple):
                v = list(v)
            d[f.name] = v
        return d

    def policy_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.as_dict(), sort_keys=True, default=str).encode()).hexdigest()

    def validate_for_mode(self, mode: str) -> None:
        if mode == "live" and not self.allowed_environments:
            raise PolicyError("allowed_environments must be non-empty in live mode")
        both = sorted(set(self.allowed_environments) & set(self.production_environments))
        if both:
            raise PolicyError(f"environment(s) {both} are listed as production AND allowed: "
                              "a live write there is exactly what production_environments exists to stop")


_ENUMS = {
    "winner_rule": {"both", "win_probability_only"},
    "win_probability_semantics": {"good_direction", "metric_higher"},
    "results_source": {"fixtures", "mcp"},
}
_PROBS = {
    "max_excluded_identity_share", "srm_p_threshold", "winner_min_win_probability",
    "harm_max_win_probability", "guardrail_warn_win_probability_max",
}
_NONNEG = {
    "min_identities_per_variation", "min_conversions_occurrence", "max_results_age_minutes",
    "min_runtime_hours", "excluded_growth_tolerance", "g5_tolerance", "wilson_z",
    "srm_min_identities", "severe_min_relative_worsening", "poll_interval_seconds",
    "approval_ttl_minutes", "probe_identities", "min_sum_mean", "mean_z", "zero_baseline_tolerance",
}
_METRIC_ENUMS = {"kind": {"failure_rate", "standard"}, "criticality": {"critical", "standard"},
                 "ceiling_unit": {"rate", "absolute"}}


def _num(name: str, v: Any, integer: bool) -> Any:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise PolicyError(f"{name}: expected a number, got {v!r}")
    if integer and (isinstance(v, float) and not v.is_integer()):
        raise PolicyError(f"{name}: expected an integer, got {v!r}")
    return int(v) if integer else v


def _metrics(raw: Any) -> dict[str, MetricPolicy]:
    if not isinstance(raw, dict):
        raise PolicyError("metrics: expected a mapping")
    out = {}
    for mid, spec in raw.items():
        if not isinstance(spec, dict):
            raise PolicyError(f"metrics.{mid}: expected a mapping")
        unknown = set(spec) - {"kind", "criticality", "abs_ceiling", "ceiling_unit"}
        if unknown:
            raise PolicyError(f"metrics.{mid}: unknown keys {sorted(unknown)}")
        for k, allowed in _METRIC_ENUMS.items():
            if k in spec and spec[k] not in allowed:
                raise PolicyError(f"metrics.{mid}.{k}: {spec[k]!r} not in {sorted(allowed)}")
        unit = spec.get("ceiling_unit", "rate")
        ceil = spec.get("abs_ceiling")
        if ceil is not None:
            ceil = float(_num(f"metrics.{mid}.abs_ceiling", ceil, False))
            if unit == "rate" and not 0 < ceil < 1:
                raise PolicyError(f"metrics.{mid}.abs_ceiling must be in (0,1) for ceiling_unit: rate")
            if unit == "absolute" and ceil <= 0:
                raise PolicyError(f"metrics.{mid}.abs_ceiling must be > 0 for ceiling_unit: absolute")
        out[str(mid)] = MetricPolicy(spec.get("kind", "standard"), spec.get("criticality", "standard"), ceil, unit)
    return out


def from_dict(raw: dict) -> Policy:
    if not isinstance(raw, dict):
        raise PolicyError("policy must be a mapping")
    known = {f.name: f for f in fields(Policy)}
    unknown = set(raw) - set(known)
    if unknown:
        raise PolicyError(f"unknown policy keys: {sorted(unknown)}")
    if raw.get("policy_version") != POLICY_VERSION:
        raise PolicyError(f"policy_version must be {POLICY_VERSION}")
    kw: dict[str, Any] = {}
    for name, v in raw.items():
        t = known[name].type
        if name == "metrics":
            kw[name] = _metrics(v)
        elif name == "primary_metric_map":
            if not isinstance(v, dict):
                raise PolicyError("primary_metric_map: expected a mapping")
            kw[name] = {str(k): str(x) for k, x in v.items()}
        elif name in ("allowed_environments", "production_environments"):
            if not isinstance(v, list) or any(isinstance(i, bool) or not isinstance(i, int) for i in v):
                raise PolicyError(f"{name}: expected a list of integer ids")
            kw[name] = tuple(v)
        elif name == "supported_aggregations":
            if not isinstance(v, list) or any(not isinstance(i, str) for i in v):
                raise PolicyError("supported_aggregations: expected a list of strings")
            bad = [i for i in v if i not in AGGREGATIONS]
            if bad:
                raise PolicyError(f"supported_aggregations: {bad} not in {list(AGGREGATIONS)}")
            if not v:
                raise PolicyError("supported_aggregations must name at least one aggregation")
            kw[name] = tuple(v)
        elif name == "prod_name_markers":
            if not isinstance(v, list) or any(not isinstance(i, str) for i in v):
                raise PolicyError("prod_name_markers: expected a list of strings")
            kw[name] = tuple(v)
        elif t == "bool":
            if not isinstance(v, bool):
                raise PolicyError(f"{name}: expected true/false, got {v!r}")
            kw[name] = v
        elif t == "str":
            if not isinstance(v, str):
                raise PolicyError(f"{name}: expected a string, got {v!r}")
            kw[name] = v
        elif t in ("int", "float"):
            kw[name] = _num(name, v, t == "int")
        else:  # pragma: no cover - guards against a new field without a rule
            raise PolicyError(f"{name}: no validation rule")
        if name in _ENUMS and kw[name] not in _ENUMS[name]:
            raise PolicyError(f"{name}: {kw[name]!r} not in {sorted(_ENUMS[name])}")
        if name in _PROBS and not 0 <= kw[name] <= 1:
            raise PolicyError(f"{name}: must be within [0, 1]")
        if name in _NONNEG and kw[name] < 0:
            raise PolicyError(f"{name}: must be >= 0")
    if kw.get("confirmation_cycles", 1) < 1:
        raise PolicyError("confirmation_cycles must be >= 1")
    return Policy(**kw)


def load(path: str | Path = "policy.yaml") -> Policy:
    p = Path(path)
    return from_dict(yaml.safe_load(p.read_text(encoding="utf-8")))
