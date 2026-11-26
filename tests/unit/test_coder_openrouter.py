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
    return OpenRouterCoder(model=model, api_key="sk-or-FAKE-0000", consent=True, sleep=lambda s: None, **kw)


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
