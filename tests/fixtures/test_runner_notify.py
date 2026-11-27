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


def test_the_runner_records_the_notifier_state_for_the_home_page(tmp_path):
    w = World(tmp_path)
    w.tick()
    counts = get_status(w.conn).get("notices_counts", {})
    assert counts.get("sent") == len(w.sink.posts) and counts.get("failed") == 0
