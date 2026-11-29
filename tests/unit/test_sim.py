"""`guardian sim`: the traffic simulator (I4). No network - both calls are injected.

What these protect, in order of how badly a mistake would hurt:
  * a server-side key must be refused (it is a secret the simulator does not need)
  * a dry run must make **no** call, because an identity evaluation is itself an exposure
  * the arm must be READ from Flagsmith, never assumed
  * the event body must match the schema verified in the instance's OpenAPI document
"""
from __future__ import annotations

import pytest

from guardian.sim.traffic import (CONVERSION_FLOOR, SimError, TrafficSimulator, arm_of,
                                  render_metrics)

CLIENT = "PRODFAKE00000000000000"          # 22 chars, no prefix: a client-side key
FEATURE = "instant_refund"
EVENT = "refund_requested"


def payload(arm: str | None, feature: str = FEATURE) -> dict:
    if arm is None:
        return {"flags": []}
    return {"flags": [{"feature": {"id": 1, "name": feature}, "feature_state_value": arm}]}


def sim(evaluate=None, post=None, **kw) -> TrafficSimulator:
    return TrafficSimulator(client_key=CLIENT, evaluate=evaluate, post=post, **kw)


# --------------------------------------------------------------------------- the key
def test_a_server_side_key_is_refused():
    """D-I2-13: the simulator needs only the client-side key, so it must not accept a secret."""
    with pytest.raises(SimError, match="SERVER-side"):
        TrafficSimulator(client_key="ser.AbCdEfGhIjKlMnOpQrSt")


def test_an_empty_key_is_refused():
    with pytest.raises(SimError, match="client-side environment key is required"):
        TrafficSimulator(client_key="")


# --------------------------------------------------------------------------- dry run
def test_a_dry_run_makes_no_call_at_all():
    """An evaluation IS an exposure, so a dry run that evaluated would change the experiment."""
    calls = []
    s = sim(evaluate=lambda k, i: calls.append(i) or payload("control"),
            post=lambda *a: calls.append("POST"))
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=50,
                rates={"control": 0.5}, send=False)
    assert calls == [], "a dry run must not evaluate or post"
    assert res.events_sent == 0 and res.arms == {}
    assert any("no call was made" in e for e in res.errors)


def test_probe_is_separate_and_says_it_exposes():
    calls = []
    s = sim(evaluate=lambda k, i: calls.append(i) or payload("control"))
    res = s.probe(feature_name=FEATURE, users=3)
    assert len(calls) == 3
    assert res.arms["control"].exposures == 3 and res.arms["control"].conversions == 0
    assert "exposes" in TrafficSimulator.probe.__doc__ or "exposure" in TrafficSimulator.probe.__doc__


# --------------------------------------------------------------------------- identities and arms
def test_identifiers_are_stable_and_obviously_synthetic():
    a, b = sim(), sim()
    assert a.identifier(7) == b.identifier(7) == "guardian-sim-1-00007"
    assert sim(seed=2).identifier(7) != a.identifier(7)


def test_the_same_identifier_is_used_for_evaluation_and_the_event():
    """Otherwise Flagsmith cannot attribute the conversion to the arm it served."""
    seen, posted = [], {}
    s = sim(evaluate=lambda k, i: seen.append(i) or payload("Variant_1"),
            post=lambda u, b, h: posted.update(b))
    s.run(feature_name=FEATURE, event_name=EVENT, users=4, rates={"Variant_1": 1.0}, send=True)
    assert [e["identifier"] for e in posted["events"]] == seen


def test_the_arm_is_read_from_flagsmith_not_assumed():
    s = sim(evaluate=lambda k, i: payload("Variant_1" if int(i[-5:]) % 2 else "control"),
            post=lambda *a: None)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=10,
                rates={"control": 1.0, "Variant_1": 1.0}, send=True)
    assert res.arms["control"].exposures == 5 and res.arms["Variant_1"].exposures == 5


def test_a_feature_not_served_is_reported_not_counted_as_control():
    s = sim(evaluate=lambda k, i: payload(None), post=lambda *a: None)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=3, rates={"control": 1.0}, send=True)
    assert res.arms == {}, "an unserved feature must not be silently attributed to control"
    assert len(res.errors) == 3 and "not served" in res.errors[0]


def test_arm_of_reads_the_served_value_and_handles_a_missing_flag():
    assert arm_of(payload("Variant_2"), FEATURE) == "Variant_2"
    assert arm_of(payload(None), FEATURE) is None
    assert arm_of({"flags": [{"feature": {"name": "other"}, "feature_state_value": "x"}]}, FEATURE) is None
    # a flag served with no value is the base state, i.e. control
    assert arm_of({"flags": [{"feature": {"name": FEATURE}, "feature_state_value": None}]}, FEATURE) == "control"


# --------------------------------------------------------------------------- rates and the floor
def test_conversion_rates_are_applied_per_arm():
    s = sim(evaluate=lambda k, i: payload("Variant_1" if int(i[-5:]) % 2 else "control"),
            post=lambda *a: None, seed=7)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=1000,
                rates={"control": 0.05, "Variant_1": 0.25}, send=True)
    assert 0.02 < res.arms["control"].rate < 0.09
    assert 0.19 < res.arms["Variant_1"].rate < 0.31
    assert res.arms["Variant_1"].rate > res.arms["control"].rate


def test_an_unnamed_arm_takes_the_default_rate_and_is_still_counted():
    s = sim(evaluate=lambda k, i: payload("Variant_9"), post=lambda *a: None)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=20, rates={"control": 1.0},
                default_rate=0.0, send=True)
    assert res.arms["Variant_9"].exposures == 20 and res.arms["Variant_9"].conversions == 0


def test_arms_below_the_conversion_floor_are_flagged():
    """D-2B-15: below 5 conversions Flagsmith computes no inference, so the run proves nothing."""
    s = sim(evaluate=lambda k, i: payload("control"), post=lambda *a: None)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=10, rates={"control": 0.0}, send=True)
    assert res.below_floor == ["control"]
    assert f"{CONVERSION_FLOOR}-conversion floor" in res.summary()


# --------------------------------------------------------------------------- the event body
def test_the_event_body_matches_the_verified_schema():
    """`SDKExperimentationEventBatch`: {"events": [...]}, each requiring `event` and `timestamp`."""
    captured = {}
    s = sim(evaluate=lambda k, i: payload("control"),
            post=lambda url, body, headers: captured.update(url=url, body=body, headers=headers))
    s.run(feature_name=FEATURE, event_name=EVENT, users=2, rates={"control": 1.0}, send=True)
    assert captured["url"].endswith("/api/v1/events/")
    assert captured["headers"] == {"X-Environment-Key": CLIENT}, "SDK auth, not the master key"
    assert set(captured["body"]) == {"events"}
    for e in captured["body"]["events"]:
        assert e["event"] == EVENT, "the metric's definition.event, not its display name"
        assert isinstance(e["timestamp"], int)
        assert e["identifier"].startswith("guardian-sim-")
        assert e["feature_name"] == FEATURE


def test_the_timestamp_unit_is_selectable_because_the_api_does_not_say():
    sec = sim(evaluate=lambda k, i: payload("c"), post=lambda *a: None)
    ms = sim(evaluate=lambda k, i: payload("c"), post=lambda *a: None,
             timestamp_unit="milliseconds")
    assert ms._timestamp() > sec._timestamp() * 100


def test_a_rejected_event_batch_is_reported_not_swallowed():
    def boom(*a):
        raise SimError("HTTP error 400: Bad Request")
    s = sim(evaluate=lambda k, i: payload("control"), post=boom)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=5, rates={"control": 1.0}, send=True)
    assert res.events_sent == 0
    assert any("rejected" in e for e in res.errors)


def test_an_evaluation_failure_does_not_stop_the_other_users():
    def flaky(k, i):
        if i.endswith("00002"):
            raise SimError("HTTP error 503: Service Unavailable")
        return payload("control")
    s = sim(evaluate=flaky, post=lambda *a: None)
    res = s.run(feature_name=FEATURE, event_name=EVENT, users=5, rates={"control": 1.0}, send=True)
    assert res.arms["control"].exposures == 4 and len(res.errors) == 1


# --------------------------------------------------------------------------- metric listing
def test_render_metrics_shows_the_event_name_and_explains_the_decrease_point():
    rows = [{"id": 480, "name": "Refunds Requested", "direction": "down",
             "definition": {"event": "refund_requested"}, "experiments": [{"id": 496}]},
            {"id": 380, "name": "Payment Success Rate", "direction": "up",
             "definition": {"event": "payment_success"}, "experiments": []}]
    text = render_metrics(rows)
    assert "refund_requested" in text and "payment_success" in text
    assert "DECREASE metric" in text and "settle S3" in text
