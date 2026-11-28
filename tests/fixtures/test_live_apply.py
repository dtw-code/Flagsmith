"""P6-P9 on the real write path (plan I8), against a stub Flagsmith instead of the network.

The real pieces are in the loop: `MgmtBackend` builds the verified Management API call, `McpResultsSource` reads the
state back, and the proposal graph decides. What is faked is only the server, so the one irreversible call in the
system (`experiment_complete`, `D-2B-06`) can be exercised without ending anything real.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from guardian import doctor
from guardian.adapters.live import LiveProber, LiveWriteRefused, MgmtBackend
from guardian.channels.base import RecordingChannel
from guardian.channels.scripted import ScriptedChannel
from guardian.gateway import Gateway
from guardian.gateway.mcp_client import FixtureTransport
from guardian.gateway.redact import Redactor
from guardian.graphs.monitor import Runtime, run_monitor
from guardian.policy import load
from guardian.review import run_review
from guardian.sources.base import ToolResult
from guardian.sources.mcp import McpResultsSource
from guardian.store import audit, db
from dataclasses import replace

from tests.helpers import REPLAY_ENV_ID, SECRET, actions

ROOT = Path(__file__).resolve().parent.parent.parent
REPLAY = ROOT / "fixtures" / "replay_661"
DEV_KEY = "fs_test_FAKE_0000"                      # Development's client key in the recorded payloads (already redacted)
DEV_ID = 119158
API_BASE = "https://api.flagsmith.test"
APPROVE = {"decision": "approve", "typed_phrase": "END 661"}


def _now() -> str:
    from guardian import app
    return app._replay_now(str(REPLAY))


class FakeFlagsmith:
    """Reads come from the recording; the verified write routes mutate the experiment the reads then serve."""

    def __init__(self, *, complete_lag: int = 0, complete_status: int = 200):
        self.inner = FixtureTransport(REPLAY)
        self.exp = copy.deepcopy(json.loads((REPLAY / "call_get_experiment_661.json").read_text())["structured_content"])
        self.requests: list[tuple[str, str, dict | None, dict]] = []
        self.complete_lag = complete_lag               # reads that still show the OLD state after complete/ (server lag)
        self.complete_status = complete_status
        self._reads_after_complete = 0
        self._completed_body: dict | None = None

    # ---- the read transport
    def call(self, tool: str, args: dict, timeout: float = 30.0) -> ToolResult:
        if tool == "get_experiment" and args.get("experiment_id") == 661:
            if self._completed_body is not None:
                if self._reads_after_complete >= self.complete_lag:
                    self.exp["status"] = "completed"
                    self.exp["rollout_decision"] = self._completed_body["rollout_decision"]
                    self.exp["rollout_variant"] = self._completed_body.get("rollout_variant")
                self._reads_after_complete += 1
            return ToolResult(True, copy.deepcopy(self.exp), json.dumps(self.exp))
        return self.inner.call(tool, args, timeout)

    # ---- the Management API
    def http(self, method: str, url: str, *, headers: dict, body=None, timeout: float = 60.0) -> tuple[int, str]:
        self.requests.append((method, url, body, headers))
        if url.endswith("/complete/"):
            if self.complete_status != 200:
                return self.complete_status, '{"detail": "boom"}'
            self._completed_body = body
            return 200, json.dumps({"id": 661, "status": "completed"})
        if url.endswith("/rollout/"):
            self.exp["experiment_rollout"]["rollout_percentage"] = body["rollout_percentage"]
            return 200, json.dumps(self.exp["experiment_rollout"])
        return 404, '{"detail": "no such route"}'


class StubProbe:
    """The identity probe's HTTP: every identity is served whatever the experiment now decides."""

    def __init__(self, server: FakeFlagsmith, feature_id: int = 305596):
        self.server, self.feature_id = server, feature_id

    def __call__(self, key: str, identity: str) -> dict:
        exp = self.server.exp
        value = exp["feature"]["initial_value"]
        if exp.get("rollout_decision") == "variant" and exp.get("rollout_variant"):
            value = next(o["string_value"] for o in exp["feature"]["multivariate_options"] if o["id"] == exp["rollout_variant"])
        return {"flags": [{"feature": {"id": self.feature_id}, "feature_state_value": value}]}


def _runtime(tmp_path, server: FakeFlagsmith, *, mode="live", readback_attempts=1, channel=None):
    # The recorded world's own environment, not whichever live project this install points at:
    # `allowed_environments` follows the operator's Flagsmith account, and a replay must not.
    policy = replace(load(ROOT / "policy.yaml"), allowed_environments=(REPLAY_ENV_ID,))
    conn = db.open_db(tmp_path / "live.db", synchronous="NORMAL")
    source = McpResultsSource(transport=server, project_id=55611, fixed_now=_now())
    mgmt = MgmtBackend(API_BASE, "fs_master_FAKE_0000", allowed_envs=tuple(policy.allowed_environments), http=server.http)
    prober = LiveProber("fs_client_FAKE_0000", lambda row: server.exp, fetch=StubProbe(server))
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()}, results_source=source,
                 backends={"mgmt": mgmt}, mode=mode, hmac_secret=SECRET, redactor=Redactor(),
                 env_keys={DEV_KEY: DEV_ID}, kill_switch_path=tmp_path / ".guardian_stop", sleep=lambda s: None)
    rt = Runtime(policy=policy, conn=conn, gateway=gw, channel=channel or RecordingChannel(), source=source,
                 evidence_dir=tmp_path / "evidence", sleep=lambda s: None, wait_between_cycles=False, max_cycles=1,
                 prober=prober, readback_attempts=readback_attempts, readback_wait=0.0)
    return rt, conn


def _proposal(tmp_path, server, **kw):
    rt, conn = _runtime(tmp_path, server, **kw)
    run_monitor(rt)
    row = conn.execute("SELECT * FROM proposals WHERE experiment_id=661").fetchone()
    return rt, conn, dict(row)


# --------------------------------------------------------------------------- the backend builds the verified call
def test_complete_and_rollout_use_the_verified_routes_and_auth():
    server = FakeFlagsmith()
    be = MgmtBackend(API_BASE, "fs_master_FAKE_0000", allowed_envs=(DEV_ID,), http=server.http)
    res = be.call("experiment_rollout", {"environment_id": DEV_ID, "experiment_id": 661, "environment_api_key": DEV_KEY,
                                         "body": {"enabled": True, "rollout_percentage": 0}})
    assert res.ok
    res = be.call("experiment_complete", {"environment_id": DEV_ID, "experiment_id": 661, "environment_api_key": DEV_KEY,
                                          "body": {"rollout_decision": "control"}})
    assert res.ok
    (m1, u1, b1, h1), (m2, u2, b2, h2) = server.requests
    assert (m1, u1) == ("PATCH", f"{API_BASE}/api/v1/environments/{DEV_KEY}/experiments/661/rollout/")
    assert (m2, u2) == ("POST", f"{API_BASE}/api/v1/environments/{DEV_KEY}/experiments/661/complete/")
    assert h2["Authorization"] == "Api-Key fs_master_FAKE_0000" and b2 == {"rollout_decision": "control"}


def test_a_variant_decision_sends_the_option_id():
    """The rollout half of the irreversible call: `rollout_variant` is the multivariate OPTION id (B1)."""
    server = FakeFlagsmith()
    be = MgmtBackend(API_BASE, "k" * 8, allowed_envs=(DEV_ID,), http=server.http)
    assert be.call("experiment_complete", {"environment_id": DEV_ID, "experiment_id": 661, "environment_api_key": DEV_KEY,
                                           "body": {"rollout_decision": "variant", "rollout_variant": 37284}}).ok
    assert server.requests[0][2] == {"rollout_decision": "variant", "rollout_variant": 37284}
    assert server.exp["status"] == "running", "the fake only changes what a read shows, never the plan"


@pytest.mark.parametrize("args,why", [
    ({"environment_id": 119157, "experiment_id": 1, "environment_api_key": DEV_KEY, "body": {}}, "Production"),
    ({"environment_id": 999, "experiment_id": 1, "environment_api_key": DEV_KEY, "body": {}}, "allowed_environments"),
    ({"environment_id": DEV_ID, "experiment_id": 1, "body": {}}, "environment key"),
])
def test_the_backend_refuses_without_sending(args, why):
    server = FakeFlagsmith()
    be = MgmtBackend(API_BASE, "k" * 8, allowed_envs=(DEV_ID,), http=server.http)
    res = be.call("experiment_complete", args)
    assert not res.ok and why in res.text
    assert server.requests == [], "a refused call must not reach the network"


def test_an_unverified_route_is_refused():
    server = FakeFlagsmith()
    be = MgmtBackend(API_BASE, "k" * 8, allowed_envs=(DEV_ID,), http=server.http)
    assert "not a verified Management API route" in be.call("experiment_delete", {}).text
    assert server.requests == []


def test_production_in_allowed_environments_refuses_every_write():
    be = MgmtBackend(API_BASE, "k" * 8, allowed_envs=(119157,), http=FakeFlagsmith().http)
    assert "refusing to write" in be.call("experiment_complete", {"environment_id": 119157, "experiment_id": 1}).text


# --------------------------------------------------------------------------- P6 to P9 end to end
def test_a_live_rollback_ends_the_experiment_and_verifies(tmp_path):
    server = FakeFlagsmith()
    rt, conn, row = _proposal(tmp_path, server)
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "verified", res.get("reason")
    assert db.get_proposal(conn, row["proposal_id"])["status"] == "VERIFIED"
    # contain first, then the irreversible end: order of operations (rule 8)
    assert [u.rsplit("/", 2)[-2] for _, u, _, _ in server.requests] == ["rollout", "complete"]
    assert server.exp["status"] == "completed" and server.exp["rollout_decision"] == "control"
    done = [a for a in actions(conn) if a["idempotency_key"].startswith(row["proposal_id"])]
    assert [a["status"] for a in done] == ["STARTED", "SUCCEEDED", "STARTED", "SUCCEEDED"]
    assert all(a["dry_run"] == 0 for a in done)
    assert audit.verify(conn).ok


def test_nothing_is_sent_without_the_typed_phrase(tmp_path):
    server = FakeFlagsmith()
    rt, conn, row = _proposal(tmp_path, server)
    rt.channel = ScriptedChannel([{"decision": "approve", "typed_phrase": "END 660"}] * 3)
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "invalid"
    assert server.requests == [] and server.exp["status"] == "running"


def test_read_back_waits_for_the_server_before_calling_it_a_mismatch(tmp_path):
    """A real server can lag an irreversible call; one read would report a successful rollback as PARTIAL."""
    server = FakeFlagsmith(complete_lag=2)
    rt, conn, row = _proposal(tmp_path, server, readback_attempts=6)
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "verified"
    retries = conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='READBACK_RETRIED'").fetchone()[0]
    assert retries >= 1


def test_a_server_that_never_shows_the_change_is_partial_not_verified(tmp_path):
    server = FakeFlagsmith(complete_lag=10_000)
    rt, conn, row = _proposal(tmp_path, server, readback_attempts=2)
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "partial" and "expected 'completed'" in res["reason"]
    assert db.get_proposal(conn, row["proposal_id"])["status"] == "PARTIAL"


def test_a_failed_complete_leaves_the_proposal_partial_after_the_contain_step(tmp_path):
    server = FakeFlagsmith(complete_status=500)
    rt, conn, row = _proposal(tmp_path, server)
    rt.channel = ScriptedChannel([APPROVE])
    res = run_review(rt, row["proposal_id"], checkpoint_path=tmp_path / "cp.db")
    assert res["outcome"] == "partial" and "step 2" in res["reason"]
    assert db.get_proposal(conn, row["proposal_id"])["status"] == "PARTIAL"
    assert server.exp["experiment_rollout"]["rollout_percentage"] == 0, "the reversible contain step did take effect"
    assert server.exp["status"] == "running"


# --------------------------------------------------------------------------- the probe reads its map from Flagsmith
def test_the_probe_names_the_variation_from_the_experiment_payload():
    server = FakeFlagsmith()
    p = LiveProber("k" * 8, lambda row: server.exp, fetch=StubProbe(server))
    row = {"experiment_id": 661, "feature_id": 305596, "environment_id": DEV_ID}
    assert p.values_for(row) == {"control": "control", "Variant_1": "high_failure"}
    assert p.serve(row, "guardian-probe-0") == "control"
    server.exp["rollout_decision"], server.exp["rollout_variant"] = "variant", 37284
    assert p.serve(row, "guardian-probe-0") == "Variant_1"


def test_an_unknown_served_value_is_never_a_pass():
    server = FakeFlagsmith()
    server.exp["feature"]["initial_value"] = "renamed"
    p = LiveProber("k" * 8, lambda row: server.exp, fetch=StubProbe(server))
    row = {"experiment_id": 661, "feature_id": 305596, "environment_id": DEV_ID}
    p._values[661] = {"control": "control", "Variant_1": "high_failure"}        # the map read before the rename
    assert p.serve(row, "i") == "?renamed"


def test_the_probe_needs_a_client_key():
    with pytest.raises(LiveWriteRefused):
        LiveProber("", lambda row: {})


# --------------------------------------------------------------------------- the replay may not drive a live write
def test_a_replay_may_not_drive_live_writes(monkeypatch, tmp_path):
    from guardian import app
    monkeypatch.setenv("RESULTS_SOURCE", "mcp")
    monkeypatch.setenv("GUARDIAN_MODE", "live")
    monkeypatch.setenv("GUARDIAN_REPLAY_DIR", str(REPLAY))
    monkeypatch.setenv("GUARDIAN_DB_PATH", str(tmp_path / "x.db"))
    with pytest.raises(app.NotWired, match="staleness gate"):
        app.build_runtime()


# --------------------------------------------------------------------------- the routes are the instance's own
def test_every_route_exists_in_the_instances_openapi_document():
    """The strongest offline proof that a live write would hit a real URL: the route table is checked against the
    OpenAPI document recorded from the instance itself (B1), path and method, not against a memory of the docs."""
    from guardian.gateway import mgmt_api
    spec = json.loads((ROOT / "fixtures" / "real" / "openapi_swagger.json").read_text(encoding="utf-8"))["paths"]
    for name, (method, tmpl, _verified) in mgmt_api.ROUTES.items():
        path = mgmt_api.BASE_PATH + tmpl
        assert path in spec, f"{name}: {path} is not in the instance's OpenAPI document"
        assert method.lower() in spec[path], f"{name}: {path} has no {method}"


def test_a_live_write_to_production_is_refused_by_the_gateway_and_the_backend(tmp_path):
    """The live runtime knows Production's client key (it discovers every environment), so prove the key being
    known is not the same as it being usable: both layers refuse, and nothing reaches the network (`D-I8-05`)."""
    from guardian.gateway import Refused
    server = FakeFlagsmith()
    rt, conn = _runtime(tmp_path, server)
    rt.gateway.env_keys["PHdJeihFuN7pb3DwibkJof"] = 119157           # Production's key, as discovery would register it
    plan = [{"n": 1, "backend": "mgmt", "tool": "experiment_complete", "reversible": False,
             "description": "end it", "args": {"environment_id": 119157, "experiment_id": 1,
                                               "body": {"rollout_decision": "control"}}}]
    with pytest.raises(Refused) as e:
        rt.gateway.write(plan=plan, step_no=1, token="whatever", proposal_id="prop_x", evidence_hash="eh")
    assert e.value.code == "ENV_NOT_ALLOWED"
    assert server.requests == []
    # and the backend refuses on its own, even if the gateway were bypassed
    assert "Production" in rt.gateway.backends["mgmt"].call("experiment_complete", plan[0]["args"]).text
    assert server.requests == []
