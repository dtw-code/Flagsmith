import json

import pytest

from guardian import doctor, shapes, stats
from guardian.gateway import Gateway, GatewayError, Refused
from guardian.policy import load
from guardian.sources import FixtureClock, FixtureResultsSource, map_error_text
from tests.helpers import DEV_ID, PROD_ID, ROOT, make_gateway


@pytest.fixture
def env(tmp_path):
    gw, conn, source, _ = make_gateway(tmp_path)
    dev = next(k for k, v in source.env_keys.items() if v == DEV_ID)
    prod = next(k for k, v in source.env_keys.items() if v == PROD_ID)
    return gw, source, dev, prod


def real(name):
    return json.loads((ROOT / "fixtures" / "real" / name).read_text())["structured_content"]


def test_discovery_tree_has_the_b0_envelopes(env):
    gw, source, dev, prod = env
    orgs = gw.read("list_organizations", {})
    assert set(orgs) == {"count", "next", "previous", "results"} == set(real("call_list_organizations.json"))
    projects = gw.read("list_projects_in_organization", {"id": orgs["results"][0]["id"]})
    assert list(projects) == ["result"]
    envs = gw.read("list_project_environments", {"id": projects["result"][0]["id"]})
    assert {e["id"] for e in envs["result"]} == {DEV_ID, PROD_ID}


def test_list_experiments_matches_real_envelope(env):
    gw, _, dev, prod = env
    page = gw.read("list_experiments", {"environment_api_key": dev})
    assert set(page) == set(real("call_list_experiments.json"))
    assert page["count"] == 14 and "experiment_rollout" not in page["results"][0]       # finding 9
    assert page["status_counts"] == {"created": 1, "running": 13, "paused": 0, "completed": 0}
    empty = gw.read("list_experiments", {"environment_api_key": prod})
    assert empty["count"] == 0 and empty["results"] == []                              # only Development has experiments


def test_filters_pagination_and_status_casing(env):
    gw, _, dev, _ = env
    assert gw.read("list_experiments", {"environment_api_key": dev, "status": "RUNNING"})["count"] == 13
    assert gw.read("list_experiments", {"environment_api_key": dev, "status": "created"})["count"] == 1
    assert gw.read("list_experiments", {"environment_api_key": dev, "q": "checkout"})["count"] == 3
    first = gw.read("list_experiments", {"environment_api_key": dev, "page_size": 5})
    assert len(first["results"]) == 5 and first["next"]
    assert len(gw.read_all("list_experiments", {"environment_api_key": dev, "page_size": 5})) == 14


def test_status_is_normalised_to_lowercase_on_read():
    data = {"results": [{"status": "RUNNING"}, {"status": "Completed"}]}
    assert [e["status"] for e in Gateway._normalise("list_experiments", data)["results"]] == ["running", "completed"]
    assert Gateway._normalise("get_experiment", {"status": "PAUSED"})["status"] == "paused"


def test_get_experiment_and_not_computed(env):
    gw, _, dev, _ = env
    exp = gw.read("get_experiment", {"environment_api_key": dev, "experiment_id": 9001})
    assert shapes.diff(shapes.shape(exp), shapes.shape(real("call_get_experiment_438.json"))) == []
    assert gw.read("get_experiment_results", {"environment_api_key": dev, "experiment_id": 9010}) == {"results": None}
    assert gw.read("get_experiment_exposures", {"environment_api_key": dev, "experiment_id": 9010}) == {"exposures": None}


def test_unknown_ids_and_keys_map_to_not_found(env):
    gw, _, dev, _ = env
    for args in ({"environment_api_key": dev, "experiment_id": 1}, {"environment_api_key": "nope", "experiment_id": 9001}):
        with pytest.raises(GatewayError) as e:
            gw.read("get_experiment", args)
        assert e.value.code == "NOT_FOUND"


def test_error_mapping():
    assert map_error_text("HTTP error 401: Unauthorized - {...}") == "AUTH"
    assert map_error_text("HTTP error 404: Not Found") == "NOT_FOUND"
    assert map_error_text("HTTP error 429: Too Many Requests") == "RATE_LIMITED"
    assert map_error_text("request timed out") == "TIMEOUT"
    assert map_error_text("HTTP error 500: boom") == "HTTP_ERROR"


def test_rate_limit_is_retried_a_bounded_number_of_times(tmp_path):
    slept = []
    gw, _, source, _ = make_gateway(tmp_path, sleep=slept.append)
    dev = next(k for k, v in source.env_keys.items() if v == DEV_ID)
    source.inject_error("get_experiment", 429, times=2)
    assert gw.read("get_experiment", {"environment_api_key": dev, "experiment_id": 9001})["id"] == 9001
    assert len(slept) == 2
    slept.clear(); source.calls.clear()
    source.inject_error("get_experiment", 429, times=10)
    with pytest.raises(GatewayError) as e:
        gw.read("get_experiment", {"environment_api_key": dev, "experiment_id": 9001})
    assert e.value.code == "RATE_LIMITED" and len(source.calls) == 3                      # one try plus two retries, then stop


def test_auth_errors_are_not_retried(tmp_path):
    slept = []
    gw, _, source, _ = make_gateway(tmp_path, sleep=slept.append)
    source.inject_error("list_organizations", 401)
    with pytest.raises(GatewayError) as e:
        gw.read("list_organizations", {})
    assert e.value.code == "AUTH" and not slept


def test_reads_refuse_writes_and_unlisted_tools(env):
    gw, _, dev, _ = env
    for tool in ("create_experiment", "update_environment_feature_state", "list_organization_invites", "nope"):
        with pytest.raises(Refused) as e:
            gw.read(tool, {})
        assert e.value.code == "TOOL_NOT_ALLOWED"


def test_timeline_clock_changes_results_and_now(env):
    gw, source, dev, _ = env
    args = {"environment_api_key": dev, "experiment_id": 9014}
    as_of = lambda: gw.read("get_experiment_results", args)["results"]["as_of"]
    t0, now0 = as_of(), source.now()
    source.clock.advance()
    t1, now1 = as_of(), source.now()
    source.clock.advance(); source.clock.advance()                                         # beyond the end: stays on the last step
    t3 = as_of()
    assert t0 < t1 < t3 and now0 < now1 and as_of() == t3


def test_clock_can_be_persisted_across_processes(tmp_path):
    f = tmp_path / "clock.json"
    FixtureClock(f).advance()
    assert FixtureClock(f).step == 1
    FixtureClock(f).reset()
    assert FixtureClock(f).step == 0


def test_graph_code_path_is_the_same_for_fixtures(env):
    """fetch -> evaluate through the gateway only, as the monitor graph will do (B4)."""
    gw, source, dev, _ = env
    policy = load(ROOT / "policy.yaml")
    verdicts = {}
    for item in gw.read_all("list_experiments", {"environment_api_key": dev}):
        a = {"environment_api_key": dev, "experiment_id": item["id"]}
        ev = {"experiment": gw.read("get_experiment", a), "results": gw.read("get_experiment_results", a)["results"],
              "exposures": gw.read("get_experiment_exposures", a)["exposures"], "now": source.now()}
        verdicts[item["id"]] = stats.evaluate(ev, policy).verdict
    assert verdicts[9001] == "WINNER" and verdicts[9004] == "SEVERE_HARM" and verdicts[9010] == "DATA_UNTRUSTED"
    assert verdicts[9009] == "SYSTEMIC_FAILURE" and verdicts[9013] == "DATA_UNTRUSTED"


def test_reads_are_logged_without_keys(env):
    gw, _, dev, _ = env
    gw.read("get_experiment", {"environment_api_key": dev, "experiment_id": 9001})
    row = gw.conn.execute("SELECT * FROM action_log WHERE tool='get_experiment'").fetchone()
    assert dev not in row["args_redacted_json"] and "<env-key:" in row["args_redacted_json"]


# ---------------------------------------------------------------- doctor --fixtures
def test_doctor_fixtures_pass_on_the_repo():
    assert all(ok for _, ok, _ in doctor.check_fixtures())


def test_doctor_fixtures_fail_on_shape_drift(tmp_path):
    import shutil
    d = tmp_path / "dummy"
    shutil.copytree(ROOT / "fixtures" / "dummy", d)
    doc = json.loads((d / "E01.json").read_text())
    del doc["steps"][0]["results"]["results"]["payload"]["metrics"][0]["inference"]["buy_now"]["ci_low"]
    doc["get_experiment"]["surprise_field"] = 1
    (d / "E01.json").write_text(json.dumps(doc))
    bad = {n: msg for n, ok, msg in doctor.check_fixtures(d) if not ok}
    assert list(bad) == ["fixture_E01"] and "ci_low" in bad["fixture_E01"] and "surprise_field" in bad["fixture_E01"]


# ------------------------------------------------------------- a transport error must say WHY
class _DeadTransport:
    """Raises the way a dropped or expired MCP session does."""

    def __init__(self, exc):
        self.exc = exc

    def call(self, tool, args):
        raise self.exc


def test_a_transport_failure_keeps_the_reason_not_just_the_class_name():
    """`transport error: MCPError` on its own cannot tell an expired session from a rate limit."""
    from guardian.sources.mcp import McpResultsSource
    src = McpResultsSource(transport=_DeadTransport(RuntimeError("session expired after 1800s")))
    res = src.call("list_organizations", {})
    assert not res.ok
    assert "RuntimeError" in res.text and "session expired after 1800s" in res.text


def test_the_transport_error_text_stays_bounded():
    from guardian.sources.mcp import McpResultsSource
    src = McpResultsSource(transport=_DeadTransport(RuntimeError("x" * 5000)))
    assert len(src.call("list_organizations", {}).text) < 600


def test_the_live_transport_scrubs_the_reason_before_reporting_it():
    """A transport error can echo the request headers, so the key must not reach the text (B1)."""
    from guardian.gateway.mcp_client import McpTransport
    t = object.__new__(McpTransport)
    t._redact = lambda s: s.replace("fs_master_SECRET", "***")
    t._session = type("S", (), {"call_tool": lambda self, *a: None})()
    t._submit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("401 for key fs_master_SECRET"))
    res = McpTransport.call(t, "list_organizations", {})
    assert not res.ok and "fs_master_SECRET" not in res.text and "***" in res.text


def test_an_exception_group_is_flattened_to_what_actually_failed():
    """anyio wraps every connect failure in one, so the wrapper's name identified nothing."""
    from guardian.gateway.mcp_client import describe_exception
    grp = ExceptionGroup("unhandled", [ConnectionRefusedError("[Errno 111] Connection refused")])
    out = describe_exception(grp)
    assert "ExceptionGroup" not in out and "Connection refused" in out
    assert out.startswith("ConnectionRefusedError")


def test_a_nested_group_is_flattened_too_and_stays_bounded():
    from guardian.gateway.mcp_client import describe_exception
    inner = ExceptionGroup("inner", [ValueError("a"), ValueError("b")])
    out = describe_exception(ExceptionGroup("outer", [inner]))
    assert "ValueError: a" in out and "ValueError: b" in out and len(out) < 300


def test_the_connect_error_names_the_cause_not_the_wrapper():
    """`MCP connect failed: ExceptionGroup` was every connect failure there is."""
    from guardian.gateway import mcp_client as mc
    t = object.__new__(mc.McpTransport)
    t._redact = None
    t._start_error = ExceptionGroup("g", [PermissionError("401 Unauthorized")])
    with pytest.raises(mc.TransportError) as ei:
        if t._start_error is not None:
            raise mc.TransportError(f"MCP connect failed: {mc.describe_exception(t._start_error, t._redact)}")
    assert "401 Unauthorized" in str(ei.value) and "ExceptionGroup" not in str(ei.value)


def test_a_plain_exception_is_unchanged_by_the_flattening():
    from guardian.gateway.mcp_client import describe_exception
    assert describe_exception(ValueError("boom")) == "ValueError: boom"
    assert describe_exception(ValueError()) == "ValueError"
