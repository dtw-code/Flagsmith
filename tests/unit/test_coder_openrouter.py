"""`OpenRouterCoder`: the request is shaped from the model's published capabilities, and the answer is parsed
out of whatever the model actually said (plan I9, `D-I9-08`).

The case that drove this: `nvidia/nemotron-3.5-lightning:free` declares no `response_format`, while the paid
`nvidia/nemotron-3.5-lightning` does. The coder used to send `response_format` unconditionally.
"""
from __future__ import annotations

import pytest

from guardian.coder import MAX_COMPLETION_TOKENS, SYSTEM_JSON_ONLY, NoScript, OpenRouterCoder, extract_edits

JOB = {"flag": "payment_failure_guard", "retained": "control", "sdk_calls": ["get_experiment_flag"],
       "references": [{"path": "app.py", "line": 45}], "reference_files": ["app.py"]}
FILES = {"app.py": "x = 1\n", "untouched.py": "y = 2\n"}
EDITS = '{"edits":[{"path":"app.py","old":"x = 1","new":"x = 2"}]}'

# Trimmed from the live OpenRouter /models response recorded while wiring I9.
MODELS = {"data": [
    {"id": "nvidia/nemotron-3.5-lightning:free", "context_length": 1000000,
     "supported_parameters": ["include_reasoning", "max_tokens", "reasoning", "seed", "temperature", "tool_choice",
                              "tools", "top_p"]},
    {"id": "nvidia/nemotron-3.5-lightning", "context_length": 1048576,
     "supported_parameters": ["max_tokens", "response_format", "structured_outputs", "temperature", "top_p"]},
]}


def coder(model="nvidia/nemotron-3.5-lightning:free", **kw):
    kw.setdefault("get", lambda url: MODELS)
    kw.setdefault("sleep", lambda s: None)
    return OpenRouterCoder(model=model, api_key="sk-or-FAKE-0000", consent=True, **kw)


# --------------------------------------------------------------------------- capabilities drive the request
def test_the_free_model_gets_no_response_format():
    c = coder()
    body = c.build_body(JOB, FILES, None)
    assert "response_format" not in body, "the model does not declare it; sending it anyway risks a 400"
    assert body["messages"][0]["content"].endswith(SYSTEM_JSON_ONLY), "it must be told in words instead"
    assert c.json_mode() is False
    assert any("no JSON mode" in n for n in c.notes)


def test_the_paid_twin_does_get_response_format():
    c = coder(model="nvidia/nemotron-3.5-lightning")
    body = c.build_body(JOB, FILES, None)
    assert body["response_format"] == {"type": "json_object"}
    assert SYSTEM_JSON_ONLY not in body["messages"][0]["content"]


def test_an_unknown_model_is_assumed_to_have_no_json_mode():
    c = coder(model="someone/not-listed")
    assert c.json_mode() is False
    assert any("not in OpenRouter's model list" in n for n in c.notes)


def test_a_failed_capability_probe_never_breaks_the_cleanup():
    def boom(url):
        raise OSError("offline")
    c = coder(get=boom)
    assert c.json_mode() is False
    assert any("could not read model capabilities" in n for n in c.notes)


def test_the_probe_is_asked_once_only():
    calls = []

    def counting(url):
        calls.append(url)
        return MODELS
    c = coder(get=counting)
    c.build_body(JOB, FILES, None)
    c.build_body(JOB, FILES, ["try again"])
    assert len(calls) == 1


def test_capabilities_can_be_pinned_without_any_probe():
    def boom(url):
        raise AssertionError("must not be asked")
    c = coder(get=boom, supports_response_format=True)
    assert c.build_body(JOB, FILES, None)["response_format"] == {"type": "json_object"}


# --------------------------------------------------------------------------- the request body itself
def test_only_files_holding_a_reference_are_sent():
    import json as _json
    body = coder().build_body(JOB, FILES, ["previous problem"])
    sent = _json.loads(body["messages"][1]["content"])
    assert list(sent["files"]) == ["app.py"], "untouched.py must never leave the machine"
    assert sent["previous_problems"] == ["previous problem"]
    assert body["temperature"] == 0 and body["max_tokens"] == MAX_COMPLETION_TOKENS


# --------------------------------------------------------------------------- parsing what came back
@pytest.mark.parametrize("answer", [
    EDITS,
    f"```json\n{EDITS}\n```",
    f"```\n{EDITS}\n```",
    f"Sure, here are the edits:\n{EDITS}\nThat removes the flag.",
    f"First I thought {{about the branches}} and then decided.\n{EDITS}",
    f'{{"note":"a decoy object with no edits"}}\n{EDITS}',
])
def test_the_edit_list_is_recovered_from_any_wrapping(answer):
    assert extract_edits(answer) == [{"path": "app.py", "old": "x = 1", "new": "x = 2"}]


@pytest.mark.parametrize("answer", ["", "no json at all", "{broken", '{"edits": "not a list"}', "{}"])
def test_unusable_answers_yield_no_edits_rather_than_an_exception(answer):
    assert extract_edits(answer) == []


def test_braces_inside_strings_do_not_confuse_the_scanner():
    answer = '{"edits":[{"path":"a.py","old":"f(\\"{\\")","new":"f(\\"}\\")"}]}'
    assert extract_edits(answer) == [{"path": "a.py", "old": 'f("{")', "new": 'f("}")'}]


def test_edits_goes_through_the_parser():
    c = coder(post=lambda url, headers, body: f"```json\n{EDITS}\n```")
    assert c.edits(JOB, FILES, None) == [{"path": "app.py", "old": "x = 1", "new": "x = 2"}]


# --------------------------------------------------------------------------- transport
def test_reasoning_is_used_when_content_is_empty():
    """A reasoning model can answer in `reasoning` and leave `content` empty; that is not "no edits needed"."""
    assert OpenRouterCoder.message_text({"choices": [{"message": {"content": "", "reasoning": EDITS}}]}) == EDITS
    assert OpenRouterCoder.message_text({"choices": [{"message": {"content": EDITS}}]}) == EDITS
    assert OpenRouterCoder.message_text({"choices": [{"message": {"content": [{"text": EDITS}]}}]}) == EDITS
    assert OpenRouterCoder.message_text({}) == ""


def test_consent_is_still_required():
    with pytest.raises(NoScript, match="not allowed"):
        OpenRouterCoder(model="m", api_key="k", consent=False, get=lambda url: MODELS)


def test_a_model_id_and_a_key_are_still_required():
    with pytest.raises(NoScript, match="must be set"):
        OpenRouterCoder(model="", api_key="k", consent=True)


# --------------------------------------------------------------------------- the setup probe agrees with the coder
def test_the_setup_probe_matches_the_coder_for_a_model_without_json_mode(monkeypatch):
    """`guardian setup --only llm` must not reject a model the coder can drive (`D-I9-08`)."""
    from guardian.setup import probes
    sent = []

    def fake_request(url, *, headers, data=None, method="GET", timeout=30.0):
        if url.endswith("/models"):
            return MODELS
        sent.append(__import__("json").loads(data.decode()))
        return {"choices": [{"message": {"content": "", "reasoning": '```json\n{"ok":true}\n```'}}]}

    monkeypatch.setattr(probes, "_json_request", fake_request)
    call = probes.llm_caller("sk-or-FAKE-0000")
    assert call("nvidia/nemotron-3.5-lightning:free") == {"ok": True}
    assert "response_format" not in sent[0], "the free model does not declare it"
    assert sent[0]["max_tokens"] >= 2048, "a reasoning model needs room before it answers"


def test_the_setup_probe_still_uses_json_mode_where_it_exists(monkeypatch):
    from guardian.setup import probes
    sent = []

    def fake_request(url, *, headers, data=None, method="GET", timeout=30.0):
        if url.endswith("/models"):
            return MODELS
        sent.append(__import__("json").loads(data.decode()))
        return {"choices": [{"message": {"content": '{"ok":true}'}}]}

    monkeypatch.setattr(probes, "_json_request", fake_request)
    assert probes.llm_caller("k")("nvidia/nemotron-3.5-lightning") == {"ok": True}
    assert sent[0]["response_format"] == {"type": "json_object"}


def test_an_empty_answer_is_still_rejected_by_the_probe(monkeypatch):
    from guardian.setup import probes
    monkeypatch.setattr(probes, "_json_request",
                        lambda url, *, headers, data=None, method="GET", timeout=30.0:
                        MODELS if url.endswith("/models") else {"choices": [{"message": {"content": ""}}]})
    with pytest.raises(probes.ProbeError, match="empty answer"):
        probes.llm_caller("k")("nvidia/nemotron-3.5-lightning:free")


# --------------------------------------------------------------------------- CRLF (D-I9-12)
def test_an_lf_edit_applies_to_a_crlf_file_and_keeps_its_endings():
    """A model answers in LF; a file checked out on Windows holds CRLF. The edit must still apply, and the file must
    not end up with mixed endings."""
    from guardian.cleanup import apply_edits, match_text
    crlf = "def f():\r\n    if flag:\r\n        return 1\r\n    return 2\r\n"
    files = {"a.py": crlf}
    new, spans, probs = apply_edits(files, [{"path": "a.py", "old": "    if flag:\n        return 1\n    return 2\n",
                                             "new": "    return 1\n"}])
    assert probs == [], probs
    assert new["a.py"] == "def f():\r\n    return 1\r\n"
    assert "\n" not in new["a.py"].replace("\r\n", ""), "no stray LF was introduced"
    assert spans["a.py"]

    # and the other way round: a CRLF edit against an LF file
    lf = "x = 1\ny = 2\n"
    new2, _, probs2 = apply_edits({"b.py": lf}, [{"path": "b.py", "old": "x = 1\r\ny = 2\r\n", "new": "x = 3\r\n"}])
    assert probs2 == [] and new2["b.py"] == "x = 3\n"


def test_ambiguous_or_missing_text_is_still_refused():
    from guardian.cleanup import apply_edits
    _, _, probs = apply_edits({"a.py": "p\r\np\r\n"}, [{"path": "a.py", "old": "p\n", "new": "q\n"}])
    assert [p.code for p in probs] == ["edit_not_applicable"], "two matches must stay a refusal"
    _, _, probs2 = apply_edits({"a.py": "p\r\n"}, [{"path": "a.py", "old": "nope\n", "new": "q\n"}])
    assert [p.code for p in probs2] == ["edit_not_applicable"]


# --------------------------------------------------------------- 429: wait as long as it says, once
class _Resp:
    def __init__(self, status, headers=None, payload=None):
        self.status_code, self.headers = status, headers or {}
        self._payload = payload or {"choices": [{"message": {"content": EDITS}, "finish_reason": "stop"}]}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected raise_for_status on {self.status_code}")


def _posts(monkeypatch, *responses):
    """Patch the real transport and record every request actually sent."""
    import httpx
    sent = []
    queue = list(responses)

    def post(url, headers=None, json=None, timeout=None):
        sent.append(url)
        return queue.pop(0) if queue else _Resp(200)

    monkeypatch.setattr(httpx, "post", post)
    return sent


def test_retry_after_is_read_as_seconds_or_a_date():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    from guardian.coder import retry_after_seconds
    assert retry_after_seconds("120", 60.0) == 120.0
    assert retry_after_seconds(None, 60.0) == 60.0
    assert retry_after_seconds("soon", 60.0) == 60.0               # unparseable -> the fallback
    soon = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=90))
    assert 60 < retry_after_seconds(soon, 60.0) <= 90


def test_a_long_429_is_handed_back_instead_of_slept_through(monkeypatch):
    """The runner is one thread: sleeping here stops monitor cycles and every other proposal."""
    from guardian.coder import RateLimited
    sent = _posts(monkeypatch, _Resp(429, {"Retry-After": "300"}))
    slept = []
    c = coder(sleep=slept.append)
    with pytest.raises(RateLimited) as ei:
        c.edits(JOB, FILES, None)
    assert ei.value.retry_after == 300.0
    assert slept == [], "a five minute wait must not block the worker"
    assert len(sent) == 1, "and it must not keep trying into a wall"


def test_a_short_429_is_still_waited_out_in_place(monkeypatch):
    """Nothing is gained by parking a proposal for three seconds."""
    sent = _posts(monkeypatch, _Resp(429, {"Retry-After": "3"}), _Resp(200))
    slept = []
    c = coder(sleep=slept.append)
    assert c.edits(JOB, FILES, None)
    assert slept == [3.0] and len(sent) == 2


def test_a_429_with_no_header_falls_back_rather_than_guessing_short(monkeypatch):
    from guardian.coder import RATE_LIMIT_FALLBACK, RateLimited
    _posts(monkeypatch, _Resp(429, {}))
    with pytest.raises(RateLimited) as ei:
        coder().edits(JOB, FILES, None)
    assert ei.value.retry_after == RATE_LIMIT_FALLBACK


def test_the_limit_is_remembered_so_the_next_caller_does_not_send(monkeypatch):
    """One coder serves every proposal. The second must not learn the limit by hitting it."""
    from guardian.coder import RateLimited
    clock = [1000.0]
    sent = _posts(monkeypatch, _Resp(429, {"Retry-After": "300"}))
    c = coder(clock=lambda: clock[0])
    with pytest.raises(RateLimited):
        c.edits(JOB, FILES, None)
    assert c.rate_limited_for() == 300.0
    with pytest.raises(RateLimited):
        c.edits(JOB, FILES, None)                                  # a second proposal
    assert len(sent) == 1, "the second call must not reach the provider at all"


def test_the_hold_expires_on_its_own(monkeypatch):
    clock = [1000.0]
    _posts(monkeypatch, _Resp(429, {"Retry-After": "300"}), _Resp(200))
    c = coder(clock=lambda: clock[0])
    with pytest.raises(Exception):
        c.edits(JOB, FILES, None)
    clock[0] += 301
    assert c.rate_limited_for() == 0.0
    assert c.edits(JOB, FILES, None)


def test_other_retryable_statuses_keep_the_old_ladder(monkeypatch):
    """Only 429 carries a Retry-After contract; a 503 is still the fixed backoff."""
    from guardian.coder import RETRY_BACKOFF
    sent = _posts(monkeypatch, _Resp(503), _Resp(200))
    slept = []
    c = coder(sleep=slept.append)
    assert c.edits(JOB, FILES, None)
    assert slept == [RETRY_BACKOFF[0]] and len(sent) == 2
    assert c.rate_limited_for() == 0.0, "a 503 is not a rate limit"
