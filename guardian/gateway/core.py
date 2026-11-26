"""Tool gateway: the only way the graphs touch Flagsmith, git or GitHub.

Reads go through a ResultsSource (fixtures or MCP). Writes need an approval token bound to the plan hash and
evidence hash, run only from the approved plan (I5), respect the allowed environments (I4), log STARTED before and
an outcome after (I8), are idempotent per proposal_id:step_no (I7), stop at the kill switch (I13) and default to
dry-run (I12). Secrets are redacted from everything logged (I11).
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .. import approvals
from . import mgmt_api as mgmt_routes, toolpolicy
from ..policy import Policy
from .redact import Redactor
from ..sources import RETRYABLE, ToolResult
from ..store import audit, db

MODES = ("dry_run", "live")
RETRY_BACKOFF_SECONDS = (1.0, 3.0)      # bounded: at most len() retries for rate limits and timeouts

# (backend, tool) -> (required gate, environment scoped). Anything not listed is refused.
WRITE_REGISTRY: dict[tuple[str, str], tuple[str, bool]] = {
    ("mcp", "update_environment_feature_state"): ("A1", True),
    ("mcp", "create_environment_feature_version"): ("A1", True),
    ("mcp", "update_environment_feature_version_state"): ("A1", True),
    ("mcp", "publish_environment_feature_version"): ("A1", True),
    ("mgmt", "experiment_complete"): ("A1", True),
    ("mgmt", "experiment_rollout"): ("A1", True),
    ("mgmt", "feature_delete"): ("A4", False),
    ("git", "worktree_add"): ("A2", False),
    ("git", "commit"): ("A2", False),                 # local only: nothing leaves the machine before A3
    ("git", "push"): ("A3", False),
    ("gh", "pr_create"): ("A3", False),
}
ENV_ID_FIELDS = ("environment_pk", "environment", "environment_id")
# Management routes whose URL carries the environment client key. Plans name the environment by id; the key is
# injected here at call time so no key ever sits in a plan, its hash, graph state or the database.
KEYED_ROUTES = ("experiment_complete", "experiment_rollout")
PLACEHOLDER = re.compile(r"^\$\{([A-Za-z0-9_.]+)\}$")


class GatewayError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message = code, message


class Refused(GatewayError):
    """A safety rule stopped the call. Nothing was sent."""


class NeedsReconcile(GatewayError):
    """A previous attempt of this step started and never recorded an outcome: read live state first (7.2)."""


@dataclass
class WriteResult:
    status: str                 # DRY_RUN | SUCCEEDED | SKIPPED
    data: Any = None
    result_ref: str | None = None
    actor: str | None = None


def _sha(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(approvals.canonical(obj).encode()).hexdigest()


class Gateway:
    def __init__(self, *, policy: Policy, conn, tools: dict[str, dict], results_source, backends: dict[str, Any] | None = None,
                 mode: str = "dry_run", hmac_secret: str | None = None, redactor: Redactor | None = None,
                 env_keys: dict[str, int] | None = None, kill_switch_path: str | Path | None = None,
                 now: Callable[[], datetime] | None = None, sleep: Callable[[float], None] = time.sleep):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        policy.validate_for_mode(mode)
        self.policy, self.conn, self.tools, self.source = policy, conn, tools, results_source
        self.backends = backends or {}
        self.mode = mode
        self.secret = hmac_secret
        self.redactor = redactor or Redactor()
        self.env_keys = env_keys if env_keys is not None else dict(getattr(results_source, "env_keys", {}))
        self.kill_switch = Path(kill_switch_path or policy.kill_switch_file)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep

    # ------------------------------------------------------------------------------------------ reads
    def read(self, tool: str, args: dict, *, run_id: str | None = None) -> Any:
        ok, why = toolpolicy.may_read(tool, self.tools.get(tool))
        if not ok:
            self._log_read(tool, args, "FAILED", f"REFUSED:{why}")
            raise Refused("TOOL_NOT_ALLOWED", f"{tool}: {why}")
        res = ToolResult(False, code="HTTP_ERROR")
        for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
            res = self.source.call(tool, args)
            if res.ok or res.code not in RETRYABLE or attempt == len(RETRY_BACKOFF_SECONDS):
                break
            self.sleep(RETRY_BACKOFF_SECONDS[attempt])
        if not res.ok:
            self._log_read(tool, args, "FAILED", res.text)
            raise GatewayError(res.code or "HTTP_ERROR", self.redactor.text(res.text))
        self._log_read(tool, args, "SUCCEEDED", None)
        return self._normalise(tool, res.data)

    def read_all(self, tool: str, args: dict) -> list[dict]:
        """Every page of a paginated list tool (count, next, previous, results)."""
        out, page = [], 1
        while True:
            data = self.read(tool, {**args, "page": page})
            out += data["results"]
            if not data.get("next"):
                return out
            page += 1

    @staticmethod
    def _normalise(tool: str, data: Any) -> Any:
        """B0 finding 2: statuses are lowercase in payloads; normalise on read so nothing depends on casing."""
        if isinstance(data, dict):
            if tool == "get_experiment" and "status" in data:
                data["status"] = str(data["status"]).lower()
            if tool == "list_experiments":
                for e in data.get("results", []):
                    e["status"] = str(e.get("status", "")).lower()
        return data

    def _log_read(self, tool: str, args: dict, status: str, error: str | None) -> None:
        db.log_action(self.conn, proposal_id=None, step_no=None, actor="system", tool=tool, target=None,
                      args_redacted=self.redactor.obj(args), idempotency_key=f"read:{time.monotonic_ns()}", status=status,
                      dry_run=False, error=self.redactor.text(error) if error else None)

    # ------------------------------------------------------------------------------------------ writes
    def _env_refs(self, args: Any) -> tuple[set[int], set[str]]:
        ids: set[int] = set()
        keys: set[str] = set()

        def walk(o: Any) -> None:
            if isinstance(o, dict):
                for k, v in o.items():
                    if k in ENV_ID_FIELDS and (isinstance(v, int) and not isinstance(v, bool) or (isinstance(v, str) and v.isdigit())):
                        ids.add(int(v))
                    elif k == "environment_api_key" and isinstance(v, str):
                        keys.add(v)
                    else:
                        walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(args)
        return ids, keys

    def _check_env(self, step: dict, args: Any, env_scoped: bool) -> None:
        ids, keys = self._env_refs(args)
        for k in keys:
            if k not in self.env_keys:
                raise Refused("ENV_UNKNOWN", "a step names an environment key the gateway does not know (fail closed)")
            ids.add(self.env_keys[k])
        if env_scoped and not ids:
            raise Refused("ENV_REQUIRED", f"step {step.get('n')} ({step.get('tool')}) does not name an environment")
        bad = sorted(i for i in ids if i not in self.policy.allowed_environments)
        if bad:
            raise Refused("ENV_NOT_ALLOWED", f"environment(s) {bad} are not in allowed_environments {list(self.policy.allowed_environments)}")

    def _check_no_secrets(self, node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k) == "environment_api_key":
                    raise Refused("PLAN_HAS_SECRET", "plans name environments by id; the gateway injects keys at call time")
                self._check_no_secrets(v)
        elif isinstance(node, list):
            for v in node:
                self._check_no_secrets(v)
        elif isinstance(node, str) and (node in self.env_keys or self.redactor.contains_secret(node)):
            raise Refused("PLAN_HAS_SECRET", "a plan contains a secret value")

    def _inject_key(self, step: dict, args: dict) -> dict:
        if step["backend"] != "mgmt" or step["tool"] not in KEYED_ROUTES:
            return args
        by_id = {v: k for k, v in self.env_keys.items()}
        env_id = args.get("environment_id")
        if env_id not in by_id:
            raise Refused("ENV_UNKNOWN", f"no environment key known for environment {env_id}")
        return {**args, "environment_api_key": by_id[env_id]}

    def _check_step(self, step: dict) -> tuple[str, bool]:
        reg = WRITE_REGISTRY.get((step.get("backend"), step.get("tool")))
        if reg is None:
            raise Refused("TOOL_NOT_ALLOWED", f"{step.get('backend')}:{step.get('tool')} is not an allowed write")
        if step["backend"] == "mcp":
            tool = self.tools.get(step["tool"])
            if tool is None or toolpolicy.is_read_only(tool) or step["tool"] not in toolpolicy.WRITE_ALLOWLIST:
                raise Refused("TOOL_NOT_ALLOWED", f"mcp:{step['tool']} is not an allow-listed write tool")
        elif step["backend"] == "mgmt" and step["tool"] not in mgmt_routes.ALLOWED:
            raise Refused("TOOL_NOT_ALLOWED", f"mgmt:{step['tool']} is not an allowed route")
        return reg

    @staticmethod
    def _resolve(args: Any, bindings: dict[str, Any]) -> Any:
        if isinstance(args, dict):
            return {k: Gateway._resolve(v, bindings) for k, v in args.items()}
        if isinstance(args, list):
            return [Gateway._resolve(v, bindings) for v in args]
        if isinstance(args, str):
            m = PLACEHOLDER.match(args)
            if m:
                if m.group(1) not in bindings:
                    raise Refused("BINDING_MISSING", f"placeholder ${{{m.group(1)}}} has no value")
                return bindings[m.group(1)]
        return args

    def _refuse(self, proposal_id: str, step_no: int, tool: str, code: str, message: str, actor: str) -> Refused:
        db.log_action(self.conn, proposal_id=proposal_id, step_no=step_no, actor=actor, tool=tool, target=None,
                      args_redacted=None, idempotency_key=f"{proposal_id}:{step_no}", status="FAILED",
                      dry_run=self.mode == "dry_run", error=f"REFUSED:{code}")
        audit.append(self.conn, "WRITE_REFUSED", actor, proposal_id=proposal_id,
                     payload={"step": step_no, "tool": tool, "code": code, "message": self.redactor.text(message)})
        return Refused(code, message)

    def write(self, *, plan: list[dict], step_no: int, token: str | None, proposal_id: str, evidence_hash: str | None = None,
              run_id: str | None = None, bindings: dict[str, Any] | None = None, resume: bool = False) -> WriteResult:
        """Execute step `step_no` of an approved plan. The tool and arguments come from the plan, never from the caller."""
        step = next((s for s in plan if s.get("n") == step_no), None)
        actor = "unknown"
        tool_name = f"{step.get('backend')}:{step.get('tool')}" if step else "?"
        try:
            if step is None:
                raise Refused("PLAN_STEP_MISSING", f"plan has no step {step_no}")
            gate, env_scoped = self._check_step(step)
            self._check_no_secrets(plan)
            for other in plan:                              # fail closed if ANY step of the plan names a forbidden environment
                _, scoped = self._check_step(other)
                self._check_env(other, other.get("args"), scoped)
            args = self._resolve(step.get("args", {}), bindings or {})
            self._check_env(step, args, env_scoped)
            args = self._inject_key(step, args)
            if self.kill_switch.exists():
                raise Refused("KILL_SWITCH", f"{self.kill_switch} exists")
            if self.mode == "live" and step["backend"] not in self.backends:
                raise Refused("NO_BACKEND", f"no backend registered for {step['backend']}")
        except Refused as e:
            raise self._refuse(proposal_id, step_no, tool_name, e.code, e.message, actor) from e

        key = f"{proposal_id}:{step_no}"
        state = db.idempotency_state(self.conn, key)
        if state["succeeded"]:                                   # already done (crash after the write): never repeat it
            db.log_action(self.conn, proposal_id=proposal_id, step_no=step_no, actor="system", tool=tool_name, target=None,
                          args_redacted=None, idempotency_key=key, status="SKIPPED", dry_run=self.mode == "dry_run",
                          result_ref=state["result_ref"])
            return WriteResult("SKIPPED", None, state["result_ref"])
        if state["unresolved"] and not resume:
            raise NeedsReconcile("NEEDS_RECONCILE", f"{key} started earlier without an outcome")

        try:
            claims = approvals.verify(self.secret or "", token, proposal_id=proposal_id, gate=gate,
                                      plan_hash=approvals.plan_hash(plan), step_no=step_no,
                                      evidence_hash=evidence_hash, now=self.now())
        except approvals.ApprovalError as e:
            raise self._refuse(proposal_id, step_no, tool_name, e.code.upper(), e.message, actor) from e
        actor = claims.actor
        dry = self.mode == "dry_run"
        red_args = self.redactor.obj(args)
        try:
            with db.txn(self.conn):
                if not (resume and state["unresolved"]):
                    approvals.consume(self.conn, claims, step_no, used_at=db.now_iso())
                db.log_action(self.conn, proposal_id=proposal_id, step_no=step_no, actor=actor, tool=tool_name,
                              target=None, args_redacted=red_args, idempotency_key=key,
                              status="PLANNED" if dry else "STARTED", dry_run=dry)
        except approvals.ApprovalError as e:
            raise self._refuse(proposal_id, step_no, tool_name, e.code.upper(), e.message, actor) from e
        if dry:
            return WriteResult("DRY_RUN", {"would_call": tool_name, "args": red_args}, None, actor)

        started = time.monotonic()
        try:
            res: ToolResult = self.backends[step["backend"]].call(step["tool"], args)
        except Exception as e:  # noqa: BLE001 - recorded, then surfaced as a gateway error
            self._outcome(key, proposal_id, step_no, actor, tool_name, red_args, "FAILED", started,
                          error=f"{type(e).__name__}: {self.redactor.text(str(e))}")
            raise GatewayError("BACKEND_ERROR", self.redactor.text(str(e))) from e
        if not res.ok:
            self._outcome(key, proposal_id, step_no, actor, tool_name, red_args, "FAILED", started, error=self.redactor.text(res.text))
            raise GatewayError(res.code or "HTTP_ERROR", self.redactor.text(res.text))
        ref = _sha(self.redactor.obj(res.data))
        self._outcome(key, proposal_id, step_no, actor, tool_name, red_args, "SUCCEEDED", started, result_ref=ref)
        return WriteResult("SUCCEEDED", res.data, ref, actor)

    def reconcile(self, *, proposal_id: str, step_no: int, tool_name: str, note: str) -> None:
        """A step started and never recorded an outcome; live state shows its effect is present. Record that as the outcome
        (no second call is made). The caller read the live state (7.2); the note says what it saw."""
        db.log_action(self.conn, proposal_id=proposal_id, step_no=step_no, actor="system", tool=tool_name, target=None,
                      args_redacted=None, idempotency_key=f"{proposal_id}:{step_no}", status="SUCCEEDED", dry_run=False,
                      result_ref=f"reconciled:{note}")
        audit.append(self.conn, "STEP_RECONCILED", "system", proposal_id=proposal_id, payload={"step": step_no, "tool": tool_name, "note": note})

    def _outcome(self, key, proposal_id, step_no, actor, tool, red_args, status, started, *, result_ref=None, error=None) -> None:
        db.log_action(self.conn, proposal_id=proposal_id, step_no=step_no, actor=actor, tool=tool, target=None,
                      args_redacted=red_args, idempotency_key=key, status=status, dry_run=False, result_ref=result_ref,
                      error=error, duration_ms=int((time.monotonic() - started) * 1000))
