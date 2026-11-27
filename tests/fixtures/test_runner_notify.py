"""K2 through a real `Runner.tick`: the monitor finds an experiment, a gate opens, one message goes out.

`test_notify_wiring.py` pins the pieces. This pins the thing the operator actually gets: start the
runner on a fake world, let it tick, and a notice for the A1 gate is sent exactly once - and keeps
being sent while the kill switch is on, because that is when a person most needs telling.
"""
import pytest

from guardian.notify import setup as notify_setup
from guardian.notify.outbox import Outbox
from guardian.notify.slack import RecordingSink
from guardian.runner.asks import AskStore
from guardian.runner.loop import Runner, get_status
from tests.live_helpers import make_cleanup

pytestmark = pytest.mark.fixtures


class World:
    """`guardian run`'s wiring, as `Runner.run` does it, with a recording sink instead of Slack."""

    def __init__(self, tmp_path, kinds=("ask", "alert", "reminder")):
        self.rt, self.conn, self.source, self.store, self.repo = make_cleanup(tmp_path)
        self.sink = RecordingSink()
        self.notices = notify_setup.Notices(sink=self.sink, kinds=kinds, public_url="http://127.0.0.1:8765")
        self.kill = tmp_path / ".guardian_stop"
        self.runner = Runner(lambda ch: self.rt, db_path=str(tmp_path / "guardian.db"), checkpoint_path=tmp_path / "cp.db")
        self.runner.rt = self.rt
        self.runner.notices = self.notices
        self.runner.outbox = Outbox(self.conn, kinds=kinds)
        self.runner.channel.bind(self.conn, outbox=self.runner.outbox, notices=self.notices)
        self.rt.channel = self.runner.channel
        self.runner.asks = self.runner.channel.store

    def tick(self):
        self.runner.tick(300.0)

    def texts(self):
        return [p["text"] for p in self.sink.posts]


def test_one_tick_opens_the_gates_and_sends_one_notice_each(tmp_path):
    """The fake world holds several experiments, so a tick can open several gates. One notice per
    gate is the rule - never one per tick, and never one per experiment the monitor merely looked at."""
    w = World(tmp_path)
    w.tick()
    asks = AskStore(w.conn).open_asks()
    assert asks and all(a["gate"] == "A1" for a in asks)
    # The monitor's own alerts go out in the same tick, so count the ask notices by their link.
    gate_notices = [t for t in w.texts() if "/asks/" in t]
    assert len(gate_notices) == len(asks)
    for a in asks:
        assert sum(1 for t in gate_notices if f"/asks/{a['id']}" in t) == 1
    assert all("A1" in t and "Slack cannot answer" in t for t in gate_notices)


def test_further_ticks_send_nothing_while_the_person_thinks(tmp_path):
    """A gate stays open for as long as it takes, and the runner ticks every couple of seconds."""
    w = World(tmp_path)
    w.tick()
    first = len(w.sink.posts)
    assert first >= 1
    for _ in range(5):
        w.tick()
    assert len(w.sink.posts) == first


def test_a_queued_notice_is_still_sent_while_the_kill_switch_is_on(tmp_path):
    """The switch refuses writes to the experiment system. Telling a person is not a write, and a
    stopped system is exactly when they need to hear from it - so the drain runs before the tick's
    early return, not after it."""
    from guardian.channels.base import Message

    w = World(tmp_path)
    w.kill.write_text("stop", encoding="utf-8")
    w.rt.gateway.kill_switch = w.kill
    w.runner.channel.notify(Message("alert", "Something a person must know", "body", None, None))
    w.tick()
    assert get_status(w.conn)["state"] == "killed"
    assert any("Something a person must know" in t for t in w.texts())


def test_a_dead_sink_does_not_stop_the_gates_opening(tmp_path):
    """The end-to-end version of the property that matters: Slack is broken, and the system still
    reaches its gates and waits for a person."""
    from guardian.notify.outbox import PermanentError

    w = World(tmp_path)
    w.notices.sink = RecordingSink(fail_times=99, error=PermanentError("invalid_auth"))
    w.tick()
    asks = AskStore(w.conn).open_asks()
    assert asks
    assert get_status(w.conn)["state"] == "running"
    assert all(w.runner.outbox.get("ask", str(a["id"]))["status"] == "failed" for a in asks)


def test_nothing_is_sent_when_every_kind_is_off(tmp_path):
    w = World(tmp_path, kinds=())
    w.tick()
    assert AskStore(w.conn).open_asks()                              # the gate still opens
    assert w.sink.posts == []
    assert w.conn.execute("SELECT COUNT(*) n FROM outbound_notices").fetchone()["n"] == 0


def backdate(conn, minutes):
    """Make every open ask look as though it has been waiting that long."""
    from datetime import datetime, timedelta, timezone
    when = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    conn.execute("UPDATE pending_asks SET created_at=? WHERE status='open'", (when,))


def test_a_gate_nobody_answers_is_reminded_once(tmp_path):
    """Nothing is ever auto-approved, so an unanswered gate waits for as long as it takes. One
    reminder, in the ask's own thread - not a nag on every tick.

    The ask ttl is pushed out of the way here so the A1 ask survives to be reminded about; the test
    below covers what happens at the default ttl, which is the more common path.
    """
    w = World(tmp_path)
    w.runner.ask_ttl_minutes = 10 ** 6
    w.notices.remind_after_minutes = 60
    w.tick()
    sent = len(w.sink.posts)
    backdate(w.conn, 90)
    w.tick()
    reminders = [p for p in w.sink.posts[sent:] if "still waiting" in p["text"]]
    assert len(reminders) == len(AskStore(w.conn).open_asks())
    assert all(p["thread_ts"] is not None for p in reminders)       # replies under the original notice
    assert all("Nothing has been changed" in p["text"] for p in reminders)
    after = len(w.sink.posts)
    for _ in range(3):
        w.tick()
    assert len(w.sink.posts) == after                               # and never again


def test_an_unanswered_a1_is_re_announced_rather_than_reminded(tmp_path):
    """What an operator actually sees at the default ttl, and it is worth knowing.

    An A1 ask that ages past its own ttl is withdrawn and the graph asks again with re-validated
    evidence (`_refresh_if_old`). So the channel gets a withdrawal reply and a fresh notice, not a
    reminder: the question really is a new one, about numbers that were checked again. Reminders
    therefore mostly serve A2-A4, which do not expire.
    """
    w = World(tmp_path)
    w.notices.remind_after_minutes = 60
    w.tick()
    sent = len(w.sink.posts)
    backdate(w.conn, 120)                                            # past the A1 ttl and the reminder wait
    w.tick()
    w.tick()                                                         # the withdrawn graph asks again
    fresh = [p["text"] for p in w.sink.posts[sent:]]
    assert any("withdrawn" in t for t in fresh)
    assert any("approval needed" in t for t in fresh)
    assert not any("still waiting" in t for t in fresh)


def test_no_reminder_before_the_wait_has_passed(tmp_path):
    w = World(tmp_path)
    w.notices.remind_after_minutes = 240
    w.tick()
    backdate(w.conn, 30)
    w.tick()
    assert not any("still waiting" in t for t in w.texts())


def test_reminders_can_be_switched_off(tmp_path):
    w = World(tmp_path, kinds=("ask", "alert"))
    w.notices.remind_after_minutes = 60
    w.tick()
    backdate(w.conn, 999)
    w.tick()
    assert not any("still waiting" in t for t in w.texts())


def test_zero_minutes_means_no_reminders_rather_than_every_tick(tmp_path):
    """A misread of this setting as "remind immediately" would turn every tick into a message."""
    w = World(tmp_path)
    w.notices.remind_after_minutes = 0
    w.tick()
    backdate(w.conn, 999)
    w.tick()
    assert not any("still waiting" in t for t in w.texts())


def test_the_runner_records_the_notifier_state_for_the_home_page(tmp_path):
    w = World(tmp_path)
    w.tick()
    counts = get_status(w.conn).get("notices_counts", {})
    assert counts.get("sent") == len(w.sink.posts) and counts.get("failed") == 0
