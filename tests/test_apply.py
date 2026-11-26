"""B6 on the FAKE flag store: P6 to P9 (apply, read-back, probe) for S1, S3, S4, plus partial states and recovery."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import audit, db
from tests.helpers import Crash, actions
from tests.live_helpers import make_live

IDENTS = [f"guardian-probe-{i}" for i in range(20)]


def world(tmp_path, decisions=(), **kw):
    rt, conn, source, store = make_live(tmp_path, **kw)
    run_monitor(rt)
    rt.channel = ScriptedChannel(list(decisions), messages=list(rt.channel.messages))
    return rt, conn, source, store


def pid_for(conn, exp):
    return conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=? ORDER BY created_at DESC", (exp,)).fetchone()[0]


def review(rt, conn, exp, tmp_path):
    return run_review(rt, pid_for(conn, exp), checkpoint_path=tmp_path / "cp.db")


def approve(exp, **kw):
    return {"decision": "approve", "typed_phrase": f"END {exp}", **kw}


def served(store, exp):
    return {store.served(exp, i) for i in IDENTS}


def status(conn, exp):
    return db.get_proposal(conn, pid_for(conn, exp))["status"]


def writes(conn, pid):
    return [a for a in actions(conn) if a["idempotency_key"].startswith(pid) and a["status"] in ("STARTED", "SUCCEEDED", "FAILED", "SKIPPED")]


def tools(store):
    return [t for _, t, _ in store.calls]


# ------------------------------------------------------------------------------------ the fake world itself
def test_before_anything_the_running_experiment_splits_traffic(tmp_path):
    rt, conn, source, store = world(tmp_path)
    assert served(store, 9001) == {"control", "buy_now"}               # the probe can tell a split from a full rollout
    assert served(store, 9004) == {"control", "retry_b"}


# ------------------------------------------------------------------------------------ S1, S2, S3, S4 live on the fake store
def test_s1_winner_is_served_to_everyone_and_verified(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    pid = pid_for(conn, 9001)
    assert store.calls == []                                             # nothing before approval
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "verified", res
    assert status(conn, 9001) == "VERIFIED" and served(store, 9001) == {"buy_now"}
    assert [(b, t) for b, t, _ in store.calls] == [("mgmt", "experiment_complete")]
    args = store.calls[0][2]
    assert args["body"] == {"rollout_decision": "variant", "rollout_variant": 140010} and args["environment_api_key"] in source.env_keys
    w = writes(conn, pid)
    assert [x["status"] for x in w] == ["STARTED", "SUCCEEDED"] and all(x["dry_run"] == 0 for x in w)
    types = [e["type"] for e in audit.show(conn, pid)]
    order = ["STATE_APPROVED", "STATE_SHIFTING", "STATE_APPLIED", "READBACK_OK", "STATE_VERIFIED"]
    assert [types.index(t) for t in order] == sorted(types.index(t) for t in order)
    shifting = next(e for e in audit.show(conn, pid) if e["type"] == "STATE_SHIFTING")
    assert shifting["detail"]["simulated_end"] is True                  # labelled SIMULATED (slice section 2)
    assert any("SIMULATED" in m.body for m in rt.channel.messages if m.title.endswith("verified"))
    assert audit.verify(conn).ok
    got = source.call("get_experiment", {"environment_api_key": store.exps[9001].env_key, "experiment_id": 9001}).data
    assert got["status"] == "completed"                                  # the monitor now leaves it alone


def test_s2_the_chosen_variation_is_what_everyone_gets(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9003, chosen_variation="C")])
    assert review(rt, conn, 9003, tmp_path)["outcome"] == "verified"
    assert served(store, 9003) == {"C"}


def test_s3_lower_is_better_winner_live(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9006)])
    assert review(rt, conn, 9006, tmp_path)["outcome"] == "verified"
    assert served(store, 9006) == {"fix_v1"}


def test_s4_critical_rollback_serves_control_to_everyone(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9004)])
    pid = pid_for(conn, 9004)
    assert rt.channel.alerts()                                           # the alert came first
    assert review(rt, conn, 9004, tmp_path)["outcome"] == "verified"
    assert tools(store) == ["experiment_rollout", "experiment_complete"]    # contain, then end on control
    assert store.exps[9004].rollout["rollout_percentage"] == 0
    assert served(store, 9004) == {"control"} and status(conn, 9004) == "VERIFIED"
    assert [x["status"] for x in writes(conn, pid)] == ["STARTED", "SUCCEEDED", "STARTED", "SUCCEEDED"]


def test_rejection_touches_nothing(tmp_path):
    rt, conn, source, store = world(tmp_path, [{"decision": "reject"}])
    assert review(rt, conn, 9001, tmp_path)["outcome"] == "rejected"
    assert store.calls == [] and served(store, 9001) == {"control", "buy_now"}


# ------------------------------------------------------------------------------------ partial states and recovery
def test_first_step_fails_nothing_changed(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9004)])
    store.inject("experiment_rollout", 500)
    res = review(rt, conn, 9004, tmp_path)
    assert res["outcome"] == "failed" and status(conn, 9004) == "FAILED"
    assert tools(store) == ["experiment_rollout"]                        # stopped at the first failure: complete never called
    assert served(store, 9004) == {"control", "retry_b"}
    assert any(m.level == "alert" and "failed" in m.title for m in rt.channel.messages)


def test_second_step_fails_partial_then_retry_finishes_without_repeating_step_one(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9004)])
    store.inject("experiment_complete", 500)
    res = review(rt, conn, 9004, tmp_path)
    pid = pid_for(conn, 9004)
    assert res["outcome"] == "partial" and status(conn, 9004) == "PARTIAL"
    assert store.exps[9004].rollout["rollout_percentage"] == 0 and store.exps[9004].status == "running"      # contained, not ended
    assert served(store, 9004) == {"control"}                            # containing already protects users
    again = review(rt, conn, 9004, tmp_path)                             # the person runs review again: retry the rest
    assert again["outcome"] == "verified" and status(conn, 9004) == "VERIFIED"
    assert tools(store).count("experiment_rollout") == 1                 # step 1 is not repeated
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=?", (pid,)).fetchone()[0] == 1       # no second approval needed


def test_response_lost_after_the_call_took_effect_is_reconciled_not_failed(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    store.inject("experiment_complete", 500, after_effect=True)
    pid = pid_for(conn, 9001)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "verified" and status(conn, 9001) == "VERIFIED"
    assert tools(store) == ["experiment_complete"]                       # never called twice
    assert [e for e in audit.show(conn, pid) if e["type"] == "STEP_RECONCILED"]


class CrashAround:
    """A backend whose process 'dies' around one call: before it, or after it took effect but before the outcome was logged."""

    def __init__(self, inner, tool, before=False):
        self.inner, self.tool, self.before, self.armed = inner, tool, before, True
        self.calls = inner.calls

    def call(self, tool, args):
        if self.armed and tool == self.tool:
            self.armed = False
            if not self.before:
                self.inner.call(tool, args)
            raise Crash()
        return self.inner.call(tool, args)


@pytest.mark.parametrize("before", [False, True])
def test_crash_mid_call_resumes_by_reading_live_state(tmp_path, before):
    rt, conn, source, store = world(tmp_path, [approve(9001)] * 2)
    rt.gateway.backends["mgmt"] = CrashAround(rt.gateway.backends["mgmt"], "experiment_complete", before=before)
    pid = pid_for(conn, 9001)
    with pytest.raises(Crash):
        review(rt, conn, 9001, tmp_path)
    assert [x["status"] for x in writes(conn, pid)] == ["STARTED"]       # no outcome was recorded
    assert status(conn, 9001) == "SHIFTING"
    res = review(rt, conn, 9001, tmp_path)                               # a new run continues from the checkpoint
    assert res["outcome"] == "verified"
    assert tools(store).count("experiment_complete") == 1                # one effective call, whichever side of it the crash was
    assert served(store, 9001) == {"buy_now"}


def test_silent_failure_is_caught_by_read_back(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    store.inject("experiment_complete", noop=True)                       # answers success, changes nothing
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "partial" and "experiment status" in res["reason"]
    assert status(conn, 9001) == "PARTIAL" and rt.channel.alerts()[-1].title.endswith("read-back does not match")


def test_probe_that_disagrees_marks_the_proposal_partial(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    rt.prober = type("Liar", (), {"serve": lambda self, row, ident: "control"})()
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "partial" and status(conn, 9001) == "PARTIAL"
    ev = [e for e in audit.show(conn, pid_for(conn, 9001)) if e["type"] == "STATE_PARTIAL"][-1]
    assert ev["detail"]["stage"] == "PROBE_MISMATCH" and ev["detail"]["matching"] == 0


def test_no_prober_means_applied_but_not_verified(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    rt.prober = None
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "applied_unverified" and status(conn, 9001) == "APPLIED"


def test_kill_switch_between_steps_stops_the_plan(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9004)])
    inner = rt.gateway.backends["mgmt"]

    class Stopper:
        calls = inner.calls

        def call(self, tool, args):
            res = inner.call(tool, args)
            rt.gateway.kill_switch.write_text("stop")
            return res
    rt.gateway.backends["mgmt"] = Stopper()
    res = review(rt, conn, 9004, tmp_path)
    assert res["outcome"] == "partial" and tools(store) == ["experiment_rollout"]
    assert "KILL_SWITCH" in res["reason"]


def test_evidence_that_moves_after_approval_voids_it_before_any_write(tmp_path):
    rt, conn, source, store = make_live(tmp_path, max_cycles=2, advance_clock=True)
    run_monitor(rt)                                                      # two cycles: E14 proposal exists
    rt.channel = ScriptedChannel([approve(9014)])
    pid = pid_for(conn, 9014)
    rt.gateway.mode = "dry_run"                                          # approve under dry-run (APPROVED, nothing written) ...
    assert review(rt, conn, 9014, tmp_path)["outcome"] == "approved"
    rt.gateway.mode = "live"
    source.clock.advance()                                               # ... then the data moves before the live apply
    res = review(rt, conn, 9014, tmp_path)
    assert res["outcome"] == "voided_before_apply" and status(conn, 9014) == "FAILED"
    assert store.calls == [] and [e for e in audit.show(conn, pid) if e["type"] == "APPROVAL_VOIDED"]


def test_an_old_approval_is_not_reused_to_finish_a_partial_apply(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9004)])
    store.inject("experiment_complete", 500)
    assert review(rt, conn, 9004, tmp_path)["outcome"] == "partial"
    rt.gateway.now = lambda: datetime.now(timezone.utc) + timedelta(minutes=rt.policy.approval_ttl_minutes + 5)
    res = review(rt, conn, 9004, tmp_path)
    assert res["outcome"] == "approval_expired" and served(store, 9004) == {"control"}
    assert tools(store).count("experiment_complete") == 1                # no further call was made
    assert status(conn, 9004) == "PARTIAL"                               # found by the chaos run: it used to be left in SHIFTING
    assert rt.channel.alerts()[-1].title.endswith("the approval has expired")


@pytest.mark.parametrize("effect_first", [False, True])
def test_a_crash_followed_by_an_expired_approval_never_leaves_it_half_way(tmp_path, effect_first):
    rt, conn, source, store = world(tmp_path, [approve(9004)] * 2)
    rt.gateway.backends["mgmt"] = CrashAround(rt.gateway.backends["mgmt"], "experiment_complete", before=not effect_first)
    with pytest.raises(Crash):
        review(rt, conn, 9004, tmp_path)
    assert status(conn, 9004) == "SHIFTING"
    rt.gateway.now = lambda: datetime.now(timezone.utc) + timedelta(minutes=rt.policy.approval_ttl_minutes + 5)
    res = review(rt, conn, 9004, tmp_path)
    assert res["outcome"] == "approval_expired" and status(conn, 9004) == "PARTIAL"      # step 1 (contain) was done, so PARTIAL, not SHIFTING
    assert served(store, 9004) == {"control"} and rt.channel.alerts()


# ------------------------------------------------------------------------------------ v2 fallback (experiment already ended)
def end_elsewhere(store, exp):
    """Somebody else ended the experiment after the proposal was made."""
    store.exps[exp].status = "completed"
    store.exps[exp].rollout_decision = "control"


def test_v2_fallback_when_the_experiment_has_already_ended(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    end_elsewhere(store, 9001)
    pid = pid_for(conn, 9001)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "verified", res
    assert tools(store) == ["create_environment_feature_version", "update_environment_feature_version_state",
                            "publish_environment_feature_version"]
    upd = store.calls[1][2]
    assert upd["id__path"] == upd["id"] and upd["feature_state_value"]["string_value"] == "control_value"       # real ids and current value, read not guessed
    assert upd["multivariate_feature_state_values"] == [{"id": 990000 + 140010, "multivariate_feature_option": 140010, "percentage_allocation": 100.0}]
    assert served(store, 9001) == {"buy_now"} and store.base_allocation(9001) == {"buy_now": 100.0}
    plan_text = json.dumps(json.loads(db.get_proposal(conn, pid)["plan_json"]))
    assert "${version_uuid}" in plan_text and not any(k in plan_text for k in source.env_keys)                   # placeholders, never keys or live ids


def test_v2_update_failure_stops_before_publish_and_retry_reuses_the_draft(tmp_path):
    rt, conn, source, store = world(tmp_path, [approve(9001)])
    end_elsewhere(store, 9001)
    store.inject("update_environment_feature_version_state", 400)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "partial"
    assert "publish_environment_feature_version" not in tools(store)     # a failed update must never be published (B1 S6)
    assert served(store, 9001) == {"control"}
    again = review(rt, conn, 9001, tmp_path)
    assert again["outcome"] == "verified" and served(store, 9001) == {"buy_now"}
    assert tools(store).count("create_environment_feature_version") == 1   # the draft from the first attempt is reused
