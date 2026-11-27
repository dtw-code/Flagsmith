"""K1: the outbox and the Slack formatter. No network and no credentials, so this is the `unit` tier.

What these tests are really defending:

* a restart, a retry or a double enqueue must never post the same thing twice;
* a Slack failure must never reach the caller, because the caller is a gate recording that a person
  is needed, and the system must be able to ask for a person while Slack is down;
* a message must not carry a secret, a hash, a typed phrase or a diff.
"""
from datetime import datetime, timedelta, timezone

import pytest

from guardian.gateway.redact import Redactor
from guardian.notify import outbox as ob
from guardian.notify.outbox import Outbox, PermanentError, SendError
from guardian.notify.slack import (FOOTER, RecordingSink, SlackSink, alert_text, ask_text, plan_summary,
                                   reminder_text, withdrawn_text)
from guardian.setup import config as cfg_mod
from guardian.store import db

pytestmark = pytest.mark.unit

T0 = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)
        return self.t


@pytest.fixture
def conn():
    c = db.open_db(":memory:", synchronous="OFF")
    yield c
    c.close()


def box(conn, **kw):
    kw.setdefault("now", Clock())
    return Outbox(conn, **kw)


def request(**over):
    """An A1 ApprovalRequest, shaped as `graphs/proposal.py` builds it."""
    req = {"proposal_id": "prop_1", "gate": "A1", "kind": "ROLLBACK", "headline": "Roll back checkout_cta",
           "priority": "HIGH", "alert": True, "verdict": "SEVERE_HARM", "experiment_id": 9001,
           "experiment_name": "Checkout CTA", "feature_name": "checkout_cta", "environment_id": 119158,
           "mode": "live", "evidence_hash": "c" * 64, "evidence_lines": ["conversion down 12%"],
           "candidates": ["control"], "choose_required": False, "plan_hashes": {"control": "a" * 64},
           "typed_phrase": "END 9001", "ttl_minutes": 60,
           "steps": [{"n": 1, "text": "End the experiment", "reversible": False, "tool": "experiment_complete"},
                     {"n": 2, "text": "Serve control to everyone", "reversible": True, "tool": "flag_update"}],
           "steps_by_candidate": {}}
    req.update(over)
    return req


# --------------------------------------------------------------------------- enqueue and dedupe
def test_enqueue_then_drain_sends_once(conn):
    o, sink = box(conn), RecordingSink()
    assert o.enqueue("ask", "17", "an ask is open", proposal_id="prop_1") is not None
    assert o.drain(sink) == {"sent": 1, "failed": 0, "deferred": 0}
    assert [p["text"] for p in sink.posts] == ["an ask is open"]
    assert o.get("ask", "17")["status"] == "sent"
    assert o.drain(sink)["sent"] == 0 and len(sink.posts) == 1       # a sent notice is not due again


def test_same_ref_twice_is_one_row(conn):
    """The restart guarantee: the second enqueue is refused by the unique index, not by Python."""
    o = box(conn)
    first = o.enqueue("ask", "17", "an ask is open")
    assert first is not None
    assert o.enqueue("ask", "17", "an ask is open again") is None
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 1
    assert o.get("ask", "17")["text"] == "an ask is open"            # the first wording stands


def test_same_ref_in_another_kind_is_a_separate_notice(conn):
    o = box(conn)
    assert o.enqueue("ask", "17", "open") is not None
    assert o.enqueue("reminder", "17", "still waiting") is not None


def test_a_kind_that_is_off_is_dropped_at_enqueue(conn):
    o = box(conn, kinds=("ask", "alert"))
    assert o.enqueue("info", "prop_1", "PR raised") is None
    assert conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 0
    assert o.enqueue("ask", "1", "open") is not None


def test_unknown_kind_is_a_programming_error(conn):
    with pytest.raises(ValueError):
        box(conn).enqueue("email", "1", "hello")


def test_text_is_scrubbed_before_it_is_stored(conn):
    """A secret must not reach the table, never mind the channel: redaction happens at enqueue, so a
    notice that is never sent still cannot leak from the database."""
    r = Redactor(["supersecretvalue"])
    o = box(conn, scrub=r.text)
    o.enqueue("alert", "a1", "the call failed with key supersecretvalue and token ghp_" + "a" * 30)
    stored = o.get("alert", "a1")["text"]
    assert "supersecretvalue" not in stored and "ghp_" not in stored and "***" in stored


def test_text_is_truncated(conn):
    o = box(conn)
    o.enqueue("alert", "a1", "x" * 5000)
    assert len(o.get("alert", "a1")["text"]) == ob.TEXT_LIMIT


# --------------------------------------------------------------------------- failure handling
def test_a_transient_failure_backs_off_and_stays_pending(conn):
    clock = Clock()
    o = box(conn, now=clock)
    o.enqueue("ask", "17", "an ask is open")
    assert o.drain(RecordingSink(fail_times=1)) == {"sent": 0, "failed": 0, "deferred": 1}
    row = o.get("ask", "17")
    assert row["status"] == "pending" and row["attempts"] == 1 and row["error"]
    assert o.drain(RecordingSink())["sent"] == 0                     # not due yet: the backoff holds it
    clock.advance(ob.BACKOFF[0] + 1)
    sink = RecordingSink()
    assert o.drain(sink)["sent"] == 1 and len(sink.posts) == 1       # and then it goes, exactly once
    assert o.get("ask", "17")["error"] is None


def test_it_gives_up_after_max_attempts(conn):
    clock = Clock()
    o = box(conn, now=clock)
    o.enqueue("ask", "17", "an ask is open")
    for _ in range(ob.MAX_ATTEMPTS):
        clock.advance(1000)
        o.drain(RecordingSink(fail_times=1))
    row = o.get("ask", "17")
    assert row["status"] == "failed" and row["attempts"] == ob.MAX_ATTEMPTS
    clock.advance(10000)
    assert o.drain(RecordingSink())["sent"] == 0                     # failed is final; it is not retried forever


def test_a_permanent_failure_is_not_retried(conn):
    o = box(conn)
    o.enqueue("ask", "17", "an ask is open")
    tally = o.drain(RecordingSink(fail_times=1, error=PermanentError("channel_not_found")))
    assert tally == {"sent": 0, "failed": 1, "deferred": 0}
    row = o.get("ask", "17")
    assert row["status"] == "failed" and row["attempts"] == 1 and "channel_not_found" in row["error"]


def test_retry_after_overrides_the_backoff(conn):
    """A 429 says how long to wait, and guessing shorter is how an app gets limited harder."""
    clock = Clock()
    o = box(conn, now=clock)
    o.enqueue("ask", "17", "an ask is open")
    o.drain(RecordingSink(fail_times=1, error=SendError("ratelimited", retry_after=300.0)))
    clock.advance(ob.BACKOFF[0] + 1)
    assert o.drain(RecordingSink())["sent"] == 0                     # the ladder would have sent it; 300 s has not passed
    clock.advance(300)
    assert o.drain(RecordingSink())["sent"] == 1


def test_an_undeclared_sink_failure_never_reaches_the_caller(conn):
    """The runner tick calls this. A sink that raises something it never declared must not stop the
    runner from driving proposals, so it is treated as transient."""
    class Broken:
        def send(self, text, *, thread_ts=None):
            raise RuntimeError("boom")

    o = box(conn)
    o.enqueue("ask", "17", "an ask is open")
    assert o.drain(Broken()) == {"sent": 0, "failed": 0, "deferred": 1}
    assert "boom" in o.get("ask", "17")["error"]


def test_no_sink_is_not_an_error(conn):
    """Slack off, or a token missing: notices queue harmlessly and nothing pretends to have been sent."""
    o = box(conn)
    o.enqueue("ask", "17", "an ask is open")
    assert o.drain(None) == {"sent": 0, "failed": 0, "deferred": 0}
    assert o.get("ask", "17")["status"] == "pending"


def test_drain_limit_is_respected(conn):
    o, sink = box(conn), RecordingSink()
    for i in range(5):
        o.enqueue("alert", f"a{i}", f"alert {i}")
    assert o.drain(sink, limit=2)["sent"] == 2
    assert o.drain(sink, limit=10)["sent"] == 3


# --------------------------------------------------------------------------- threading and status
def test_a_reply_threads_under_its_parent(conn):
    o, sink = box(conn), RecordingSink()
    o.enqueue("ask", "17", "an ask is open")
    o.drain(sink)
    parent_ts = o.get("ask", "17")["message_ts"]
    o.enqueue("reminder", "17", "still waiting", thread_ref=("ask", "17"))
    o.drain(sink)
    assert sink.posts[-1]["thread_ts"] == parent_ts


def test_a_reply_whose_parent_failed_goes_out_on_its_own(conn):
    """A thread is a nicety; a person reading the message is the point. So a reminder whose ask never
    made it out is still sent, unthreaded, rather than held back or dropped."""
    o = box(conn)
    o.enqueue("ask", "17", "an ask is open")
    o.drain(RecordingSink(fail_times=1, error=PermanentError("channel_not_found")))
    assert o.get("ask", "17")["status"] == "failed"
    o.enqueue("reminder", "17", "still waiting", thread_ref=("ask", "17"))
    sink = RecordingSink()
    assert o.drain(sink)["sent"] == 1
    assert sink.posts[0]["thread_ts"] is None


def test_a_parent_and_its_reply_in_one_batch_still_thread(conn):
    """The parent is sent first (ordered by id), so the reply finds its timestamp within the same drain."""
    o, sink = box(conn), RecordingSink()
    o.enqueue("ask", "17", "an ask is open")
    o.enqueue("reminder", "17", "still waiting", thread_ref=("ask", "17"))
    assert o.drain(sink)["sent"] == 2
    assert sink.posts[0]["thread_ts"] is None
    assert sink.posts[1]["thread_ts"] == o.get("ask", "17")["message_ts"]


def test_counts_report_what_the_home_page_shows(conn):
    o = box(conn)
    o.enqueue("ask", "1", "one")
    o.enqueue("ask", "2", "two")
    o.enqueue("ask", "3", "three")
    o.drain(RecordingSink(), limit=1)
    o.drain(RecordingSink(fail_times=1, error=PermanentError("invalid_auth")), limit=1)
    counts = o.counts()
    assert counts["sent"] == 1 and counts["failed"] == 1 and counts["pending"] == 1
    assert "invalid_auth" in counts["last_error"] and counts["last_error_time"]


def test_a_send_is_audited(conn):
    o = box(conn)
    o.enqueue("ask", "17", "an ask is open", proposal_id="prop_1")
    o.drain(RecordingSink())
    types = [r["event_type"] for r in conn.execute("SELECT event_type FROM audit_events").fetchall()]
    assert "NOTICE_SENT" in types


# --------------------------------------------------------------------------- the words
def test_ask_text_says_the_gate_the_experiment_and_where_to_go():
    text = ask_text(request(), 17, public_url="http://127.0.0.1:8765")
    assert "A1" in text and "approval needed" in text
    assert "Roll back checkout_cta" in text
    assert "Checkout CTA" in text and "SEVERE_HARM" in text and "checkout_cta" in text
    assert "http://127.0.0.1:8765/asks/17" in text
    assert FOOTER in text                                            # a reader must know Slack cannot answer


def test_ask_text_carries_no_secret_no_hash_no_typed_phrase_no_diff():
    """The security property of the whole feature. A typed phrase in a channel would hand anyone in
    that channel the one thing that proves a person looked at the real page."""
    req = request(diff="--- a/app.py\n+++ b/app.py\n-    if flags.checkout_cta:")
    text = ask_text(req, 17, public_url="http://127.0.0.1:8765")
    assert "a" * 64 not in text and "c" * 64 not in text
    assert "END 9001" not in text
    assert "app.py" not in text and "+++" not in text
    assert "evidence_hash" not in text and "plan_hash" not in text


def test_ask_text_tags_the_mode():
    assert "LIVE" in ask_text(request(mode="live"), 1, public_url="u")
    assert "DRY RUN" in ask_text(request(mode="dry_run"), 1, public_url="u")
    assert "DRY RUN" in ask_text(request(mode=None), 1, public_url="u")   # unknown is never read as live


@pytest.mark.parametrize("gate,word", [("A1", "shift traffic"), ("A2", "worktree"),
                                       ("A3", "pull request"), ("A4", "delete the flag")])
def test_each_gate_says_what_it_is_about(gate, word):
    assert word in ask_text(request(gate=gate), 1, public_url="u")


def test_plan_summary_counts_steps_and_names_the_first():
    assert plan_summary(request()) == "2 steps, 1 irreversible - End the experiment"
    assert plan_summary({"steps": []}) == "no steps recorded"
    assert plan_summary({"steps": [{"text": "Create a worktree", "reversible": True}]}) == "1 step - Create a worktree"


def test_plan_summary_does_not_list_the_steps():
    """A channel is where a person learns there is a decision; the page is where they see it."""
    assert "Serve control to everyone" not in ask_text(request(), 1, public_url="u")


def test_a_url_with_a_trailing_slash_does_not_double_up():
    assert "http://host:8765/asks/5" in ask_text(request(), 5, public_url="http://host:8765/")


def test_reminder_says_nothing_has_changed():
    text = reminder_text(request(), 17, public_url="http://h", waiting_minutes=240)
    assert "4.0 h" in text and "still waiting" in text
    assert "Nothing has been changed" in text
    assert "http://h/asks/17" in text
    assert "30 min" in reminder_text(request(), 1, public_url="http://h", waiting_minutes=30)


def test_withdrawn_says_why_and_that_nothing_changed():
    text = withdrawn_text(request(), 17, "the plan or the evidence changed after this was shown")
    assert "A1 withdrawn" in text and "Roll back checkout_cta" in text
    assert "the plan or the evidence changed" in text
    assert "Nothing was changed" in text and "asked again" in text
    assert "/asks/" not in text                                      # nothing to go and do


def test_withdrawn_without_a_reason_still_reads():
    assert "Nothing was changed" in withdrawn_text(request(), 1, "")


def test_alert_text_is_a_title_and_a_body():
    text = alert_text("Proposal prop_1 failed", "the read-back does not match", proposal_id="prop_1")
    assert "Proposal prop_1 failed" in text and "read-back" in text and "prop_1" in text


def test_alert_body_is_capped():
    assert len(alert_text("t", "x" * 2000)) < 700


# --------------------------------------------------------------------------- the sink's own rules
class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        import json
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def sink(payload, *, captured=None):
    def opener(req, timeout=None):
        if captured is not None:
            captured.append(req)
        return FakeResponse(payload)
    return SlackSink("xoxb-token", "C123", opener=opener)


def test_ok_false_on_an_http_200_is_a_failure():
    """Slack answers 200 with `ok: false`. A transport success is not proof of delivery - the same
    rule as every other adapter here (architecture rule 7)."""
    with pytest.raises(SendError):
        sink({"ok": False, "error": "something_odd"}).send("hello")


def test_a_bad_token_or_channel_is_permanent():
    for err in ("invalid_auth", "channel_not_found", "not_in_channel"):
        with pytest.raises(PermanentError):
            sink({"ok": False, "error": err}).send("hello")


def test_ratelimited_in_the_body_carries_a_retry_after():
    with pytest.raises(SendError) as e:
        sink({"ok": False, "error": "ratelimited"}).send("hello")
    assert not isinstance(e.value, PermanentError) and e.value.retry_after == 60.0


def test_a_successful_post_returns_the_timestamp_for_threading():
    assert sink({"ok": True, "ts": "1711.0001"}).send("hello").ts == "1711.0001"


def test_the_request_is_a_bearer_post_with_the_channel_and_no_thread_by_default():
    import json
    captured = []
    sink({"ok": True, "ts": "1"}, captured=captured).send("hello")
    req = captured[0]
    assert req.method == "POST" and req.get_header("Authorization") == "Bearer xoxb-token"
    body = json.loads(req.data)
    assert body == {"channel": "C123", "text": "hello"}
    sink({"ok": True, "ts": "2"}, captured=captured).send("reply", thread_ts="1")
    assert json.loads(captured[1].data)["thread_ts"] == "1"


def test_a_sink_without_a_token_or_channel_refuses_to_exist():
    for token, channel in (("", "C1"), ("xoxb", "")):
        with pytest.raises(ValueError):
            SlackSink(token, channel)


# --------------------------------------------------------------------------- config
def test_config_notice_kinds_match_the_outbox():
    """`config.py` spells the kinds out rather than importing the store; this is what stops them drifting."""
    assert cfg_mod.NOTICE_KINDS == ob.KINDS


def test_config_defaults_are_off_with_the_agreed_notice_set():
    c = cfg_mod.Config()
    assert c.slack.enabled is False and c.slack.channel == ""
    assert c.slack.notify == ["ask", "alert", "reminder"]             # info off: pleasant, not actionable
    assert c.slack.remind_after_minutes == 240
    assert c.public_url == "http://127.0.0.1:8765"


def test_slack_config_round_trips_and_refuses_typos(tmp_path):
    c = cfg_mod.Config(profile="sandbox")
    c.slack = cfg_mod.Slack(enabled=True, channel="C123", notify=["ask"], remind_after_minutes=60)
    c.public_url = "http://box.local:8765"
    p = cfg_mod.save(c, root=tmp_path)
    back = cfg_mod.load(p)
    assert back.slack == c.slack and back.public_url == c.public_url
    p.write_text(p.read_text(encoding="utf-8").replace("remind_after_minutes", "remind_after_mins"), encoding="utf-8")
    with pytest.raises(cfg_mod.ConfigError):
        cfg_mod.load(p)


def test_an_unknown_notice_kind_is_refused(tmp_path):
    c = cfg_mod.Config(profile="sandbox")
    c.slack = cfg_mod.Slack(enabled=True, channel="C1", notify=["ask", "sms"])
    p = cfg_mod.save(c, root=tmp_path)
    with pytest.raises(cfg_mod.ConfigError, match="unknown kind"):
        cfg_mod.load(p)


def test_enabled_without_a_channel_fails_closed(tmp_path):
    """Notices would have nowhere to go, and a silently dead notifier is the worst outcome."""
    c = cfg_mod.Config(profile="sandbox")
    c.slack = cfg_mod.Slack(enabled=True, channel="")
    p = cfg_mod.save(c, root=tmp_path)
    with pytest.raises(cfg_mod.ConfigError, match="nowhere to go"):
        cfg_mod.load(p)


def test_enabled_slack_needs_the_bot_token():
    c = cfg_mod.Config(profile="sandbox")
    assert "SLACK_BOT_TOKEN" not in cfg_mod.required_secrets(c)
    c.slack = cfg_mod.Slack(enabled=True, channel="C1")
    assert "SLACK_BOT_TOKEN" in cfg_mod.required_secrets(c)


def test_demo_profile_still_needs_no_secrets():
    """I2's definition of done, and the scenario lock depends on it."""
    assert cfg_mod.required_secrets(cfg_mod.demo_config()) == []
