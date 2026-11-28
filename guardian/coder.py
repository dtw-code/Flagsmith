"""Who proposes the cleanup edits. The model never decides anything else (rule 4): it returns search/replace edits and
`cleanup.validate` accepts or refuses them. `ScriptedCoder` is deterministic (tests, demos); `OpenRouterCoder` is the real
model and is not used until a model id is configured and source snippets may leave the machine.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Protocol


class NoScript(Exception):
    pass


class RateLimited(Exception):
    """The provider said 429 and how long to wait. Carries the wait so a caller can park, not sleep.

    `notify/slack.py` already works this way - "a 429 means wait exactly as long as it says" - and
    this is the same bargain with the other provider we call.
    """

    def __init__(self, message: str, *, retry_after: float):
        super().__init__(message)
        self.retry_after = float(retry_after)


def retry_after_seconds(value: Any, fallback: float) -> float:
    """`Retry-After` as seconds. The header is either a number of seconds or an HTTP date."""
    if value is None:
        return fallback
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        from email.utils import parsedate_to_datetime
        when = parsedate_to_datetime(str(value))
        if when is None:
            return fallback
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(1.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return fallback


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
    "branch. Never touch other flags, conversion/analytics event calls, or anything unrelated.\n"
    "Answer with a JSON object of the form {\"edits\": [ ... ]}, where each element has exactly the keys path, old and new.\n"
    "Rules for every edit, all of them checked before anything is applied:\n"
    "1. `path` must be copied character for character from the `allowed_paths` list in the request. Never invent a path, "
    "never abbreviate one and never answer with a placeholder such as \"...\" or \"file.py\".\n"
    "2. `old` must be copied verbatim out of that file's text in `files`, including its exact indentation and line breaks, "
    "and must occur EXACTLY ONCE in that file. Quote enough surrounding lines to make it unique. Never paraphrase it and "
    "never describe it.\n"
    "3. `new` is the replacement text, with the same kind of indentation. Use \"\" to delete the matched text.\n"
    "4. Leave the file syntactically valid: if you delete the `if` of an if/else, delete the whole `else` branch too.\n"
    "Worked example. If allowed_paths is [\"checkout.py\"] and files[\"checkout.py\"] contains:\n"
    "    def label(flags):\n"
    "        if flags.get_feature_value(\"cta\") == \"buy\":\n"
    "            return \"Buy now\"\n"
    "        return \"Checkout\"\n"
    "then keeping the winning variation \"buy\" is:\n"
    '{"edits": [{"path": "checkout.py", "old": "    if flags.get_feature_value(\\"cta\\") == \\"buy\\":\\n'
    '        return \\"Buy now\\"\\n    return \\"Checkout\\"\\n", "new": "    return \\"Buy now\\"\\n"}]}'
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
# How long this client will block its caller waiting out a 429 before handing the wait back instead.
# The runner is ONE worker thread: a sleep here stops monitor cycles, every other proposal and the
# Slack drain as well, so a long wait must become a parked proposal rather than a stalled agent.
MAX_INLINE_WAIT = 20.0
RATE_LIMIT_FALLBACK = 60.0              # a 429 with no `Retry-After` to read
# A reasoning model spends most of its completion budget thinking: measured 14,975 reasoning tokens out of 16,000 on
# this very job, which truncated the JSON mid-string and looked exactly like "no edits needed" (`D-I9-11`). So the
# budget is taken from what the model itself allows, and reasoning effort is asked to be low for what is a mechanical
# search-and-replace task.
MAX_COMPLETION_TOKENS = 32000           # floor when the provider publishes nothing
MAX_COMPLETION_CEILING = 64000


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
                 models_url: str | None = None, get=None, sleep=None, clock=None):
        self.model = model or os.environ.get("LLM_MODEL_CODER", "")
        self.key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self.base = (base_url or os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")).rstrip("/")
        self._post = post
        self._models_url = models_url or MODELS_URL
        self._get = get
        self._json_mode = supports_response_format       # None: ask OpenRouter the first time it matters
        self.sleep = sleep or time.sleep
        self.notes: list[str] = []
        self._row: dict | None = None
        self.last_finish_reason: str | None = None
        self.last_reasoning_tokens: int | None = None
        # One Runtime builds one coder, so this is shared by every proposal the runner drives.
        # Without it each proposal learned about the rate limit by hitting it: approving three
        # experiments sent three bursts of up to twelve requests into a provider that had already
        # said stop. The first 429 now holds the others back instead.
        self.limited_until: float = 0.0
        self.clock = clock or time.time
        if not self.model or not self.key:
            raise NoScript("LLM_MODEL_CODER and OPENROUTER_API_KEY must be set to use the real coder")
        # `consent` lets guardian.yaml's `llm_for_code` drive this, so the answer given to `guardian setup` is the one
        # that counts; the environment variable remains the override for a one-off run (I9).
        allowed = consent if consent is not None else os.environ.get("ALLOW_SOURCE_TO_LLM") == "1"
        if not allowed:
            raise NoScript("sending source files to the model provider is not allowed "
                           "(run `guardian setup --only llm` and consent, or set ALLOW_SOURCE_TO_LLM=1 for one run)")

    # ------------------------------------------------------------------ capabilities
    def _model_row(self) -> dict:
        if self._row is not None:                    # asked once per coder: json_mode, the budget and the parameters share it
            return self._row
        get = self._get or self._http_get
        try:
            data = get(self._models_url)
        except Exception as e:                       # noqa: BLE001 - never fail a cleanup over a capability probe
            self.notes.append(f"could not read model capabilities ({type(e).__name__}); assuming no JSON mode")
            self._row = {}
            return self._row
        row = next((m for m in (data or {}).get("data", []) if m.get("id") == self.model), None)
        if row is None:
            self.notes.append(f"{self.model} is not in OpenRouter's model list; assuming no JSON mode")
        self._row = row or {}
        return self._row

    def completion_budget(self) -> int:
        """As much of the answer as the model will allow, so reasoning cannot crowd out the JSON."""
        published = ((self._model_row().get("top_provider") or {}) or {}).get("max_completion_tokens")
        if not isinstance(published, int) or published <= 0:
            return MAX_COMPLETION_TOKENS
        return max(MAX_COMPLETION_TOKENS, min(published, MAX_COMPLETION_CEILING))

    def supported_parameters(self) -> set[str]:
        """What OpenRouter says this model accepts. An empty set means the question could not be asked."""
        return set(self._model_row().get("supported_parameters") or [])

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
        # `allowed_paths` is named explicitly: both free models tried answering with the literal "..." out of the
        # schema example until the prompt said where paths come from (`D-I9-10`).
        user = {"flag": job["flag"], "keep_variation": job["retained"], "allowed_paths": sorted(shown),
                "files": shown, "sdk_calls": job["sdk_calls"],
                "references": job["references"], "previous_problems": feedback or []}
        json_mode = self.json_mode()
        body: dict = {"model": self.model, "temperature": 0, "max_tokens": self.completion_budget(),
                      "messages": [{"role": "system", "content": SYSTEM if json_mode else SYSTEM + SYSTEM_JSON_ONLY},
                                   {"role": "user", "content": json.dumps(user)}]}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if "reasoning" in self.supported_parameters():
            body["reasoning"] = {"effort": "low"}
        return body

    def edits(self, job: dict, files: dict[str, str], feedback: list[str] | None) -> list[dict]:
        post = self._post or self._http
        body = self.build_body(job, files, feedback)
        text = post(f"{self.base}/chat/completions", {"Authorization": f"Bearer {self.key}"}, body)
        got = extract_edits(text)
        if not got and self.last_finish_reason == "length":
            # Truncation is not "no edits needed": say so, or a cut-off answer passes as a clean cleanup.
            self.notes.append(f"{self.model} hit the {body['max_tokens']}-token answer limit and was cut off "
                              f"({self.last_reasoning_tokens} tokens went to reasoning); no usable edits")
        return got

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

    def rate_limited_for(self) -> float:
        """Seconds the provider is still asking us to wait, or 0. The runner parks a proposal on this."""
        return max(0.0, self.limited_until - self.clock())

    def _hold(self, seconds: float, why: str) -> None:
        self.limited_until = max(self.limited_until, self.clock() + seconds)
        self.notes.append(why)

    def _http(self, url: str, headers: dict, body: dict) -> str:
        import httpx
        waiting = self.rate_limited_for()
        if waiting:
            # Asked before the request, not after: the point is not to send it.
            raise RateLimited(f"{self.model} is rate limited for another {waiting:.0f}s", retry_after=waiting)
        for attempt in range(len(RETRY_BACKOFF) + 1):
            r = httpx.post(url, headers=headers, json=body, timeout=180)
            if r.status_code == 429:
                # The provider said how long. `notify/slack.py` has honoured this for its own 429s
                # all along; this client invented its own 2/5/12 ladder, which on a free tier whose
                # window is minutes or a day is guaranteed to burn every attempt and fail anyway.
                wait = retry_after_seconds((r.headers or {}).get("Retry-After"), RATE_LIMIT_FALLBACK)
                self._hold(wait, f"{self.model} rate limited; waiting {wait:.0f}s as it asked")
                if wait > MAX_INLINE_WAIT or attempt >= len(RETRY_BACKOFF):
                    raise RateLimited(f"{self.model} answered 429; retry after {wait:.0f}s", retry_after=wait)
                self.sleep(wait)
                self.limited_until = 0.0                 # waited it out here; the gate is clear again
                continue
            if r.status_code in RETRY_STATUS and attempt < len(RETRY_BACKOFF):
                self.notes.append(f"{self.model} answered {r.status_code}; retrying in {RETRY_BACKOFF[attempt]:.0f}s")
                self.sleep(RETRY_BACKOFF[attempt])
                continue
            if r.status_code == 400 and "reasoning" in body:
                # A model that declares `reasoning` may still reject this shape; drop it rather than fail the cleanup.
                self.notes.append(f"{self.model} refused the reasoning parameter; retrying without it")
                body = {k: v for k, v in body.items() if k != "reasoning"}
                continue
            r.raise_for_status()
            payload = r.json()
            choice = (payload.get("choices") or [{}])[0] or {}
            self.last_finish_reason = choice.get("finish_reason")
            self.last_reasoning_tokens = ((payload.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens")
            return self.message_text(payload)
        return ""

    @staticmethod
    def _http_get(url: str) -> dict:
        import httpx
        r = httpx.get(url, timeout=CAPABILITY_TIMEOUT)
        r.raise_for_status()
        return r.json()
