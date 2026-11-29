"""Phase 2 section 6.9 (12 worked rows) and 6.11 (symmetry, monotonic safety, SRM, determinism, no literals,
boundaries) plus the slice extensions."""
import ast
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ROOT, load_generator
from guardian import policy as pol, stats

gen = load_generator()
POLICY = pol.load(ROOT / "policy.yaml")
NOW = "2026-11-25T12:02:00+00:00"


def inf(lift, lo, hi, win):
    return {"lift": lift, "ci_low": lo, "ci_high": hi, "chance_to_win": win}


def build(blocks, *, names=("purchase",), arms=("v",), srm=0.5, status="running", exp_id=9001, direction=None,
          excluded=0, as_of=gen.AS_OF, agg="occurrence"):
    exp = gen.experiment_obj(exp_id, "", "f", list(names), list(arms), status=status, aggregation=agg,
                             direction_override=direction)
    pairs = blocks
    return {"experiment": exp,
            "results": gen.results_obj([b for b, _ in pairs], pairs[0][1], as_of, srm)["results"],
            "exposures": gen.exposures_obj(pairs[0][1], as_of, excluded)["exposures"], "now": NOW}


def blk(name, control, arms, sign=1, override=None, no_inference=False):
    return gen.metric_block(gen.METRICS[name][0], control, arms, sign=sign, override=override, no_inference=no_inference)


def ev_conv(o, control=(5000, 211), arm=(5000, 234)):
    return build([blk("purchase", control, {"v": arm}, override={"v": o})])


def verdict(ev, policy=POLICY, **kw):
    return stats.evaluate(ev, policy, **kw)


ROW1 = inf(0.11, 0.02, 0.20, 0.99)


# ---------------------------------------------------------------- 6.9 worked examples
def test_row01_winner():
    v = verdict(ev_conv(ROW1))
    assert (v.verdict, v.candidates, v.next_node) == ("WINNER", ["v"], "create_rollout_proposal")


def test_row02_borderline():
    v = verdict(ev_conv(inf(0.11, -0.03, 0.14, 0.97)))
    assert v.verdict == "WINNER_BORDERLINE" and v.next_node == "record_no_decision"


def test_row03_inconclusive():
    assert verdict(ev_conv(inf(0.11, -0.03, 0.14, 0.84))).verdict == "INCONCLUSIVE"


def test_row04_severe_harm():
    ev = build([blk("payment_failure", (800, 10), {"v": (800, 25)}, sign=-1, override={"v": inf(1.58, 0.6, 2.8, 0.001)})],
               names=("payment_failure",), exp_id=9004)
    v = verdict(ev)
    assert (v.verdict, v.priority, v.next_node) == ("SEVERE_HARM", "HIGH", "create_rollback_proposal")
    assert v.alert and v.critical_metrics == ["9104"] and v.safe_state == "control"


def test_row05_harmful_variant_high():
    ev = build([blk("payment_failure", (800, 10), {"v": (800, 15)}, sign=-1, override={"v": inf(0.58, -0.05, 1.40, 0.04)})],
               names=("payment_failure",), exp_id=9004)
    v = verdict(ev)
    assert (v.verdict, v.priority) == ("HARMFUL_VARIANT", "HIGH")


def test_row06_guardrail_warning():
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                blk("refund_rate", (5000, 100), {"v": (5000, 140)}, sign=-1, override={"v": inf(0.40, -0.20, 1.00, 0.12)})],
               names=("purchase", "refund_rate"), exp_id=9011)
    v = verdict(ev)
    assert (v.verdict, v.next_node) == ("GUARDRAIL_WARNING", "notify_only")


def test_row07_srm_blocks():
    ev = ev_conv(ROW1); ev["results"]["payload"]["srm_p_value"] = 0.0004
    v = verdict(ev)
    assert v.verdict == "DATA_UNTRUSTED" and v.srm_warning is True and "srm_warning" in v.codes()


def test_row08_collecting():
    ev = build([blk("purchase", (30, 4), {"v": (5000, 234)}, no_inference=True)])
    assert verdict(ev).verdict == "COLLECTING_DATA"


def test_row09_systemic_failure():
    ev = build([blk("login_failure", (5000, 600), {"v": (5000, 625)}, sign=-1)], names=("login_failure",), exp_id=9009)
    v = verdict(ev)
    assert (v.verdict, v.next_node) == ("SYSTEMIC_FAILURE", "notify_only") and v.alert


def test_row10_null_results():
    ev = ev_conv(ROW1); ev["results"] = None
    assert verdict(ev).verdict == "DATA_UNTRUSTED"


def test_row11_two_candidates():
    ev = build([blk("purchase", (5000, 211), {"B": (5000, 240), "C": (5000, 238)},
                    override={"B": inf(0.14, 0.03, 0.25, 0.97), "C": inf(0.13, 0.02, 0.24, 0.96)})], arms=("B", "C"))
    v = verdict(ev)
    assert v.verdict == "WINNER" and v.candidates == ["B", "C"]


def test_row12_direction_contradiction():
    ev = build([blk("ticket_rate", (5000, 200), {"v": (5000, 220)}, sign=-1, override={"v": inf(0.10, 0.02, 0.18, 0.97)})],
               names=("ticket_rate",), exp_id=9005)
    v = verdict(ev)
    assert v.verdict == "DATA_UNTRUSTED" and "direction_semantics" in v.codes()


# ---------------------------------------------------------------- 6.11
def _flip(ev):
    """Flip the metric direction and negate lift and bounds (win probability stays 'good direction')."""
    ev = copy.deepcopy(ev)
    ev["experiment"]["metrics"][0]["expected_direction"] = {"increase": "decrease", "decrease": "increase"}[
        ev["experiment"]["metrics"][0]["expected_direction"]]
    for m in ev["results"]["payload"]["metrics"]:
        for i in m["inference"].values():
            i["lift"], i["ci_low"], i["ci_high"] = -i["lift"], -i["ci_high"], -i["ci_low"]
    return ev


@pytest.mark.parametrize("o,expected", [(ROW1, "WINNER"), (inf(0.11, -0.03, 0.14, 0.97), "WINNER_BORDERLINE"),
                                        (inf(0.11, -0.03, 0.14, 0.84), "INCONCLUSIVE"),
                                        (inf(-0.30, -0.50, -0.10, 0.01), "SEVERE_HARM"),
                                        (inf(-0.30, -0.60, 0.01, 0.04), "HARMFUL_VARIANT")])
def test_symmetry(o, expected):
    ev = ev_conv(o)
    flipped = _flip(ev)
    assert verdict(ev).verdict == expected == verdict(flipped).verdict


@pytest.mark.parametrize("factor", [1, 1.5, 2, 5, 20])
def test_widening_never_creates_a_winner(factor):
    lift, lo, hi = 0.11, -0.03, 0.14          # INCONCLUSIVE at factor 1
    mid = (lo + hi) / 2
    half = (hi - lo) / 2 * factor
    ev = ev_conv(inf(mid, mid - half, mid + half, 0.84))
    assert verdict(ev).verdict != "WINNER"


@pytest.mark.parametrize("factor", [1.5, 3, 10])
def test_widening_a_winner_never_becomes_harm_free_upgrade(factor):
    ev = ev_conv(inf(0.11, 0.11 - 0.09 * factor, 0.11 + 0.09 * factor, 0.99))
    assert verdict(ev).verdict in ("WINNER", "WINNER_BORDERLINE")
    assert verdict(ev).verdict != "WINNER" or 0.11 - 0.09 * factor > 0


def test_srm_always_untrusted_and_harm_outranks_winner():
    for o in (ROW1, inf(-0.3, -0.5, -0.1, 0.01)):
        ev = ev_conv(o); ev["results"]["payload"]["srm_p_value"] = 0.0001
        assert verdict(ev).verdict == "DATA_UNTRUSTED"
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                blk("refund_rate", (5000, 100), {"v": (5000, 180)}, sign=-1, override={"v": inf(0.8, 0.5, 1.1, 0.001)})],
               names=("purchase", "refund_rate"), exp_id=9011)
    assert verdict(ev).verdict == "SEVERE_HARM"          # guardrail breach beats the primary win


def test_determinism():
    ev = ev_conv(ROW1)
    assert verdict(ev).to_dict() == verdict(copy.deepcopy(ev)).to_dict()


def test_no_threshold_literals_in_stats():
    tree = ast.parse((ROOT / "guardian" / "stats.py").read_text(encoding="utf-8"))
    allowed = {0, 1, 2, 4, 0.5}      # structural constants (sign, midpoint, Wilson formula)
    bad = [(n.lineno, n.value) for n in ast.walk(tree)
           if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool)
           and n.value not in allowed]
    assert not bad, f"threshold-like literals in stats.py: {bad}"


# boundaries -------------------------------------------------------------------------------------------
def _win(win, ci_low=0.01):
    return verdict(ev_conv(inf(0.11, ci_low, 0.21, win)))


def test_boundary_win_probability_exactly_at_threshold():
    assert _win(POLICY.winner_min_win_probability).verdict == "WINNER"
    assert _win(POLICY.winner_min_win_probability - 1e-6).verdict == "INCONCLUSIVE"


def test_boundary_interval_touching_zero_is_borderline():
    assert _win(0.99, ci_low=0.0).verdict == "WINNER_BORDERLINE"


def test_boundary_harm_probability():
    def h(w):
        return verdict(ev_conv(inf(-0.1, -0.30, 0.10, w))).verdict
    assert h(POLICY.harm_max_win_probability) == "HARMFUL_VARIANT"
    assert h(POLICY.harm_max_win_probability + 1e-6) == "INCONCLUSIVE"


def test_boundary_guardrail_warning():
    def g(w):
        ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                    blk("refund_rate", (5000, 100), {"v": (5000, 110)}, sign=-1, override={"v": inf(0.1, -0.3, 0.5, w)})],
                   names=("purchase", "refund_rate"), exp_id=9011)
        return verdict(ev).verdict
    assert g(POLICY.guardrail_warn_win_probability_max) == "GUARDRAIL_WARNING"
    assert g(POLICY.guardrail_warn_win_probability_max + 1e-6) == "WINNER"


def test_boundary_identities_and_conversions():
    floor_n, floor_c = POLICY.min_identities_per_variation, POLICY.min_conversions_occurrence
    ok = build([blk("purchase", (floor_n, floor_c), {"v": (5000, 234)}, override={"v": ROW1})])
    assert verdict(ok).verdict != "COLLECTING_DATA"
    assert verdict(build([blk("purchase", (floor_n - 1, floor_c), {"v": (5000, 234)}, no_inference=True)])).verdict == "COLLECTING_DATA"
    assert verdict(build([blk("purchase", (floor_n, floor_c - 1), {"v": (5000, 234)}, no_inference=True)])).verdict == "COLLECTING_DATA"


# ---------------------------------------------------------------- slice extensions
def test_g5_fires_on_corrupted_real_shaped_fixture():
    doc = json.loads((ROOT / "fixtures" / "dummy" / "E01.json").read_text())
    st = doc["steps"][0]
    ev = {"experiment": doc["get_experiment"], "results": st["results"]["results"], "exposures": st["exposures"]["exposures"], "now": NOW}
    assert verdict(ev).verdict == "WINNER"
    ev["results"]["payload"]["metrics"][0]["inference"]["buy_now"]["chance_to_win"] = 0.01   # corrupt
    v = verdict(ev)
    assert v.verdict == "DATA_UNTRUSTED" and "direction_semantics" in v.codes()


def test_semantics_switch_metric_higher():
    base = lambda w: build([blk("checkout_error", (3000, 90), {"v": (3000, 60)}, sign=-1)], names=("checkout_error",), exp_id=9006)
    ev = base(0)
    # generated under good_direction: winner. Read the same numbers as "P(metric higher)" and G5 must catch it.
    assert verdict(ev).verdict == "WINNER"
    assert "direction_semantics" in verdict(ev, replace(POLICY, win_probability_semantics="metric_higher")).codes()
    # a payload that really reports P(metric higher) is understood
    ev2 = copy.deepcopy(ev)
    i = ev2["results"]["payload"]["metrics"][0]["inference"]["v"]
    i["chance_to_win"] = 1 - i["chance_to_win"]
    assert verdict(ev2, replace(POLICY, win_probability_semantics="metric_higher")).verdict == "WINNER"


def test_unknown_direction_and_aggregation_and_unmatched_metric():
    ev = ev_conv(ROW1); ev["experiment"]["metrics"][0]["expected_direction"] = "sideways"
    assert "unknown_direction" in verdict(ev).codes()
    ev = ev_conv(ROW1); ev["experiment"]["metrics"][0]["aggregation"] = "sum"
    assert "unsupported_aggregation" in verdict(ev).codes()
    ev = ev_conv(ROW1); ev["experiment"]["metrics"][0]["metric"] = 1
    assert "metric_unmatched" in verdict(ev).codes()


def test_status_gate_and_override():
    ev = ev_conv(ROW1); ev["experiment"]["status"] = "COMPLETED"
    assert "status_not_actionable" in verdict(ev).codes()
    assert verdict(ev, allowed_statuses=("running", "completed")).verdict == "WINNER"


def test_stale_results():
    ev = ev_conv(ROW1); ev["now"] = "2026-11-25T13:00:00+00:00"
    v = verdict(ev)
    assert v.verdict == "DATA_UNTRUSTED" and "stale_results" in v.codes()


def test_srm_unknown_policy():
    ev = ev_conv(ROW1); ev["results"]["payload"]["srm_p_value"] = None
    v = verdict(ev)
    assert v.verdict == "WINNER" and v.srm_warning is None and "srm_unknown" in v.codes()
    assert verdict(ev, replace(POLICY, allow_unknown_srm=False)).verdict == "DATA_UNTRUSTED"


def test_srm_needs_minimum_identities():
    ev = build([blk("purchase", (50, 6), {"v": (50, 8)}, no_inference=True)])
    ev["results"]["payload"]["srm_p_value"] = 0.0001           # 100 identities total: gate may fire
    assert verdict(ev).srm_warning is True
    ev = build([blk("purchase", (40, 6), {"v": (40, 8)}, no_inference=True)], srm=0.0001)
    assert verdict(ev).srm_warning is False                    # fewer than srm_min_identities: cannot fire


def test_excluded_identities_gate():
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1})], excluded=1000)
    assert "excluded_share_high" in verdict(ev).codes()
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1})], excluded=100)   # ~1%
    assert verdict(ev).verdict == "WINNER"
    assert "excluded_share_growing" in verdict(ev, prior_excluded_share=0.0).codes()


def test_min_runtime_hours():
    p = replace(POLICY, min_runtime_hours=168)
    v = verdict(ev_conv(ROW1), p)
    assert v.verdict == "COLLECTING_DATA" and "min_runtime" in v.codes()


def test_zero_exposure_and_missing_control():
    ev = build([blk("purchase", (5000, 211), {"v": (0, 0)}, no_inference=True)])
    assert "zero_exposure" in verdict(ev).codes()
    ev = ev_conv(ROW1); del ev["results"]["payload"]["metrics"][0]["variants"]["control"]
    assert "no_control_arm" in verdict(ev).codes()


def test_missing_inference_after_collecting_gate():
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, no_inference=True)])
    assert verdict(ev).verdict == "DATA_UNTRUSTED" and "missing_inference" in verdict(ev).codes()


def test_confirmation_cycles():
    p = replace(POLICY, confirmation_cycles=2)
    first = verdict(ev_conv(ROW1), p, prior_consecutive=0)
    assert first.verdict == "INCONCLUSIVE" and "awaiting_confirmation" in first.codes()
    assert verdict(ev_conv(ROW1), p, prior_consecutive=1).verdict == "WINNER"


def test_no_primary_metric_blocks_winner_but_not_harm():
    p = replace(POLICY, primary_metric_map={})
    # Two goal metrics and no map entry: there is a real choice to make, so no winner is produced.
    # (With a single goal metric the primary is inferred instead - see the primary-metric tests below.)
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                blk("click_through", (5000, 300), {"v": (5000, 340)}, override={"v": ROW1})],
               names=("purchase", "click_through"), exp_id=9001)
    v = verdict(ev, p)
    assert v.verdict == "INCONCLUSIVE" and "no_primary_metric" in v.codes()
    ev = build([blk("ticket_rate", (800, 24), {"v": (800, 42)}, sign=-1)], names=("ticket_rate",), exp_id=9005)
    assert verdict(ev, p).verdict == "HARMFUL_VARIANT"                 # harm never needed a primary metric


def test_borderline_proposal_switch():
    ev = ev_conv(inf(0.11, -0.03, 0.14, 0.97))
    assert verdict(ev, replace(POLICY, allow_borderline_proposal=True)).next_node == "create_rollout_proposal"
    assert verdict(ev, replace(POLICY, winner_rule="win_probability_only")).verdict == "WINNER"


def test_safe_state_prefers_proven_treatment():
    ev = build([blk("payment_failure", (800, 10), {"bad": (800, 38), "good": (800, 5)}, sign=-1,
                    override={"bad": inf(2.8, 0.2, 5.4, 0.01), "good": inf(-0.6, -0.9, -0.3, 0.99)})],
               names=("payment_failure",), arms=("bad", "good"), exp_id=9004)
    v = verdict(ev)
    assert v.verdict == "SEVERE_HARM" and v.harmful_arms == ["bad"] and v.safe_state == "good"


def test_absolute_ceiling_harm_without_significance():
    # treatment breaches the ceiling, control does not, relative test is not significant -> HARMFUL_VARIANT
    ev = build([blk("payment_failure", (800, 12), {"v": (800, 40)}, sign=-1, override={"v": inf(2.3, -0.4, 5.0, 0.2)})],
               names=("payment_failure",), exp_id=9004)
    v = verdict(ev)
    assert v.verdict == "HARMFUL_VARIANT" and v.rows[0]["breach_arm"] and not v.rows[0]["breach_control"]


def test_evidence_hash_ignores_now_and_tracks_data():
    a, b = ev_conv(ROW1), ev_conv(ROW1)
    b["now"] = "2026-11-25T12:09:00+00:00"
    assert stats.evidence_hash(a) == stats.evidence_hash(b)
    c = ev_conv(inf(0.12, 0.02, 0.20, 0.99))
    assert stats.evidence_hash(a) != stats.evidence_hash(c)


def test_comparison_count():
    ev = build([blk("purchase", (5000, 211), {"B": (5000, 240), "C": (5000, 238)},
                    override={"B": inf(0.14, 0.03, 0.25, 0.97), "C": inf(0.13, 0.02, 0.24, 0.96)})], arms=("B", "C"))
    assert verdict(ev).comparisons == 2


def test_winner_seen_flag_tracks_held_back_winner():
    p = replace(POLICY, confirmation_cycles=2)
    held = verdict(ev_conv(ROW1), p, prior_consecutive=0)
    assert held.verdict == "INCONCLUSIVE" and held.winner_seen
    assert not verdict(ev_conv(inf(0.11, -0.03, 0.14, 0.84)), p).winner_seen


# ---------------------------------------------------------------- primary metric: map, then inference
UNMAPPED = 7777          # deliberately absent from policy.yaml's primary_metric_map


def test_a_single_goal_metric_is_taken_as_primary_without_a_map_entry():
    """Flagsmith sends no `is_primary`, but with one goal metric there is nothing for a person to decide.

    `guardian setup` already takes the sole metric as primary (D-L-06); refusing to do the same here
    left every unmapped experiment INCONCLUSIVE however strong its numbers.
    """
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1})], exp_id=UNMAPPED)
    v = verdict(ev)
    assert v.verdict == "WINNER" and v.candidates == ["v"]
    assert v.primary_metric == "9101"
    assert "primary_metric_inferred" in v.codes() and "no_primary_metric" not in v.codes()


def test_a_guardrail_does_not_make_the_primary_ambiguous():
    """Only `increase`/`decrease` metrics are goals, so a healthy guardrail beside them decides nothing."""
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                blk("refund_rate", (5000, 100), {"v": (5000, 80)}, sign=-1, override={"v": inf(-0.20, -0.45, 0.05, 0.92)})],
               names=("purchase", "refund_rate"), exp_id=UNMAPPED)
    v = verdict(ev)
    assert v.verdict == "WINNER" and v.primary_metric == "9101" and "primary_metric_inferred" in v.codes()


def test_two_goal_metrics_still_need_the_map():
    """The map keeps its real job: with a genuine choice to make, nobody guesses on the operator's behalf."""
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, override={"v": ROW1}),
                blk("click_through", (5000, 300), {"v": (5000, 340)}, override={"v": ROW1})],
               names=("purchase", "click_through"), exp_id=UNMAPPED)
    v = verdict(ev)
    assert v.verdict == "INCONCLUSIVE" and v.primary_metric is None
    assert "no_primary_metric" in v.codes() and "primary_metric_inferred" not in v.codes()


def test_an_approved_map_entry_still_wins_over_inference():
    ev = ev_conv(ROW1)                                     # exp 9001 -> 9101, approved in policy.yaml
    v = verdict(ev)
    assert v.verdict == "WINNER" and v.primary_metric == "9101" and "primary_metric_inferred" not in v.codes()


# ------------------------------------------------- an undeclared metric is a default, not a judgement
def test_a_metric_with_no_policy_entry_says_so(tmp_path):
    """D-L-08 accepted not surveying metrics because the cost would be visible. It was not."""
    ev = ev_conv(ROW1)
    v = stats.evaluate(ev, replace(POLICY, metrics={}))
    codes = [r["code"] for r in v.reasons]
    assert "metric_undeclared" in codes
    r = next(r for r in v.reasons if r["code"] == "metric_undeclared")
    assert r["level"] == "info" and r["numbers"]["metrics"] == ["9101"]
    assert "not an approved choice" in r["text"]


def test_saying_so_does_not_change_the_verdict(tmp_path):
    """It is a note on the record, not a gate: the ladder must land in exactly the same place."""
    ev = ev_conv(ROW1)
    declared = replace(POLICY, metrics={**POLICY.metrics, "9101": pol.MetricPolicy()})
    a = stats.evaluate(ev, declared)
    b = stats.evaluate(ev, replace(POLICY, metrics={}))
    assert a.verdict == b.verdict and a.priority == b.priority
    assert [r["code"] for r in a.reasons if r["code"] != "metric_undeclared"] == \
           [r["code"] for r in b.reasons if r["code"] != "metric_undeclared"]


def test_a_declared_metric_is_not_reported_as_undeclared(tmp_path):
    ev = ev_conv(ROW1)
    v = stats.evaluate(ev, replace(POLICY, metrics={**POLICY.metrics, "9101": pol.MetricPolicy()}))
    assert "metric_undeclared" not in [r["code"] for r in v.reasons]


def test_the_row_records_whether_the_metric_was_declared(tmp_path):
    """`guardian verdicts` and the UI read rows, so the fact has to survive into them."""
    ev = ev_conv(ROW1)
    v = stats.evaluate(ev, replace(POLICY, metrics={}))
    assert v.rows and all(r["declared"] is False for r in v.rows)


def test_an_untrusted_experiment_still_reports_its_undeclared_metrics(tmp_path):
    """The note is useless if it hides behind the trust gates: DATA_UNTRUSTED is when it is wanted."""
    ev = ev_conv(ROW1)
    ev["results"]["as_of"] = "2000-01-01T00:00:00+00:00"           # far older than max_results_age_minutes
    v = stats.evaluate(ev, replace(POLICY, metrics={}))
    codes = [r["code"] for r in v.reasons]
    assert v.verdict == "DATA_UNTRUSTED" and "stale_results" in codes
    assert "metric_undeclared" in codes


# ---------------------------------------------------------------- mean family (K)
MEAN_POLICY = replace(POLICY, supported_aggregations=("occurrence", "mean"))


def ev_mean(control=(4000, 12.5, 8.0), arm=(4000, 13.4, 8.0), *, name="revenue_per_user", sign=1,
            exp_id=9015, no_inference=False, override=None, direction=None):
    exp = gen.experiment_obj(exp_id, "", "f", [name], ["v"], aggregation="mean", direction_override=direction)
    block = gen.metric_block_mean(gen.METRICS[name][0], control, {"v": arm}, sign=sign,
                                  override=override, no_inference=no_inference)
    return {"experiment": exp,
            "results": gen.results_obj([block[0]], block[1], gen.AS_OF, 0.5)["results"],
            "exposures": gen.exposures_obj(block[1], gen.AS_OF, 0)["exposures"], "now": NOW}


OCCURRENCE_ONLY = replace(POLICY, supported_aggregations=("occurrence",))


def test_a_mean_metric_is_refused_until_policy_names_its_aggregation():
    """The gate itself, asserted against an occurrence-only policy rather than against the repo's
    policy.yaml - that file has since approved `mean` (D-N-08), and this is a test of the gate."""
    v = verdict(ev_mean(), OCCURRENCE_ONLY)
    assert v.verdict == "DATA_UNTRUSTED" and "unsupported_aggregation" in v.codes()


def test_an_aggregation_nobody_has_seen_is_refused_even_if_every_family_is_on():
    ev = ev_mean()
    ev["experiment"]["metrics"][0]["aggregation"] = "p95"
    v = verdict(ev, replace(POLICY, supported_aggregations=pol.AGGREGATIONS))
    assert v.verdict == "DATA_UNTRUSTED" and "unsupported_aggregation" in v.codes()


def test_a_mean_metric_reaches_a_winner_on_a_reported_inference():
    v = verdict(ev_mean(), MEAN_POLICY)
    assert v.verdict == "WINNER" and v.candidates == ["v"]
    r = v.rows[0]
    assert (r["family"], r["aggregation"], r["inference_source"]) == ("mean", "mean", "flagsmith")
    assert r["rate_control"] == pytest.approx(12.5) and r["rate_arm"] == pytest.approx(13.4)


def test_a_mean_row_carries_no_wilson_bound():
    """A Wilson interval is a statement about a proportion. Reporting one for a latency would be a lie."""
    r = verdict(ev_mean(), MEAN_POLICY).rows[0]
    assert r["wilson_low_control"] is None and r["wilson_low_arm"] is None
    assert r["bound_control"] is not None and r["bound_arm"] is not None


def test_an_occurrence_row_keeps_its_wilson_bound():
    r = verdict(ev_conv(ROW1)).rows[0]
    assert r["family"] == "proportion" and r["inference_source"] == "flagsmith"
    assert r["wilson_low_arm"] == pytest.approx(r["bound_arm"])


def test_a_mean_metric_cannot_crash_the_wilson_formula():
    """The bug this family exists to avoid: p = sum/n above 1 makes sqrt(p(1-p)) a domain error."""
    with pytest.raises(ValueError):
        stats.wilson_lower(4000 * 12.5, 4000, POLICY.wilson_z)      # what the old code would have done
    assert verdict(ev_mean(), MEAN_POLICY).verdict == "WINNER"       # and what happens now


# ---- the volume floor ------------------------------------------------------------------------------
def test_the_mean_family_has_its_own_volume_floor():
    pol_ = replace(MEAN_POLICY, min_sum_mean=1000)
    v = verdict(ev_mean(control=(100, 2.0, 1.0), arm=(100, 1.8, 1.0), name="retries", sign=-1), pol_)
    assert v.verdict == "COLLECTING_DATA" and "collecting_sum" in v.codes()
    assert "collecting_conversions" not in v.codes()


def test_the_conversion_floor_is_not_applied_to_a_mean_metric():
    """5 conversions and 5 milliseconds are not the same claim; one floor for both passes always."""
    pol_ = replace(MEAN_POLICY, min_conversions_occurrence=10**9, min_sum_mean=0)
    assert verdict(ev_mean(), pol_).verdict == "WINNER"


# ---- absolute ceilings -----------------------------------------------------------------------------
def _latency(control=(4000, 180.0, 40.0), arm=(4000, 300.0, 70.0), **kw):
    return ev_mean(control=control, arm=arm, name="latency_ms", sign=-1, exp_id=9016, **kw)


def test_an_absolute_ceiling_breach_on_a_mean_metric_is_severe_harm():
    v = verdict(_latency(), MEAN_POLICY)
    r = v.rows[0]
    assert v.verdict == "SEVERE_HARM" and v.priority == "HIGH" and v.alert
    assert r["breach_arm"] and not r["breach_control"] and r["ceiling_unit"] == "absolute"


def test_a_control_side_breach_on_a_mean_metric_is_systemic():
    v = verdict(_latency(control=(4000, 400.0, 40.0), arm=(4000, 420.0, 70.0)), MEAN_POLICY)
    assert v.verdict == "SYSTEMIC_FAILURE" and "systemic_failure" in v.codes()


def test_a_rate_ceiling_on_a_mean_metric_is_refused_rather_than_compared():
    """0.60 against a latency of 180 ms would 'breach' at once, and a control breach is systemic."""
    pol_ = replace(MEAN_POLICY, metrics={**MEAN_POLICY.metrics,
                                         "9113": pol.MetricPolicy("failure_rate", "critical", 0.60, "rate")})
    v = verdict(_latency(), pol_)
    assert v.verdict == "DATA_UNTRUSTED" and "ceiling_unit_mismatch" in v.codes()
    assert "systemic_failure" not in v.codes()


def test_a_ceiling_needs_moments_and_says_so_when_they_are_absent():
    ev = _latency()
    for variant in ev["results"]["payload"]["metrics"][0]["variants"].values():
        del variant["sum_squares"]
    v = verdict(ev, MEAN_POLICY)
    assert v.verdict == "DATA_UNTRUSTED" and "degenerate_moments" in v.codes()


def test_absent_moments_cost_nothing_when_no_ceiling_needs_them():
    """`sum_squares` is only required where a variance is actually used - refusing earlier would
    turn away mean metrics the ladder could judge perfectly well from a reported inference."""
    ev = ev_mean()
    for variant in ev["results"]["payload"]["metrics"][0]["variants"].values():
        del variant["sum_squares"]
    assert verdict(ev, MEAN_POLICY).verdict == "WINNER"


# ---- inference the engine computes itself ----------------------------------------------------------
COMPUTE_ON = replace(MEAN_POLICY, allow_computed_inference=True)


def test_without_the_opt_in_a_missing_inference_stays_a_blocker():
    v = verdict(ev_mean(no_inference=True), MEAN_POLICY)
    assert v.verdict == "DATA_UNTRUSTED"
    assert {"computed_inference_disabled", "missing_inference"} <= set(v.codes())


def test_with_the_opt_in_the_engine_supplies_the_inference():
    v = verdict(ev_mean(no_inference=True), COMPUTE_ON)
    assert v.verdict == "WINNER" and "inference_computed" in v.codes()
    assert v.rows[0]["inference_source"] == "guardian"


def test_a_computed_inference_agrees_with_the_one_flagsmith_would_have_sent():
    """The same payload, judged from its own moments and from a reported inference: one answer."""
    reported = verdict(ev_mean(), MEAN_POLICY)
    computed = verdict(ev_mean(no_inference=True), COMPUTE_ON)
    assert reported.verdict == computed.verdict == "WINNER"
    a, b = reported.rows[0], computed.rows[0]
    for key in ("lift", "ci_low", "ci_high", "chance_to_win", "win_n", "lift_n", "ci_low_n", "ci_high_n"):
        assert b[key] == pytest.approx(a[key]), key


def test_a_reported_inference_is_never_replaced_by_our_own():
    """Flagsmith wins wherever it sent numbers, opt-in or not: ours are a fallback, not a view."""
    v = verdict(ev_mean(override={"v": inf(0.5, 0.4, 0.6, 0.99)}), COMPUTE_ON)
    r = v.rows[0]
    assert r["inference_source"] == "flagsmith" and r["lift"] == pytest.approx(0.5)
    assert "inference_computed" not in v.codes()


def test_the_engine_never_computes_an_inference_for_an_occurrence_metric():
    """Out of scope by decision: occurrence already works, and computing would move live verdicts."""
    ev = build([blk("purchase", (5000, 211), {"v": (5000, 234)}, no_inference=True)])
    v = verdict(ev, COMPUTE_ON)
    assert v.verdict == "DATA_UNTRUSTED" and "missing_inference" in v.codes()
    assert "inference_computed" not in v.codes() and "computed_inference_disabled" not in v.codes()


def test_a_computed_inference_is_refused_on_a_zero_baseline():
    ev = ev_mean(control=(4000, 0.0, 0.0), arm=(4000, 1.0, 1.0), no_inference=True)
    v = verdict(ev, COMPUTE_ON)
    assert v.verdict == "DATA_UNTRUSTED" and "computed_inference_refused" in v.codes()


def test_a_computed_inference_follows_the_metrics_direction():
    """A decrease metric whose variant is lower is BETTER, and win_n has to say so."""
    v = verdict(_latency(control=(4000, 200.0, 40.0), arm=(4000, 180.0, 40.0), no_inference=True), COMPUTE_ON)
    r = v.rows[0]
    assert r["lift"] < 0 and r["lift_n"] > 0 and r["win_n"] > 0.95
    assert v.verdict == "WINNER"


def test_a_computed_inference_under_metric_higher_semantics():
    """`_report_win` has to put our raw P(higher) into whichever convention policy declares."""
    args = dict(control=(4000, 200.0, 40.0), arm=(4000, 180.0, 40.0), no_inference=True)
    good = verdict(_latency(**args), COMPUTE_ON)
    higher = verdict(_latency(**args), replace(COMPUTE_ON, win_probability_semantics="metric_higher"))
    assert good.rows[0]["win_n"] == pytest.approx(higher.rows[0]["win_n"])
    assert good.rows[0]["chance_to_win"] == pytest.approx(1 - higher.rows[0]["chance_to_win"])


def test_the_mean_family_is_deterministic():
    ev = ev_mean(no_inference=True)
    assert verdict(ev, COMPUTE_ON).to_dict() == verdict(copy.deepcopy(ev), COMPUTE_ON).to_dict()
