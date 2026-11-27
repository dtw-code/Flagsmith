"""Slack: the words of a notice, and the one place that posts them.

The formatter and the sink are separate because the formatter is the part worth testing. What a
message may and may not contain is a security property, not a presentation choice:

* **Never a secret, a hash, a typed phrase or a diff.** A hash is useless to a reader and a typed
  phrase is the one thing proving a person looked at the real page, so putting it in a channel would
  hand it to anyone in the channel. The diff can hold source. Everything here is either a public fact
  about the experiment or a plain link.
* **The link carries no authority.** It is `{public_url}/asks/<id>` and nothing more. Whoever opens it
  still meets the web UI's login, Host, Origin and CSRF checks, so a forwarded message grants nothing.
* **The message says what cannot be done from Slack.** There is no inbound route, and the footer says
  so, because a reader who believes they can reply "approve" is a reader who stops looking at the page.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .outbox import PermanentError, SendError, Sent

POST_URL = "https://slack.com/api/chat.postMessage"
USER_AGENT = "experiment-guardian"          # generic on purpose: no user or project details
TIMEOUT = 15.0

# What each gate is actually about, in the reader's terms, with whether it can be taken back. This is
# the same framing the web UI's footer uses, so a message and the page do not describe a gate differently.
GATES = {
    "A1": ("end the experiment and shift traffic", "irreversible"),
    "A2": ("create a worktree and commit locally", "nothing leaves this machine"),
    "A3": ("push the branch and open the pull request", "public once pushed"),
    "A4": ("delete the flag", "irreversible"),
}
# Slack's own errors that no amount of retrying will fix: the config or the token is wrong.
PERMANENT = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired",
             "channel_not_found", "is_archived", "not_in_channel", "msg_too_long", "invalid_arguments",
             "no_text", "restricted_action", "team_access_not_granted"}
FOOTER = "Approve or reject in the web UI - Slack cannot answer this."


def _mode_tag(mode: str | None) -> str:
    return "LIVE" if str(mode or "").lower() == "live" else "DRY RUN"


def plan_summary(req: dict) -> str:
    """One line: how many steps, how many cannot be taken back, and what the first one does.

    Deliberately not the steps themselves. A channel is where someone learns there is a decision to
    make; the page is where they see what they are approving.
    """
    steps = req.get("steps") or []
    if not steps:
        return "no steps recorded"
    irreversible = sum(1 for s in steps if not s.get("reversible"))
    first = str(steps[0].get("text") or "").strip().rstrip(".")
    parts = [f"{len(steps)} step" + ("s" if len(steps) != 1 else "")]
    if irreversible:
        parts.append(f"{irreversible} irreversible")
    return ", ".join(parts) + (f" - {first}" if first else "")


def ask_url(public_url: str, ask_id: int | str) -> str:
    return f"{str(public_url).rstrip('/')}/asks/{ask_id}"


def ask_text(req: dict, ask_id: int | str, *, public_url: str, mode: str | None = None) -> str:
    """The message for an open gate. This is the whole feature: a person learns an ask is waiting."""
    gate = str(req.get("gate") or "?")
    what, caveat = GATES.get(gate, ("approve this step", ""))
    exp_name = req.get("experiment_name") or req.get("experiment_id")
    lines = [
        f"*{gate}: approval needed* [{_mode_tag(mode or req.get('mode'))}] - {what} ({caveat})",
        str(req.get("headline") or "").strip(),
    ]
    facts = []
    if exp_name:
        facts.append(f"experiment {exp_name}")
    if req.get("verdict"):
        facts.append(f"verdict {req['verdict']}")
    if req.get("feature_name"):
        facts.append(f"flag {req['feature_name']}")
    if req.get("priority"):
        facts.append(str(req["priority"]).lower() + " priority")
    if facts:
        lines.append(" | ".join(facts))
    lines.append("Plan: " + plan_summary(req))
    if req.get("ttl_minutes"):
        lines.append(f"Expires in {int(req['ttl_minutes'])} min; nothing is changed until you answer.")
    lines.append(ask_url(public_url, ask_id))
    lines.append(FOOTER)
    return "\n".join(x for x in lines if x)


def reminder_text(req: dict, ask_id: int | str, *, public_url: str, waiting_minutes: float) -> str:
    """Sent once if a gate is still open after the configured wait. Nothing is ever auto-approved,
    so an unanswered ask simply sits there - and that is exactly what a person needs telling."""
    hours = waiting_minutes / 60.0
    waited = f"{hours:.1f} h" if hours >= 1 else f"{int(waiting_minutes)} min"
    return "\n".join([
        f"*{req.get('gate') or '?'} still waiting ({waited})* - {req.get('headline') or 'an approval is open'}",
        "Nothing has been changed, and nothing will be until a person answers.",
        ask_url(public_url, ask_id),
    ])


def withdrawn_text(req: dict, ask_id: int | str, reason: str) -> str:
    """Sent when an ask is withdrawn, as a reply under the message that announced it.

    Without this, a notice is a link to a page that no longer has a question on it, and the reader is
    left to guess whether they missed their chance or something went wrong. It carries no link, on
    purpose: there is nothing to go and do.
    """
    return "\n".join([
        f"*{req.get('gate') or '?'} withdrawn* - {req.get('headline') or 'the approval is no longer open'}",
        f"Reason: {str(reason).strip()}" if reason else "",
        "Nothing was changed. If this still needs doing, it will be asked again.",
    ]).replace("\n\n", "\n")


def alert_text(title: str, body: str = "", *, proposal_id: str | None = None, public_url: str = "") -> str:
    """A graph alert, a runner error or a kill-switch change. No link unless there is one worth giving."""
    lines = [f"*{str(title).strip()}*"]
    if body:
        lines.append(str(body).strip()[:600])
    if proposal_id:
        lines.append(f"proposal {proposal_id}")
    if public_url:
        lines.append(str(public_url).rstrip("/") + "/")
    return "\n".join(lines)


# --------------------------------------------------------------------------- sinks
@dataclass
class RecordingSink:
    """The fake. Tests and `guardian demo` use it, and the demo already unsets real credentials, so a
    scenario cannot post to a real channel even by mistake."""
    posts: list[dict] = field(default_factory=list)
    fail_times: int = 0                              # fail this many sends, then succeed (retry tests)
    error: SendError | None = None

    def send(self, text: str, *, thread_ts: str | None = None) -> Sent:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error or SendError("recording sink: asked to fail")
        self.posts.append({"text": text, "thread_ts": thread_ts})
        return Sent(ts=f"171000000.{len(self.posts):06d}")


class SlackSink:
    """`chat.postMessage`, with the two things that bite everyone who writes this once.

    1. **Slack answers 200 with `ok: false`.** A transport-level success is not proof the message was
       delivered - the same rule as every other adapter here (architecture rule 7). The body decides.
    2. **A 429 means wait exactly as long as it says.** `Retry-After` goes straight into the backoff,
       because guessing shorter is how an app gets rate limited harder.
    """

    def __init__(self, token: str, channel: str, *, url: str = POST_URL, timeout: float = TIMEOUT, opener=None):
        if not token or not channel:
            raise ValueError("SlackSink needs a bot token and a channel id")
        self._token, self._channel, self._url, self._timeout = token, channel, url, timeout
        self._opener = opener or urllib.request.urlopen

    def send(self, text: str, *, thread_ts: str | None = None) -> Sent:
        body: dict[str, Any] = {"channel": self._channel, "text": text}
        if thread_ts:
            body["thread_ts"] = thread_ts
        req = urllib.request.Request(
            self._url, data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json; charset=utf-8",
                     "User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with self._opener(req, timeout=self._timeout) as r:
                payload = json.loads(r.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as e:
            retry = e.headers.get("Retry-After") if getattr(e, "headers", None) else None
            if e.code == 429:
                raise SendError("rate limited by Slack", retry_after=_seconds(retry, 60.0)) from None
            if e.code in (401, 403, 404):
                raise PermanentError(f"Slack refused the request: HTTP {e.code}") from None
            raise SendError(f"Slack HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise SendError(f"could not reach slack.com: {e.reason}") from None
        except (ValueError, OSError) as e:
            raise SendError(f"{type(e).__name__}: {e}") from None
        if not payload.get("ok"):                     # the body, not the status code, is the truth
            err = str(payload.get("error") or "unknown_error")
            if err == "ratelimited":
                raise SendError("rate limited by Slack", retry_after=60.0)
            if err in PERMANENT:
                raise PermanentError(f"Slack refused the message: {err}")
            raise SendError(f"Slack error: {err}")
        return Sent(ts=payload.get("ts"))


def _seconds(value: Any, fallback: float) -> float:
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return fallback
