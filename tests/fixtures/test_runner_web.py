"""`guardian run` end to end, in one process and one thread: the runner's tick, the web UI's routes, the fake world.

A person's clicks are HTTP posts through Starlette's TestClient. Nothing is approved except by such a post.
"""
import inspect
import json

import pytest
from starlette.testclient import TestClient

from guardian.runner.asks import AskStore, ack_required
from guardian.runner.loop import Runner, get_status
from guardian.store import audit, db
from guardian.web.ui import Ui, build_ui
from tests.live_helpers import make_cleanup


class World:
    def __init__(self, tmp_path):
        self.rt, self.conn, self.source, self.store, self.repo = make_cleanup(tmp_path)
        self.path = str(tmp_path / "guardian.db")
        self.runner = Runner(lambda ch: self.rt, db_path=self.path, checkpoint_path=tmp_path / "cp.db")
        self.runner.rt = self.rt
        self.runner.channel.bind(self.conn)
        self.rt.channel = self.runner.channel
        self.runner.asks = self.runner.channel.store
        self.ui = Ui(self.path, kill_switch=str(tmp_path / ".guardian_stop"), mode="live")
        self.client = TestClient(build_ui(self.ui))

    def tick(self, clear=False):
        if clear:
            self.runner.parked.clear()
        self.runner.tick(300.0)

    def ask(self, gate, pid=None):
        rows = [a for a in AskStore(self.conn).open_asks() if a["gate"] == gate and (pid is None or a["proposal_id"] == pid)]
        return rows[0] if rows else None

    def post(self, ask, **fields):
        return self.client.post(f"/asks/{ask['id']}/answer", data={"csrf_token": self.ui.csrf, **fields}, follow_redirects=False)

    def pid(self, exp=9001):
        return self.conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=?", (exp,)).fetchone()[0]

    def status(self, pid):
        return db.get_proposal(self.conn, pid)["status"]


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_a_proposal_goes_from_creation_to_the_first_gate_with_no_command(w):
    w.tick()
    pid = w.pid()
    ask = w.ask("A1", pid)
    assert ask is not None and ask["kind"] == "rollout" and w.status(pid) == "PENDING_APPROVAL"
    assert get_status(w.conn)["state"] == "running" and get_status(w.conn)["cycles"] == 1
    page = w.client.get("/").text
    assert "waiting for you" in page and "checkout_cta" in page and "LIVE" in page
    w.tick()
    assert len(AskStore(w.conn).for_proposal(pid)) == 1                 # ticking again while waiting adds nothing


def test_a1_to_a_deleted_flag_purely_through_the_browser(w):
    w.tick()
    pid = w.pid()
    a1 = w.ask("A1", pid)
    card = w.client.get(f"/asks/{a1['id']}").text
    assert "END 9001" in card and "IRREVERSIBLE" in card and "cannot be undone" in card
    r = w.post(a1, decision="approve", typed_phrase="end 9001")             # a button alone, or a wrong phrase, decides nothing
    assert r.status_code == 400 and w.status(pid) == "PENDING_APPROVAL" and w.ask("A1", pid)
    assert w.post(a1, decision="approve", typed_phrase="END 9001").status_code == 303
    w.tick()                                                              # resumes the graph, applies, verifies, offers cleanup
    assert w.status(pid) == "CLEANUP_OFFERED" and w.store.effects
    a2 = w.ask("A2", pid)
    assert a2 and "nothing leaves this machine" in w.client.get(f"/asks/{a2['id']}").text
    assert w.post(a2, decision="approve").status_code == 303
    w.tick()
    a3 = w.ask("A3", pid)
    assert a3 and w.status(pid) == "PR_PENDING_APPROVAL"
    req = json.loads(a3["payload_json"])
    assert req["diff"] and "public once pushed" in w.client.get(f"/asks/{a3['id']}").text
    if ack_required(req):                                                  # coverage loss: approving needs the ticked box (D-I9-16)
        refused = w.post(a3, decision="approve")
        assert refused.status_code == 400 and "tick the box" in refused.text and w.ask("A3", pid)
    assert w.post(a3, decision="approve", ack="1").status_code == 303
    w.tick()
    assert w.status(pid) == "PR_RAISED" and w.ask("A4", pid) is None      # no merge capability: it waits for a person on GitHub
    assert "merge the pull request on GitHub" in w.client.get("/proposals").text
    w.tick(clear=True)
    assert w.status(pid) == "PR_RAISED"
    w.rt.github.fake_merge(1)                                             # stands in for the person merging
    w.tick(clear=True)
    assert w.status(pid) == "PR_MERGED"
    a4 = w.ask("A4", pid)
    assert a4 and "DELETE checkout_cta" in w.client.get(f"/asks/{a4['id']}").text
    assert w.post(a4, decision="approve", typed_phrase="DELETE nope").status_code == 400
    assert w.post(a4, decision="approve", typed_phrase="DELETE checkout_cta").status_code == 303
    w.tick()
    assert w.status(pid) == "FLAG_DELETED"
    trace = w.client.get(f"/trace?proposal={pid}").text
    assert "ASK_ANSWERED" in trace and "audit chain: OK" in trace and "human" in trace
    assert audit.verify(w.conn).ok
    answered = [e for e in audit.show(w.conn, pid) if e["type"] == "ASK_ANSWERED"]
    assert [e["actor"] for e in answered] == ["human:local-operator"] * 4
    assert all(a["status"] != "open" for a in AskStore(w.conn).for_proposal(pid))


def test_evidence_moving_while_an_ask_is_open_withdraws_it(w):
    w.tick()
    pid = w.pid()
    a1 = w.ask("A1", pid)
    db.update_proposal_fields(w.conn, pid, evidence_hash="0" * 64)         # the evidence moved after it was shown
    r = w.post(a1, decision="approve", typed_phrase="END 9001")
    assert r.status_code == 409 and "changed" in r.text
    assert AskStore(w.conn).get(a1["id"])["status"] == "withdrawn" and w.status(pid) == "PENDING_APPROVAL"
    w.tick()                                                              # the graph asks again, with the evidence it now has
    assert w.ask("A1", pid) is not None and w.ask("A1", pid)["id"] != a1["id"]


def test_supersede_withdraws_the_open_ask(w):
    w.tick()
    pid = w.pid()
    a1 = w.ask("A1", pid)
    db.transition(w.conn, pid, "SUPERSEDED", actor="system")
    w.tick()
    assert AskStore(w.conn).get(a1["id"])["status"] == "withdrawn"
    assert "withdrawn" in w.client.get(f"/asks/{a1['id']}").text


def test_every_post_route_is_guarded_and_a_forged_post_is_refused(w):
    w.tick()
    pid = w.pid()
    a1 = w.ask("A1", pid)
    assert w.client.post(f"/asks/{a1['id']}/answer", data={"decision": "reject"}).status_code == 403          # no CSRF token
    assert w.client.post(f"/asks/{a1['id']}/answer", data={"decision": "reject", "csrf_token": "x"}).status_code == 403
    assert w.client.post("/killswitch/on", data={}).status_code == 403
    bad = TestClient(build_ui(w.ui), base_url="http://evil.example")
    assert bad.post(f"/asks/{a1['id']}/answer", data={"decision": "reject", "csrf_token": w.ui.csrf}).status_code == 403
    assert w.status(pid) == "PENDING_APPROVAL" and not w.ui.kill_switch.exists()
    posts = [r for r in build_ui(w.ui).routes if "POST" in (r.methods or ())]
    assert posts and all("_guard(request)" in inspect.getsource(r.endpoint) for r in posts)                  # the Phase 5 hook point


def test_kill_switch_is_audited_and_stops_the_driving(w):
    w.tick()
    pid = w.pid()
    assert w.client.post("/killswitch/on", data={"csrf_token": w.ui.csrf}, follow_redirects=False).status_code == 303
    assert w.ui.kill_switch.exists() and "Kill switch is ON" in w.client.get("/").text
    a1 = w.ask("A1", pid)
    w.post(a1, decision="approve", typed_phrase="END 9001")
    w.tick()
    assert w.status(pid) == "PENDING_APPROVAL" and not w.store.effects        # nothing was driven while the switch was on
    assert w.client.post("/killswitch/off", data={"csrf_token": w.ui.csrf}, follow_redirects=False).status_code == 303
    w.tick()
    assert w.status(pid) == "CLEANUP_OFFERED"                                   # the answer was kept; it resumes after
    kinds = [r["event_type"] for r in w.conn.execute("SELECT event_type FROM audit_events")]
    assert "KILL_SWITCH_ON" in kinds and "KILL_SWITCH_OFF" in kinds


def test_experiments_pages_show_the_verdict_and_the_reasons(w):
    w.tick()
    page = w.client.get("/experiments").text
    assert "9001" in page and "WINNER" in page
    detail = w.client.get("/experiments/9001").text
    assert "Verdict (from stats.py)" in detail and "Deterministic reasons" in detail
    assert w.client.get("/experiments/424242").status_code == 404


def test_an_open_ask_survives_a_restart_and_is_still_answerable(w, tmp_path):
    w.tick()
    pid = w.pid()
    a1 = w.ask("A1", pid)
    n = len(AskStore(w.conn).for_proposal(pid))
    again = Runner(lambda ch: w.rt, db_path=w.path, checkpoint_path=tmp_path / "cp.db")          # a new process: nothing in memory
    again.rt = w.rt
    again.channel.bind(w.conn)
    again.asks = again.channel.store
    w.rt.channel = again.channel
    again.tick(300.0)
    again.tick(300.0)
    assert len(AskStore(w.conn).for_proposal(pid)) == n and w.ask("A1", pid)["id"] == a1["id"]      # no duplicate ask
    assert w.post(a1, decision="approve", typed_phrase="END 9001").status_code == 303
    assert w.post(a1, decision="reject").status_code == 303                                         # double submit: first answer stands
    again.tick(300.0)
    assert w.status(pid) == "CLEANUP_OFFERED"
    ends = [r for r in w.conn.execute("SELECT * FROM action_log WHERE proposal_id=? AND tool LIKE '%experiment_complete'", (pid,))]
    assert [r["status"] for r in ends].count("SUCCEEDED") == 1                                      # one write, not two


def test_trace_is_newest_first_and_dates_are_readable(w):
    import re
    from datetime import datetime
    w.tick()
    w.post(w.ask("A1", w.pid()), decision="reject")
    page = w.client.get("/trace").text
    stamps = re.findall(r"<time datetime=['\"]([^'\"]+)", page)
    assert len(stamps) > 10
    parsed = [datetime.fromisoformat(s.replace("Z", "+00:00")) for s in stamps]
    assert parsed == sorted(parsed, reverse=True)                              # latest first, across audit and gateway rows
    assert "when (newest first)" in page
    exp = w.client.get("/experiments").text
    assert re.search(r"\d{2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2}:\d{2} \(UTC", exp)   # e.g. 27 Nov 2026, 19:35:09 (UTC+05:30)
    detail = w.client.get("/experiments/9001").text
    assert "evaluated <time" in detail and "results as of <time" in detail


def test_retry_cleanup_button_only_for_a_failed_cleanup_and_audited(w):
    w.tick()
    pid = w.pid()
    w.post(w.ask("A1", pid), decision="approve", typed_phrase="END 9001")
    w.tick()
    assert w.status(pid) == "CLEANUP_OFFERED"
    url = f"/proposals/{pid}/retry-cleanup"
    assert "Retry cleanup" not in w.client.get("/proposals").text
    assert w.client.post(url, data={"csrf_token": w.ui.csrf}).status_code == 409           # not failed: refused, nothing changes
    assert w.status(pid) == "CLEANUP_OFFERED"
    db.transition(w.conn, pid, "CLEANUP_FAILED", actor="system", node="baseline")           # e.g. no_test_command
    w.runner.asks.withdraw_orphans()
    w.tick()
    assert w.status(pid) == "CLEANUP_FAILED"                                                # the runner never retries on its own
    page = w.client.get("/proposals").text
    assert "Retry cleanup" in page and "Nothing is retried automatically" in page
    assert w.client.post(url, data={}).status_code == 403                                   # no CSRF token
    r = w.client.post(url, data={"csrf_token": w.ui.csrf}, follow_redirects=False)
    assert r.status_code == 303 and w.status(pid) == "CLEANUP_OFFERED"
    ev = [e for e in audit.show(w.conn, pid) if e["type"] == "STATE_CLEANUP_OFFERED" and e["actor"] == "human:local-operator"]
    assert len(ev) == 1
    w.tick()                                                                                # the cleanup graph resumes and asks again
    assert w.ask("A2", pid) is not None or w.ask("A3", pid) is not None
    assert w.client.post(url, data={"csrf_token": w.ui.csrf}).status_code == 409           # a second click does nothing


# ---------------------------------------------- the dashboard must not show a healed error as current
def _break_monitor(w, exc=RuntimeError("GatewayError: HTTP_ERROR: transport error: MCPError")):
    """A failure the monitor raises OUT of run_monitor, which is what `_error` records."""
    import guardian.graphs.monitor as mon
    real = mon.run_monitor
    mon.run_monitor = lambda *a, **k: (_ for _ in ()).throw(exc)
    return real


def test_a_runner_error_is_recorded_with_the_time_it_happened(w):
    real = _break_monitor(w)
    try:
        w.runner._monitor(300.0)
    finally:
        __import__("guardian.graphs.monitor", fromlist=["x"]).run_monitor = real
    st = get_status(w.conn)
    assert st["last_error"].startswith("RuntimeError")
    assert st["last_error_time"] and st["last_error_where"] == "monitor"


def test_a_clean_cycle_retires_the_monitor_error_it_had_before(w):
    """`last_error` used to be written once and never cleared, so an old blip stayed red for ever."""
    real = _break_monitor(w)
    try:
        w.runner._monitor(300.0)
    finally:
        __import__("guardian.graphs.monitor", fromlist=["x"]).run_monitor = real
    assert get_status(w.conn)["last_error"]
    w.runner.next_monitor = 0.0
    w.runner._monitor(300.0)                                   # a cycle that works
    st = get_status(w.conn)
    assert st["last_error"] is None and st["last_error_time"] is None
    assert st["errors"], "the history is kept; only the current-state banner is retired"


def test_an_error_from_elsewhere_is_not_retired_by_a_clean_monitor_cycle(w):
    """A monitor cycle proves the monitor is healthy; it says nothing about the notifier."""
    w.runner._error("notices", RuntimeError("slack is down"))
    w.runner.next_monitor = 0.0
    w.runner._monitor(300.0)
    assert get_status(w.conn)["last_error"].endswith("slack is down")


def test_the_dashboard_puts_an_age_on_the_error_it_shows(w):
    real = _break_monitor(w)
    try:
        w.runner._monitor(300.0)
    finally:
        __import__("guardian.graphs.monitor", fromlist=["x"]).run_monitor = real
    page = w.client.get("/").text
    assert "ago in monitor:" in page, "a red line with no time on it reads as happening now"


def test_the_dashboard_says_when_a_cycle_reached_no_experiments(w):
    from guardian.runner.loop import set_status
    set_status(w.conn, last_cycle="2026-01-01T00:00:00+00:00", last_error=None,
               last_totals={k: 0 for k in ("evaluated", "unchanged", "no_decision", "skipped", "errors")})
    page = w.client.get("/").text
    assert "found no experiments to monitor" in page and "allowed_environments" in page


def test_a_normal_cycle_gets_no_warning(w):
    w.tick()
    page = w.client.get("/").text
    assert "found no experiments to monitor" not in page


def test_a_status_row_from_before_the_timestamp_existed_still_renders(w):
    """No time recorded is not the same as 'never': show the error, claim no age for it."""
    from guardian.runner.loop import set_status
    set_status(w.conn, last_error="GatewayError: HTTP_ERROR: transport error: MCPError")
    page = w.client.get("/").text
    line = [l for l in page.split("<p") if "transport error: MCPError" in l]
    assert len(line) == 1 and "never" not in line[0]          # the stat tiles may say "never"; the error must not
    assert line[0].lstrip().startswith("class='foot err'>GatewayError")


def test_a_previous_process_error_does_not_survive_a_restart(w):
    """`self.errors` is in-memory; `last_error` is in the database. A banner from a dead runner
    could never be retired by the clean-cycle rule, so it stayed red across every restart."""
    import threading
    from guardian.runner.loop import set_status
    set_status(w.conn, last_error="GatewayError: HTTP_ERROR: transport error: MCPError",
               last_error_time="2026-01-01T00:00:00+00:00", last_error_where="monitor")
    stop, wake = threading.Event(), threading.Event()
    stop.set()                                                 # start, reach "running", stop at once
    w.runner.run(stop, wake)
    st = get_status(w.conn)
    assert st["last_error"] is None and st["last_error_time"] is None


def test_a_clean_cycle_retires_an_error_this_process_did_not_record(w):
    """The clear must read the stored error, not only what this process happens to remember."""
    from guardian.runner.loop import set_status
    set_status(w.conn, last_error="GatewayError: HTTP_ERROR: transport error: MCPError",
               last_error_time="2026-01-01T00:00:00+00:00", last_error_where="monitor")
    assert not w.runner.errors, "nothing in memory: exactly the post-restart case"
    w.runner.next_monitor = 0.0
    w.runner._monitor(300.0)
    assert get_status(w.conn)["last_error"] is None


def test_a_legacy_banner_with_no_recorded_source_is_also_retired(w):
    """Rows written before `last_error_where` existed: nothing says they belong to someone else."""
    from guardian.runner.loop import set_status
    set_status(w.conn, last_error="GatewayError: HTTP_ERROR: transport error: MCPError")
    w.runner.next_monitor = 0.0
    w.runner._monitor(300.0)
    assert get_status(w.conn)["last_error"] is None


# ------------------------------------------- a rate-limited provider parks proposals, not the runner
class _Limited:
    """A coder standing in for one the provider has told to wait."""

    def __init__(self, seconds):
        self.seconds = seconds
        self.calls = 0

    def rate_limited_for(self):
        return self.seconds

    def edits(self, job, files, feedback):
        self.calls += 1
        raise AssertionError("the runner must not call a coder it knows is rate limited")


def _cleanup_row(w):
    from guardian.runner.nextstep import CLEANUP, NEXT_STEP
    status = next(s for s, a in NEXT_STEP.items() if a == CLEANUP)
    return {"proposal_id": "prop_x", "status": status}


def test_a_known_rate_limit_parks_a_cleanup_without_calling_the_model(w):
    """Each proposal used to learn about the limit by hitting it; three approvals, three bursts."""
    w.rt.coder = _Limited(300.0)
    w.runner.asks = w.runner.channel.store
    moved = w.runner._step(_cleanup_row(w))
    assert moved is False and w.rt.coder.calls == 0
    _, until = w.runner.parked["prop_x"]
    assert until - __import__("time").monotonic() > 250


def test_the_hold_is_read_from_the_coder_and_defaults_to_zero(w):
    w.rt.coder = object()                                    # a coder with no such method
    assert w.runner._llm_hold() == 0.0
    w.rt.coder = _Limited(42.0)
    assert w.runner._llm_hold() == 42.0


def test_a_broken_coder_is_never_a_reason_to_stop(w):
    class _Boom:
        def rate_limited_for(self):
            raise RuntimeError("nope")

    w.rt.coder = _Boom()
    assert w.runner._llm_hold() == 0.0


def test_rate_limited_parks_for_exactly_what_the_provider_asked(w):
    """Not the doubling backoff: arriving second is not this proposal's fault."""
    import time as _t
    from guardian.coder import RateLimited
    w.runner._drive = lambda action, pid: (_ for _ in ()).throw(RateLimited("429", retry_after=240.0))
    row = _cleanup_row(w)
    assert w.runner._step(row) is False
    _, until = w.runner.parked["prop_x"]
    assert 200 < until - _t.monotonic() <= 240
    # It is marked, at zero: the marker is also what makes the park survive an answered-unconsumed
    # ask, so a rate-limited proposal cannot be driven again every tick. What must not happen is the
    # count advancing, which would make the NEXT real failure start part-way up the doubling ladder.
    assert w.runner.failures.get("prop_x", 0) == 0, "a rate limit is not a failure of this proposal"


def test_an_ordinary_failure_still_uses_the_doubling_backoff(w):
    import time as _t
    from guardian.runner.loop import BACKOFF_FIRST
    w.runner._drive = lambda action, pid: (_ for _ in ()).throw(RuntimeError("boom"))
    row = _cleanup_row(w)
    w.runner._step(row)
    assert w.runner.failures["prop_x"] == 1
    _, until = w.runner.parked["prop_x"]
    assert until - _t.monotonic() <= BACKOFF_FIRST


# ------------------------------------- an error backoff must survive an answered-but-unconsumed ask
def _answered_ask(w, pid, gate="A3"):
    """What `asks.active` returns after a person answers: answered, not yet consumed by the graph."""
    from guardian.store import db
    w.conn.execute(
        "INSERT INTO pending_asks(proposal_id, gate, kind, payload_json, plan_hash, evidence_hash, "
        "status, created_at, answered_at) VALUES (?,?,?,?,?,?,'answered',?,?)",
        (pid, gate, "cleanup", "{}", "p" * 64, "e" * 64, db.now_iso(), db.now_iso()))
    w.conn.commit()
    got = w.runner.asks.active(pid)
    assert got is not None and got["status"] == "answered", "the case that defeated the backoff"
    return got


def test_a_crashing_step_backs_off_even_with_an_answer_waiting(w):
    """`asks.active` returns an answered-unconsumed ask too, so `ask is None` was False every tick,
    the parked check was skipped, and a step that crashes after its gate was answered retried at
    tick speed - the same AttributeError every two seconds, for ever."""
    from guardian.runner.nextstep import CLEANUP, NEXT_STEP
    status = next(s for s, a in NEXT_STEP.items() if a == CLEANUP)
    row = {"proposal_id": "prop_x", "status": status}
    _answered_ask(w, "prop_x")
    calls = []
    w.runner._drive = lambda a, p: (calls.append(p), (_ for _ in ()).throw(RuntimeError("boom")))[1]
    assert w.runner._step(row) is False and len(calls) == 1          # crashes once, parks
    assert w.runner._step(row) is False and len(calls) == 1          # and is NOT driven again
    assert w.runner.failures["prop_x"] == 1


def test_an_answered_ask_still_short_circuits_an_outcome_park(w):
    """The reason the park is skipped: a freshly answered gate should not wait out a poll interval.
    A real proposal row, because `_step` reads the proposal back after driving it."""
    import time as _t
    w.tick()
    pid = w.pid()
    status = w.status(pid)
    row = {"proposal_id": pid, "status": status}
    _answered_ask(w, pid)
    w.runner.parked[pid] = (status, _t.monotonic() + 10 ** 6)        # parked by an outcome, not an error
    assert pid not in w.runner.failures
    calls = []
    w.runner._drive = lambda a, p: (calls.append(p), {"outcome": "deferred"})[1]
    w.runner._step(row)
    assert calls == [pid], "an answer must still be picked up at once"


def test_with_no_ask_the_park_holds_as_before(w):
    import time as _t
    from guardian.runner.nextstep import CLEANUP, NEXT_STEP
    status = next(s for s, a in NEXT_STEP.items() if a == CLEANUP)
    row = {"proposal_id": "prop_z", "status": status}
    w.runner.parked["prop_z"] = (status, _t.monotonic() + 10 ** 6)
    w.runner._drive = lambda a, p: (_ for _ in ()).throw(AssertionError("must not be driven"))
    assert w.runner._step(row) is False


def test_a_rate_limited_proposal_is_not_driven_again_next_tick(w):
    """The same hole the crash loop fell through: an answered ask must not bypass this park either."""
    from guardian.coder import RateLimited
    from guardian.runner.nextstep import CLEANUP, NEXT_STEP
    status = next(s for s, a in NEXT_STEP.items() if a == CLEANUP)
    row = {"proposal_id": "prop_r", "status": status}
    _answered_ask(w, "prop_r")
    calls = []

    def drive(a, p):
        calls.append(p)
        raise RateLimited("429", retry_after=300.0)

    w.runner._drive = drive
    assert w.runner._step(row) is False and len(calls) == 1
    assert w.runner._step(row) is False and len(calls) == 1


# ------------------------------- an answered ask the graph never took must not drive for ever
def test_an_answered_ask_for_a_gate_the_proposal_left_is_retired(w):
    """`withdraw_orphans` swept open asks only, while `active()` also returns answered-unconsumed
    ones. A2 answered, proposal now at PR_RAISED: invisible to the sweep, visible to the runner."""
    w.tick()
    pid = w.pid()
    a = _answered_ask(w, pid, gate="A2")                      # PENDING_APPROVAL is not an A2 state
    assert w.runner.asks.active(pid, gate="A2") is not None
    assert w.runner.asks.withdraw_orphans() >= 1
    assert w.runner.asks.active(pid, gate="A2") is None, "it must stop being offered to the runner"
    assert w.runner.asks.active(pid, gate="A1") is not None, "the live A1 ask is untouched"


def test_a_retired_answer_is_consumed_not_withdrawn(w):
    """The person did answer; the answer was overtaken. Withdrawing would say it was thrown away."""
    from guardian.store import audit
    w.tick()
    pid = w.pid()
    a = _answered_ask(w, pid, gate="A2")
    w.runner.asks.withdraw_orphans()
    row = w.runner.asks.get(a["id"])
    assert row["status"] == "answered" and row["consumed_at"], dict(row)
    assert any(e["type"] == "ASK_SUPERSEDED" for e in audit.show(w.conn, pid))


def test_an_open_orphan_is_still_withdrawn(w):
    """The behaviour that already existed must not change."""
    from guardian.store import db
    w.tick()
    pid = w.pid()
    w.conn.execute(
        "INSERT INTO pending_asks(proposal_id, gate, kind, payload_json, plan_hash, evidence_hash, "
        "status, created_at) VALUES (?,?,?,?,?,?,'open',?)",
        (pid, "A4", "delete", "{}", "p" * 64, "e" * 64, db.now_iso()))
    w.conn.commit()
    w.runner.asks.withdraw_orphans()
    got = [r for r in w.runner.asks.for_proposal(pid) if r["gate"] == "A4"][0]
    assert got["status"] == "withdrawn"


def test_the_same_answered_ask_does_not_bypass_the_park_twice(w):
    """The loop the operator saw: one stale answer, a RUN_STARTED every two seconds."""
    import time as _t
    w.tick()
    pid = w.pid()
    status = w.status(pid)
    row = {"proposal_id": pid, "status": status}
    _answered_ask(w, pid, gate="A2")
    calls = []
    w.runner._drive = lambda a, p: (calls.append(p), {"outcome": "approval_expired"})[1]
    w.runner._step(row)
    assert calls == [pid], "the first sight of an answer still drives it"
    w.runner._step(row)
    w.runner._step(row)
    assert calls == [pid], "the same answer must not drive it again every tick"


def test_a_new_answer_still_bypasses_the_park(w):
    """What the bypass is for: a freshly answered gate is not made to wait out a poll interval."""
    import time as _t
    w.tick()
    pid = w.pid()
    status = w.status(pid)
    row = {"proposal_id": pid, "status": status}
    _answered_ask(w, pid, gate="A2")
    calls = []
    w.runner._drive = lambda a, p: (calls.append(p), {"outcome": "approval_expired"})[1]
    w.runner._step(row)
    w.runner._step(row)
    assert len(calls) == 1
    _answered_ask(w, pid, gate="A2")                          # a different ask id: a new answer
    w.runner._step(row)
    assert len(calls) == 2, "a new answer must still be picked up at once"
