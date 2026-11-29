"""`McpResultsSource`: the live read path (plan I3, finishing Mini-Graph 1's B3).

Implements the same seam as `FixtureResultsSource` - `call(tool, args) -> ToolResult` - so the
graphs cannot tell the two apart and the gateway keeps doing the allow-listing. The walk is the
one B0 established:

    project_id -> list_project_environments -> each environment's CLIENT-side api_key
               -> list_experiments(environment_api_key=...)
               -> get_experiment / get_experiment_exposures / get_experiment_results

**One failing call never stops the other experiments** (plan I3). A failure is recorded as a
`RunError` against that experiment id and the walk continues; the caller decides what to do with
a partially filled result, exactly as the monitor already does for fixtures.

Reads are cached for `CACHE_SECONDS` (Mini-Graph 1's behaviour), so a monitor cycle that evaluates
one experiment several times does not re-fetch its results.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import mapping
from ..models import RunError
from .base import ToolResult, err

# Mini-Graph 1's results cache: the same (tool, args) within this window reuses the response.
CACHE_SECONDS = 300.0
CACHED_TOOLS = {"get_experiment_exposures", "get_experiment_results"}

# The five read tools this source may use; the gateway's allow-list is the real gate (D-M1-05).
DISCOVERY_TOOLS = ("list_organizations", "list_projects_in_organization", "list_project_environments")
EXPERIMENT_TOOLS = ("list_experiments", "get_experiment", "get_experiment_exposures", "get_experiment_results")


@dataclass
class Environment:
    id: int | None
    name: str
    api_key: str | None = None

    @property
    def usable(self) -> bool:
        return bool(self.api_key)


@dataclass
class McpResultsSource:
    """A read-only view of one Flagsmith project through the MCP server."""

    transport: Any                                   # gateway.mcp_client.McpTransport or FixtureTransport
    project_id: int | None = None
    clock: Callable[[], float] = time.monotonic
    errors: list[RunError] = field(default_factory=list)
    _cache: dict[tuple, tuple[float, ToolResult]] = field(default_factory=dict)
    _environments: list[Environment] | None = None
    fixed_now: str | None = None                     # replay only: pin "now" next to the recorded results

    def now(self) -> str:
        from datetime import datetime, timezone
        return self.fixed_now or datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------ the seam
    def call(self, tool: str, args: dict | None = None) -> ToolResult:
        """What the gateway routes to. Caching and error mapping happen here, nothing else."""
        args = args or {}
        key = (tool, tuple(sorted((k, str(v)) for k, v in args.items())))
        if tool in CACHED_TOOLS and key in self._cache:
            at, cached = self._cache[key]
            if self.clock() - at < CACHE_SECONDS:
                return cached
        try:
            res = self.transport.call(tool, args)
        except Exception as e:                       # noqa: BLE001 - a transport failure is a failed read
            # Keep why, not just which class: the transport already scrubs its own text, and a bare
            # class name leaves "transport error: MCPError" as the only thing anyone ever sees.
            return err(502, "transport error", f"{type(e).__name__}: {e}".strip()[:300])
        if res.ok and tool in CACHED_TOOLS:
            self._cache[key] = (self.clock(), res)
        return res

    # also expose the fixture source's attribute, so `app.py` can treat the two alike
    @property
    def env_keys(self) -> list[str]:
        """Every environment client key seen, so the redactor can scrub them from logs."""
        return [e.api_key for e in (self._environments or []) if e.api_key]

    # ------------------------------------------------------------------ discovery
    def environments(self, project_id: int | None = None, *, refresh: bool = False) -> list[Environment]:
        """project -> environments, each with its client key (B0 Q1). Cached for the run."""
        if self._environments is not None and not refresh:
            return self._environments
        pid = project_id if project_id is not None else self.project_id
        if pid is None:
            self._note("environments", "no project id configured", None)
            self._environments = []
            return self._environments
        res = self.call("list_project_environments", {"id": pid})
        if not res.ok:
            self._note("environments", res.text or "list_project_environments failed", res.code)
            self._environments = []
            return self._environments
        out: list[Environment] = []
        for row in mapping.environment_rows(res.data):
            out.append(Environment(id=row.get("id"), name=str(row.get("name", "")),
                                   api_key=mapping.environment_api_key(row)))
        for e in out:
            if not e.usable:
                self._note("environments", f"environment {e.name} has no client api_key", None)
        self._environments = out
        return out

    def discover_experiments(self, project_id: int | None = None, *,
                             environment_id: int | None = None,
                             statuses: tuple[str, ...] | None = None) -> list[Any]:
        """Every experiment in the project, or in one environment.

        The status filter is applied **client side**: the docs say the server wants UPPERCASE while
        the payloads are lowercase, and which the filter accepts is UNVERIFIED (B0 Q2).
        A failure in one environment does not hide the others.
        """
        found: list[Any] = []
        for e in self.environments(project_id):
            if environment_id is not None and e.id != environment_id:
                continue
            if not e.usable:
                continue
            res = self.call("list_experiments", {"environment_api_key": e.api_key})
            if not res.ok:
                self._note(f"list_experiments[{e.name}]", res.text or "failed", res.code)
                continue
            for row in mapping.experiment_rows(res.data):
                summary = mapping.to_experiment_summary(row, environment_id=e.id, environment_name=e.name)
                if statuses and summary.status and summary.status.lower() not in {s.lower() for s in statuses}:
                    continue
                found.append(summary)
        return found

    # ------------------------------------------------------------------ one experiment
    def fetch_evidence(self, summary: Any, *, now: str) -> dict:
        """The three raw payloads for one experiment, as the evidence dict the store keeps.

        Missing pieces come back as `None`, which `mapping.to_snapshot` records as "not computed
        yet" - the same envelope `get_experiment_results` returns for an experiment that has not
        run (B0 Q6). A failed call is noted and the key is left None; it is never fabricated.
        """
        env = self._environment_for(summary)
        args = {"environment_api_key": env, "experiment_id": summary.experiment_id} if env else None
        evidence: dict[str, Any] = {"experiment": summary.raw or None, "results": None,
                                    "exposures": None, "now": now}
        if args is None:
            self._note("fetch_evidence", "no environment client key for this experiment",
                       None, summary.experiment_id)
            return evidence
        for tool, slot in (("get_experiment", "experiment"),
                           ("get_experiment_exposures", "exposures"),
                           ("get_experiment_results", "results")):
            res = self.call(tool, args)
            if res.ok:
                evidence[slot] = res.data
            else:
                self._note(tool, res.text or "failed", res.code, summary.experiment_id)
        return evidence

    def snapshot(self, summary: Any, *, now: str):
        """Evidence plus the normalised reading of it, for `guardian report`."""
        evidence = self.fetch_evidence(summary, now=now)
        exp_raw = evidence.get("experiment") or summary.raw
        enriched = mapping.to_experiment_summary(
            exp_raw, environment_id=summary.environment_id,
            environment_name=summary.environment_name) if exp_raw else summary
        return mapping.to_snapshot(enriched, exp_raw, evidence.get("exposures"),
                                   evidence.get("results"), fetched_at=now), evidence

    # ------------------------------------------------------------------ helpers
    def _environment_for(self, summary: Any) -> str | None:
        for e in self.environments():
            if e.id == summary.environment_id:
                return e.api_key
        return next((e.api_key for e in self.environments() if e.usable), None)

    def _note(self, where: str, message: str, code: str | None, experiment_id: int | None = None) -> None:
        self.errors.append(RunError(where=where, message=message, code=code, experiment_id=experiment_id))

    def drift_shapes(self) -> dict[str, Any]:
        """Key sets of the live responses, for the contract check against `fixtures/real/`."""
        from .. import shapes
        out: dict[str, Any] = {}
        for tool, args in (("list_organizations", {}),
                           ("list_project_environments", {"id": self.project_id})):
            res = self.call(tool, args)
            if res.ok:
                out[tool] = shapes.shape(res.data)
        return out
