"""What the runtime hands the runner: a sink, the kinds that are on, and where to point a person.

Kept apart from `outbox.py` and `slack.py` so neither of those reads config or touches a secret
store. This is the only file in the package that knows `guardian.yaml` exists.

**A missing or broken notifier is never an error.** Slack is a convenience bolted to the side of a
system whose whole point is that it stops and waits for a person. If the token is absent, the config
is half filled in or the channel is empty, `build` returns a `Notices` that queues nothing and says
why - and `guardian run` starts exactly as it did before. The one thing it must not do is look
configured and silently drop messages, which is why `reason` is carried all the way to the home page.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .outbox import KINDS
from .slack import SlackSink

SECRET = "SLACK_BOT_TOKEN"
PURPOSE = "post approval notices to Slack"


@dataclass
class Notices:
    """`kinds` empty means the outbox drops everything at enqueue, so a disabled notifier leaves no rows."""
    sink: Any = None
    kinds: tuple[str, ...] = ()
    public_url: str = ""
    remind_after_minutes: int = 240
    state: str = "off"                      # off | ready | incomplete | broken  (shown on the home page)
    reason: str = "not configured"

    @property
    def on(self) -> bool:
        return self.sink is not None and bool(self.kinds)


def build(cfg: Any, broker: Any = None) -> Notices:
    """Never raises. A notifier that cannot work is reported, not thrown."""
    slack = getattr(cfg, "slack", None)
    public_url = str(getattr(cfg, "public_url", "") or "")
    base = {"public_url": public_url,
            "remind_after_minutes": int(getattr(slack, "remind_after_minutes", 240) or 240)}
    if slack is None or not getattr(slack, "enabled", False):
        return Notices(**base, state="off", reason="slack.enabled is false in guardian.yaml")
    if not slack.channel:
        return Notices(**base, state="incomplete", reason="slack.channel is empty")
    kinds = tuple(k for k in slack.notify if k in KINDS)
    if not kinds:
        return Notices(**base, state="incomplete", reason="slack.notify lists no notice kinds")
    token = ""
    if broker is not None:
        try:
            token = broker.optional(SECRET, PURPOSE) or ""
        except Exception as e:  # noqa: BLE001  (a secret store that cannot be read must not stop the runner)
            return Notices(**base, state="broken", reason=f"could not read {SECRET}: {type(e).__name__}")
    if not token:
        return Notices(**base, state="incomplete", reason=f"{SECRET} is not set")
    try:
        sink = SlackSink(token, slack.channel)
    except ValueError as e:
        return Notices(**base, state="broken", reason=str(e))
    return Notices(sink=sink, kinds=kinds, **base, state="ready",
                   reason="posting " + ", ".join(kinds) + f" to {slack.channel}")
