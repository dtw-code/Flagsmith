import re
from datetime import datetime, timedelta, timezone

import pytest

from guardian import approvals as ap
from guardian.store import db
from tests.helpers import SECRET, plan, token_for

PLAN = plan()
PH = ap.plan_hash(PLAN)


def check(token, **kw):
    args = dict(proposal_id="prop_t1", gate="A1", plan_hash=PH, step_no=1, evidence_hash="evh")
    args.update(kw)
    return ap.verify(SECRET, token, **args)


def code(token, **kw):
    with pytest.raises(ap.ApprovalError) as e:
        check(token, **kw)
    return e.value.code


def test_valid_token():
    c = check(token_for(PLAN))
    assert (c.proposal_id, c.gate, c.actor, c.scope, c.kind) == ("prop_t1", "A1", "human:test", (1, 2, 3), "human")


def test_missing_and_malformed():
    assert code(None) == "no_token" and code("") == "no_token"
    assert code("garbage") == "bad_format"
    assert code("a.b") == "bad_format"


def test_tampered_signature_and_payload():
    t = token_for(PLAN)
    body, sig = t.split(".")
    assert code(body + "." + sig[:-2] + ("AA" if not sig.endswith("AA") else "BB")) == "bad_signature"
    other = token_for(PLAN, scope=(1, 2, 3, 4)).split(".")[0]          # claims of another token, this token's signature
    assert code(other + "." + sig) == "bad_signature"


def test_signed_with_another_secret_is_refused():
    assert code(ap.mint("a-different-secret-0123456789", proposal_id="prop_t1", gate="A1", plan_hash=PH, evidence_hash="evh",
                        actor="x", scope=[1], ttl_minutes=5)) == "bad_signature"


def test_expiry():
    past = datetime.now(timezone.utc) - timedelta(minutes=61)
    assert code(token_for(PLAN, now=past, ttl=60)) == "expired"
    assert check(token_for(PLAN, ttl=60))                                   # still valid
    t = token_for(PLAN, ttl=10)
    assert code(t, now=datetime.now(timezone.utc) + timedelta(minutes=11)) == "expired"


def test_wrong_plan_hash():
    changed = plan()
    changed[0]["args"]["body"]["rollout_variant"] = 1
    assert code(token_for(PLAN), plan_hash=ap.plan_hash(changed)) == "plan_hash_mismatch"


def test_wrong_scope_gate_proposal_evidence():
    assert code(token_for(PLAN, scope=(2, 3)), step_no=1) == "step_out_of_scope"
    assert code(token_for(PLAN, gate="A2")) == "wrong_gate"
    assert code(token_for(PLAN, proposal_id="prop_other")) == "wrong_proposal"
    assert code(token_for(PLAN, evidence_hash="old")) == "evidence_hash_mismatch"


def test_nonce_is_single_use_per_step(tmp_path):
    conn = db.open_db(tmp_path / "n.db")
    claims = check(token_for(PLAN, nonce="n1"))
    ap.consume(conn, claims, 1, used_at="t")
    with pytest.raises(ap.ApprovalError) as e:
        ap.consume(conn, claims, 1, used_at="t")
    assert e.value.code == "nonce_reused"
    ap.consume(conn, claims, 2, used_at="t")                             # the same approval may cover another step once


def test_secret_and_scope_validation():
    with pytest.raises(ap.ApprovalError, match="bad_secret"):
        ap.mint("short", proposal_id="p", gate="A1", plan_hash=PH, evidence_hash="e", actor="x", scope=[1], ttl_minutes=1)
    with pytest.raises(ap.ApprovalError, match="empty_scope"):
        ap.mint(SECRET, proposal_id="p", gate="A1", plan_hash=PH, evidence_hash="e", actor="x", scope=[], ttl_minutes=1)
    with pytest.raises(ap.ApprovalError, match="bad_gate"):
        ap.mint(SECRET, proposal_id="p", gate="A9", plan_hash=PH, evidence_hash="e", actor="x", scope=[1], ttl_minutes=1)
    with pytest.raises(ap.ApprovalError, match="bad_secret"):
        ap.verify("", token_for(PLAN), proposal_id="prop_t1", gate="A1", plan_hash=PH, step_no=1)


def test_policy_token_is_marked():
    t = ap.mint(SECRET, proposal_id="prop_t1", gate="A1", plan_hash=PH, evidence_hash="evh", actor="policy:auto_rollback",
                scope=[1], ttl_minutes=5, kind="policy")
    assert check(t).kind == "policy"


def test_plan_hash_is_order_and_content_sensitive():
    assert ap.plan_hash(PLAN) == ap.plan_hash(plan())
    assert ap.plan_hash(PLAN) != ap.plan_hash(list(reversed(PLAN)))


def test_only_a_hash_of_the_token_is_stored(tmp_path):
    conn = db.open_db(tmp_path / "t.db")
    token = token_for(PLAN)
    db.record_approval(conn, proposal_id="prop_t1", gate="A1", decision="approve", actor="human:test",
                       token_hash=ap.token_hash(token), typed_ok=True)
    dump = "\n".join(conn.iterdump())
    assert token not in dump and token.split(".")[1] not in dump and ap.token_hash(token) in dump
    assert re.fullmatch(r"[0-9a-f]{64}", ap.token_hash(token))
