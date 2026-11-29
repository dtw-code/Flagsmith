"""`guardian refresh`: ask Flagsmith to recompute an experiment's results from the warehouse (plan I8).

Why this exists. Results only carry an `as_of` from the last recompute, so an experiment whose events are arriving can
still read `stale_results` for hours and every verdict on it is DATA_UNTRUSTED - which, with
`revalidate_before_apply`, voids any rollout or rollback before it writes. The instance has verified routes for the
recompute (`results/refresh/`, `exposures/refresh/`, both answered 202 live), so the fix is to ask for it rather than
to weaken `max_results_age_minutes` (`D-I5-04`, `D-I8-09`).

This is not a write in the sense of rule 2: it changes nothing that any identity is served and no experiment or flag
configuration, so it needs no approval token and is allowed in `dry_run` too. It is still audited, environment-guarded
and stopped by the kill switch, and the body sent is always `{}` - never a populated `Experiment`, which the route
would accept and which could overwrite the experiment's own configuration.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .adapters.live import request_json
from .gateway import mgmt_api
from .setup.config import PRODUCTION_ENV_ID
from .store import audit, db

KINDS = ("results_refresh", "exposures_refresh")
ACCEPTED = (200, 202, 204)
# The route is rate limited per experiment, ~120 s, and says how long is left (the first 429 this project has ever
# seen live, I8). It means a recompute is already under way, which is what the caller wanted, so it is not a failure.
COOLDOWN = 429


class RefreshRefused(Exception):
    pass


@dataclass
class RefreshReport:
    asked: list[tuple[int, str, int]] = field(default_factory=list)      # (experiment_id, kind, status)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def render(self) -> str:
        lines = [f"experiment {e}: {k.split('_')[0]} -> {s}" for e, k, s in self.asked]
        lines += [f"  note: {n}" for n in self.notes]
        lines += [f"  PROBLEM: {p}" for p in self.problems]
        if self.ok and self.asked:
            lines.append("recompute requested; results refresh within seconds. Nothing served has changed.")
        return "\n".join(lines) or "nothing to refresh"


def request_recompute(*, api_base: str, api_key: str, environment_key: str, environment_id: int,
                      experiment_ids: list[int], allowed_environments: tuple[int, ...], conn=None,
                      kill_switch=None, http: Callable[..., tuple[int, str]] | None = None) -> RefreshReport:
    if not api_base:
        raise RefreshRefused("no Management API base URL is configured: run `guardian setup --only flagsmith`")
    if int(environment_id) == PRODUCTION_ENV_ID or int(environment_id) not in allowed_environments:
        raise RefreshRefused(f"environment {environment_id} is not in allowed_environments {list(allowed_environments)}")
    if kill_switch is not None and kill_switch.exists():
        raise RefreshRefused(f"{kill_switch} exists")
    call = http or request_json
    rep = RefreshReport()
    for eid in experiment_ids:
        for kind in KINDS:
            method, path = mgmt_api.build(kind, environment_api_key=environment_key, experiment_id=eid)
            status, text = call(method, api_base.rstrip("/") + path,
                                headers={"Authorization": f"Api-Key {api_key}"}, body={})
            rep.asked.append((eid, kind, status))
            if status == COOLDOWN:
                rep.notes.append(f"experiment {eid}: a recompute was already requested recently - {_detail(text)}")
            elif status not in ACCEPTED:
                rep.problems.append(f"experiment {eid} {kind} answered {status}: {text[:200]}")
            good = status in ACCEPTED or status == COOLDOWN
            if conn is not None:
                audit.append(conn, "RESULTS_REFRESH_REQUESTED", "system",
                             payload={"experiment_id": eid, "kind": kind, "status": status,
                                      "environment_id": int(environment_id)})
                db.log_action(conn, proposal_id=None, step_no=None, actor="system", tool=f"mgmt:{kind}", target=str(eid),
                              args_redacted={"experiment_id": eid, "environment_id": int(environment_id)},
                              idempotency_key=f"refresh:{eid}:{kind}:{db.now_iso()}",
                              status="SUCCEEDED" if good else "FAILED", dry_run=False,
                              error=None if good else text[:200])
    return rep


def recompute_port(*, api_base: str, api_key: str, policy, source, conn=None, kill_switch=None):
    """A `recompute(environment_id, experiment_ids)` the monitor loop can call before it reads.

    `guardian refresh` was a command a person typed, which is fine for a spike and useless for a
    service: results only carry an `as_of` from the last recompute, so on a real environment every
    experiment reads `stale_results`, every verdict is DATA_UNTRUSTED, and `guardian run --live`
    monitors for ever without ever raising the alert the whole chain starts with. The runner asks for
    the recompute itself now, and this is the one place that knows how.

    It resolves the environment key from the source (never from state), and everything the hand-typed
    command enforces still applies: the environment allow-list, production refusal, the kill switch,
    the audit row, and `{}` as the body so an experiment's own configuration can never be overwritten.
    """
    def recompute(environment_id: int, experiment_ids: list[int]) -> RefreshReport:
        env = next((e for e in source.environments() if e.id == int(environment_id)), None)
        if env is None or not env.api_key:
            raise RefreshRefused(f"no environment key is known for environment {environment_id}")
        return request_recompute(api_base=api_base, api_key=api_key, environment_key=env.api_key,
                                 environment_id=int(environment_id),
                                 experiment_ids=[int(i) for i in experiment_ids],
                                 allowed_environments=tuple(policy.allowed_environments),
                                 conn=conn, kill_switch=kill_switch)
    return recompute


def _detail(text: str) -> str:
    """The route's own wording, which carries the seconds remaining."""
    import json as _json
    try:
        return str(_json.loads(text).get("detail") or text)[:160]
    except ValueError:
        return text[:160]
