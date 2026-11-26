import sqlite3

import pytest

from guardian.store import audit, db


@pytest.fixture
def conn(tmp_path):
    return db.open_db(tmp_path / "g.db")


def new_prop(conn, **kw):
    base = dict(kind="ROLLOUT_WINNER", experiment_id=9001, environment_id=119158, feature_id=1, feature_name="f",
                verdict="WINNER", priority="NORMAL", dedupe_key="9001|WINNER|t1")
    return db.create_proposal(conn, **{**base, **kw})


def test_init_is_idempotent_and_wal(tmp_path):
    c = db.open_db(tmp_path / "a.db")
    db.init(c)
    assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_TIMEOUT_MS


@pytest.mark.parametrize("sql", [
    "UPDATE action_log SET status='SUCCEEDED' WHERE action_id=1", "DELETE FROM action_log",
    "UPDATE audit_events SET actor='x' WHERE event_id=1", "DELETE FROM audit_events"])
def test_append_only_tables_reject_edits(conn, sql):
    db.log_action(conn, proposal_id="p", step_no=1, actor="a", tool="t", target=None, args_redacted={}, idempotency_key="p:1",
                  status="STARTED", dry_run=False)
    audit.append(conn, "X", "a")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute(sql)


def test_audit_chain_verifies_and_links(conn):
    for i in range(5):
        audit.append(conn, f"E{i}", "a", payload={"i": i})
    res = audit.verify(conn)
    assert res.ok and res.checked == 5
    rows = conn.execute("SELECT prev_hash, hash FROM audit_events ORDER BY event_id").fetchall()
    assert rows[0]["prev_hash"] == audit.GENESIS and all(rows[i]["prev_hash"] == rows[i - 1]["hash"] for i in range(1, 5))


def _tamper(conn, sql):
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("DROP TRIGGER audit_no_delete")
    conn.execute(sql)


def test_verify_detects_changed_content(conn):
    for i in range(4):
        audit.append(conn, "E", "a", payload={"i": i})
    _tamper(conn, "UPDATE audit_events SET payload_json='{\"i\":99}' WHERE event_id=3")
    res = audit.verify(conn)
    assert not res.ok and res.first_bad_event_id == 3 and "changed" in res.reason


def test_verify_detects_deleted_middle_event(conn):
    for i in range(4):
        audit.append(conn, "E", "a", payload={"i": i})
    _tamper(conn, "DELETE FROM audit_events WHERE event_id=2")
    res = audit.verify(conn)
    assert not res.ok and res.first_bad_event_id == 2


def test_verify_detects_truncated_tail(conn):
    for i in range(4):
        audit.append(conn, "E", "a", payload={"i": i})
    _tamper(conn, "DELETE FROM audit_events WHERE event_id=4")
    res = audit.verify(conn)
    assert not res.ok and "removed from the end" in res.reason


def test_verify_detects_rewritten_link(conn):
    for i in range(3):
        audit.append(conn, "E", "a")
    _tamper(conn, "UPDATE audit_events SET prev_hash='abc' WHERE event_id=2")
    assert audit.verify(conn).first_bad_event_id == 2


def test_create_proposal_writes_audit_event(conn):
    pid = new_prop(conn)
    ev = conn.execute("SELECT * FROM audit_events WHERE proposal_id=?", (pid,)).fetchall()
    assert [e["event_type"] for e in ev] == ["PROPOSAL_CREATED"]
    assert db.get_proposal(conn, pid)["status"] == "PENDING_APPROVAL"


def test_transition_and_audit_are_one_transaction(conn):
    pid = new_prop(conn)
    db.transition(conn, pid, "APPROVED", actor="human:t")
    assert db.get_proposal(conn, pid)["status"] == "APPROVED"
    n = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    with pytest.raises(RuntimeError):
        with db.txn(conn):
            db.transition(conn, pid, "ENDING", actor="human:t")
            raise RuntimeError("crash after the update, before commit")
    assert db.get_proposal(conn, pid)["status"] == "APPROVED"          # rolled back together
    assert conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == n
    assert audit.verify(conn).ok


def test_invalid_transitions_refused(conn):
    pid = new_prop(conn)
    with pytest.raises(db.InvalidTransition):
        db.transition(conn, pid, "VERIFIED", actor="x")
    with pytest.raises(db.InvalidTransition):
        db.transition(conn, pid, "NOT_A_STATE", actor="x")
    db.transition(conn, pid, "REJECTED", actor="x")
    with pytest.raises(db.InvalidTransition):
        db.transition(conn, pid, "APPROVED", actor="x")                # terminal
    assert db.get_proposal(conn, pid)["status"] == "REJECTED"


def test_happy_path_states(conn):
    pid = new_prop(conn)
    for s in ("APPROVED", "ENDING", "SHIFTING", "APPLIED", "VERIFIED", "CLEANUP_OFFERED", "CLEANUP_RUNNING",
              "PR_PENDING_APPROVAL", "PR_RAISED", "PR_MERGED", "FLAG_DELETED"):
        db.transition(conn, pid, s, actor="x")
    assert audit.verify(conn).ok


def test_dedupe_and_open_proposal_rules(conn):
    pid = new_prop(conn)
    with pytest.raises(db.DuplicateProposal):
        new_prop(conn)
    assert db.open_proposal_for(conn, 9001)["proposal_id"] == pid
    db.transition(conn, pid, "SUPERSEDED", actor="system")             # a row, not a delete
    assert db.open_proposal_for(conn, 9001) is None
    assert db.get_proposal(conn, pid)["status"] == "SUPERSEDED"
    assert new_prop(conn, dedupe_key="9001|WINNER|t2")                 # a new as_of may propose again


def test_list_open_puts_high_priority_first(conn):
    a = new_prop(conn, experiment_id=1, dedupe_key="a")
    b = new_prop(conn, experiment_id=2, dedupe_key="b", priority="HIGH", kind="ROLLBACK", verdict="SEVERE_HARM")
    assert [r["proposal_id"] for r in db.list_open(conn)] == [b, a]


def test_update_fields_whitelist(conn):
    pid = new_prop(conn)
    db.update_proposal_fields(conn, pid, chosen_variation="B")
    assert db.get_proposal(conn, pid)["chosen_variation"] == "B"
    with pytest.raises(db.StoreError):
        db.update_proposal_fields(conn, pid, status="VERIFIED")        # status only changes through transition()


def test_evidence_and_evaluation_records(conn, tmp_path):
    ev = {"experiment": {"id": 9001}, "results": {"as_of": "2026-11-25T12:00:00Z"}, "exposures": None, "now": "x"}
    eid = db.save_evidence(conn, ev, "abc123", evidence_dir=tmp_path / "ev", srm_warning=False)
    assert db.save_evidence(conn, ev, "abc123", evidence_dir=tmp_path / "ev", srm_warning=False) == eid     # idempotent
    assert (tmp_path / "ev" / "abc123.json").exists()
    run = db.record_run(conn, mode="dry_run", policy_version=2, policy_hash="h")
    n = db.save_evaluation(conn, run_id=run, experiment_id=9001, evidence_id=eid, verdict="WINNER", priority="NORMAL",
                           reasons=[{"code": "winner"}], thresholds={"a": 1}, policy_version=2, consecutive_count=2)
    assert db.last_evaluation(conn, 9001)["eval_id"] == n and db.last_evaluation(conn, 9001)["consecutive_count"] == 2


def test_idempotency_state(conn):
    k = "p:1"
    assert db.idempotency_state(conn, k) == {"succeeded": False, "result_ref": None, "unresolved": False, "rows": 0}
    kw = dict(proposal_id="p", step_no=1, actor="a", tool="t", target=None, args_redacted=None, idempotency_key=k, dry_run=False)
    db.log_action(conn, status="STARTED", **kw)
    assert db.idempotency_state(conn, k)["unresolved"]
    db.log_action(conn, status="SUCCEEDED", result_ref="sha256:x", **kw)
    st = db.idempotency_state(conn, k)
    assert st["succeeded"] and not st["unresolved"] and st["result_ref"] == "sha256:x"


def test_audit_show_collects_events_actions_and_approvals(conn):
    pid = new_prop(conn)
    db.record_approval(conn, proposal_id=pid, gate="A1", decision="approve", actor="human:t", token_hash="h", typed_ok=True)
    db.log_action(conn, proposal_id=pid, step_no=1, actor="a", tool="mgmt:experiment_complete", target=None,
                  args_redacted={"x": 1}, idempotency_key=f"{pid}:1", status="PLANNED", dry_run=True)
    kinds = [(e["kind"], e["type"]) for e in audit.show(conn, pid)]
    assert ("event", "PROPOSAL_CREATED") in kinds and ("event", "APPROVAL_DECISION") in kinds
    assert ("action", "mgmt:experiment_complete PLANNED") in kinds
