"""I11 web channel: the page shows the request, and the browser can never widen a decision.

In-process only - Starlette's TestClient, no socket, no credentials - so this is the `unit` tier.
"""
import threading

import pytest
from starlette.testclient import TestClient

from guardian.channels.base import Abort, Message
from guardian.web.channel import DecisionRefused, WebChannel, build_app, render, serve

PLAN_HASH = "a" * 64
OTHER_HASH = "b" * 64
EVIDENCE = "c" * 64


def request(**over):
    req = {"proposal_id": "prop_1", "gate": "A1", "kind": "ROLLBACK", "headline": "Roll back checkout_cta",
           "priority": "HIGH", "alert": True, "verdict": "SEVERE_HARM", "experiment_id": 9001,
           "experiment_name": "Checkout CTA", "feature_name": "checkout_cta", "environment_id": 119158,
           "mode": "live", "evidence_hash": EVIDENCE, "evidence_lines": ["conversion down 12%", ""],
           "candidates": ["control"], "choose_required": False, "plan_hashes": {"control": PLAN_HASH},
           "typed_phrase": None, "steps": [{"n": 1, "text": "End the experiment", "reversible": False,
                                            "simulated": False}],
           "steps_by_candidate": {}, "ttl_minutes": 60}
    req.update(over)
    return req


def pending(channel, req):
    """Put a request in the channel the way `ask` does, without blocking this thread."""
    channel._pending = req
    channel.requests.append(req)
    channel._answered.clear()
    return req


def client(channel):
    return TestClient(build_app(channel))


# ------------------------------------------------------------------ the page
def test_the_empty_page_says_nothing_is_waiting():
    page = render(WebChannel())
    assert "Nothing is waiting for a decision" in page and "<form" not in page


def test_the_page_shows_the_request_and_marks_the_irreversible_step():
    ch = WebChannel()
    pending(ch, request())
    page = render(ch)
    assert "Roll back checkout_cta" in page and "conversion down 12%" in page
    assert "End the experiment" in page and "IRREVERSIBLE" in page
    assert "Nothing has been changed yet." in page                 # the A1 footer
    assert EVIDENCE[:16] in page and EVIDENCE not in page          # shown truncated, never in full


def test_no_hash_is_a_form_field_so_a_post_cannot_supply_one():
    """The binding values must come from the held request. If they are not inputs, a forged form has nothing to say."""
    ch = WebChannel()
    pending(ch, request(typed_phrase="DELETE checkout_cta"))
    page = render(ch)
    assert "name=plan_hash" not in page and 'name="plan_hash"' not in page
    assert "name=evidence_hash" not in page and 'name="evidence_hash"' not in page
    assert PLAN_HASH not in page
    assert "DELETE checkout_cta" in page and "name=typed_phrase" in page


def test_the_page_escapes_everything_that_came_from_outside():
    ch = WebChannel()
    pending(ch, request(headline="<script>alert(1)</script>", feature_name="a&b",
                        evidence_lines=["<img src=x onerror=1>"]))
    page = render(ch)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<img src=x" not in page and "a&amp;b" in page


def test_a_diff_is_shown_line_by_line_and_still_escaped():
    ch = WebChannel()
    pending(ch, request(diff="--- a\n+++ b\n+added <b>\n-removed\n context\n"))
    page = render(ch)
    assert 'class="add"' in page and 'class="del"' in page
    assert "+added &lt;b&gt;" in page and "<b>" not in page.split("<pre>")[1].split("</pre>")[0]


# ------------------------------------------------------------------ CSRF
def test_a_post_without_the_token_decides_nothing():
    ch = WebChannel()
    pending(ch, request())
    r = client(ch).post("/decide", data={"decision": "approve", "actor": "pat"})
    assert r.status_code == 400 and "CSRF" in r.text
    assert ch._decision is None and not ch._answered.is_set()


def test_a_post_with_another_servers_token_decides_nothing():
    ch = WebChannel()
    pending(ch, request())
    r = client(ch).post("/decide", data={"csrf_token": WebChannel().csrf_token,
                                         "decision": "approve", "actor": "pat"})
    assert r.status_code == 400 and ch._decision is None


def test_the_right_token_is_accepted_and_the_page_comes_back():
    ch = WebChannel()
    pending(ch, request())
    r = client(ch).post("/decide", data={"csrf_token": ch.csrf_token, "decision": "defer", "actor": "pat"})
    assert r.status_code == 200 and ch._decision["decision"] == "defer"


# ------------------------------------------------------------------ what a decision may contain
def test_the_plan_hash_comes_from_the_request_not_from_the_form():
    ch = WebChannel()
    pending(ch, request())
    d = ch.decide({"decision": "approve", "actor": "pat", "plan_hash": OTHER_HASH,
                   "evidence_hash": OTHER_HASH, "proposal_id": "prop_1", "gate": "A1"})
    assert d["plan_hash"] == PLAN_HASH and d["evidence_hash"] == EVIDENCE
    assert d["actor"] == "human:pat" and d["chosen_variation"] == "control"


def test_an_approval_must_name_a_person():
    ch = WebChannel()
    pending(ch, request())
    for name in ("", "   ", "human:", "human:  "):
        with pytest.raises(DecisionRefused, match="name is required"):
            ch.decide({"decision": "approve", "actor": name})
    assert ch._decision is None


def test_a_name_typed_with_the_prefix_is_not_doubled():
    ch = WebChannel()
    pending(ch, request())
    assert ch.decide({"decision": "defer", "actor": "human:pat"})["actor"] == "human:pat"


@pytest.mark.parametrize("choice", ["", "APPROVE", "yes", "merge"])
def test_only_the_three_decisions_are_accepted(choice):
    ch = WebChannel()
    pending(ch, request())
    with pytest.raises(DecisionRefused, match="decision must be one of"):
        ch.decide({"decision": choice, "actor": "pat"})


def test_when_several_variations_qualify_one_of_them_must_be_picked():
    ch = WebChannel()
    pending(ch, request(candidates=["buy_now", "order"], choose_required=True,
                        plan_hashes={"buy_now": PLAN_HASH, "order": OTHER_HASH}))
    for bad in ("", "control", "buy_now_v2"):
        with pytest.raises(DecisionRefused, match="choose one of"):
            ch.decide({"decision": "approve", "actor": "pat", "chosen_variation": bad})
    d = ch.decide({"decision": "approve", "actor": "pat", "chosen_variation": "order"})
    assert d["chosen_variation"] == "order" and d["plan_hash"] == OTHER_HASH


def test_the_typed_phrase_is_passed_through_verbatim_for_the_gate_to_judge():
    """The channel never checks the phrase: `check_a4` does, and it is the only thing that may."""
    ch = WebChannel()
    pending(ch, request(gate="A4", typed_phrase="DELETE checkout_cta"))
    d = ch.decide({"decision": "approve", "actor": "pat", "typed_phrase": "delete checkout_cta"})
    assert d["typed_phrase"] == "delete checkout_cta"


def test_a_reject_or_defer_carries_no_variation_hash_or_phrase():
    ch = WebChannel()
    pending(ch, request(gate="A4", typed_phrase="DELETE checkout_cta"))
    d = ch.decide({"decision": "reject", "actor": "pat", "comment": "not now",
                   "typed_phrase": "DELETE checkout_cta", "chosen_variation": "control"})
    assert d["plan_hash"] is None and d["chosen_variation"] is None and d["typed_phrase"] is None
    assert d["comment"] == "not now"


def test_a_form_left_open_for_another_request_is_refused():
    ch = WebChannel()
    pending(ch, request())
    with pytest.raises(DecisionRefused, match="another proposal_id"):
        ch.decide({"decision": "approve", "actor": "pat", "proposal_id": "prop_other"})
    with pytest.raises(DecisionRefused, match="another gate"):
        ch.decide({"decision": "approve", "actor": "pat", "gate": "A4"})


def test_nothing_can_be_decided_when_nothing_is_waiting():
    with pytest.raises(DecisionRefused, match="nothing is waiting"):
        WebChannel().decide({"decision": "approve", "actor": "pat"})


# ------------------------------------------------------------------ ask(): blocking, timeout, one at a time
def test_ask_blocks_until_the_browser_answers_and_returns_that_decision():
    ch = WebChannel(ttl_seconds=10)
    out = {}

    def graph():
        out["d"] = ch.ask(request())

    t = threading.Thread(target=graph)
    t.start()
    for _ in range(100):                                          # wait for the request to be published
        if ch.pending is not None:
            break
        threading.Event().wait(0.01)
    assert ch.pending["proposal_id"] == "prop_1"
    client(ch).post("/decide", data={"csrf_token": ch.csrf_token, "decision": "approve", "actor": "pat"})
    t.join(timeout=5)
    assert out["d"]["decision"] == "approve" and out["d"]["plan_hash"] == PLAN_HASH
    assert ch.pending is None                                     # cleared, so the next gate can ask


def test_an_unanswered_request_aborts_and_decides_nothing():
    """Closing the browser must behave exactly like Ctrl-C at the terminal prompt: the proposal stays pending."""
    ch = WebChannel(ttl_seconds=0.05)
    with pytest.raises(Abort, match="stays pending"):
        ch.ask(request())
    assert ch.pending is None and ch._decision is None


def test_two_requests_at_once_are_refused():
    ch = WebChannel(ttl_seconds=0.2)
    pending(ch, request())
    with pytest.raises(DecisionRefused, match="already waiting"):
        ch.ask(request(proposal_id="prop_2"))


# ------------------------------------------------------------------ the rest of the surface
def test_state_reports_what_is_pending_and_no_hashes():
    ch = WebChannel()
    ch.notify(Message("alert", "Rollback proposed", "conversion down"))
    pending(ch, request())
    body = client(ch).get("/state").json()
    assert body["pending"]["proposal_id"] == "prop_1" and body["pending"]["gate"] == "A1"
    assert body["messages"][-1]["title"] == "Rollback proposed"
    assert EVIDENCE not in str(body) and PLAN_HASH not in str(body)


def test_messages_are_shown_and_the_version_moves_on_every_change():
    ch = WebChannel()
    v0 = ch.version
    ch.notify(Message("info", "Pull request raised", "http://example.invalid/pr/1"))
    assert ch.version > v0 and "Pull request raised" in render(ch)
    assert ch.alerts() == []


def test_the_server_binds_localhost_only():
    with pytest.raises(DecisionRefused, match="localhost only"):
        serve(WebChannel(), host="0.0.0.0")


def test_the_cookie_is_samesite_strict():
    ch = WebChannel()
    r = client(ch).get("/")
    assert "samesite=strict" in r.headers["set-cookie"].lower()
