from guardian import doctor
from guardian.gateway import toolpolicy as tp

TOOLS = doctor.load_tools()

def test_54_tools_31_read():
    c = tp.classify(TOOLS)
    assert len(c) == 54 and sum(v == "READ" for v in c.values()) == 31

def test_doctor_tool_checks_pass():
    assert all(ok for n, ok, _ in doctor.check_tools(TOOLS) if n != "no_end_experiment_tool")

def test_missing_annotation_is_write():
    assert not tp.is_read_only({"name": "x"})
    assert not tp.is_read_only({"name": "x", "annotations": {}})

def test_write_not_on_allowlist_refused():
    t = next(t for t in TOOLS if t["name"] == "update_project")
    ok, why = tp.may_call("update_project", t)
    assert not ok and why == "write_not_allowlisted"

def test_allowlisted_write_allowed_and_unknown_refused():
    t = next(t for t in TOOLS if t["name"] == "publish_environment_feature_version")
    assert tp.may_call(t["name"], t)[0]
    assert not tp.may_call("nope", None)[0]

def test_read_tool_outside_allowlist_refused():
    t = next(t for t in TOOLS if t["name"] == "list_organization_invites")
    assert not tp.may_call(t["name"], t)[0]


def test_update_experiment_not_writable():
    assert "update_experiment" not in tp.WRITE_ALLOWLIST

def test_mgmt_routes_build():
    from guardian.gateway import mgmt_api as m
    assert m.build("experiment_complete", environment_api_key="K", experiment_id=5) == ("POST", "/api/v1/environments/K/experiments/5/complete/")
    assert m.build("feature_delete", project_pk=1, id=2)[0] == "DELETE"


def test_may_read_rejects_every_write_tool():
    for t in TOOLS:
        if not tp.is_read_only(t):
            assert not tp.may_read(t["name"], t)[0], t["name"]
