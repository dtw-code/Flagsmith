"""Sandbox adapters (B6) against a STUB real world. No network: the stub is a second fake store whose flag and option
ids differ from the dummy experiments', so id translation is tested in both directions. The live run is done by a person."""
import copy
import json

import pytest

from guardian.adapters import sandbox as sb
from guardian.adapters.flagstore import FakeFlagStore
from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.sources import ToolResult, err
from guardian.store import db
from tests.helpers import actions
from tests.live_helpers import make_live

SHIFT = 5_000_000
IDENTS = [f"guardian-probe-{i}" for i in range(20)]


def real_docs(docs):
    out = {}
    for eid, d in docs.items():
        d = copy.deepcopy(d)
        f = d["get_experiment"]["feature"]
        f["id"] += SHIFT
        f["name"] = sb.PREFIX + f["name"]
        for o in f["multivariate_options"]:
            o["id"] += SHIFT
        rollout = d["get_experiment"].get("experiment_rollout")
        if rollout:
            for m in rollout["multivariate_feature_state_values"]:
                m["multivariate_feature_option"] += SHIFT
        out[eid] = d
    return out


class StubServer:
    """What the real MCP server would answer, backed by a second fake store. Records every call."""

    def __init__(self, docs):
        self.store = FakeFlagStore(real_docs(docs))
        for st in self.store.exps.values():
            st.status = "completed"                                  # the real throwaway flag has no experiment override, only its base state
        self.mcp = self.store.backend("mcp")
        self.created: set[str] = set()
        self.calls: list[tuple[str, dict]] = []

    def _feature(self, name):
        for s in self.store.exps.values():
            if s.feature["name"] == name:
                return s.feature

    def call(self, tool, args):
        self.calls.append((tool, copy.deepcopy(args)))
        if tool == "list_project_features":
            f = self._feature(args["search"]) if args["search"] in self.created else None
            return ToolResult(True, {"results": [f] if f else []}, "")
        if tool == "create_feature":
            f = self._feature(args["name"])
            if f is None:
                return err(400, "Bad Request", "unknown throwaway flag in the stub")
            self.created.add(args["name"])
            return ToolResult(True, copy.deepcopy(f), "")
        if tool == "get_environment_feature_version_states":
            return self.store.read(tool, args)
        return self.mcp.call(tool, args)

    def fetch(self, smap, dummy_feature_id):
        """The client-SDK answer for an identity, in the shape of the edge API."""
        info = smap.features[dummy_feature_id]
        eid = next(e for e, s in self.store.exps.items() if s.feature["id"] == info["feature_id"])

        def f(key, identity):
            var = self.store.served(eid, identity)
            return {"flags": [{"feature": {"id": info["feature_id"]}, "feature_state_value": info["values"][var]}]}
        return f


def seeded(tmp_path, experiments=(9001, 9004)):
    rt, conn, source, store = make_live(tmp_path)
    stub = StubServer(source.docs)
    smap = sb.seed(stub, source.docs, project_id=55611, environment_id=119158, experiments=experiments, log=lambda s: None)
    return rt, conn, source, store, stub, smap


def sandbox_world(tmp_path, decisions, experiments=(9001, 9004)):
    rt, conn, source, store, stub, smap = seeded(tmp_path, experiments)
    allowed = tuple(rt.policy.allowed_environments)
    source.overlay = sb.SandboxOverlay(store, stub, smap, allowed)
    rt.gateway.backends["mcp"] = sb.SandboxMcpBackend(stub, smap, allowed)
    rt.shift_v2 = True
    rt.probe_attempts = 2
    run_monitor(rt)
    rt.channel = ScriptedChannel(list(decisions), messages=list(rt.channel.messages))
    return rt, conn, source, store, stub, smap


def pid_for(conn, exp):
    return conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=? ORDER BY created_at DESC", (exp,)).fetchone()[0]


def go(rt, conn, exp, tmp_path):
    rt.prober = sb.EdgeProber(rt.prober_map, "client-key", fetch=rt.prober_fetch)
    return run_review(rt, pid_for(conn, exp), checkpoint_path=tmp_path / "cp.db")


def approve(exp, **kw):
    return {"decision": "approve", "typed_phrase": f"END {exp}", **kw}


# ------------------------------------------------------------------------------------ seed
def test_seed_creates_only_prefixed_flags_and_a_visible_split(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    assert {i["name"] for i in smap.features.values()} == {"guardian_demo_checkout_cta", "guardian_demo_payment_retry"}
    assert stub.store.base_allocation(9001) == {"buy_now": 50.0} and stub.store.base_allocation(9004) == {"retry_b": 50.0}
    assert {t for t, _ in stub.calls} <= {"list_project_features", "create_feature", "create_environment_feature_version",
                                          "get_environment_feature_version_states", "update_environment_feature_version_state",
                                          "publish_environment_feature_version"}
    assert all(a["name"].startswith(sb.PREFIX) for t, a in stub.calls if t == "create_feature")
    assert "119157" not in json.dumps(stub.calls)
    # mapping: option ids are matched by value, translated both ways
    info = smap.features[409001]
    assert info["feature_id"] == 409001 + SHIFT and info["options"] == {140010: 140010 + SHIFT}


def test_seed_is_idempotent(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    again = sb.seed(stub, source.docs, project_id=55611, environment_id=119158, experiments=(9001, 9004), log=lambda s: None)
    assert [t for t, _ in stub.calls].count("create_feature") == 2 and again.features.keys() == smap.features.keys()


def test_seed_never_publishes_after_a_failed_update(tmp_path):
    rt, conn, source, store = make_live(tmp_path)
    stub = StubServer(source.docs)
    stub.store.inject("update_environment_feature_version_state", 400)
    with pytest.raises(sb.SandboxError):
        sb.seed(stub, source.docs, project_id=55611, environment_id=119158, experiments=(9001,), log=lambda s: None)
    assert "publish_environment_feature_version" not in [t for t, _ in stub.calls]


# ------------------------------------------------------------------------------------ end to end on the stub real world
def run_scenario(tmp_path, exp):
    rt, conn, source, store, stub, smap = sandbox_world(tmp_path, [approve(exp)])
    rt.prober_map, rt.prober_fetch = smap, stub.fetch(smap, source.docs[exp]["get_experiment"]["feature"]["id"])
    return rt, conn, source, store, stub, smap, go(rt, conn, exp, tmp_path)


def test_s1_sandbox_end_is_simulated_and_the_real_flag_changes(tmp_path):
    rt, conn, source, store, stub, smap, res = run_scenario(tmp_path, 9001)
    assert res["outcome"] == "verified", res
    pid = pid_for(conn, 9001)
    plan = json.loads(db.get_proposal(conn, pid)["plan_json"])
    assert [s["tool"] for s in plan] == ["experiment_complete", "create_environment_feature_version",
                                         "update_environment_feature_version_state", "publish_environment_feature_version"]
    assert json.dumps(plan).count("409001") >= 3 and str(409001 + SHIFT) not in json.dumps(plan)          # plan keeps the dummy ids
    assert store.exps[9001].status == "completed"                                                     # the experiment: simulated
    assert stub.store.base_allocation(9001) == {"buy_now": 100.0}                                       # the flag: really changed
    real_writes = [(t, a) for t, a in stub.calls if t == "update_environment_feature_version_state"][-1][1]
    assert real_writes["feature_pk"] == 409001 + SHIFT and real_writes["feature"] == 409001 + SHIFT
    assert real_writes["multivariate_feature_state_values"][0]["multivariate_feature_option"] == 140010 + SHIFT   # translated out
    assert real_writes["environment_pk"] == 119158


def test_s4_sandbox_critical_rollback_moves_everyone_to_control(tmp_path):
    rt, conn, source, store, stub, smap, res = run_scenario(tmp_path, 9004)
    assert res["outcome"] == "verified", res
    pid = pid_for(conn, 9004)
    assert [s["tool"] for s in json.loads(db.get_proposal(conn, pid)["plan_json"])][:2] == ["experiment_rollout", "experiment_complete"]
    assert stub.store.base_allocation(9004) == {"retry_b": 0.0}
    probe = rt.prober
    assert {probe.serve(dict(db.get_proposal(conn, pid)), i) for i in IDENTS} == {"control"}


def test_a_real_flag_that_ignores_the_publish_is_caught_by_the_probe(tmp_path):
    rt, conn, source, store, stub, smap = sandbox_world(tmp_path, [approve(9001)])
    stub.store.inject("publish_environment_feature_version", noop=True)         # server says ok, flag unchanged
    rt.prober_map, rt.prober_fetch = smap, stub.fetch(smap, 409001)
    res = go(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "partial" and "probe" in res["reason"]
    assert rt.channel.alerts()


# ------------------------------------------------------------------------------------ guards
def test_backend_refuses_production_unmapped_flags_and_other_environments(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    be = sb.SandboxMcpBackend(stub, smap, (119158,))
    n = len(stub.calls)
    for args in ({"environment_pk": 119157, "feature_pk": 409001}, {"environment_pk": 119158, "feature_pk": 999},
                 {"environment_pk": 119158, "feature_pk": 409001, "description": "prod rollout"}):
        res = be.call("create_environment_feature_version", args)
        assert not res.ok
    assert len(stub.calls) == n                                                    # nothing reached the server


def test_teardown_deletes_only_confirmed_prefixed_flags(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    smap.features[1] = {"name": "checkout_cta", "feature_id": 1, "options": {}, "values": {}}          # a real flag that is NOT a throwaway
    sent = []
    http = lambda m, p, k: (sent.append((m, p)) or (204, ""))                                         # noqa: E731
    assert sb.teardown(smap, "k", confirm=lambda q: False, log=lambda s: None, http=http) == 0 and sent == []
    assert sb.teardown(smap, "k", confirm=lambda q: True, log=lambda s: None, http=http) == 2
    assert all(m == "DELETE" and "/features/" in p for m, p in sent) and not any(p.endswith("/features/1/") for _, p in sent)


def test_map_roundtrip(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    smap.save(tmp_path / "m.json")
    again = sb.SandboxMap.load(tmp_path / "m.json")
    assert again.features == smap.features and again.real_option(409001, 140010) == 140010 + SHIFT
    with pytest.raises(sb.SandboxError):
        sb.SandboxMap.load(tmp_path / "missing.json")


def test_probe_reports_an_unknown_value_instead_of_guessing(tmp_path):
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    prober = sb.EdgeProber(smap, "k", fetch=lambda k, i: {"flags": [{"feature": {"id": 409001 + SHIFT}, "feature_state_value": "surprise"}]})
    assert prober.serve({"feature_id": 409001}, "x") == "?surprise"
    prober = sb.EdgeProber(smap, "k", fetch=lambda k, i: {"flags": []})
    assert prober.serve({"feature_id": 409001}, "x") == "?missing"
