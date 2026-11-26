"""Who proposes the cleanup edits. The model never decides anything else (rule 4): it returns search/replace edits and
`cleanup.validate` accepts or refuses them. `ScriptedCoder` is deterministic (tests, demos); `OpenRouterCoder` is the real
model and is not used until a model id is configured and source snippets may leave the machine.
"""
from __future__ import annotations

import json
import os
import re
from typing import Protocol


class NoScript(Exception):
    pass


class Coder(Protocol):
    def edits(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> list[dict]: ...


# Edits for the demo app (fixtures/demo_app): flag `checkout_cta`, retained variation `buy_now`.
_SHOP_OLD = '''    variant = flags.get_feature_value(CHECKOUT_CTA_FLAG)
    track_exposure(CHECKOUT_CTA_FLAG, variant)
    if variant == "buy_now":
        return "Buy now"
    return "Proceed to checkout"
'''
_TESTS_OLD = '''def test_cta_buy_now_variant():
    assert cta_label(FlagsClient({"checkout_cta": "buy_now"}), "u1") == "Buy now"


def test_cta_control_variant():
    assert cta_label(FlagsClient({"checkout_cta": "control_value"}), "u1") == "Proceed to checkout"


def test_exposure_is_recorded_for_the_flag():
    EXPOSURES.clear()
    cta_label(FlagsClient({"checkout_cta": "buy_now"}), "u1")
    assert EXPOSURES == [("checkout_cta", "buy_now")]


def test_purchase_is_tracked_as_a_conversion():
    EVENTS.clear()
    out = complete_purchase(FlagsClient({"checkout_cta": "buy_now"}), "u1", 10.0)
'''
_TESTS_NEW = '''def test_cta_is_buy_now():
    assert cta_label(FlagsClient(), "u1") == "Buy now"


def test_purchase_is_tracked_as_a_conversion():
    EVENTS.clear()
    out = complete_purchase(FlagsClient(), "u1", 10.0)
'''
DEMO_SCRIPT = {
    ("checkout_cta", "buy_now"): [
        {"path": "shop.py", "old": "from analytics import track_event, track_exposure\n", "new": "from analytics import track_event\n"},
        {"path": "shop.py", "old": "from constants import CHECKOUT_CTA_FLAG, CURRENCY\n", "new": "from constants import CURRENCY\n"},
        {"path": "shop.py", "old": _SHOP_OLD, "new": '    return "Buy now"\n'},
        {"path": "constants.py", "old": 'CHECKOUT_CTA_FLAG = "checkout_cta"\n', "new": ""},
        {"path": "app.py", "old": 'FlagsClient({"checkout_cta": "buy_now"})', "new": "FlagsClient()"},
        {"path": "tests/test_shop.py", "old": "from analytics import EVENTS, EXPOSURES\n", "new": "from analytics import EVENTS\n"},
        {"path": "tests/test_shop.py", "old": _TESTS_OLD, "new": _TESTS_NEW},
    ],
}


class ScriptedCoder:
    """`answers`: a list of edit lists returned in order (the last one repeats): used to inject bad output in tests.
    Without it the canned demo script for (flag, retained variation) is used."""

    def __init__(self, answers: list[list[dict]] | None = None):
        self.answers, self.calls, self.feedback = answers, 0, []

    def edits(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> list[dict]:
        self.calls += 1
        self.feedback.append(feedback)
        if self.answers is not None:
            return json.loads(json.dumps(self.answers[min(self.calls - 1, len(self.answers) - 1)]))
        script = DEMO_SCRIPT.get((job["flag"], job["retained"]))
        if script is None:
            raise NoScript(f"no scripted edits for flag {job['flag']!r} keeping {job['retained']!r}")
        return json.loads(json.dumps(script))


SYSTEM = (
    "You remove a feature flag from code after one variation won an experiment. Keep the winning behaviour, delete the flag "
    "read, the exposure call, dead branches and now-unneeded imports or constants, and update tests that covered the losing "
    "branch. Never touch other flags, conversion/analytics event calls, or anything unrelated. Answer with JSON only: "
    '{"edits":[{"path":"...","old":"exact text that occurs once in the file","new":"replacement"}]}'
)


class OpenRouterCoder:
    """The real model through OpenRouter. Refuses to run unless a model id is set AND sending source to the provider was
    allowed explicitly (ALLOW_SOURCE_TO_LLM=1): open question 5 of the slice plan is not answered yet."""

    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str | None = None, post=None,
                 consent: bool | None = None):
        self.model = model or os.environ.get("LLM_MODEL_CODER", "")
        self.key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self.base = (base_url or os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")).rstrip("/")
        self._post = post
        if not self.model or not self.key:
            raise NoScript("LLM_MODEL_CODER and OPENROUTER_API_KEY must be set to use the real coder")
        # `consent` lets guardian.yaml's `llm_for_code` drive this, so the answer given to `guardian setup` is the one
        # that counts; the environment variable remains the override for a one-off run (I9).
        allowed = consent if consent is not None else os.environ.get("ALLOW_SOURCE_TO_LLM") == "1"
        if not allowed:
            raise NoScript("sending source files to the model provider is not allowed "
                           "(run `guardian setup --only llm` and consent, or set ALLOW_SOURCE_TO_LLM=1 for one run)")

    def edits(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> list[dict]:
        shown = {p: t for p, t in files.items() if p in job["reference_files"]}        # only files that contain a reference
        user = {"flag": job["flag"], "keep_variation": job["retained"], "files": shown, "sdk_calls": job["sdk_calls"],
                "references": job["references"], "previous_problems": feedback or []}
        body = {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": json.dumps(user)}]}
        post = self._post or self._http
        text = post(f"{self.base}/chat/completions", {"Authorization": f"Bearer {self.key}"}, body)
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0))["edits"] if m else []

    @staticmethod
    def _http(url: str, headers: dict, body: dict) -> str:
        import httpx
        r = httpx.post(url, headers=headers, json=body, timeout=120)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
