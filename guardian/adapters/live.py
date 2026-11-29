"""Live write adapters (plan I8): the real Flagsmith calls, on the real experiment's own flag.

This is what replaces the SIMULATED end step. Three backends, each a thin, guarded shell around a route or tool that
was verified against the instance itself - nothing here is constructed from a guess:

* `MgmtBackend`      - the Management API routes in `gateway/mgmt_api.py` (B1). `experiment_complete` is the one
                       irreversible call in the system: it ends the experiment AND decides what the feature serves
                       (`D-2B-06`), which is why it is one step and why the person types `END <id>` for it.
* `McpWriteBackend`  - the allow-listed MCP write tools, for the v2 flag-version sequence (B1 S6). Unlike the sandbox
                       backend there is no id translation: a live plan already names the experiment's own real ids.
* `LiveProber`       - P9's identity probe against the client SDK endpoint. The value-to-variation map is read from the
                       experiment payload, never written down here.

Guards are defence in depth, not the primary gate: the gateway has already checked the approval token, the plan hash,
the environment allow-list and the kill switch before a backend is ever reached. These checks exist so that a bug in
that chain still cannot reach Production or an unmapped route.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .. import mapping
from ..gateway import mgmt_api
from ..setup.config import PRODUCTION_ENV_ID
from ..sources import ToolResult, err

EDGE_URL = "https://edge.api.flagsmith.com/api/v1/identities/"
TIMEOUT = 60.0
OK_STATUS = (200, 201, 202, 204)


class LiveWriteRefused(Exception):
    """A guard in this layer stopped the call. Nothing was sent."""


def _numbers(node: Any) -> set[int]:
    """Every integer value anywhere in the arguments, compared exactly.

    Deliberately NOT a substring scan of the JSON text: `prod_name_markers` contains "prod" and "live", which match
    innocent words like "product" and "deliver", and `str(119157) in blob` also matches the id 1191570. Production is
    refused here by exact id; refusing it by NAME is the gateway's and setup's job, where environment names are known
    rather than guessed from a payload (`D-I8-02`).
    """
    out: set[int] = set()
    if isinstance(node, bool):
        return out
    if isinstance(node, int):
        return {node}
    if isinstance(node, str) and node.isdigit():
        return {int(node)}
    if isinstance(node, dict):
        for v in node.values():
            out |= _numbers(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            out |= _numbers(v)
    return out


def _refuse_production(args: Any, allowed: tuple[int, ...], production: tuple[int, ...] = ()) -> None:
    """Fail closed on Production by exact id, whatever the gateway thought.

    `production` is `policy.production_environments`. The module constant on its own is one id from
    one Flagsmith account, so on any other project this tripwire was checking a number that does not
    exist there - inert exactly where it is meant to be the last line. The constant stays in the set,
    so an install that declares nothing is no worse off than before.
    """
    if not allowed:
        raise LiveWriteRefused("no allowed environments: live writes are refused")
    ids = {PRODUCTION_ENV_ID, *production}
    both = sorted(ids & set(allowed))
    if both:
        raise LiveWriteRefused(f"Production {both} is in allowed_environments: refusing to write")
    named = sorted(ids & _numbers(args))
    if named:
        raise LiveWriteRefused(f"the call names Production {named}")


def _refuse_other_environment(env_id: Any, allowed: tuple[int, ...]) -> None:
    if env_id is None:
        raise LiveWriteRefused("the call does not name an environment")
    if int(env_id) not in allowed:
        raise LiveWriteRefused(f"environment {env_id} is not in allowed_environments {list(allowed)}")


def request_json(method: str, url: str, *, headers: dict[str, str], body: Any = None,
                 timeout: float = TIMEOUT) -> tuple[int, str]:
    """One HTTP call. Returns (status, text); never raises for an HTTP status."""
    data = None
    head = dict(headers)
    if body is not None:
        data = json.dumps(body).encode()
        head["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, headers=head, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:1000]
    except urllib.error.URLError as e:
        return 0, f"{type(e).__name__}: {e}"


class MgmtBackend:
    """The `mgmt` write backend against the real Management API.

    The gateway injects `environment_api_key` at call time (plans carry environment ids only), so the key never sits
    in a plan, its hash or the database. `allowed_environments` is checked again here against the id the plan named.
    """

    def __init__(self, api_base: str, api_key: str, *, allowed_envs: tuple[int, ...],
                 production_envs: tuple[int, ...] = (),
                 http: Callable[..., tuple[int, str]] | None = None):
        if not api_base:
            raise LiveWriteRefused("no Management API base URL is configured: run `guardian setup --only flagsmith`")
        self.base = api_base.rstrip("/")
        self._key = api_key
        self.allowed = tuple(allowed_envs)
        self.production = tuple(production_envs)
        self._http = http or request_json
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, dict(args)))
        try:
            if tool not in mgmt_api.ALLOWED:
                raise LiveWriteRefused(f"{tool} is not a verified Management API route")
            _refuse_production(args, self.allowed, self.production)
            if tool in ("experiment_complete", "experiment_rollout"):
                _refuse_other_environment(args.get("environment_id"), self.allowed)
                key = args.get("environment_api_key")
                if not key:
                    raise LiveWriteRefused("the gateway did not inject an environment key")
                method, path = mgmt_api.build(tool, environment_api_key=key, experiment_id=args["experiment_id"])
            elif tool == "feature_delete":
                method, path = mgmt_api.build(tool, project_pk=args["project_pk"], id=args["id"])
            else:                                                   # a verified route with no caller here yet
                raise LiveWriteRefused(f"{tool} has no live caller: refusing rather than guessing its arguments")
        except (LiveWriteRefused, KeyError) as e:
            return err(400, "Refused", f"live: {e}")
        status, text = self._http(method, self.base + path, headers={"Authorization": f"Api-Key {self._key}"},
                                  body=args.get("body"))
        if status not in OK_STATUS:
            return err(status or 502, "Error", f"{tool} answered {status}: {text[:300]}")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            data = {}
        return ToolResult(True, data, text)


class McpWriteBackend:
    """The `mcp` write backend on the experiment's own flag: the allow-listed write tools, called as the plan says."""

    def __init__(self, client, *, allowed_envs: tuple[int, ...], production_envs: tuple[int, ...] = ()):
        self.client = client
        self.allowed = tuple(allowed_envs)
        self.production = tuple(production_envs)
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, dict(args)))
        try:
            _refuse_production(args, self.allowed, self.production)
            _refuse_other_environment(args.get("environment_pk"), self.allowed)
        except LiveWriteRefused as e:
            return err(400, "Refused", f"live: {e}")
        return self.client.call(tool, args)


class LiveProber:
    """P9: what does the real flag serve this identity right now?

    The map from a served `feature_state_value` to a variation key is built from the experiment's own feature payload
    (control is the feature's `initial_value`; each variation is its option's `string_value`), so a renamed variation
    cannot silently pass the probe.
    """

    def __init__(self, client_env_key: str, fetch_experiment: Callable[[dict], dict],
                 *, fetch: Callable[[str, str], dict] | None = None):
        if not client_env_key:
            raise LiveWriteRefused("FLAGSMITH_CLIENT_ENV_KEY is required for the identity probe (P9)")
        self.key = client_env_key
        self._experiment = fetch_experiment
        self._fetch = fetch or self._http
        self._values: dict[int, dict[str, str]] = {}

    @staticmethod
    def _http(key: str, identity: str) -> dict:
        url = f"{EDGE_URL}?identifier={urllib.parse.quote(identity)}"
        status, text = request_json("GET", url, headers={"X-Environment-Key": key}, timeout=20)
        if status not in OK_STATUS:
            raise LiveWriteRefused(f"identity probe answered {status}: {text[:200]}")
        return json.loads(text)

    def values_for(self, row: dict) -> dict[str, str]:
        """{variation key: the value Flagsmith serves for it}. `mapping` owns those raw names (X2)."""
        eid = int(row["experiment_id"])
        if eid not in self._values:
            self._values[eid] = mapping.variation_values(self._experiment(row))
        return self._values[eid]

    def serve(self, row: dict, identity: str) -> str:
        values = self.values_for(row)
        flags = self._fetch(self.key, identity).get("flags", [])
        flag = next((f for f in flags if f.get("feature", {}).get("id") == row["feature_id"]), None)
        if flag is None:
            return "?missing"
        value = flag.get("feature_state_value")
        for key, v in values.items():
            if v == value:
                return key
        return f"?{value}"
