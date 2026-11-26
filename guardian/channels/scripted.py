"""Scripted channel: answers approval requests from a prepared list. Same ApprovalDecision JSON a person produces,
so tokens are minted the normal way: there is no bypass (slice section 5.2)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .base import Abort, Message


@dataclass
class ScriptedChannel:
    """`decisions` are dicts or callables(request)->dict. Missing plan_hash/evidence_hash/proposal_id/gate are filled
    from the request, as a person's screen would; everything else is exactly what the script says."""
    decisions: list = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)

    def notify(self, message: Message) -> None:
        self.messages.append(message)

    def alerts(self) -> list[Message]:
        return [m for m in self.messages if m.level == "alert"]

    def ask(self, request: dict) -> dict:
        self.requests.append(request)
        if not self.decisions:
            raise Abort("scripted channel has no more decisions")
        d = self.decisions.pop(0)
        d = dict(d(request) if callable(d) else d)
        d.setdefault("proposal_id", request["proposal_id"])
        d.setdefault("gate", request["gate"])
        d.setdefault("evidence_hash", request["evidence_hash"])
        d.setdefault("actor", "human:scripted")
        if "plan_hash" not in d:
            key = d.get("chosen_variation") or (request["candidates"][0] if len(request["candidates"]) == 1 else None)
            d["plan_hash"] = request["plan_hashes"].get(key) if key else None
        return d
