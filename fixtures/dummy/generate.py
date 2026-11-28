"""Deterministic generator for the dummy experiments (slice section 6).

Two sets, deliberately named apart:
  E1..E14   the DEMO WORLD. `guardian.sources.fixture` globs `E*.json` and serves each one as a live
            experiment, so this set is what the monitor, the soak and scenarios S1..S14 run over.
            Adding to it changes those stories, so it is fixed.
  M15..M19  the MEAN FAMILY's ladder scenarios. Evaluated by `verdicts` and the fixture tests, and
            NOT part of the demo world - every one of them needs a `policy_overrides` the approved
            policy.yaml does not grant, so as live experiments they would only ever read
            DATA_UNTRUSTED and clutter the demo for nothing (D-N-05).

Output shapes mirror the real B0 payloads in fixtures/real (same key sets; a contract test checks this).

How lift, interval and chance are derived (recorded in DECISIONS.md): the real payload for experiment 438
shows a symmetric interval around a relative lift and chance_to_win ~= Phi(lift / se_lift). So
    r = rate_arm / rate_control            lift = r - 1
    se_log = sqrt((1-rc)/sum_c + (1-ra)/sum_a)        se_lift = r * se_log
    interval = lift +/- 1.96 * se_lift     P(arm higher) = Phi(lift / se_lift)
chance_to_win is reported in the metric's good direction (policy win_probability_semantics: good_direction):
for a "decrease" metric it is P(arm lower) = 1 - P(arm higher).
The generator asserts lift == r - 1 and sum_squares == sum (occurrence metrics), so no fixture can
contradict its own counts. Run:  python fixtures/dummy/generate.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

OUT = Path(__file__).resolve().parent
ENV_ID, ENV_KEY = 119158, "fs_test_FAKE_0000"   # Development (public client key, recorded in fixtures/real)
AS_OF = "2026-11-25T12:00:00.000000Z"
Z95 = 1.96
SCHEMA_Z = 1.96
# The MEAN path uses the exact two-sided 95% quantile, because that is the one Flagsmith was measured
# to use on live experiment 1542 (D-N-07/08) and these fixtures imitate Flagsmith. The occurrence path
# keeps 1.96: no real occurrence payload has been solved for its z, and E3's intervals are tuned to
# clear zero under 1.96, so changing it there would move fixtures for a fact we do not have.
Z95_MEAN = 1.959963985

# metric name -> (id, expected_direction)
METRICS = {
    "purchase": (9101, "increase"), "click_through": (9102, "increase"), "signup_complete": (9103, "increase"),
    "payment_failure": (9104, "decrease"), "ticket_rate": (9105, "decrease"), "checkout_error": (9106, "decrease"),
    "login_failure": (9107, "decrease"), "refund_rate": (9108, "not_increase"), "revenue_signal": (9109, "increase"),
    "weird_metric": (9110, "sideways"), "profile_metric": (9111, "increase"), "nav_metric": (9112, "increase"),
    # mean family (aggregation `mean`/`sum`/`count`): a per-identity quantity, not a rate
    "latency_ms": (9113, "decrease"), "revenue_per_user": (9114, "increase"), "retries": (9115, "not_increase"),
}


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def derive(control: tuple[int, int], arm: tuple[int, int], sign: int) -> dict:
    (nc, sc), (na, sa) = control, arm
    rc, ra = sc / nc, sa / na
    r = ra / rc
    lift = r - 1
    se_lift = r * math.sqrt((1 - rc) / sc + (1 - ra) / sa)
    p_higher = phi(lift / se_lift)
    return {"lift": lift, "ci_low": lift - Z95 * se_lift, "ci_high": lift + Z95 * se_lift,
            "chance_to_win": p_higher if sign > 0 else 1 - p_higher}


def check_consistency(control, arm, inf):
    (nc, sc), (na, sa) = control, arm
    assert abs(inf["lift"] - ((sa / na) / (sc / nc) - 1)) < 1e-12, "lift contradicts counts"


# ---------------------------------------------------------------- mean family
def moments(n: int, mean: float, sd: float) -> tuple[float, float]:
    """(sum, sum_squares) for n identities with this mean and sample standard deviation.

    Inverts s^2 = (sum(x^2) - (sum x)^2 / n) / (n - 1), which is what `guardian.aggregates` reads
    back. Generating from mean and sd rather than from raw moments keeps the fixtures legible: a
    latency metric is written as "250 ms, sd 60", not as a pair of seven-digit sums.
    """
    total = n * mean
    return total, sd * sd * (n - 1) + n * mean * mean


def derive_mean(control: tuple[int, float, float], arm: tuple[int, float, float], sign: int) -> dict:
    """The inference a mean metric would carry, in the same log-ratio form as the occurrence one.

    Deliberately the same arithmetic as `guardian.aggregates.inference`: a fixture whose expected
    verdict came from a different formula than the engine's would test nothing. The engine is the
    thing under test, so these two must agree by construction and a unit test pins them together.
    """
    (nc, mc, sdc), (na, ma, sda) = control, arm
    se_c, se_a = sdc / math.sqrt(nc), sda / math.sqrt(na)
    r = ma / mc
    lift = r - 1
    se_lift = r * math.sqrt((se_c / mc) ** 2 + (se_a / ma) ** 2)
    p_higher = phi(lift / se_lift)
    return {"lift": lift, "ci_low": lift - Z95_MEAN * se_lift, "ci_high": lift + Z95_MEAN * se_lift,
            "chance_to_win": p_higher if sign > 0 else 1 - p_higher}


def metric_block_mean(mid: int, control: tuple[int, float, float], arms: dict[str, tuple[int, float, float]], *,
                      sign: int = 1, override: dict | None = None, no_inference: bool = False) -> tuple[dict, dict]:
    """A mean-family metric block. Arms are (n, mean, sd) - `sum_squares` carries the spread.

    `no_inference=True` leaves the `inference` block empty, which is the case the engine may compute
    for itself: whether Flagsmith populates inference for a mean metric is UNVERIFIED, so both the
    "it does" and "it does not" worlds need a fixture.
    """
    variants, inference = {}, {}
    for name, spec in [("control", control), *arms.items()]:
        n, mean, sd = spec
        total, sq = moments(n, mean, sd)
        variants[name] = {"n": n, "sum": float(total), "sum_squares": float(sq)}
        back = (sq - total * total / n) / (n - 1)
        assert abs(math.sqrt(max(back, 0.0)) - sd) < 1e-9, "moments contradict the requested sd"
        assert abs(total / n - mean) < 1e-12, "moments contradict the requested mean"
    for name, spec in arms.items():
        if no_inference:
            continue
        inf = derive_mean(control, spec, sign)
        if override and name in override:
            inf = {**inf, **override[name]}
        inference[name] = inf
    pts = {a: v["n"] for a, v in variants.items()}
    return {"variants": variants, "inference": inference, "metric_id": mid,
            "conversions_timeseries": {"points": [{"bucket": "2026-11-25T12:00:00+00:00",
                                                    "converted_identities": {a: int(v["sum"]) for a, v in variants.items()}}],
                                       "granularity": "hour"}}, pts


def metric_block(mid: int, control: tuple[int, int], arms: dict[str, tuple[int, int]], *, sign: int = 1,
                 override: dict | None = None, no_inference: bool = False) -> dict:
    variants = {"control": {"n": control[0], "sum": float(control[1]), "sum_squares": float(control[1])}}
    inference = {}
    for name, (n, s) in arms.items():
        variants[name] = {"n": n, "sum": float(s), "sum_squares": float(s)}
        assert variants[name]["sum_squares"] == variants[name]["sum"]
        if no_inference:
            continue
        inf = derive(control, (n, s), sign)
        check_consistency(control, (n, s), inf)
        if override and name in override:
            inf = {**inf, **override[name]}
        inference[name] = inf
    pts = {a: v["n"] for a, v in variants.items()}
    return {"variants": variants, "inference": inference, "metric_id": mid,
            "conversions_timeseries": {"points": [{"bucket": "2026-11-25T12:00:00+00:00",
                                                    "converted_identities": {a: int(v["sum"]) for a, v in variants.items()}}],
                                       "granularity": "hour"}}, pts


def results_obj(blocks: list[dict], arms_n: dict, as_of: str = AS_OF, srm_p=None) -> dict:
    return {"results": {"as_of": as_of, "last_error_at": None, "refresh_requested_at": as_of,
                        "payload": {"metrics": blocks, "srm_p_value": srm_p,
                                    "exposures_timeseries": {"points": [{"bucket": "2026-11-25T12:00:00+00:00",
                                                                         "new_identities": arms_n}], "granularity": "hour"}},
                        "is_final": False}}


def exposures_obj(arms_n: dict, as_of: str = AS_OF, excluded: int = 0) -> dict:
    return {"exposures": {"as_of": as_of, "last_error_at": None, "refresh_requested_at": as_of,
                          "payload": {"timeseries": {"points": [{"bucket": "2026-11-25T12:00:00+00:00",
                                                                 "new_identities": arms_n}], "granularity": "hour"},
                                      "excluded_identities": excluded}, "is_final": False}}


def experiment_obj(exp_id: int, name: str, feature: str, metrics: list[str], arms: list[str], *, status="running",
                   aggregation="occurrence", direction_override: dict | None = None) -> dict:
    fid = 400000 + exp_id
    opts = [{"id": 50000 + exp_id * 10 + i, "uuid": f"00000000-0000-4000-8000-{exp_id:06d}{i:06d}", "type": "unicode",
             "integer_value": None, "string_value": f"{a}_value", "boolean_value": None,
             "default_percentage_allocation": 0.0, "key": a} for i, a in enumerate(arms)]
    ms = []
    for i, m in enumerate(metrics):
        mid, d = METRICS[m]
        d = (direction_override or {}).get(m, d)
        ms.append({"id": 60000 + exp_id * 10 + i, "metric": mid, "metric_name": m, "aggregation": aggregation,
                   "direction": "down" if d in ("decrease", "not_increase") else "up", "expected_direction": d,
                   "created_at": "2026-11-20T09:00:00.000000Z"})
    running = status != "created"
    return {"id": exp_id, "feature": {"id": fid, "name": feature, "type": "MULTIVARIATE", "initial_value": None,
                                      "multivariate_options": opts},
            "name": f"{feature}_exp", "hypothesis": f"dummy scenario for {feature}", "status": status, "metrics": ms,
            "experiment_rollout": {"enabled": True, "rollout_percentage": 100.0,
                                   "feature_state_value": {"type": "string", "value": "control_value"},
                                   "multivariate_feature_state_values": [
                                       {"multivariate_feature_option": o["id"], "percentage_allocation": 50.0} for o in opts],
                                   "audience": {"match": "any", "segments": []}},
            "created_at": "2026-11-20T09:00:00.000000Z", "updated_at": "2026-11-20T09:05:00.000000Z",
            "started_at": "2026-11-20T09:05:00.000000Z" if running else None, "ended_at": None,
            "rollout_decision": None, "rollout_variant": None}


def step(blocks_pts, *, srm_p=None, excluded=0, as_of=AS_OF, expected=None, note=""):
    blocks = [b for b, _ in blocks_pts]
    arms_n = blocks_pts[0][1]
    return {"results": results_obj(blocks, arms_n, as_of, srm_p), "exposures": exposures_obj(arms_n, as_of, excluded),
            "expected": expected or {}, "note": note}


def scenario(sid, exp, steps, desc, policy_overrides: dict | None = None):
    """`policy_overrides` is applied to policy.yaml by `verdicts.fixture_policy` before evaluating.

    It is how a scenario says which policy it needs to mean anything - the mean-family ones need
    `supported_aggregations` widened, which the repo's approved policy deliberately does not do.
    """
    doc = {"scenario": sid, "description": desc, "environment_id": ENV_ID, "environment_api_key": ENV_KEY,
           "get_experiment": exp, "steps": steps}
    if policy_overrides:
        doc["policy_overrides"] = policy_overrides
    return doc


def build() -> dict[str, dict]:
    S: dict[str, dict] = {}
    m = METRICS
    # E1 higher is better, clear winner
    e = experiment_obj(9001, "", "checkout_cta", ["purchase"], ["buy_now"])
    S["E01"] = scenario("E1", e, [step([metric_block(m["purchase"][0], (10000, 420), {"buy_now": (10000, 500)})],
                         srm_p=0.62, expected={"verdict": "WINNER", "candidates": ["buy_now"]})], "higher-better winner")
    # E2 inconclusive
    e = experiment_obj(9002, "", "search_ranking", ["click_through"], ["v2"])
    S["E02"] = scenario("E2", e, [step([metric_block(m["click_through"][0], (5000, 200), {"v2": (5000, 214)})],
                         srm_p=0.5, expected={"verdict": "INCONCLUSIVE"})], "small uncertain lift")
    # E3 two winners (counts tuned so both intervals clear zero under the derived interval)
    e = experiment_obj(9003, "", "onboarding_flow", ["signup_complete"], ["B", "C"])
    S["E03"] = scenario("E3", e, [step([metric_block(m["signup_complete"][0], (4000, 320), {"B": (4000, 380), "C": (4000, 378)})],
                         srm_p=0.7, expected={"verdict": "WINNER", "candidates": ["B", "C"]})], "two candidates, person chooses")
    # E4 critical failure rate, very bad variant
    e = experiment_obj(9004, "", "payment_retry", ["payment_failure"], ["retry_b"])
    S["E04"] = scenario("E4", e, [step([metric_block(m["payment_failure"][0], (800, 10), {"retry_b": (800, 38)}, sign=-1)],
                         srm_p=0.8, expected={"verdict": "SEVERE_HARM", "priority": "HIGH", "alert": True, "safe_state": "control"})],
                        "critical lower-is-better, very bad variant")
    # E5 non-critical lower-is-better harm
    e = experiment_obj(9005, "", "support_widget", ["ticket_rate"], ["v2"])
    S["E05"] = scenario("E5", e, [step([metric_block(m["ticket_rate"][0], (800, 24), {"v2": (800, 42)}, sign=-1)],
                         srm_p=0.8, expected={"verdict": "HARMFUL_VARIANT", "priority": "NORMAL", "alert": False})],
                        "non-critical lower-is-better harm")
    # E6 lower-is-better winner
    e = experiment_obj(9006, "", "checkout_errors", ["checkout_error"], ["fix_v1"])
    S["E06"] = scenario("E6", e, [step([metric_block(m["checkout_error"][0], (3000, 90), {"fix_v1": (3000, 60)}, sign=-1)],
                         srm_p=0.9, expected={"verdict": "WINNER", "candidates": ["fix_v1"]})], "lower-is-better winner")
    # E7 SRM
    e = experiment_obj(9007, "", "promo_banner", ["purchase"], ["big"])
    S["E07"] = scenario("E7", e, [step([metric_block(m["purchase"][0], (10000, 420), {"big": (10000, 500)})],
                         srm_p=0.0004, expected={"verdict": "DATA_UNTRUSTED", "codes": ["srm_warning"]})], "sample ratio mismatch")
    # E8 collecting
    e = experiment_obj(9008, "", "profile_edit", ["profile_metric"], ["v2"])
    S["E08"] = scenario("E8", e, [step([metric_block(m["profile_metric"][0], (34, 3), {"v2": (500, 45)}, no_inference=True)],
                         srm_p=None, expected={"verdict": "COLLECTING_DATA"})], "one arm under 50 identities")
    # E9 systemic failure
    e = experiment_obj(9009, "", "login_flow", ["login_failure"], ["v2"])
    S["E09"] = scenario("E9", e, [step([metric_block(m["login_failure"][0], (5000, 600), {"v2": (5000, 625)}, sign=-1)],
                         srm_p=0.9, expected={"verdict": "SYSTEMIC_FAILURE", "alert": True})], "control already above ceiling")
    # E10 not computed
    e = experiment_obj(9010, "", "new_nav", ["nav_metric"], ["v2"], status="created")
    S["E10"] = scenario("E10", e, [{"results": {"results": None}, "exposures": {"exposures": None},
                                    "expected": {"verdict": "DATA_UNTRUSTED", "codes": ["null_results"]}, "note": ""}],
                        "status created, results null (like experiment 410)")
    # E11 guardrail warning
    e = experiment_obj(9011, "", "cart_upsell", ["purchase", "refund_rate"], ["up"])
    S["E11"] = scenario("E11", e, [step([metric_block(m["purchase"][0], (10000, 420), {"up": (10000, 500)}),
                                        metric_block(m["refund_rate"][0], (10000, 60), {"up": (10000, 72)}, sign=-1)],
                         srm_p=0.6, expected={"verdict": "GUARDRAIL_WARNING"})], "winning primary, worsening guardrail")
    # E12 direction semantics contradiction: interval strictly negative but chance 0.97
    e = experiment_obj(9012, "", "pricing_page", ["revenue_signal"], ["v2"])
    S["E12"] = scenario("E12", e, [step([metric_block(m["revenue_signal"][0], (10000, 450), {"v2": (10000, 400)},
                                                      override={"v2": {"chance_to_win": 0.97}})],
                         srm_p=0.6, expected={"verdict": "DATA_UNTRUSTED", "codes": ["direction_semantics"]})], "gate G5")
    # E13 unknown direction string
    e = experiment_obj(9013, "", "unknown_dir", ["weird_metric"], ["v2"])
    S["E13"] = scenario("E13", e, [step([metric_block(m["weird_metric"][0], (10000, 420), {"v2": (10000, 500)})],
                         srm_p=0.6, expected={"verdict": "DATA_UNTRUSTED", "codes": ["unknown_direction"]})], "unrecognised direction")
    # E14 timeline: with confirmation_cycles 2 -> INCONCLUSIVE (awaiting), WINNER, INCONCLUSIVE
    e = experiment_obj(9014, "", "checkout_cta_tl", ["purchase"], ["buy_now"])
    t = ["2026-11-25T12:00:00.000000Z", "2026-11-25T12:10:00.000000Z", "2026-11-25T12:20:00.000000Z"]
    S["E14"] = scenario("E14", e, [
        step([metric_block(m["purchase"][0], (10000, 420), {"buy_now": (10000, 500)})], srm_p=0.6, as_of=t[0],
             expected={"verdict": "INCONCLUSIVE", "codes": ["awaiting_confirmation"]}, note="cycle 1 (confirmation_cycles=2)"),
        step([metric_block(m["purchase"][0], (10200, 428), {"buy_now": (10150, 508)})], srm_p=0.6, as_of=t[1],
             expected={"verdict": "WINNER"}, note="cycle 2"),
        step([metric_block(m["purchase"][0], (10400, 437), {"buy_now": (10350, 455)})], srm_p=0.6, as_of=t[2],
             expected={"verdict": "INCONCLUSIVE"}, note="cycle 3 effect fades"),
    ], "timeline for confirmation and supersession", {"confirmation_cycles": 2})

    # ---------------------------------------------------------------- mean family (E15..E19)
    # Every one of these needs `supported_aggregations` widened: the repo's policy.yaml ships with
    # occurrence alone, so these scenarios are also the proof that the default changes nothing.
    MEAN_ON = {"supported_aggregations": ["occurrence", "mean"]}

    # E15 a mean metric with a Flagsmith inference: higher is better, variant wins
    e = experiment_obj(9015, "", "pricing_panel", ["revenue_per_user"], ["tiered"], aggregation="mean")
    S["M15"] = scenario("M15", e, [step([metric_block_mean(m["revenue_per_user"][0], (4000, 12.50, 8.0),
                                                           {"tiered": (4000, 13.40, 8.0)})],
                         srm_p=0.55, expected={"verdict": "WINNER", "candidates": ["tiered"]})],
                        "mean family, higher-better winner", MEAN_ON)

    # E16 a mean metric with an ABSOLUTE ceiling: the variant's latency breaches 250 ms. Control's
    # does not, so this is SEVERE_HARM and not SYSTEMIC_FAILURE - the distinction the ceiling exists for.
    e = experiment_obj(9016, "", "checkout_latency", ["latency_ms"], ["async_path"], aggregation="mean")
    S["M16"] = scenario("M16", e, [step([metric_block_mean(m["latency_ms"][0], (4000, 180.0, 40.0),
                                                           {"async_path": (4000, 300.0, 70.0)}, sign=-1)],
                         srm_p=0.6, expected={"verdict": "SEVERE_HARM", "priority": "HIGH", "alert": True,
                                              "safe_state": "control", "codes": ["severe_harm"]})],
                        "mean family, absolute ceiling breached by the variant", MEAN_ON)

    # E17 Flagsmith sent NO inference for a mean metric and the engine is allowed to compute one.
    # Same numbers as E15, so the computed verdict has to match the reported one.
    e = experiment_obj(9017, "", "pricing_panel_own", ["revenue_per_user"], ["tiered"], aggregation="mean")
    S["M17"] = scenario("M17", e, [step([metric_block_mean(m["revenue_per_user"][0], (4000, 12.50, 8.0),
                                                           {"tiered": (4000, 13.40, 8.0)}, no_inference=True)],
                         srm_p=0.55, expected={"verdict": "WINNER", "candidates": ["tiered"],
                                               "codes": ["inference_computed"]})],
                        "mean family, inference computed by the engine", {**MEAN_ON, "allow_computed_inference": True})

    # E18 the same payload with computing left off: no verdict, and the reason names the policy key.
    e = experiment_obj(9018, "", "pricing_panel_off", ["revenue_per_user"], ["tiered"], aggregation="mean")
    S["M18"] = scenario("M18", e, [step([metric_block_mean(m["revenue_per_user"][0], (4000, 12.50, 8.0),
                                                           {"tiered": (4000, 13.40, 8.0)}, no_inference=True)],
                         srm_p=0.55, expected={"verdict": "DATA_UNTRUSTED",
                                               "codes": ["computed_inference_disabled", "missing_inference"]})],
                        "mean family, computing refused by policy", MEAN_ON)

    # E19 the mean family's own volume floor. The conversion floor would pass this trivially.
    e = experiment_obj(9019, "", "retry_budget", ["retries"], ["backoff"], aggregation="mean")
    S["M19"] = scenario("M19", e, [step([metric_block_mean(m["retries"][0], (100, 2.0, 1.0),
                                                           {"backoff": (100, 1.8, 1.0)}, sign=-1)],
                         srm_p=0.5, expected={"verdict": "COLLECTING_DATA", "codes": ["collecting_sum"]})],
                        "mean family, below the summed-value floor", {**MEAN_ON, "min_sum_mean": 1000})
    for k, v in S.items():
        v["get_experiment"]["name"] = f"{v['get_experiment']['feature']['name']}_exp"
    return S


def main() -> None:
    for pattern in ("E*.json", "M*.json"):
        for old in OUT.glob(pattern):
            old.unlink()
    for key, doc in build().items():
        (OUT / f"{key}.json").write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print("wrote", len(build()), "scenario files to", OUT)


if __name__ == "__main__":
    main()
