"""I11 end to end: a real proposal graph takes its A1 approval through the web channel instead of the terminal.

The point of the test is that nothing in the graph changes. The gate mints its token the same way, from a decision
the browser could only partly fill in, and the write happens because the token verifies - not because a form said so.
"""
import threading

import pytest
from starlette.testclient import TestClient

from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import audit, db
from guardian.web.channel import WebChannel, build_app
from tests.live_helpers import make_live


def world(tmp_path):
    rt, conn, source, store = make_live(tmp_path)
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    ch = WebChannel(ttl_seconds=30)
    rt.channel = ch
    return rt, conn, store, pid, ch


def wait_for_request(ch, n, timeout=20.0):
    """Wait until the graph has asked for the n-th time. The GRAPH keeps the main thread - its SQLite connection is
    bound to it, exactly as in `guardian review --web`, where only the server runs in a thread of its own."""
    clock = threading.Event()
    for _ in range(int(timeout / 0.02)):
        if len(ch.requests) >= n and ch.pending is not None:
            return ch.pending
        clock.wait(0.02)
    raise AssertionError(f"the graph never asked for approval number {n}")


def post(ch, **fields):
    return TestClient(build_app(ch)).post("/decide", data={"csrf_token": ch.csrf_token, **fields})


def answers(ch, *rounds, before=None):
    """Answer each gate from a thread, the way a browser would. `rounds` are form dicts, one per request."""
    seen: list = []

    def go():
        for i, fields in enumerate(rounds, start=1):
            wait_for_request(ch, i)
            if i == 1 and before is not None:
                seen.append(before(ch))
            seen.append(post(ch, **fields))

    t = threading.Thread(target=go, name="browser")
    t.start()
    return seen, t


def test_an_approval_given_in_the_browser_executes_the_plan(tmp_path):
    rt, conn, store, pid, ch = world(tmp_path)
    seen, t = answers(ch, {"decision": "approve", "actor": "pat", "typed_phrase": "END 9001"})
    res = run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")
    t.join(timeout=10)
    assert [r.status_code for r in seen] == [200]
    assert res.get("outcome") == "verified", res
    assert ch.requests[0]["gate"] == "A1" and ch.requests[0]["typed_phrase"] == "END 9001"
    assert db.get_proposal(conn, pid)["status"] == "VERIFIED"
    assert [e["actor"] for e in audit.show(conn, pid) if e["type"] == "APPROVAL_DECISION"] == ["human:pat"]
    assert store.effects                                        # the plan really ran against the fake flag store
    assert ch.pending is None


def test_a_wrong_typed_phrase_is_refused_by_the_gate_not_by_the_page(tmp_path):
    """The channel passes the phrase through; the gate is what rejects it. The proposal stays pending."""
    rt, conn, store, pid, ch = world(tmp_path)
    seen, t = answers(ch,
                      {"decision": "approve", "actor": "pat", "typed_phrase": "end 9001"},
                      {"decision": "defer", "actor": "pat"})
    res = run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")
    t.join(timeout=10)
    assert [r.status_code for r in seen] == [200, 200]
    assert res.get("outcome") == "deferred", res
    assert db.get_proposal(conn, pid)["status"] == "PENDING_APPROVAL"
    assert "typed_phrase" in [e["detail"]["code"] for e in audit.show(conn, pid) if e["type"] == "DECISION_INVALID"]
    assert not store.effects


def test_a_rejection_in_the_browser_writes_nothing(tmp_path):
    rt, conn, store, pid, ch = world(tmp_path)
    seen, t = answers(ch, {"decision": "reject", "actor": "pat", "comment": "we will fix the metric first"})
    res = run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")
    t.join(timeout=10)
    assert res.get("outcome") == "rejected", res
    assert db.get_proposal(conn, pid)["status"] == "REJECTED" and not store.effects
    row = conn.execute("SELECT actor, comment FROM approvals WHERE proposal_id=? AND gate='A1'", (pid,)).fetchone()
    assert row["actor"] == "human:pat" and row["comment"] == "we will fix the metric first"


def test_a_forged_post_without_the_csrf_token_leaves_the_graph_waiting(tmp_path):
    rt, conn, store, pid, ch = world(tmp_path)

    def forged(channel):
        r = TestClient(build_app(channel)).post("/decide", data={"decision": "approve", "actor": "pat",
                                                                 "typed_phrase": "END 9001"})
        assert r.status_code == 400 and channel.pending is not None     # still waiting
        return r

    seen, t = answers(ch, {"decision": "defer", "actor": "pat"}, before=forged)
    res = run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")
    t.join(timeout=10)
    assert [r.status_code for r in seen] == [400, 200]
    assert res.get("outcome") == "deferred", res
    assert not store.effects                                            # the forged post wrote nothing
    assert db.get_proposal(conn, pid)["status"] == "PENDING_APPROVAL"


def test_the_browser_cannot_substitute_a_plan_hash(tmp_path):
    """A post that names a different plan hash is ignored: the decision carries the one from the held request."""
    rt, conn, store, pid, ch = world(tmp_path)
    seen, t = answers(ch, {"decision": "approve", "actor": "pat", "typed_phrase": "END 9001",
                           "plan_hash": "f" * 64, "evidence_hash": "e" * 64})
    res = run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")
    t.join(timeout=10)
    assert res.get("outcome") == "verified", res
    req = ch.requests[0]
    assert conn.execute("SELECT plan_hash FROM proposals WHERE proposal_id=?",
                        (pid,)).fetchone()[0] == req["plan_hashes"][req["candidates"][0]]
