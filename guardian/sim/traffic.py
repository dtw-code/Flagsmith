"""`guardian sim`: synthetic traffic for a real experiment (plan section 12, milestone I4).

Its only purpose is to give a real experiment enough data for Flagsmith to compute inference, so
that **S3** can be settled with evidence. It is a test instrument, not part of the Guardian's
decision path, and it never touches the Guardian's database, graphs or approval machinery.

Four rules it is built around:

1. **The client-side key only.** Event ingestion is an SDK endpoint authenticated with
   `X-Environment-Key` (verified in the instance's own OpenAPI document). The master key is never
   loaded here, so the simulator cannot change a flag or an experiment even by accident
   (`D-I2-13`, `D-I4-01`).
2. **One stable identifier per simulated user**, used for *both* the flag evaluation and the metric
   event. That is what lets Flagsmith attribute a conversion to the arm it actually served.
3. **The arm is read, never assumed.** Each user's variation comes back from the flag evaluation.
   We do not decide who is in which arm - Flagsmith does, through the experiment's own
   segment override - and a simulator that guessed would silently fake the very attribution the
   experiment is testing.
4. **Dry run by default.** Nothing is sent without `send=True`; the plan is printed first.

The event name is the metric's `definition.event`, **not** its display name: metric 480 "Refunds
Requested" ingests `refund_requested` (`D-I4-02`).
"""
from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

EDGE_IDENTITIES = "https://edge.api.flagsmith.com/api/v1/identities/"
EVENTS_PATH = "/api/v1/events/"
USER_AGENT = "experiment-guardian-sim"          # generic: no user or project details

# Flagsmith computes nothing for an arm below this many conversions (D-2B-15), so a run that
# does not clear it in BOTH arms produces no inference and settles nothing.
CONVERSION_FLOOR = 5


class SimError(Exception):
    pass


@dataclass
class ArmTally:
    exposures: int = 0
    conversions: int = 0

    @property
    def rate(self) -> float:
        return self.conversions / self.exposures if self.exposures else 0.0


@dataclass
class SimResult:
    identifiers: list[str] = field(default_factory=list)
    arms: dict[str, ArmTally] = field(default_factory=dict)
    events_sent: int = 0
    errors: list[str] = field(default_factory=list)
    sent: bool = False

    def tally(self, arm: str) -> ArmTally:
        return self.arms.setdefault(arm, ArmTally())

    @property
    def below_floor(self) -> list[str]:
        """Arms that will produce no inference, which is the usual reason a run proves nothing."""
        return [a for a, t in self.arms.items() if t.conversions < CONVERSION_FLOOR]

    def summary(self) -> str:
        lines = [f"{'arm':<20} {'exposures':>9} {'conversions':>12} {'rate':>8}"]
        for arm in sorted(self.arms):
            t = self.arms[arm]
            lines.append(f"{arm:<20} {t.exposures:>9} {t.conversions:>12} {t.rate:>7.2%}")
        lines.append(f"{'':<20} {'':>9} events sent: {self.events_sent}"
                     + ("" if self.sent else "   (DRY RUN: nothing was sent)"))
        if self.below_floor:
            lines.append(f"WARNING: arm(s) {self.below_floor} are below the {CONVERSION_FLOOR}-conversion "
                         "floor, so Flagsmith will compute no inference for them (D-2B-15)")
        for e in self.errors[:5]:
            lines.append(f"error: {e}")
        return "\n".join(lines)


def _post_json(url: str, body: dict, headers: dict[str, str], timeout: float = 30.0) -> Any:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json",
                 "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {"status": r.status}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200] if hasattr(e, "read") else ""
        raise SimError(f"HTTP error {e.code}: {e.reason} - {detail}") from None
    except urllib.error.URLError as e:
        raise SimError(f"could not reach the events endpoint: {e.reason}") from None


def evaluate_identity(client_key: str, identifier: str, *, timeout: float = 30.0) -> dict:
    """Which variation does this identity get? This call is also what registers the exposure."""
    url = f"{EDGE_IDENTITIES}?identifier={urllib.parse.quote(identifier)}"
    req = urllib.request.Request(url, headers={"X-Environment-Key": client_key,
                                               "User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise SimError(f"HTTP error {e.code}: {e.reason}") from None
    except urllib.error.URLError as e:
        raise SimError(f"could not reach the identities endpoint: {e.reason}") from None


def arm_of(payload: dict, feature_name: str) -> str | None:
    """The variation served for `feature_name`, as Flagsmith reports it.

    A multivariate flag's served value is in `feature_state_value`; that string is the arm label.
    Returns None when the flag is absent, which is a real condition worth reporting rather than
    silently counting as control.
    """
    for flag in (payload or {}).get("flags") or []:
        if ((flag.get("feature") or {}).get("name")) == feature_name:
            value = flag.get("feature_state_value")
            return str(value) if value is not None else "control"
    return None


@dataclass
class TrafficSimulator:
    """Drives synthetic users through one experiment's feature."""

    client_key: str
    api_url: str = "https://api.flagsmith.com"
    run_tag: str = "guardian-sim"
    seed: int = 1
    timestamp_unit: str = "seconds"           # seconds | milliseconds (UNVERIFIED which the API wants)
    evaluate: Callable[[str, str], dict] | None = None
    post: Callable[[str, dict, dict], Any] | None = None

    def __post_init__(self) -> None:
        if not self.client_key:
            raise SimError("the client-side environment key is required")
        if self.client_key.startswith("ser."):
            # The simulator must not be handed a secret it does not need (D-I2-13).
            raise SimError("that is a SERVER-side key; the simulator takes the client-side "
                           "environment key only")
        self._rng = random.Random(self.seed)
        self._eval = self.evaluate or (lambda k, i: evaluate_identity(k, i))
        self._post = self.post or (lambda u, b, h: _post_json(u, b, h))

    def identifier(self, n: int) -> str:
        """Stable and obviously synthetic, so these identities are recognisable in Flagsmith."""
        return f"{self.run_tag}-{self.seed}-{n:05d}"

    def _timestamp(self) -> int:
        t = time.time()
        return int(t * 1000) if self.timestamp_unit == "milliseconds" else int(t)

    def run(self, *, feature_name: str, event_name: str, users: int,
            rates: dict[str, float], default_rate: float = 0.0, send: bool = False) -> SimResult:
        """Expose `users` identities and convert each one with its arm's configured rate.

        `rates` maps an arm label to its conversion probability; `default_rate` covers an arm the
        caller did not name, which happens whenever Flagsmith serves a variation we were not told
        about - reported rather than guessed.
        """
        res = SimResult(sent=send)
        if not send:
            # A dry run must touch NOTHING. Evaluating an identity is itself the exposure - that
            # call is what puts the identity into `new_identities` - so "evaluate but do not send
            # the conversion" would still change the experiment's data. Use `probe()` to look at
            # arm assignment, which says plainly that it exposes the identities it evaluates.
            res.errors.append("dry run: no call was made. Add --send to run it for real.")
            return res
        batch: list[dict] = []
        for i in range(users):
            ident = self.identifier(i)
            res.identifiers.append(ident)
            try:
                payload = self._eval(self.client_key, ident)
            except SimError as e:
                res.errors.append(f"{ident}: {e}")
                continue
            arm = arm_of(payload, feature_name)
            if arm is None:
                res.errors.append(f"{ident}: feature {feature_name!r} not served to this identity")
                continue
            tally = res.tally(arm)
            tally.exposures += 1
            rate = rates.get(arm, default_rate)
            if self._rng.random() < rate:
                tally.conversions += 1
                batch.append({"event": event_name, "timestamp": self._timestamp(),
                              "identifier": ident, "feature_name": feature_name})
        if batch and send:
            try:
                self._post(self.api_url.rstrip("/") + EVENTS_PATH, {"events": batch},
                           {"X-Environment-Key": self.client_key})
                res.events_sent = len(batch)
            except SimError as e:
                res.errors.append(f"event batch rejected: {e}")
        return res

    def probe(self, *, feature_name: str, users: int = 5) -> SimResult:
        """Evaluate a few identities to see which arm they get.

        **This is not read-only.** Each evaluation registers an exposure for that identity, so a
        probe of N users adds N exposures to the experiment. Kept separate from `run()` so that
        nothing about a dry run is quietly side-effecting.
        """
        res = SimResult(sent=True)
        for i in range(users):
            ident = self.identifier(i)
            res.identifiers.append(ident)
            try:
                arm = arm_of(self._eval(self.client_key, ident), feature_name)
            except SimError as e:
                res.errors.append(f"{ident}: {e}")
                continue
            if arm is None:
                res.errors.append(f"{ident}: feature {feature_name!r} not served")
                continue
            res.tally(arm).exposures += 1
        return res

    def plan(self, *, feature_name: str, event_name: str, users: int, rates: dict[str, float]) -> str:
        return "\n".join([
            f"feature        {feature_name}",
            f"metric event   {event_name}   (the metric's definition.event, not its display name)",
            f"users          {users}  identifiers {self.identifier(0)} .. {self.identifier(users - 1)}",
            f"rates          {rates}",
            f"auth           X-Environment-Key (client-side key only; no master key is loaded)",
            f"expected conversions per arm at those rates: "
            + ", ".join(f"{a}~{int(users * r / max(len(rates), 1))}" for a, r in rates.items()),
            f"the {CONVERSION_FLOOR}-conversion floor must be cleared in BOTH arms or Flagsmith "
            "computes no inference",
        ])


def list_metrics(api_url: str, client_key: str, master_key: str) -> list[dict]:
    """Every experiment metric for the environment, with the event name the SDK must send.

    `GET /api/v1/environments/{client_key}/experiment-metrics/` with the master key. The event name
    lives in `definition.event` and is NOT the metric's display name - metric 480 "Refunds
    Requested" ingests `refund_requested` (D-I4-02). Getting this wrong sends events that are
    silently attributed to nothing.
    """
    url = f"{api_url.rstrip('/')}/api/v1/environments/{client_key}/experiment-metrics/"
    req = urllib.request.Request(url, headers={"Authorization": f"Api-Key {master_key}",
                                               "Accept": "application/json",
                                               "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise SimError(f"HTTP error {e.code}: {e.reason}") from None
    except urllib.error.URLError as e:
        raise SimError(f"could not reach the Management API: {e.reason}") from None
    rows = doc.get("results") or doc.get("result") or (doc if isinstance(doc, list) else [])
    return [r for r in rows if isinstance(r, dict)]


def render_metrics(rows: list[dict]) -> str:
    out = [f"{'id':<5} {'direction':<10} {'event (send THIS)':<24} {'experiments':<28} name"]
    for m in rows:
        ev = str((m.get("definition") or {}).get("event"))
        used = ", ".join(f"{e.get('id')}" for e in (m.get("experiments") or [])) or "-"
        out.append(f"{m.get('id'):<5} {str(m.get('direction')):<10} {ev:<24} {used:<28} {m.get('name')}")
    out.append("")
    out.append("direction `down` is a DECREASE metric: those are the only ones that can settle S3,")
    out.append("because for an `increase` metric both win-probability semantics agree.")
    return chr(10).join(out)
