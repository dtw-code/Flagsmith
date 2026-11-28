"""Monitor graph on fixtures: slice scenarios S5, S6, S7 plus dedupe, supersession, kill switch and read-only safety."""
import json
from dataclasses import replace

import pytest

from guardian import messages, stats
from guardian.gateway import GatewayError
from guardian.graphs.monitor import COUNTERS, build_monitor_graph, run_monitor
from guardian.store import audit, db
from tests.helpers import DEV_ID, PROD_ID, actions, make_runtime

PROPOSED = {9001: "WINNER", 9003: "WINNER", 9004: "SEVERE_HARM", 9005: "HARMFUL_VARIANT", 9006: "WINNER", 9014: "WINNER"}
NO_PROPOSAL = (9002, 9007, 9008, 9009, 9010, 9011, 9012, 9013)


def proposals(conn):
    return {r["experiment_id"]: dict(r) for r in conn.execute("SELECT * FROM proposals")}


def last_eval(conn, exp):
    return db.last_evaluation(conn, exp)


@pytest.fixture
def one_cycle(tmp_path):
    rt, chan, conn, source, be = make_runtime(tmp_path)
    state = run_monitor(rt)
    return rt, chan, conn, source, be, state


# ------------------------------------------------------------------------------------ S1 side: what gets proposed
def test_exactly_the_expected_proposals_are_created(one_cycle):
    _, _, conn, _, _, state = one_cycle
    got = proposals(conn)
    assert {e: p["verdict"] for e, p in got.items()} == PROPOSED
    assert all(p["status"] == "PENDING_APPROVAL" for p in got.values())
    assert state["totals"]["evaluated"] == 14 and state["totals"]["proposals_created"] == 6 and state["totals"]["errors"] == 0


def test_proposal_kinds_priorities_and_candidates(one_cycle):
    _, _, conn, _, _, _ = one_cycle
    p = proposals(conn)
    assert p[9001]["kind"] == "ROLLOUT_WINNER" and json.loads(p[9001]["candidates_json"]) == ["buy_now"]
    assert json.loads(p[9003]["candidates_json"]) == ["B", "C"]                 # S2: the person chooses
    assert (p[9004]["kind"], p[9004]["priority"]) == ("ROLLBACK", "HIGH")
    assert json.loads(p[9004]["to_state_json"]) == {"decision": "control", "target": "control", "harmful_arms": ["retry_b"]}
    assert (p[9005]["kind"], p[9005]["priority"]) == ("ROLLBACK", "NORMAL")
    assert p[9006]["kind"] == "ROLLOUT_WINNER"                                  # S3: lower-is-better winner
    for row in p.values():
        assert row["evidence_hash"] and row["dedupe_key"].startswith(f"{row['experiment_id']}|{row['verdict']}|")
        assert json.loads(row["from_state_json"])["rollout_percentage"] == 100.0   # captured from get_experiment


def test_nothing_is_written_to_flagsmith(one_cycle):
    _, _, conn, _, be, _ = one_cycle
    assert not be["mcp"].calls and not be["mgmt"].calls
    writes = [r for r in actions(conn) if r["idempotency_key"].startswith("prop")]
    assert writes == []                                                           # only reads were logged
    assert {r["tool"] for r in actions(conn)} <= {"list_organizations", "list_projects_in_organization",
                                                  "list_project_environments", "list_experiments", "get_experiment",
                                                  "get_experiment_results", "get_experiment_exposures"}


# ------------------------------------------------------------------------------------ S4, S5, S6: alerts
def test_critical_harm_alerts_immediately_and_non_critical_does_not(one_cycle):
    _, chan, conn, _, _, _ = one_cycle
    alerts = chan.alerts()
    titles = [m.title for m in alerts]
    assert any("CRITICAL metric: payment_failure" in t and "severe harm" in t for t in titles)     # S4
    assert not any(m.experiment_id == 9005 and m.level == "alert" for m in chan.messages)           # S5
    sev = next(m for m in alerts if m.experiment_id == 9004)
    assert sev.proposal_id == proposals(conn)[9004]["proposal_id"] and "guardian review" in sev.body


def test_alert_is_sent_before_the_inbox_entry(one_cycle):
    _, chan, conn, _, _, _ = one_cycle
    pid = proposals(conn)[9004]["proposal_id"]
    types = [e["event_type"] for e in conn.execute("SELECT event_type FROM audit_events WHERE proposal_id=? ORDER BY event_id", (pid,))]
    assert types == ["PROPOSAL_CREATED", "INBOX_ENTRY"]
    assert [m for m in chan.messages if m.proposal_id == pid][0].level == "alert"


def test_winner_on_a_critical_metric_is_not_an_alert(one_cycle):
    _, chan, _, _, _, _ = one_cycle
    assert not [m for m in chan.alerts() if m.experiment_id == 9006]


# ------------------------------------------------------------------------------------ S6: notify only
def test_systemic_failure_and_guardrail_warning_notify_without_proposal(one_cycle):
    _, chan, conn, _, _, _ = one_cycle
    p = proposals(conn)
    assert 9009 not in p and 9011 not in p
    sys_msg = next(m for m in chan.messages if m.experiment_id == 9009)
    assert sys_msg.level == "alert" and "CRITICAL metric: login_failure" in sys_msg.title
    assert next(m for m in chan.messages if m.experiment_id == 9011).level == "info"
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='NOTIFIED'").fetchone()[0] == 2


# ------------------------------------------------------------------------------------ S7: reasons visible with numbers
@pytest.mark.parametrize("exp,code", [(9002, "inconclusive"), (9007, "srm_warning"), (9008, "collecting_identities"),
                                      (9010, "null_results"), (9011, "guardrail_warning"), (9012, "direction_semantics"),
                                      (9013, "unknown_direction"), (9009, "systemic_failure")])
def test_no_proposal_cases_have_their_reason_and_numbers_in_the_audit(one_cycle, exp, code):
    _, _, conn, _, _, _ = one_cycle
    assert exp not in proposals(conn) or exp == 9014
    events = audit.show_experiment(conn, exp)
    ev = next(e for e in events if e["type"] == "EVALUATED")
    reasons = {r["code"]: r for r in ev["detail"]["reasons"]}
    assert code in reasons
    if code in ("srm_warning", "collecting_identities", "systemic_failure", "guardrail_warning", "direction_semantics", "unknown_direction"):
        assert reasons[code]["numbers"], f"{code} must carry its numbers"
    assert ev["detail"]["name"] and ev["detail"]["environment_id"] == DEV_ID


def test_every_experiment_has_one_evaluation_row(one_cycle):
    _, _, conn, _, _, _ = one_cycle
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 14
    assert conn.execute("SELECT COUNT(DISTINCT experiment_id) FROM evaluations").fetchone()[0] == 14
    assert audit.verify(conn).ok


# ------------------------------------------------------------------------------------ dedupe over many cycles
def test_no_duplicate_proposals_over_20_cycles(tmp_path):
    rt, chan, conn, source, _ = make_runtime(tmp_path, max_cycles=20)          # clock never advances: same snapshots
    state = run_monitor(rt)
    assert state["cycle"] == 19 and state["totals"]["proposals_created"] == 6
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 14        # unchanged snapshots are not re-recorded
    assert state["totals"]["unchanged"] == 14 * 19
    assert len(chan.alerts()) == 2 and len(chan.messages) == 8                         # and nobody is told twice


def test_a_second_process_run_creates_no_duplicates(tmp_path):
    rt, _, conn, _, _ = make_runtime(tmp_path)
    run_monitor(rt)
    run_monitor(rt)
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 6


def test_changed_policy_reevaluates_but_does_not_duplicate(tmp_path):
    rt, _, conn, _, _ = make_runtime(tmp_path)
    run_monitor(rt)
    rt.policy = rt.gateway.policy = replace(rt.policy, winner_min_win_probability=0.999)
    run_monitor(rt)
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 28
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 6 + 0       # 9001 now INCONCLUSIVE: old one superseded
    assert proposals(conn)[9001]["status"] == "SUPERSEDED"


# ------------------------------------------------------------------------------------ S9 side: timeline and supersession
def two_cycle_policy(rt):
    return replace(rt.policy, confirmation_cycles=2)


def test_timeline_confirmation_then_supersession(tmp_path):
    rt, chan, conn, source, _ = make_runtime(tmp_path, max_cycles=3, advance_clock=True)
    rt.policy = rt.gateway.policy = two_cycle_policy(rt)
    seen = {}
    state = run_monitor(rt)
    evals = conn.execute("SELECT verdict, consecutive_count, prior_consecutive, winner_seen FROM evaluations WHERE experiment_id=9014 ORDER BY eval_id").fetchall()
    assert [(e["verdict"], e["consecutive_count"]) for e in evals] == [("INCONCLUSIVE", 1), ("WINNER", 2), ("INCONCLUSIVE", 0)]
    props = [dict(r) for r in conn.execute("SELECT * FROM proposals WHERE experiment_id=9014")]
    assert len(props) == 1 and props[0]["status"] == "SUPERSEDED"                        # created after 2 cycles, voided at cycle 3
    ev = [e for e in audit.show(conn, props[0]["proposal_id"]) if e["type"] == "STATE_SUPERSEDED"][0]["detail"]
    assert ev["old_verdict"] == "WINNER" and ev["new_verdict"] == "INCONCLUSIVE"
    assert state["totals"]["superseded"] == 1 and db.open_proposal_for(conn, 9014) is None


def test_confirmation_does_not_count_the_same_snapshot_twice(tmp_path):
    rt, _, conn, _, _ = make_runtime(tmp_path, max_cycles=6)                             # clock frozen
    rt.policy = rt.gateway.policy = two_cycle_policy(rt)
    run_monitor(rt)
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE experiment_id=9014").fetchone()[0] == 0
    rt.source.clock.advance()                                                            # a new results snapshot arrives
    rt.max_cycles = 1
    run_monitor(rt)
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE experiment_id=9014").fetchone()[0] == 1


def test_supersede_only_while_pending_otherwise_note(tmp_path):
    rt, _, conn, source, _ = make_runtime(tmp_path, max_cycles=1)
    run_monitor(rt)
    pid = proposals(conn)[9001]["proposal_id"]
    db.transition(conn, pid, "APPROVED", actor="human:t")                               # someone approved, the shift is under way
    rt.policy = rt.gateway.policy = replace(rt.policy, winner_min_win_probability=0.999)
    run_monitor(rt)
    assert db.get_proposal(conn, pid)["status"] == "APPROVED"                            # never yanked from under a running shift
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='VERDICT_CHANGED_WHILE_ACTIVE' AND proposal_id=?", (pid,)).fetchone()[0] == 1


def test_changed_verdict_supersedes_and_creates_the_new_proposal(tmp_path):
    rt, chan, conn, source, _ = make_runtime(tmp_path)
    run_monitor(rt)
    old = proposals(conn)[9005]["proposal_id"]                                          # HARMFUL_VARIANT
    doc = source.docs[9005]                                                              # results get much worse: now SEVERE
    res = doc["steps"][0]["results"]["results"]
    inf = res["payload"]["metrics"][0]["inference"]["v2"]
    inf.update(lift=1.5, ci_low=0.4, ci_high=2.6, chance_to_win=0.001)
    res["as_of"] = "2026-11-25T12:30:00.000000Z"
    run_monitor(rt)
    assert db.get_proposal(conn, old)["status"] == "SUPERSEDED"
    new = db.open_proposal_for(conn, 9005)
    assert new["verdict"] == "SEVERE_HARM" and new["priority"] == "HIGH" and new["proposal_id"] != old


# ------------------------------------------------------------------------------------ robustness
def test_kill_switch_stops_the_monitor_at_once(tmp_path):
    rt, chan, conn, _, _ = make_runtime(tmp_path)
    (tmp_path / ".guardian_stop").write_text("stop")
    state = run_monitor(rt)
    assert state["stop"] and conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0


def test_kill_switch_between_cycles(tmp_path):
    rt, _, conn, _, _ = make_runtime(tmp_path, max_cycles=5)
    rt.wait_between_cycles = True
    rt.sleep = lambda s: (tmp_path / ".guardian_stop").write_text("stop")                # operator hits the switch after cycle 1
    state = run_monitor(rt)
    assert state["stop"] and state["cycle"] == 1                                       # cycle 2 began and stopped at select_next
    assert state["totals"]["evaluated"] == 14 and state["totals"]["unchanged"] == 0       # nothing was processed after the switch
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 6


def test_fetch_error_skips_that_experiment_only(tmp_path):
    rt, _, conn, source, _ = make_runtime(tmp_path)
    source.inject_error("get_experiment_results", 404, times=1)                          # the first experiment's results fail
    state = run_monitor(rt)
    assert state["totals"]["errors"] == 1 and state["totals"]["evaluated"] == 13
    failed = conn.execute("SELECT payload_json FROM audit_events WHERE event_type='FETCH_FAILED'").fetchone()
    assert json.loads(failed["payload_json"])["code"] == "NOT_FOUND"
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] in (5, 6)        # others unaffected


def test_completed_experiments_are_skipped(tmp_path):
    rt, _, conn, source, _ = make_runtime(tmp_path)
    source.docs[9001]["get_experiment"]["status"] = "completed"
    state = run_monitor(rt)
    assert state["totals"]["skipped"] == 1 and 9001 not in proposals(conn)
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='SKIPPED_COMPLETED'").fetchone()[0] == 1


def test_only_allowed_environments_are_monitored(tmp_path):
    rt, _, conn, _, _ = make_runtime(tmp_path)
    rt.policy = rt.gateway.policy = replace(rt.policy, allowed_environments=(PROD_ID,))
    state = run_monitor(rt)
    assert state["totals"]["evaluated"] == 0 and {e["id"]: e["monitored"] for e in state["environments"]} == {DEV_ID: False, PROD_ID: True}


def test_monitor_never_waits_for_a_human(one_cycle):
    _, _, conn, _, _, state = one_cycle
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE status='PENDING_APPROVAL'").fetchone()[0] == 6   # pending, yet run finished
    assert state.get("stop") or state["cycle"] == 0


def test_graph_has_the_nodes_of_section_7_1(tmp_path):
    rt, *_ = make_runtime(tmp_path)
    nodes = set(build_monitor_graph(rt).get_graph().nodes)
    assert {"init_run", "bootstrap_clients", "discover_experiments", "select_next", "fetch_evidence", "evaluate",
            "create_rollout_proposal", "create_rollback_proposal", "notify_inbox", "notify_only", "record_no_decision",
            "wrap_up_cycle", "wait_and_loop"} <= nodes


def test_state_holds_no_secrets_or_bulk_evidence(tmp_path):
    rt, _, _, source, _ = make_runtime(tmp_path)
    state = run_monitor(rt)
    blob = json.dumps(state, default=str)
    assert not any(k in blob for k in source.env_keys)
    assert "experiment_rollout" not in blob and "sum_squares" not in blob


# ------------------------------------------------------------------------------------ messages
def test_wording_for_lower_is_better_winner(one_cycle):
    rt, _, conn, source, _, _ = one_cycle
    ev = json.loads(conn.execute("SELECT payload_json FROM audit_events WHERE event_type='EVALUATED' AND json_extract(payload_json,'$.experiment_id')=9006").fetchone()[0])
    v = stats.Verdict(verdict="WINNER", priority="NORMAL", next_node="x", candidates=["fix_v1"], rows=ev["rows"],
                      primary_metric="9106", comparisons=1, srm_warning=False)
    text = " ".join(messages.winner_lines(v, 50))
    assert "checkout_error" in text and "went down from 3.00% to 2.00%" in text and "lower is better" in text
    assert messages.numbers_match(text, v, extra={"95%", "50"})
    assert not messages.numbers_match(text + " It improved by 77.7%.", v, extra={"95%", "50"})


def test_wording_for_harm_and_headline(one_cycle):
    _, _, conn, _, _, _ = one_cycle
    ev = json.loads(conn.execute("SELECT payload_json FROM audit_events WHERE event_type='EVALUATED' AND json_extract(payload_json,'$.experiment_id')=9004").fetchone()[0])
    v = stats.Verdict(verdict="SEVERE_HARM", priority="HIGH", next_node="x", harmful_arms=["retry_b"], safe_state="control",
                      rows=ev["rows"], critical_metrics=["9104"], thresholds={"harm_max_win_probability": 0.05}, alert=True)
    text = " ".join(messages.harm_lines(v))
    assert messages.headline(v) == "CRITICAL metric: payment_failure"
    assert "1.25% against 4.75%" in text and "Absolute ceiling 2.00%: breached" in text and "Safe state proposed: control. Nothing has been changed." in text


# ------------------------------------------------------------------------------------ flags stale (read-only)
def _repo(tmp_path):
    repo = tmp_path / "app"
    (repo / "lib").mkdir(parents=True)
    (repo / "lib" / "checkout.py").write_text("if flags.is_enabled('checkout_cta'):\n    pass\nlabel = 'checkoutCta'\n")
    (repo / "lib" / "other.py").write_text("x = 'checkout_cta_v2_unrelated'\n# nothing here\n")      # a different, longer name: a decoy
    (repo / "build").mkdir()
    (repo / "build" / "gen.py").write_text("checkout_cta\n")                                         # excluded path
    return repo


def test_flags_stale_lists_only_rolled_out_flags_with_references(tmp_path):
    from guardian import flagscan
    rt, _, conn, _, _ = make_runtime(tmp_path)
    run_monitor(rt)
    repo = _repo(tmp_path)
    before = {p: p.read_text() for p in repo.rglob("*") if p.is_file()}
    assert flagscan.stale_flags(conn, rt.gateway, repo, 55611) == []                       # nothing reached VERIFIED yet
    pid = proposals(conn)[9001]["proposal_id"]
    for s in ("APPROVED", "SHIFTING", "APPLIED", "VERIFIED"):
        db.transition(conn, pid, s, actor="x")
    rows = flagscan.stale_flags(conn, rt.gateway, repo, 55611)
    assert len(rows) == 1 and rows[0]["feature"] == "checkout_cta" and rows[0]["stale"]
    hits = {(h["path"], h["line"]) for h in rows[0]["local_hits"]}
    assert hits == {("lib/checkout.py", 1), ("lib/checkout.py", 3)}                         # decoy and excluded path ignored
    assert {p: p.read_text() for p in repo.rglob("*") if p.is_file()} == before            # strictly read-only


def test_flags_stale_reports_clean_when_no_references(tmp_path):
    from guardian import flagscan
    rt, _, conn, _, _ = make_runtime(tmp_path)
    run_monitor(rt)
    pid = proposals(conn)[9006]["proposal_id"]
    for s in ("APPROVED", "SHIFTING", "APPLIED", "VERIFIED"):
        db.transition(conn, pid, s, actor="x")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert flagscan.stale_flags(conn, rt.gateway, empty, 55611)[0]["stale"] is False


def test_key_forms():
    from guardian.flagscan import key_forms
    assert key_forms("checkout_cta") == {"checkout_cta", "checkout-cta", "checkoutCta", "CheckoutCta"}


def test_scan_does_not_match_longer_names(tmp_path):
    from guardian.flagscan import scan_repo
    (tmp_path / "a.py").write_text("a = 'checkout_cta'\nb = 'checkout_cta_v2'\nc = 'my_checkout_cta'\nd = 'checkout-cta-v2'\ne = 'checkout-cta'\n")
    assert [h["line"] for h in scan_repo(tmp_path, "checkout_cta")] == [1, 5]


# ------------------------------------------------------------------------------------ gate G1 vs the unchanged short-circuit
def _later(iso: str, minutes: int) -> str:
    from datetime import timedelta
    return (stats.parse_ts(iso) + timedelta(minutes=minutes)).isoformat()


def test_a_frozen_snapshot_is_re_judged_as_stale(tmp_path):
    """An experiment whose results stop advancing must still cross gate G1 (the case `guardian refresh` is for).

    The evidence hash is a function of the payloads alone, so without the age check beside it the unchanged
    short-circuit would keep the last trusted verdict for ever and `stale_results` could never fire.
    """
    rt, _, conn, source, _ = make_runtime(tmp_path)
    run_monitor(rt)
    first = conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    assert last_eval(conn, 9001)["verdict"] == "WINNER"                       # trusted while the snapshot was fresh

    frozen = source.now()                                                     # same snapshots, but hours pass
    source.now = lambda: _later(frozen, 2 * 60)
    state = run_monitor(rt)

    # 13, not 14: the experiment whose results were never computed is already DATA_UNTRUSTED on `null_results`,
    # and age says nothing about a snapshot that does not exist, so it rightly keeps short-circuiting.
    assert state["totals"]["evaluated"] == 13 and state["totals"]["unchanged"] == 1
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == first + 13
    row = last_eval(conn, 9001)
    assert row["verdict"] == "DATA_UNTRUSTED"
    assert stats.STALE_RESULTS in [r["code"] for r in json.loads(row["reasons_json"])]


def test_a_snapshot_already_judged_stale_is_not_re_recorded(tmp_path):
    """Once the stale verdict is on record the short-circuit takes over again: no row per cycle."""
    rt, _, conn, source, _ = make_runtime(tmp_path)
    frozen = source.now()
    source.now = lambda: _later(frozen, 2 * 60)
    run_monitor(rt)
    after_first = conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    state = run_monitor(rt)
    assert state["totals"]["unchanged"] == 14 and state["totals"]["evaluated"] == 0
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == after_first


# ------------------------------------------------------------- discovery survives a transport blip
def _break_discovery(rt, tool="list_organizations"):
    """Make one gateway read raise, the way a dropped MCP session does mid-walk."""
    real = rt.gateway.read

    def read(name, args=None, **kw):
        if name == tool:
            raise GatewayError("HTTP_ERROR", "transport error: MCPError: connection reset")
        return real(name, args, **kw)

    rt.gateway.read = read
    return rt


def test_a_transport_error_during_discovery_does_not_kill_the_cycle(tmp_path):
    """The whole point: one blip must cost the cycle, not crash the runner out of it."""
    rt, _, conn, _, _ = make_runtime(tmp_path)
    _break_discovery(rt)
    state = run_monitor(rt)                                      # must not raise
    assert state["totals"]["errors"] == 1 and state["totals"]["evaluated"] == 0
    assert state["discovery_failed"] is True
    rows = conn.execute("SELECT payload_json FROM audit_events WHERE event_type='DISCOVERY_FAILED'").fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0])["code"] == "HTTP_ERROR"


def test_a_failed_discovery_is_recorded_as_a_failure_not_as_an_empty_queue(tmp_path):
    """A cycle that found nothing and a cycle that broke must be told apart from the record alone."""
    rt, _, conn, _, _ = make_runtime(tmp_path)
    _break_discovery(rt)
    run_monitor(rt)
    done = json.loads(conn.execute("SELECT payload_json FROM audit_events WHERE event_type='CYCLE_DONE'").fetchone()[0])
    assert done["discovery_failed"] is True and done["totals"]["errors"] == 1


def test_an_experiment_level_fetch_error_still_only_costs_that_experiment(tmp_path):
    """The contained path is unchanged: `fetch_evidence` keeps catching its own GatewayError."""
    rt, _, conn, _, _ = make_runtime(tmp_path)
    real = rt.gateway.read

    def read(name, args=None, **kw):
        if name == "get_experiment" and (args or {}).get("experiment_id") == 9001:
            raise GatewayError("HTTP_ERROR", "transport error: MCPError")
        return real(name, args, **kw)

    rt.gateway.read = read
    state = run_monitor(rt)
    assert state["totals"]["errors"] == 1 and state["totals"]["evaluated"] == 13      # the other 13 still judged
    assert not state.get("discovery_failed")


def test_no_allowed_environment_says_so_instead_of_reporting_a_quiet_cycle(tmp_path):
    """A fresh Flagsmith project gets new environment ids; policy.yaml still names the old ones."""
    rt, _, conn, _, _ = make_runtime(tmp_path)
    rt.policy = rt.gateway.policy = replace(rt.policy, allowed_environments=(999999,))
    state = run_monitor(rt)
    assert state["totals"]["evaluated"] == 0 and state["totals"]["errors"] == 0       # nothing broke...
    row = conn.execute("SELECT payload_json FROM audit_events WHERE event_type='NO_MONITORED_ENVIRONMENT'").fetchone()
    assert row is not None, "an all-zero cycle with no explanation is the bug"        # ...but it is not silent
    p = json.loads(row[0])
    assert p["allowed_environments"] == [999999] and DEV_ID in p["found"]


def test_a_cycle_with_a_monitored_environment_says_nothing_about_environments(one_cycle):
    _, _, conn, _, _, _ = one_cycle
    assert conn.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='NO_MONITORED_ENVIRONMENT'").fetchone()[0] == 0
