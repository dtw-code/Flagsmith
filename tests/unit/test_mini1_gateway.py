import json
from pathlib import Path

import pytest

from mini1 import mapping
from mini1.gateway import (Gateway, GatewayError, NotAllowed, REQUIRED_TOOLS, ToolResult,
                           build_allowed_tools, is_write_style)
from mini1.transport import FixtureTransport

FIX = Path(__file__).resolve().parent.parent.parent / "fixtures" / "real"
KEY = "SECRET-API-KEY-123"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))["structured_content"]


def summary(exp_id):
    return mapping.to_experiment_summary(load(f"call_get_experiment_{exp_id}.json"), 119158, "Development")


# ---------- mapping ----------
def test_mapping_computed_results():
    snap = mapping.to_snapshot(summary(438), load("call_get_experiment_438.json"),
                               load("call_get_experiment_exposures_438.json"),
                               load("call_get_experiment_results_438.json"), "now")
    assert snap.results_computed and snap.results_as_of == "2026-11-24T18:19:50.209984Z"
    assert snap.excluded_identities == 0
    assert snap.srm_warning is None and snap.metrics[0].collecting_data is None
    m = snap.metrics[0]
    assert m.metric_name == "Payment Success Rate" and m.expected_direction == "increase"
    ctrl = next(a for a in m.arms if a.is_control)
    v2 = next(a for a in m.arms if a.variation == "Variant_2")
    assert ctrl.exposures == 502 and ctrl.lift is None
    assert v2.exposures == 500 and v2.metric_value == pytest.approx(282 / 500)
    assert v2.lift == pytest.approx(0.04475276752767524) and v2.win_probability == pytest.approx(0.77377005)


def test_mapping_null_results():
    snap = mapping.to_snapshot(summary(410), load("call_get_experiment_410.json"),
                               load("call_get_experiment_exposures_410.json"),
                               load("call_get_experiment_results_410.json"), "now")
    assert snap.results_computed is False and snap.metrics == []
    assert any("null" in n for n in snap.notes)


def test_mapping_missing_fields_never_fabricated():
    s = mapping.to_experiment_summary({"id": 1})
    assert s.name is None and s.status is None and s.feature_name is None
    snap = mapping.to_snapshot(s, None, None, None, "now")
    assert snap.results_computed is False and "details missing" in snap.notes


def test_mapping_partial_results_payload():
    res = {"results": {"as_of": "x", "payload": {"metrics": [{"metric_id": 9, "variants": {"control": {"n": 0, "sum": 0}}}]}}}
    snap = mapping.to_snapshot(summary(438), None, None, res, "now")
    arm = snap.metrics[0].arms[0]
    assert arm.metric_value is None and arm.exposures == 0 and arm.lift is None


# ---------- gateway ----------
class Fake:
    def __init__(self, results):
        self.results, self.calls = list(results), 0

    def list_tools(self):
        return {}

    def call_tool(self, name, args, timeout):
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def close(self):
        pass


def ok(data=None):
    return ToolResult(False, data or {}, "{}", {"content": []})


def err(text):
    return ToolResult(True, None, text, {})


def gw(results, **kw):
    f = Fake(results)
    return f, Gateway(f, sorted(REQUIRED_TOOLS), secrets=[KEY], sleep=lambda s: None, **kw)


def test_write_tools_refused_even_if_they_exist():
    tools = load_full_tools()
    allowed, missing = build_allowed_tools(tools)
    assert not missing and set(allowed) == REQUIRED_TOOLS
    writes = [t["name"] for t in tools["tools"] if is_write_style(t["name"])]
    assert writes, "fixture should contain write tools"
    g = Gateway(FixtureTransport(FIX), allowed)
    for w in writes:
        with pytest.raises(NotAllowed):
            g.call(w, {})
    assert not any(is_write_style(a) for a in allowed)
    with pytest.raises(ValueError):
        Gateway(FixtureTransport(FIX), ["create_experiment"])


def load_full_tools():
    return json.loads((FIX / "tools_list.json").read_text(encoding="utf-8"))


def test_allowlist_requires_read_only_hint():
    tools = {"tools": [{"name": n, "annotations": {"read_only_hint": False}} for n in REQUIRED_TOOLS]}
    allowed, missing = build_allowed_tools(tools)
    assert allowed == [] and set(missing) == REQUIRED_TOOLS


def test_retry_on_timeout_then_give_up():
    f, g = gw([TimeoutError()] * 3)
    with pytest.raises(GatewayError):
        g.call("get_experiment", {"experiment_id": 1})
    assert f.calls == 3


def test_retry_5xx_then_success():
    f, g = gw([err("HTTP error 503: x"), ok({"a": 1})])
    assert g.call("get_experiment", {}).data == {"a": 1} and f.calls == 2


@pytest.mark.parametrize("code", [401, 403, 404, 429])
def test_no_retry_on_4xx(code):
    f, g = gw([err(f"HTTP error {code}: nope")])
    with pytest.raises(GatewayError) as e:
        g.call("get_experiment", {})
    assert f.calls == 1 and e.value.status == code


def test_api_key_redacted():
    f, g = gw([err(f"HTTP error 401: bad {KEY}")])
    with pytest.raises(GatewayError) as e:
        g.call("get_experiment", {})
    assert KEY not in str(e.value)
    f, g = gw([RuntimeError(f"boom {KEY}")] * 3)
    with pytest.raises(GatewayError) as e:
        g.call("get_experiment", {})
    assert KEY not in str(e.value)


def test_results_cached_within_5_minutes():
    t = [0.0]
    f = Fake([ok({"n": 1}), ok({"n": 2})])
    g = Gateway(f, sorted(REQUIRED_TOOLS), clock=lambda: t[0])
    a = g.call("get_experiment_results", {"experiment_id": 1})
    b = g.call("get_experiment_results", {"experiment_id": 1})
    assert a is b and f.calls == 1
    t[0] = 301
    assert g.call("get_experiment_results", {"experiment_id": 1}).data == {"n": 2}


def test_fixture_fixtures_hold_no_master_key(master_key):
    for p in FIX.glob("*.json"):
        assert master_key not in p.read_text(encoding="utf-8")
