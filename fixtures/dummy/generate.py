"""Deterministic generator for the dummy experiments E1..E14 (slice section 6).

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

# metric name -> (id, expected_direction)
METRICS = {
    "purchase": (9101, "increase"), "click_through": (9102, "increase"), "signup_complete": (9103, "increase"),
    "payment_failure": (9104, "decrease"), "ticket_rate": (9105, "decrease"), "checkout_error": (9106, "decrease"),
    "login_failure": (9107, "decrease"), "refund_rate": (9108, "not_increase"), "revenue_signal": (9109, "increase"),
    "weird_metric": (9110, "sideways"), "profile_metric": (9111, "increase"), "nav_metric": (9112, "increase"),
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


def scenario(sid, exp, steps, desc):
    return {"scenario": sid, "description": desc, "environment_id": ENV_ID, "environment_api_key": ENV_KEY,
            "get_experiment": exp, "steps": steps}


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
    ], "timeline for confirmation and supersession")
    for k, v in S.items():
        v["get_experiment"]["name"] = f"{v['get_experiment']['feature']['name']}_exp"
    return S


def main() -> None:
    for old in OUT.glob("E*.json"):
        old.unlink()
    for key, doc in build().items():
        (OUT / f"{key}.json").write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print("wrote", len(build()), "scenario files to", OUT)


if __name__ == "__main__":
    main()
