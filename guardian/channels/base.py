"""InteractionPort: the graphs send and receive channel-neutral JSON and never know which channel is in use."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Message:
    level: str                      # info | alert
    title: str
    body: str = ""
    proposal_id: str | None = None
    experiment_id: int | None = None


class Abort(Exception):
    """The person left the prompt (Ctrl-C, closed input). Nothing is decided; the proposal stays pending."""


class InteractionPort(Protocol):
    def notify(self, message: Message) -> None: ...
    def ask(self, request: dict) -> dict: ...      # ApprovalRequest JSON in, ApprovalDecision JSON out (channel neutral)


@dataclass
class RecordingChannel:
    """Collects messages; used by tests and by `guardian demo` scripts."""
    messages: list[Message] = field(default_factory=list)

    def notify(self, message: Message) -> None:
        self.messages.append(message)

    def alerts(self) -> list[Message]:
        return [m for m in self.messages if m.level == "alert"]
