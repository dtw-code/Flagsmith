import copy
import logging
from datetime import datetime, timedelta, timezone

import pytest

from guardian import approvals
from guardian.gateway import mgmt_api as mgmt_routes, toolpolicy
from guardian.adapters.fakes import RecordingBackend
from guardian.gateway import WRITE_REGISTRY, Gateway, GatewayError, NeedsReconcile, Refused
from guardian.sources import ToolResult, err
from guardian.store import audit
from tests.helpers import CANARY, DEV_ID, PROD_ID, SECRET, Crash, actions, db_bytes, make_gateway, plan, token_for

PID = "prop_t1"
BIND = {"version_uuid": "uuid-1"}


def go(gw, plan_, step=1, token=..., **kw):
    token = token_for(plan_) if token is ... else token
    return gw.write(plan=plan_, step_no=step, token=token, proposal_id=PID, evidence_hash="evh", bindings=BIND, **kw)


def refused_code(gw, plan_, step=1, token=..., **kw):
    with pytest.raises(Refused) as e:
        go(gw, plan_, step, token, **kw)
    return e.value.code


# ----------------------------------------------------------------------------------- tokens
def test_write_without_token_is_refused_and_logged(tmp_path):
    gw, conn, _, be = make_gateway(tmp_path, mode="live")
    assert refused_code(gw, plan(), token=None) == "NO_TOKEN"
    assert not be["mgmt"].calls
    rows = actions(conn, f"{PID}:1")
    assert [r["status"] for r in rows] == ["FAILED"] and rows[0]["error"] == "REFUSED:NO_TOKEN"
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='WRITE_REFUSED'").fetchone()[0] == 1


@pytest.mark.parametrize("mutate,expected", [
    ("expired", "EXPIRED"), ("scope", "STEP_OUT_OF_SCOPE"), ("gate", "WRONG_GATE"), ("proposal", "WRONG_PROPOSAL"),
    ("evidence", "EVIDENCE_HASH_MISMATCH"), ("secret", "BAD_SIGNATURE"), ("garbage", "BAD_FORMAT")])
def test_bad_tokens_are_refused(tmp_path, mutate, expected):
    gw, conn, _, be = make_gateway(tmp_path, mode="live")
    p = plan()
    tok = {
        "expired": lambda: token_for(p, now=datetime.now(timezone.utc) - timedelta(hours=3), ttl=60),
        "scope": lambda: token_for(p, scope=(2, 3)),
        "gate": lambda: token_for(p, gate="A3"),
        "proposal": lambda: token_for(p, proposal_id="prop_x"),
        "evidence": lambda: token_for(p, evidence_hash="stale"),
        "secret": lambda: token_for(p, secret="another-secret-0123456789"),
        "garbage": lambda: "not.a.token",
    }[mutate]()
    assert refused_code(gw, p, token=tok) == expected
    assert not be["mgmt"].calls


def test_plan_changed_after_approval_is_refused(tmp_path):
    gw, _, _, be = make_gateway(tmp_path, mode="live")
    approved = plan()
    tok = token_for(approved)
    tampered = copy.deepcopy(approved)
    tampered[0]["args"]["body"]["rollout_variant"] = 99          # the plan the gateway receives differs from the approved one
    assert refused_code(gw, tampered, token=tok) == "PLAN_HASH_MISMATCH"
    assert not be["mgmt"].calls


def test_nonce_cannot_be_replayed(tmp_path):
    gw, conn, _, _ = make_gateway(tmp_path)                      # dry-run consumes the nonce too
    p = plan()
    tok = token_for(p)
    assert go(gw, p, token=tok).status == "DRY_RUN"
    assert refused_code(gw, p, token=tok) == "NONCE_REUSED"


def test_one_token_can_cover_several_steps_once_each(tmp_path):
    gw, _, _, be = make_gateway(tmp_path, mode="live")
    p = plan()
    tok = token_for(p)
    for n in (1, 2, 3):
        assert go(gw, p, n, tok).status == "SUCCEEDED"
    assert len(be["mgmt"].calls) == 1 and len(be["mcp"].calls) == 2


# ----------------------------------------------------------------------------------- dry run and live
def test_default_mode_is_dry_run(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path)
    assert gw.mode == "dry_run"


def test_dry_run_plans_but_does_not_call(tmp_path):
    gw, conn, _, be = make_gateway(tmp_path)
    res = go(gw, plan())
    assert res.status == "DRY_RUN" and not be["mgmt"].calls
    row = actions(conn, f"{PID}:1")[0]
    assert (row["status"], row["dry_run"]) == ("PLANNED", 1)


def test_live_logs_started_before_and_succeeded_after(tmp_path):
    seen = {}

    def spy(tool, args):
        seen["rows"] = [r["status"] for r in actions(conn, f"{PID}:1")]      # state at the moment of the call
        return None
    be = {"mcp": RecordingBackend(), "mgmt": RecordingBackend(fail=spy)}
    gw, conn, _, _ = make_gateway(tmp_path, mode="live", backends=be)
    res = go(gw, plan())
    assert seen["rows"] == ["STARTED"]                                      # I8: STARTED is on disk before the call
    assert [r["status"] for r in actions(conn, f"{PID}:1")] == ["STARTED", "SUCCEEDED"]
    assert res.status == "SUCCEEDED" and res.result_ref.startswith("sha256:") and res.actor == "human:test"


def test_executed_args_come_from_the_plan_with_bindings_and_injected_key(tmp_path):
    gw, _, source, be = make_gateway(tmp_path, mode="live")
    p = plan()
    go(gw, p, 1)
    tool, args = be["mgmt"].calls[0]
    dev_key = next(k for k, v in source.env_keys.items() if v == DEV_ID)
    assert tool == "experiment_complete" and args["environment_api_key"] == dev_key and args["body"]["rollout_variant"] == 50010
    go(gw, p, 3)
    assert be["mcp"].calls[0] == ("publish_environment_feature_version",
                                  {"environment_pk": DEV_ID, "feature_pk": 400001, "id": "uuid-1"})


def test_missing_binding_is_refused(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path, mode="live")
    p = plan()
    with pytest.raises(Refused) as e:
        gw.write(plan=p, step_no=3, token=token_for(p), proposal_id=PID, evidence_hash="evh", bindings={})
    assert e.value.code == "BINDING_MISSING"


# ----------------------------------------------------------------------------------- idempotency and crashes
def test_completed_step_is_skipped_not_repeated(tmp_path):
    gw, conn, _, be = make_gateway(tmp_path, mode="live")
    p = plan()
    tok = token_for(p)
    first = go(gw, p, 1, tok)
    again = go(gw, p, 1, tok)                                    # even with the used token: nothing is written
    assert again.status == "SKIPPED" and again.result_ref == first.result_ref and len(be["mgmt"].calls) == 1
    assert [r["status"] for r in actions(conn, f"{PID}:1")] == ["STARTED", "SUCCEEDED", "SKIPPED"]


def test_crash_between_started_and_outcome_needs_reconcile(tmp_path):
    def crash(tool, args):
        raise Crash()
    be = {"mcp": RecordingBackend(), "mgmt": RecordingBackend(fail=crash)}
    gw, conn, _, _ = make_gateway(tmp_path, mode="live", backends=be)
    p = plan()
    tok = token_for(p)
    with pytest.raises(Crash):
        go(gw, p, 1, tok)
    assert [r["status"] for r in actions(conn, f"{PID}:1")] == ["STARTED"]
    with pytest.raises(NeedsReconcile):                          # never blindly repeated
        go(gw, p, 1, tok)
    be["mgmt"].fail = None
    res = go(gw, p, 1, tok, resume=True)                         # reconcile decided it did not take effect
    assert res.status == "SUCCEEDED" and len(be["mgmt"].calls) == 2
    assert conn.execute("SELECT COUNT(*) FROM token_uses WHERE step_no=1").fetchone()[0] == 1


def test_backend_error_is_recorded_and_redacted(tmp_path):
    be = {"mcp": RecordingBackend(), "mgmt": RecordingBackend(
        fail=lambda t, a: err(401, "Unauthorized", f"Valid Master API Key not found. Api-Key {CANARY}"))}
    gw, conn, _, _ = make_gateway(tmp_path, mode="live", backends=be)
    with pytest.raises(GatewayError) as e:
        go(gw, plan())
    assert e.value.code == "AUTH" and CANARY not in str(e.value)
    row = actions(conn, f"{PID}:1")[-1]
    assert row["status"] == "FAILED" and CANARY not in row["error"]


def test_backend_exception_is_recorded(tmp_path):
    def boom(tool, args):
        raise RuntimeError("socket closed")
    gw, conn, _, _ = make_gateway(tmp_path, mode="live", backends={"mcp": RecordingBackend(), "mgmt": RecordingBackend(fail=boom)})
    with pytest.raises(GatewayError) as e:
        go(gw, plan())
    assert e.value.code == "BACKEND_ERROR"
    assert [r["status"] for r in actions(conn, f"{PID}:1")] == ["STARTED", "FAILED"]


# ----------------------------------------------------------------------------------- environment and tool rules
def test_production_in_any_plan_step_is_refused_even_with_a_valid_token(tmp_path):
    gw, _, _, be = make_gateway(tmp_path, mode="live")
    p = plan()
    p[1]["args"]["environment_pk"] = PROD_ID                   # step 2 names Production, we execute harmless step 1
    assert refused_code(gw, p, 1) == "ENV_NOT_ALLOWED"
    assert not be["mgmt"].calls and not be["mcp"].calls


def test_production_environment_key_is_refused(tmp_path):
    gw, _, source, _ = make_gateway(tmp_path, mode="live")
    prod_key = next(k for k, v in source.env_keys.items() if v == PROD_ID)
    p = plan()
    p[0]["args"]["environment_id"] = PROD_ID
    assert refused_code(gw, p, 1) == "ENV_NOT_ALLOWED"
    p = plan()
    p[1]["args"] = {"environment_api_key": prod_key, "feature_pk": 1}
    assert refused_code(gw, p, 2) == "PLAN_HAS_SECRET"         # keys do not belong in plans at all


def test_unknown_environment_fails_closed(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path, mode="live")
    p = plan()
    p[0]["args"]["environment_id"] = 424242
    assert refused_code(gw, p, 1) == "ENV_NOT_ALLOWED"
    p = plan()
    del p[0]["args"]["environment_id"]
    assert refused_code(gw, p, 1) == "ENV_REQUIRED"


def test_empty_allowed_environments_refuses_everything(tmp_path):
    from dataclasses import replace
    gw, _, _, _ = make_gateway(tmp_path)
    gw.policy = replace(gw.policy, allowed_environments=())
    assert refused_code(gw, plan(), 1) == "ENV_NOT_ALLOWED"


@pytest.mark.parametrize("backend,tool", [("mcp", "update_project"), ("mcp", "create_feature"), ("mcp", "list_experiments"),
                                          ("mcp", "no_such_tool"), ("mgmt", "experiment_start"), ("mgmt", "nope"),
                                          ("shell", "rm"), ("mcp", "update_experiment")])
def test_tools_outside_the_allow_list_are_refused(tmp_path, backend, tool):
    gw, _, _, _ = make_gateway(tmp_path, mode="live")
    p = [{"n": 1, "backend": backend, "tool": tool, "args": {"environment_pk": DEV_ID}, "reversible": True}]
    assert refused_code(gw, p, 1) == "TOOL_NOT_ALLOWED"


def test_read_annotated_tool_cannot_be_used_as_a_write(tmp_path):
    tools = {t["name"]: copy.deepcopy(t) for t in __import__("guardian.doctor", fromlist=["x"]).load_tools()}
    tools["publish_environment_feature_version"]["annotations"]["read_only_hint"] = True
    gw, _, _, _ = make_gateway(tmp_path, mode="live", tools=tools)
    assert refused_code(gw, plan(), 3) == "TOOL_NOT_ALLOWED"


def test_missing_annotation_is_treated_as_write_so_allow_list_decides(tmp_path):
    tools = {t["name"]: copy.deepcopy(t) for t in __import__("guardian.doctor", fromlist=["x"]).load_tools()}
    tools["publish_environment_feature_version"]["annotations"] = None
    gw, _, _, _ = make_gateway(tmp_path, mode="live", tools=tools)
    assert go(gw, plan(), 3).status == "SUCCEEDED"            # on the write allow-list: fine
    tools["update_project"]["annotations"] = None
    assert not toolpolicy.may_call("update_project", tools["update_project"])[0]   # not listed: refused


def test_gate_must_match_the_step(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path, mode="live")
    p = [{"n": 1, "backend": "mgmt", "tool": "feature_delete", "args": {"project_pk": 55611, "id": 400001}, "reversible": False}]
    assert refused_code(gw, p, 1, token_for(p, gate="A1", scope=(1,))) == "WRONG_GATE"   # deleting a flag needs A4
    assert go(gw, p, 1, token_for(p, gate="A4", scope=(1,))).status == "SUCCEEDED"


def test_kill_switch_stops_writes(tmp_path):
    gw, _, _, be = make_gateway(tmp_path, mode="live")
    (tmp_path / ".guardian_stop").write_text("stop")
    assert refused_code(gw, plan(), 1) == "KILL_SWITCH"
    assert not be["mgmt"].calls


def test_plan_may_not_contain_secrets(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path, mode="live")
    p = plan()
    p[0]["args"]["body"]["note"] = f"key is {CANARY}"
    assert refused_code(gw, p, 1) == "PLAN_HAS_SECRET"


def test_live_mode_needs_a_backend_and_allowed_environments(tmp_path):
    gw, _, _, _ = make_gateway(tmp_path, mode="live", backends={})
    assert refused_code(gw, plan(), 1) == "NO_BACKEND"
    with pytest.raises(ValueError):
        make_gateway(tmp_path, mode="yolo")


def test_registry_matches_the_verified_lists():
    assert {t for b, t in WRITE_REGISTRY if b == "mcp"} <= toolpolicy.WRITE_ALLOWLIST
    assert {t for b, t in WRITE_REGISTRY if b == "mgmt"} <= mgmt_routes.ALLOWED
    assert "experiment_start" not in {t for _, t in WRITE_REGISTRY}


# ----------------------------------------------------------------------------------- secrets never persist
def test_secrets_never_reach_database_or_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    be = {"mcp": RecordingBackend(), "mgmt": RecordingBackend(responses={"experiment_complete": {"echo": f"Api-Key {CANARY}"}})}
    gw, conn, source, _ = make_gateway(tmp_path, mode="live", backends=be)
    dev_key = next(k for k, v in source.env_keys.items() if v == DEV_ID)
    p = plan()
    token = token_for(p)
    go(gw, p, 1, token)
    gw.read("get_experiment", {"environment_api_key": dev_key, "experiment_id": 9001})
    with pytest.raises(GatewayError):
        gw.read("get_experiment", {"environment_api_key": dev_key, "experiment_id": 1})
    raw = db_bytes(conn, tmp_path / "guardian.db")
    for secret in (CANARY, dev_key, SECRET, token.split(".")[1]):
        assert secret.encode() not in raw, f"{secret[:6]}... leaked into the database"
    assert dev_key not in caplog.text and CANARY not in caplog.text
    tags = [r["args_redacted_json"] for r in actions(conn) if r["tool"] == "get_experiment"]
    assert tags and all("<env-key:" in t for t in tags)
    assert audit.verify(conn).ok


# ------------------------------------------- the Production tripwire follows policy, not a constant
def test_a_declared_production_environment_is_refused_by_id():
    """`PRODUCTION_ENV_ID` is one id from one Flagsmith account. On any other project the
    last-resort check was comparing against a number that does not exist there."""
    from guardian.adapters.live import LiveWriteRefused, McpWriteBackend

    class _C:
        def call(self, tool, args):
            raise AssertionError("the guard must refuse before anything is sent")

    be = McpWriteBackend(_C(), allowed_envs=(121707,), production_envs=(121708,))
    res = be.call("create_environment_feature_version", {"environment_pk": 121708, "feature_pk": 1})
    assert not res.ok and "121708" in res.text


def test_the_legacy_constant_still_refuses_when_policy_declares_nothing():
    from guardian.adapters.live import McpWriteBackend
    from guardian.setup.config import PRODUCTION_ENV_ID

    class _C:
        def call(self, tool, args):
            raise AssertionError("the guard must refuse before anything is sent")

    be = McpWriteBackend(_C(), allowed_envs=(119158,))
    res = be.call("create_environment_feature_version", {"environment_pk": PRODUCTION_ENV_ID, "feature_pk": 1})
    assert not res.ok and str(PRODUCTION_ENV_ID) in res.text


def test_production_in_the_allow_list_refuses_every_write_by_declaration():
    from guardian.adapters.live import McpWriteBackend

    class _C:
        def call(self, tool, args):
            raise AssertionError("the guard must refuse before anything is sent")

    be = McpWriteBackend(_C(), allowed_envs=(121707, 121708), production_envs=(121708,))
    res = be.call("create_environment_feature_version", {"environment_pk": 121707, "feature_pk": 1})
    assert not res.ok and "in allowed_environments" in res.text
