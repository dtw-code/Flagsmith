"""The credential broker (plan section 7.2).

`broker.require(name, purpose)` hands a secret **to an adapter**, never to a graph, and only when
the adapter is built - so graph state, checkpoints and the database never hold one.

Three behaviours matter, and each has a test:

* **Interactive and missing** -> prompt through the channel with hidden input, validate with the
  same validator the wizard used, offer to save.
* **Non-interactive and missing** -> **fail closed**. Raise `MissingSecret`, write an audit event,
  notify "run `guardian setup --only <group>`", and skip only the affected work. The monitor keeps
  watching the other experiments.
* **Every secret handed out is registered with the redactor by VALUE**, so log lines, exceptions,
  action-log arguments and LLM prompts are scrubbed by value and not merely by key name.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable

from .store import SECRET_GROUP, SecretStore, tail


class MissingSecret(Exception):
    """Raised instead of guessing, continuing without, or prompting where nobody can answer."""

    def __init__(self, name: str, purpose: str = ""):
        self.name, self.purpose = name, purpose
        self.group = SECRET_GROUP.get(name, "flagsmith")
        super().__init__(
            f"{name} is not available ({purpose or 'needed by an adapter'}). "
            f"Run `guardian setup --only {self.group}` in your terminal."
        )

    @property
    def remedy(self) -> str:
        return f"guardian setup --only {self.group}"


@dataclass
class Broker:
    store: SecretStore
    redactor: object | None = None               # guardian.gateway.redact.Redactor
    channel: object | None = None                # guardian.channels.* (for prompts and notify)
    conn: object | None = None                   # sqlite connection, for the audit skip event
    interactive: bool = False
    validators: dict[str, Callable[[str], tuple[bool, str]]] = field(default_factory=dict)
    _handed_out: set[str] = field(default_factory=set)
    _skipped: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------ main entry
    def require(self, name: str, purpose: str = "") -> str:
        """Return the secret, or raise `MissingSecret`. Never returns an empty string."""
        value = self.store.get(name)
        if not value and self.interactive and self.channel is not None:
            value = self._prompt(name, purpose)
        if not value:
            self._fail_closed(name, purpose)
            raise MissingSecret(name, purpose)
        self._register(name, value)
        return value

    def optional(self, name: str, purpose: str = "") -> str | None:
        """For a feature that degrades rather than fails (the narrator, say)."""
        value = self.store.get(name)
        if value:
            self._register(name, value)
        return value or None

    def has(self, name: str) -> bool:
        return bool(self.store.get(name))

    # ------------------------------------------------------------------ internals
    def _register(self, name: str, value: str) -> None:
        """Teach the redactor the VALUE. This is what makes the canary test pass."""
        self._handed_out.add(name)
        r = self.redactor
        if r is not None and hasattr(r, "add"):
            r.add(value)
            if name == "GITHUB_TOKEN":
                # a token also leaks in its base64 form, through git's credential helper (D-2B-48)
                try:
                    from ..adapters import git as gitmod
                    extra = [f for f in gitmod.secret_forms(value) if f]
                    if extra:
                        r.add(*extra)
                except Exception:
                    pass

    def _prompt(self, name: str, purpose: str) -> str | None:
        ask = getattr(self.channel, "ask_secret", None)
        if ask is None:
            return None
        group = SECRET_GROUP.get(name, "flagsmith")
        value = ask(f"{name} is needed ({purpose or 'an adapter needs it'}). "
                    f"Paste it here, or leave empty to skip and run `guardian setup --only {group}`:")
        value = (value or "").strip()
        if not value:
            return None
        validate = self.validators.get(name)
        if validate is not None:
            ok, detail = validate(value)
            self._notify(f"{name}: {detail}")
            if not ok:
                return None
        if getattr(self.channel, "confirm", None) and self.channel.confirm(f"Save {name} ({tail(value)})?"):
            where = self.store.set(name, value)
            self._notify(f"{name} saved to {where}")
        return value

    def _fail_closed(self, name: str, purpose: str) -> None:
        """Audit the skip, tell the person what to run, and let the caller skip only its own work."""
        group = SECRET_GROUP.get(name, "flagsmith")
        self._skipped[name] = purpose
        self._notify(f"skipped: {name} is not set. Run `guardian setup --only {group}`.", level="alert")
        if self.conn is None:
            return
        try:
            from ..store import audit
            audit.append(self.conn, "SECRET_MISSING", "system:broker",
                         payload={"secret": name, "purpose": purpose,
                                  "remedy": f"guardian setup --only {group}",
                                  "interactive": self.interactive})
        except Exception:
            pass          # a broken audit write must not turn a skip into a crash

    def _notify(self, body: str, *, level: str = "info") -> None:
        """Channels take a `Message`, not a string (channels/base.py)."""
        fn = getattr(self.channel, "notify", None)
        if fn is None:
            return
        try:
            from ..channels.base import Message
            fn(Message(level=level, title="credentials", body=body))
        except Exception:
            pass

    # ------------------------------------------------------------------ reporting
    @property
    def skipped(self) -> dict[str, str]:
        return dict(self._skipped)

    def handed_out(self) -> list[str]:
        """Names only."""
        return sorted(self._handed_out)


def is_interactive() -> bool:
    """A background `watch` or a scheduled run must take the fail-closed path (plan section 7.2)."""
    if os.environ.get("GUARDIAN_NON_INTERACTIVE") == "1":
        return False
    try:
        import sys
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False
