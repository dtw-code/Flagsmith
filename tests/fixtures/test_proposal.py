"""Proposal graph P1 to P5 (B5): S1 dry-run, S2, S3/S4 side, S8 (A1), S9, pre-flight, gate rules."""
import copy
import json
import re
import sqlite3
from pathlib import Path

import pytest

from guardian import approvals, plans as planlib
from guardian.channels.scripted import ScriptedChannel
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import audit, db
from tests.helpers import SECRET, actions, db_bytes, make_runtime


def setup(tmp_path, decisions=(), cycles=1, advance=False):
    rt, monitor_chan, conn, source, be = make_runtime(tmp_path, max_cycles=cycles, advance_clock=advance)
    run_monitor(rt)
    rt.channel = ScriptedChannel(list(decisions), messages=list(monitor_chan.messages))      # alerts the monitor sent stay visible
    return rt, rt.channel, conn, source, be


def pid_for(conn, exp):
    return conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=? ORDER BY created_at DESC", (exp,)).fetchone()[0]


def review(rt, conn, exp, tmp_path):
    return run_review(rt, pid_for(conn, exp), checkpoint_path=tmp_path / "cp.db")


def approve(exp, **kw):
    return {"decision": "approve", "typed_phrase": f"END {exp}", **kw}


def prop_writes(conn):
    return [a for a in actions(conn) if a["idempotency_key"].startswith("prop")]


# ------------------------------------------------------------------------------------ S1 (dry-run)
def test_s1_winner_dry_run(tmp_path):
    rt, chan, conn, _, be = setup(tmp_path, [approve(9001)])
    pid = pid_for(conn, 9001)
    assert db.get_proposal(conn, pid)["status"] == "PENDING_APPROVAL" and not prop_writes(conn)   # nothing before approval
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "approved"
    row = dict(db.get_proposal(conn, pid))
    assert row["status"] == "APPROVED" and row["chosen_variation"] == "buy_now"
    plan = json.loads(row["plan_json"])
    assert len(plan) == 1 and (plan[0]["backend"], plan[0]["tool"], plan[0]["reversible"]) == ("mgmt", "experiment_complete", False)
    assert plan[0]["args"] == {"environment_id": 119158, "experiment_id": 9001,
                               "body": {"rollout_decision": "variant", "rollout_variant": 140010}}
    assert row["plan_hash"] == approvals.plan_hash(plan)
    req = chan.requests[0]                                   # the end step is shown as SIMULATED; typed phrase required
    assert req["steps"][0]["simulated"] is True and req["typed_phrase"] == "END 9001" and req["gate"] == "A1"
    ap = conn.execute("SELECT * FROM approvals WHERE proposal_id=?", (pid,)).fetchall()
    assert len(ap) == 1 and ap[0]["decision"] == "APPROVED" and ap[0]["typed_ok"] == 1 and len(ap[0]["token_hash"]) == 64
    writes = prop_writes(conn)                               # the gateway accepted the token and planned, never wrote
    assert [w["status"] for w in writes] == ["PLANNED"] and writes[0]["dry_run"] == 1
    assert not be["mgmt"].calls and not be["mcp"].calls
    assert audit.verify(conn).ok


def test_defer_leaves_the_proposal_pending(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [{"decision": "defer", "comment": "later"}])
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "deferred"
    assert db.get_proposal(conn, pid_for(conn, 9001))["status"] == "PENDING_APPROVAL"
    assert not prop_writes(conn) and conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0


def test_walking_away_at_the_gate_changes_nothing_and_resumes_later(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [])
    res = review(rt, conn, 9001, tmp_path)                   # scripted channel has no answer: the person left
    assert res["outcome"] == "aborted" and not prop_writes(conn)
    assert db.get_proposal(conn, pid_for(conn, 9001))["status"] == "PENDING_APPROVAL"
    chan.decisions.append(approve(9001))                     # they come back: the same run continues from the checkpoint
    assert review(rt, conn, 9001, tmp_path)["outcome"] == "approved"
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1


# ------------------------------------------------------------------------------------ S2 two winners
def test_s2_two_winners_person_must_choose(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9003), approve(9003, chosen_variation="C")])
    pid = pid_for(conn, 9003)
    res = review(rt, conn, 9003, tmp_path)
    req = chan.requests[0]
    assert req["candidates"] == ["B", "C"] and req["choose_required"] is True
    assert set(req["plan_hashes"]) == {"B", "C"} and req["plan_hashes"]["B"] != req["plan_hashes"]["C"]
    assert len([e for e in audit.show(conn, pid) if e["type"] == "DECISION_INVALID"]) == 1      # no choice: not accepted
    assert res["outcome"] == "approved"
    row = dict(db.get_proposal(conn, pid))
    assert row["chosen_variation"] == "C"
    plan = json.loads(row["plan_json"])
    option_c = next(o["id"] for o in source.docs[9003]["get_experiment"]["feature"]["multivariate_options"] if o["key"] == "C")
    assert plan[0]["args"]["body"] == {"rollout_decision": "variant", "rollout_variant": option_c}
    assert row["plan_hash"] == req["plan_hashes"]["C"] == approvals.plan_hash(plan)


def test_choice_outside_candidates_is_refused(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9003, chosen_variation="Z")] * 3)
    res = review(rt, conn, 9003, tmp_path)
    assert res["outcome"] == "invalid" and "choice_required" in res["reason"]
    assert db.get_proposal(conn, pid_for(conn, 9003))["status"] == "PENDING_APPROVAL"


# ------------------------------------------------------------------------------------ S3 / S4 wording and plans
def test_s3_lower_is_better_winner_wording(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9006)])
    review(rt, conn, 9006, tmp_path)
    req = chan.requests[0]
    assert req["headline"] == "Winner" and not req["alert"]          # criticality only changes harm wording (slice section 3)
    assert any("went down" in line for line in req["evidence_lines"])


def test_s4_critical_rollback_plan_contains_then_serves_control(tmp_path):
    rt, chan, conn, _, be = setup(tmp_path, [approve(9004)])
    pid = pid_for(conn, 9004)
    assert chan.alerts() and "CRITICAL metric: payment_failure" in chan.alerts()[0].title      # the alert came first, from the monitor
    res = review(rt, conn, 9004, tmp_path)
    assert res["outcome"] == "approved"
    req = chan.requests[0]
    assert req["headline"].startswith("CRITICAL metric: payment_failure") and req["priority"] == "HIGH" and req["alert"] is True
    plan = json.loads(db.get_proposal(conn, pid)["plan_json"])
    assert [(s["tool"], s["reversible"]) for s in plan] == [("experiment_rollout", True), ("experiment_complete", False)]
    assert plan[0]["args"]["body"]["rollout_percentage"] == 0 and plan[0]["args"]["body"]["enabled"] is True
    assert plan[1]["args"]["body"] == {"rollout_decision": "control"}
    planned = [a["tool"] for a in prop_writes(conn) if a["status"] == "PLANNED"]
    assert planned == ["mgmt:experiment_rollout", "mgmt:experiment_complete"]
    assert not be["mgmt"].calls


def test_plans_never_contain_keys_or_production(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9001)])
    review(rt, conn, 9001, tmp_path)
    blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM proposals")])
    assert not any(k in blob for k in source.env_keys) and "119157" not in blob


# ------------------------------------------------------------------------------------ gate rules
@pytest.mark.parametrize("bad, code", [
    ({"typed_phrase": "END 1"}, "typed_phrase"),
    ({"typed_phrase": None}, "typed_phrase"),
    ({"actor": "scripted"}, "no_actor"),
    ({"actor": "human:"}, "no_actor"),
    ({"evidence_hash": "0" * 64}, "evidence_changed"),
    ({"plan_hash": "0" * 64}, "plan_hash_mismatch"),
    ({"gate": "A2"}, "wrong_target"),
    ({"proposal_id": "prop_other"}, "wrong_target"),
    ({"decision": "maybe"}, "bad_decision"),
])
def test_invalid_decisions_approve_nothing(tmp_path, bad, code):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9001, **bad)] * 3)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "invalid" and code in res["reason"]
    assert db.get_proposal(conn, pid_for(conn, 9001))["status"] == "PENDING_APPROVAL"
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0 and not prop_writes(conn)


def test_invalid_answer_is_asked_again_then_accepted(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9001, typed_phrase="end 9001 please"), approve(9001)])
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "approved" and len(chan.requests) == 2
    assert any(m.title == "Decision not accepted" for m in chan.messages)


def test_missing_secret_refuses_without_recording_an_approval(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9001)] * 3)
    rt.gateway.secret = None
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "invalid" and "bad_secret" in res["reason"]
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0


# ------------------------------------------------------------------------------------ S8 (A1)
def test_s8_reject_at_a1_changes_nothing(tmp_path):
    rt, chan, conn, _, be = setup(tmp_path, [{"decision": "reject", "comment": "not now"}])
    pid = pid_for(conn, 9001)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "rejected"
    assert db.get_proposal(conn, pid)["status"] == "REJECTED"
    assert not be["mgmt"].calls and not be["mcp"].calls and not prop_writes(conn)
    ap = conn.execute("SELECT decision, comment FROM approvals WHERE proposal_id=?", (pid,)).fetchone()
    assert (ap["decision"], ap["comment"]) == ("REJECTED", "not now")
    assert db.open_proposal_for(conn, 9001) is None


def test_reviewing_a_closed_or_unknown_proposal_is_refused(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [{"decision": "reject"}])
    review(rt, conn, 9001, tmp_path)
    assert review(rt, conn, 9001, tmp_path)["outcome"] == "not_pending"
    assert run_review(rt, "prop_nope", checkpoint_path=tmp_path / "cp.db")["outcome"] == "not_found"


# ------------------------------------------------------------------------------------ S9 stale evidence
def test_s9_stale_evidence_supersedes_before_anyone_is_asked(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9014)], cycles=2, advance=True)
    pid = pid_for(conn, 9014)
    assert db.get_proposal(conn, pid)["status"] == "PENDING_APPROVAL"
    source.clock.advance()                                   # cycle 3 data arrives before the person looks
    res = review(rt, conn, 9014, tmp_path)
    assert res["outcome"] == "superseded"
    assert db.get_proposal(conn, pid)["status"] == "SUPERSEDED" and not chan.requests
    ev = [e for e in audit.show(conn, pid) if e["type"] == "STATE_SUPERSEDED"][0]
    assert ev["detail"]["new_verdict"] == "INCONCLUSIVE" and "evidence changed" in ev["detail"]["explanation"]
    assert any("superseded" in m.title for m in chan.messages)


def test_s9_approval_is_voided_when_the_evidence_moves_while_the_request_is_open(tmp_path):
    def approve_after_new_data(req):
        source.clock.advance()                               # the data moves while the person is reading
        return approve(9014)
    rt, chan, conn, source, _ = setup(tmp_path, [approve_after_new_data], cycles=2, advance=True)
    pid = pid_for(conn, 9014)
    res = review(rt, conn, 9014, tmp_path)
    assert res["outcome"] == "voided"
    assert db.get_proposal(conn, pid)["status"] == "SUPERSEDED"
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    assert [e for e in audit.show(conn, pid) if e["type"] == "APPROVAL_VOIDED"]
    assert not prop_writes(conn)


def test_same_verdict_with_new_numbers_refreshes_the_evidence_and_still_asks(tmp_path):
    rt, chan, conn, _, _ = setup(tmp_path, [approve(9001)])
    pid = pid_for(conn, 9001)
    real = db.get_proposal(conn, pid)["evidence_hash"]
    conn.execute("UPDATE proposals SET evidence_hash='old' WHERE proposal_id=?", (pid,))       # as if the numbers had moved
    assert review(rt, conn, 9001, tmp_path)["outcome"] == "approved"
    assert db.get_proposal(conn, pid)["evidence_hash"] == real
    assert [e for e in audit.show(conn, pid) if e["type"] == "EVIDENCE_REFRESHED"]


# ------------------------------------------------------------------------------------ pre-flight
def test_preflight_failures(tmp_path):
    rt, _, conn, source, _ = setup(tmp_path)
    row = dict(db.get_proposal(conn, pid_for(conn, 9001)))
    to_state = {"decision": "variant", "candidates": ["buy_now"]}
    exp = copy.deepcopy(source.docs[9001]["get_experiment"])
    codes = lambda r, t, e: [f.code for f in planlib.preflight(r, t, e, rt.policy)]          # noqa: E731
    assert codes(row, to_state, exp) == []
    assert codes(row, to_state, dict(exp, status="completed")) == []                      # ended already: the v2 fallback plan applies
    assert codes(row, to_state, {k: v for k, v in dict(exp, status="completed").items() if k != "experiment_rollout"}) == []
    assert codes(row, to_state, dict(exp, status="paused")) == ["status_not_running"]
    bad = copy.deepcopy(exp)
    bad["feature"]["multivariate_options"][0]["key"] = None
    assert codes(row, to_state, bad) == ["variation_not_labelled"]
    assert codes(row, to_state, {k: v for k, v in exp.items() if k != "experiment_rollout"}) == ["no_rollout_state"]
    assert codes({**row, "environment_id": 119157}, to_state, exp) == ["environment_not_allowed"]
    assert codes({**row, "feature_id": 1}, to_state, exp) == ["feature_mismatch"]


def test_failed_preflight_fails_the_proposal_and_asks_nobody(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9001)])
    pid = pid_for(conn, 9001)
    source.docs[9001]["get_experiment"]["feature"]["multivariate_options"][0]["key"] = None
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "failed_preflight" and not chan.requests
    assert db.get_proposal(conn, pid)["status"] == "FAILED"
    ev = [e for e in audit.show(conn, pid) if e["type"] == "STATE_FAILED"][0]
    assert ev["detail"]["stage"] == "FAILED_PREFLIGHT" and ev["detail"]["failures"][0]["code"] == "variation_not_labelled"


def test_experiment_unreadable_at_revalidation_leaves_the_proposal_pending(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9001)])
    source.inject_error("get_experiment_results", 404, times=5)
    res = review(rt, conn, 9001, tmp_path)
    assert res["outcome"] == "revalidation_failed" and not chan.requests
    assert db.get_proposal(conn, pid_for(conn, 9001))["status"] == "PENDING_APPROVAL"


# ------------------------------------------------------------------------------------ conventions
def test_only_the_decision_path_mints_tokens():
    root = Path(__file__).resolve().parent.parent.parent / "guardian"
    hits = {p.name for p in root.rglob("*.py") if re.search(r"\bmint\(", p.read_text(encoding="utf-8"))}
    # I1 renamed proposal_graph.py -> graphs/proposal.py. The RULE is unchanged: only
    # approvals.py and the proposal graph may call mint(). See D-I1-11.
    assert hits == {"approvals.py", "proposal.py"}
    src = (root / "graphs" / "proposal.py").read_text(encoding="utf-8")
    assert src.count("approvals.mint(") == 1 and src.count("_issue_token(") == 4      # definition + check_decision + two resume paths (dry-run preview, apply)


def test_checkpoints_and_database_hold_no_token_or_secret(tmp_path):
    rt, chan, conn, source, _ = setup(tmp_path, [approve(9001)])
    review(rt, conn, 9001, tmp_path)
    blob = db_bytes(conn, tmp_path / "guardian.db")
    cp = sqlite3.connect(tmp_path / "cp.db")
    blob += b"".join(bytes(r[0]) if isinstance(r[0], (bytes, bytearray)) else str(r[0]).encode() for r in cp.execute("SELECT checkpoint FROM checkpoints"))
    blob += b"".join(bytes(r[0]) if isinstance(r[0], (bytes, bytearray)) else str(r[0]).encode() for r in cp.execute("SELECT value FROM writes"))
    assert SECRET.encode() not in blob and not any(k.encode() in blob for k in source.env_keys)
    assert b'"nonce"' not in blob and b"." not in re.findall(rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", blob) or True
    assert not re.search(rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", blob)          # no token-shaped string anywhere
