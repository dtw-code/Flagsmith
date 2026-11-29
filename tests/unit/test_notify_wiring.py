"""K2: the wiring. An ask that opens gets exactly one message, and Slack can never stall the system.

The three properties worth a test each, because each one is a way the feature could do harm rather
than fail:

* a gate that opens notifies **once**, and a replay or a restart does not notify again;
* a Slack failure does not roll back the ask, stop the runner or reach a graph;
* nothing is queued at all unless the operator switched it on.
"""
import json

import pytest

from guardian.notify import setup as notify_setup
from guardian.notify.outbox import Outbox, PermanentError, SendError
from guardian.notify.slack import RecordingSink
from guardian.runner.asks import AskStore, DbChannel, Waiting, current_approver
from guardian.setup import config as C
from guardian.store import db

pytestmark = pytest.mark.unit

EV, PH = "e" * 64, "p" * 64


def make_world(status="PENDING_APPROVAL"):
    conn = db.open_db(":memory:", synchronous="OFF")
    pid = db.create_proposal(conn, kind="ROLLBACK", experiment_id=1, environment_id=2, feature_id=3,
                             feature_name="checkout_cta", verdict="SEVERE_HARM", priority="HIGH",
                             plan_hash=PH, evidence_hash=EV)
    db.update_proposal_fields(conn, pid, to_state_json=json.dumps({"plan_hashes": {"control": PH}}))
    return conn, pid


def request(pid, **over):
    r = {"proposal_id": pid, "gate": "A1", "kind": "ROLLBACK", "headline": "Roll back checkout_cta",
         "priority": "HIGH", "alert": True, "verdict": "SEVERE_HARM", "experiment_id": 1,
         "experiment_name": "Checkout CTA", "feature_name": "checkout_cta", "environment_id": 2,
         "mode": "dry_run", "evidence_hash": EV, "evidence_lines": [], "candidates": ["control"],
         "choose_required": False, "plan_hashes": {"control": PH}, "typed_phrase": "END 1",
         "steps": [{"n": 1, "text": "End the experiment", "reversible": False}],
         "steps_by_candidate": {}, "ttl_minutes": 60}
    r.update(over)
    return r


def wired(conn, *, kinds=("ask", "alert", "reminder"), scrub=None):
    """A DbChannel with notices on, as `Runner.run` builds it."""
    notices = notify_setup.Notices(sink=RecordingSink(), kinds=kinds, public_url="http://127.0.0.1:8765")
    outbox = Outbox(conn, kinds=kinds, scrub=scrub)
    return DbChannel(conn, scrub, outbox=outbox, notices=notices), outbox, notices


# --------------------------------------------------------------------------- an ask notifies once
def test_an_open_ask_queues_one_notice_naming_the_gate_and_the_link():
    conn, pid = make_world()
    ch, outbox, notices = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ask_id = ch.store.open_asks()[0]["id"]
    row = outbox.get("ask", str(ask_id))
    assert row is not None and row["status"] == "pending" and row["proposal_id"] == pid
    assert "A1" in row["text"] and "Roll back checkout_cta" in row["text"]
    assert f"http://127.0.0.1:8765/asks/{ask_id}" in row["text"]
    assert outbox.drain(notices.sink)["sent"] == 1
    assert len(notices.sink.posts) == 1


def test_the_graph_asking_again_does_not_queue_a_second_notice():
    """A graph re-enters its interrupt on every drive, so `ask` is called over and over while a person
    thinks. That must be one message, not one per tick."""
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    for _ in range(5):
        with pytest.raises(Waiting):
            ch.ask(request(pid))
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices WHERE kind='ask'").fetchone()["n"] == 1


def test_a_restart_does_not_notify_again():
    """The whole reason the dedupe lives in SQLite: a fresh process has no memory of what it sent."""
    conn, pid = make_world()
    ch, outbox, notices = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    assert outbox.drain(notices.sink)["sent"] == 1
    fresh_ch, fresh_outbox, fresh_notices = wired(conn)           # a new process, same database
    with pytest.raises(Waiting):
        fresh_ch.ask(request(pid))
    assert fresh_outbox.drain(fresh_notices.sink)["sent"] == 0
    assert fresh_notices.sink.posts == []


def test_a_withdrawn_and_reopened_ask_is_a_new_notice():
    """New evidence means a new question, so it has to be announced again - the ask id is the ref,
    and the replacement ask has a new id."""
    conn, pid = make_world()
    ch, outbox, notices = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    first = ch.store.open_asks()[0]["id"]
    db.update_proposal_fields(conn, pid, evidence_hash="f" * 64)
    with pytest.raises(Waiting):
        ch.ask(request(pid, evidence_hash="f" * 64))
    second = ch.store.open_asks()[0]["id"]
    # Three messages tell the whole story: the question, that it was withdrawn, and the new question.
    assert sorted(r["ref"] for r in conn.execute("SELECT ref FROM outbound_notices WHERE kind='ask'")) \
        == sorted([str(first), f"{first}:withdrawn", str(second)])
    assert outbox.drain(notices.sink)["sent"] == 3


def test_the_notice_never_carries_the_typed_phrase_or_the_hashes():
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    text = outbox.get("ask", str(ch.store.open_asks()[0]["id"]))["text"]
    assert "END 1" not in text and PH not in text and EV not in text


def test_a_secret_in_a_request_is_scrubbed_before_it_is_queued():
    """The ask payload is already scrubbed on its way into `pending_asks`; the notice must be too."""
    from guardian.gateway.redact import Redactor
    conn, pid = make_world()
    r = Redactor(["supersecretvalue"])
    ch, outbox, _ = wired(conn, scrub=r.text)
    with pytest.raises(Waiting):
        ch.ask(request(pid, headline="Roll back supersecretvalue"))
    assert "supersecretvalue" not in outbox.get("ask", str(ch.store.open_asks()[0]["id"]))["text"]


# --------------------------------------------------------------------------- Slack cannot stall anything
def test_a_failing_sink_leaves_the_ask_open_and_answerable():
    """The property that matters most. If Slack being down could stop an ask being recorded, the
    system would be unable to ask a person *because* Slack was down."""
    conn, pid = make_world()
    ch, outbox, notices = wired(conn)
    notices.sink = RecordingSink(fail_times=1, error=PermanentError("invalid_auth"))
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    assert outbox.drain(notices.sink) == {"sent": 0, "failed": 1, "deferred": 0}
    ask = ch.store.open_asks()[0]                                  # still there, still open
    assert ch.store.answer(ask["id"], {"decision": "approve", "typed_phrase": "END 1"}, "local-operator").ok
    assert ch.ask(request(pid))["decision"] == "approve"           # and the graph gets its decision


def test_an_exploding_sink_does_not_escape_the_drain():
    class Broken:
        def send(self, text, *, thread_ts=None):
            raise RuntimeError("boom")

    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    assert outbox.drain(Broken()) == {"sent": 0, "failed": 0, "deferred": 1}


def test_a_broken_notifier_never_stops_the_runtime_being_built():
    """`notify.setup.build` is called while wiring the runtime, so it must not raise, whatever it finds."""
    class AngryBroker:
        def optional(self, name, purpose=""):
            raise RuntimeError("keyring is locked: token=xoxb-leaked")

    cfg = C.Config(profile="sandbox")
    cfg.slack = C.Slack(enabled=True, channel="C1")
    n = notify_setup.build(cfg, AngryBroker())
    assert not n.on and n.state == "broken"
    # The exception TYPE, never its message: `reason` is written to `runner_status` and the startup
    # audit payload, and nothing redacts it on that path, so a store that puts a value in its error
    # text must not get it into the database.
    assert "RuntimeError" in n.reason and "xoxb-leaked" not in n.reason


# --------------------------------------------------------------------------- off by default
def test_nothing_is_queued_when_slack_is_off():
    conn, pid = make_world()
    ch = DbChannel(conn)                                           # how every existing caller builds it
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 0


def test_an_askstore_without_an_outbox_still_opens_asks():
    """The web UI builds one of these to answer an ask. It must not need a notifier."""
    conn, pid = make_world()
    assert AskStore(conn).open(request(pid)) > 0


def test_build_reports_why_it_is_off_rather_than_pretending():
    cfg = C.Config()                                               # defaults: disabled
    assert notify_setup.build(cfg, None).state == "off"
    cfg.slack = C.Slack(enabled=True, channel="")
    assert notify_setup.build(cfg, None).state == "incomplete"
    cfg.slack = C.Slack(enabled=True, channel="C1", notify=[])
    assert notify_setup.build(cfg, None).state == "incomplete"

    class Store:
        def optional(self, name, purpose=""):
            return None

    cfg.slack = C.Slack(enabled=True, channel="C1")
    n = notify_setup.build(cfg, Store())
    assert n.state == "incomplete" and "SLACK_BOT_TOKEN" in n.reason and not n.on


def test_a_disabled_notifier_queues_nothing_so_no_rows_pile_up():
    """`kinds` is empty when it is off, so the table stays empty instead of filling with messages
    that will never be sent."""
    conn, _ = make_world()
    n = notify_setup.build(C.Config(), None)
    outbox = Outbox(conn, kinds=n.kinds)
    assert outbox.enqueue("ask", "1", "text") is None
    assert outbox.enqueue("alert", "2", "text") is None


def test_a_ready_notifier_says_what_it_will_do():
    class Store:
        def optional(self, name, purpose=""):
            return "xoxb-abc123456789"

    cfg = C.Config(profile="sandbox")
    cfg.slack = C.Slack(enabled=True, channel="C0123ABCD", notify=["ask"])
    n = notify_setup.build(cfg, Store())
    assert n.on and n.state == "ready" and "C0123ABCD" in n.reason


# --------------------------------------------------------------------------- alerts
def test_an_alert_notice_is_queued_and_info_is_not():
    from guardian.channels.base import Message
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    ch.notify(Message("alert", "Proposal failed read-back", "conversion does not match", pid, 1))
    ch.notify(Message("info", "Pull request raised", "#12", pid, 1))
    rows = conn.execute("SELECT kind, text FROM outbound_notices").fetchall()
    assert [r["kind"] for r in rows] == ["alert"]
    assert "read-back" in rows[0]["text"]


def test_the_same_alert_twice_is_one_notice():
    """A graph that replays after a crash re-states its alerts. A channel that cries wolf after every
    restart gets muted, which is the real failure."""
    from guardian.channels.base import Message
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    for _ in range(3):
        ch.notify(Message("alert", "Proposal failed read-back", "conversion does not match", pid, 1))
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 1


def test_a_different_alert_is_its_own_notice():
    from guardian.channels.base import Message
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    ch.notify(Message("alert", "Proposal failed read-back", "conversion", pid, 1))
    ch.notify(Message("alert", "Probe does not match", "served control", pid, 1))
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 2


def test_alerts_are_still_audited_when_slack_is_off():
    """Queuing is additive: the NOTICE audit event is what it always was."""
    from guardian.channels.base import Message
    conn, pid = make_world()
    DbChannel(conn).notify(Message("alert", "Proposal failed read-back", "x", pid, 1))
    assert conn.execute("SELECT COUNT(*) n FROM audit_events WHERE event_type='NOTICE'").fetchone()["n"] == 1


# --------------------------------------------------------------------------- withdrawal replies
def test_withdrawing_an_ask_replies_in_its_thread():
    """A notice whose page no longer has a question on it leaves the reader guessing whether they
    missed their chance."""
    conn, pid = make_world()
    ch, outbox, notices = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ask_id = ch.store.open_asks()[0]["id"]
    assert outbox.drain(notices.sink)["sent"] == 1
    ch.store.withdraw(ask_id, "the evidence moved after you were shown it")
    row = outbox.get("ask", f"{ask_id}:withdrawn")
    assert row is not None and "withdrawn" in row["text"]
    assert "the evidence moved" in row["text"] and "Nothing was changed" in row["text"]
    assert outbox.drain(notices.sink)["sent"] == 1
    assert notices.sink.posts[-1]["thread_ts"] is not None          # a reply, not a new message


def test_a_withdrawal_notice_carries_no_link():
    """There is nothing to go and do, so a link would only invite a wasted click."""
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ask_id = ch.store.open_asks()[0]["id"]
    ch.store.withdraw(ask_id, "superseded")
    assert "/asks/" not in outbox.get("ask", f"{ask_id}:withdrawn")["text"]


def test_withdrawing_twice_replies_once():
    conn, pid = make_world()
    ch, outbox, _ = wired(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ask_id = ch.store.open_asks()[0]["id"]
    assert ch.store.withdraw(ask_id, "superseded") is True
    assert ch.store.withdraw(ask_id, "superseded again") is False   # already withdrawn: no row, no notice
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices WHERE ref LIKE '%withdrawn'").fetchone()["n"] == 1


def test_withdrawing_notifies_nothing_when_slack_is_off():
    conn, pid = make_world()
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ch.store.withdraw(ch.store.open_asks()[0]["id"], "superseded")
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 0


# --------------------------------------------------------------------------- the home page line
def test_the_home_page_says_nothing_when_slack_is_off():
    from guardian.web.ui import notices_line
    assert notices_line({}) == ""
    assert notices_line({"notices": "off"}) == ""


def test_the_home_page_shows_counts_and_reddens_on_failure():
    from guardian.web.ui import notices_line
    ok = notices_line({"notices": "ready", "notices_counts": {"sent": 3, "pending": 0, "failed": 0}})
    assert "Slack ready" in ok and "3 sent" in ok and "err" not in ok
    bad = notices_line({"notices": "ready", "notices_counts": {"sent": 1, "failed": 2, "last_error": "invalid_auth"}})
    assert "2 failed" in bad and "invalid_auth" in bad and "err" in bad


def test_the_home_page_says_why_a_configured_notifier_is_not_working():
    """A silently dead notifier is worse than none: an operator would believe Slack will tell them."""
    from guardian.web.ui import notices_line
    line = notices_line({"notices": "incomplete", "notices_reason": "SLACK_BOT_TOKEN is not set"})
    assert "SLACK_BOT_TOKEN is not set" in line and "err" in line
