"""Who proposes the cleanup edits. The model never decides anything else (rule 4): it returns search/replace edits and
`cleanup.validate` accepts or refuses them. `ScriptedCoder` is deterministic (tests, demos); `OpenRouterCoder` is the real
model and is not used until a model id is configured and source snippets may leave the machine.
"""
from __future__ import annotations

import json
import os
import re
import time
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
# For a model with no JSON mode (`response_format`): it has to be told in words what that parameter would enforce.
SYSTEM_JSON_ONLY = (
    " Output the JSON object and nothing else: no markdown fences, no ```json, no explanation before or after it and no "
    "commentary inside it. If you reason first, keep the reasoning out of your answer."
)

# OpenRouter publishes each model's `supported_parameters`, so the request is shaped from what the model actually
# accepts instead of from an assumption (`D-I9-08`). A free variant is often poorer than its paid twin: for instance
# nvidia/nemotron-3.5-lightning declares `response_format`, while nvidia/nemotron-3.5-lightning:free does not.
MODELS_URL = "https://openrouter.ai/api/v1/models"
CAPABILITY_TIMEOUT = 20.0
RETRY_STATUS = (408, 409, 429, 500, 502, 503, 504)
RETRY_BACKOFF = (2.0, 5.0, 12.0)        # a free tier rate limits; a 429 is transient, not bad model output
MAX_COMPLETION_TOKENS = 16000


def _balanced_objects(text: str):
    """Yield every balanced {...} span in `text`, ignoring braces that sit inside JSON strings."""
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    yield text[start:i + 1]
                    break


def first_json_object(text: str, require_key: str | None = None) -> dict | None:
    """The first balanced JSON object in `text`, optionally one that carries `require_key`.

    Without a JSON mode the answer can arrive fenced, prefixed with reasoning, or followed by commentary - and
    reasoning prose contains braces of its own, so a `{.*}` match could span from a stray brace in the prose to the
    last one in the answer and parse as nothing. Shared with the setup probe, so `guardian setup` accepts exactly the
    models the coder can actually drive.
    """
    if not text:
        return None
    body = re.sub(r"^\s*```(?:json)?\s*", "", text.strip(), flags=re.I)
    body = re.sub(r"\s*```\s*$", "", body)
    for span in _balanced_objects(body):
        if require_key is not None and f'"{require_key}"' not in span:
            continue
        try:
            got = json.loads(span)
        except ValueError:
            continue
        if isinstance(got, dict) and (require_key is None or require_key in got):
            return got
    return None


def extract_edits(text: str) -> list[dict]:
    """The edit list out of whatever the model actually said."""
    got = first_json_object(text, require_key="edits") or {}
    edits = got.get("edits")
    return [e for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []


class OpenRouterCoder:
    """The real model through OpenRouter. Refuses to run unless a model id is set AND sending source to the provider was
    allowed explicitly (ALLOW_SOURCE_TO_LLM=1): open question 5 of the slice plan is not answered yet."""

    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str | None = None, post=None,
                 consent: bool | None = None, supports_response_format: bool | None = None,
                 models_url: str | None = None, get=None, sleep=None):
        self.model = model or os.environ.get("LLM_MODEL_CODER", "")
        self.key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self.base = (base_url or os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")).rstrip("/")
        self._post = post
        self._models_url = models_url or MODELS_URL
        self._get = get
        self._json_mode = supports_response_format       # None: ask OpenRouter the first time it matters
        self.sleep = sleep or time.sleep
        self.notes: list[str] = []
        if not self.model or not self.key:
            raise NoScript("LLM_MODEL_CODER and OPENROUTER_API_KEY must be set to use the real coder")
        # `consent` lets guardian.yaml's `llm_for_code` drive this, so the answer given to `guardian setup` is the one
        # that counts; the environment variable remains the override for a one-off run (I9).
        allowed = consent if consent is not None else os.environ.get("ALLOW_SOURCE_TO_LLM") == "1"
        if not allowed:
            raise NoScript("sending source files to the model provider is not allowed "
                           "(run `guardian setup --only llm` and consent, or set ALLOW_SOURCE_TO_LLM=1 for one run)")

    # ------------------------------------------------------------------ capabilities
    def supported_parameters(self) -> set[str]:
        """What OpenRouter says this model accepts. An empty set means the question could not be asked."""
        get = self._get or self._http_get
        try:
            data = get(self._models_url)
        except Exception as e:                       # noqa: BLE001 - never fail a cleanup over a capability probe
            self.notes.append(f"could not read model capabilities ({type(e).__name__}); assuming no JSON mode")
            return set()
        for m in (data or {}).get("data", []):
            if m.get("id") == self.model:
                return set(m.get("supported_parameters") or [])
        self.notes.append(f"{self.model} is not in OpenRouter's model list; assuming no JSON mode")
        return set()

    def json_mode(self) -> bool:
        """Send `response_format` only to a model that declares it. Unknown means no: a parameter a model does not
        accept is either dropped silently or rejected outright, and neither is worth risking on a cleanup."""
        if self._json_mode is None:
            params = self.supported_parameters()
            self._json_mode = "response_format" in params
            if params and not self._json_mode:
                self.notes.append(f"{self.model} has no JSON mode; asking for bare JSON in the prompt instead")
        return self._json_mode

    # ------------------------------------------------------------------ the request
    def build_body(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> dict:
        shown = {p: t for p, t in files.items() if p in job["reference_files"]}        # only files that contain a reference
        user = {"flag": job["flag"], "keep_variation": job["retained"], "files": shown, "sdk_calls": job["sdk_calls"],
                "references": job["references"], "previous_problems": feedback or []}
        json_mode = self.json_mode()
        body: dict = {"model": self.model, "temperature": 0, "max_tokens": MAX_COMPLETION_TOKENS,
                      "messages": [{"role": "system", "content": SYSTEM if json_mode else SYSTEM + SYSTEM_JSON_ONLY},
                                   {"role": "user", "content": json.dumps(user)}]}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def edits(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> list[dict]:
        post = self._post or self._http
        text = post(f"{self.base}/chat/completions", {"Authorization": f"Bearer {self.key}"},
                    self.build_body(job, files, feedback))
        return extract_edits(text)

    # ------------------------------------------------------------------ transport
    @staticmethod
    def message_text(payload: dict) -> str:
        """The answer, wherever this model put it. A reasoning model can leave `content` empty and speak in
        `reasoning`, and an answer that cannot be read is indistinguishable from "no edits needed"."""
        msg = ((payload.get("choices") or [{}])[0] or {}).get("message") or {}
        for key in ("content", "reasoning", "reasoning_content"):
            value = msg.get(key)
            if isinstance(value, str) and value.strip():
                return value
            if isinstance(value, list):              # some providers return the content as parts
                joined = "".join(p.get("text", "") for p in value if isinstance(p, dict))
                if joined.strip():
                    return joined
        return ""

    def _http(self, url: str, headers: dict, body: dict) -> str:
        import httpx
        for attempt in range(len(RETRY_BACKOFF) + 1):
            r = httpx.post(url, headers=headers, json=body, timeout=180)
            if r.status_code in RETRY_STATUS and attempt < len(RETRY_BACKOFF):
                self.notes.append(f"{self.model} answered {r.status_code}; retrying in {RETRY_BACKOFF[attempt]:.0f}s")
                self.sleep(RETRY_BACKOFF[attempt])
                continue
            r.raise_for_status()
            return self.message_text(r.json())
        return ""

    @staticmethod
    def _http_get(url: str) -> dict:
        import httpx
        r = httpx.get(url, timeout=CAPABILITY_TIMEOUT)
        r.raise_for_status()
        return r.json()
