"""Sandbox adapters (slice section 2, `sandbox` mode): real Flagsmith calls on THROWAWAY flags `guardian_demo_*`
in the Development environment (119158) only.

The dummy experiments do not exist in Flagsmith, so the experiment itself stays simulated (the fake store). What is
real is the flag: after the simulated end, the plan serves the target to everyone through a new flag version
(create draft, update state, publish: the v2 sequence verified in B1 S6). The plan keeps the dummy ids the monitor
saw; this layer translates them to the real flag and option ids on the way out and back on the way in, so a plan, its
hash and the approval do not change between fake and sandbox.

Safety on top of the gateway (defence in depth): every call must name environment 119158 and a mapped throwaway
feature; anything that mentions Production is refused here too.
"""
from __future__ import annotations

import copy
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..sources import ToolResult, err

MAP_FILE = ".guardian/sandbox_map.json"
# Single source of truth (I2): these were literals here and in chaos.py/scenarios.py.
# The `demo` profile keeps Phase 2b's exact values, so the regression lock is unchanged.
from ..setup.config import DEMO_FLAG_PREFIX as PREFIX
from ..setup.config import PRODUCTION_ENV_ID as PRODUCTION_ID
EDGE_URL = "https://edge.api.flagsmith.com/api/v1/identities/"
API_BASE = "https://api.flagsmith.com"


class SandboxError(Exception):
    pass


class SandboxMap:
    """dummy feature id -> {name, feature_id (real), options: {dummy option id: real option id}, values: {variation key: string value}}"""

    def __init__(self, features: dict[int, dict], project_id: int, environment_id: int):
        self.features, self.project_id, self.environment_id = features, project_id, environment_id

    @classmethod
    def load(cls, path: str | Path = MAP_FILE) -> "SandboxMap":
        p = Path(path)
        if not p.exists():
            raise SandboxError(f"{p} not found: run `guardian sandbox seed` first")
        d = json.loads(p.read_text(encoding="utf-8"))
        feats = {int(k): {**v, "options": {int(a): int(b) for a, b in v["options"].items()}} for k, v in d["features"].items()}
        return cls(feats, d["project_id"], d["environment_id"])

    def save(self, path: str | Path = MAP_FILE) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps({"project_id": self.project_id, "environment_id": self.environment_id,
                                          "features": {str(k): v for k, v in self.features.items()}}, indent=1, sort_keys=True), encoding="utf-8")

    def real_feature(self, dummy_id: int) -> int:
        if dummy_id not in self.features:
            raise SandboxError(f"feature {dummy_id} is not a mapped throwaway flag")
        return self.features[dummy_id]["feature_id"]

    def dummy_feature(self, real_id: int) -> int:
        for k, v in self.features.items():
            if v["feature_id"] == real_id:
                return k
        raise SandboxError(f"real feature {real_id} is not in the sandbox map")

    def real_option(self, dummy_feature: int, dummy_opt: int) -> int:
        return self.features[dummy_feature]["options"][dummy_opt]

    def dummy_option(self, dummy_feature: int, real_opt: int) -> int:
        for d, r in self.features[dummy_feature]["options"].items():
            if r == real_opt:
                return d
        raise SandboxError(f"real option {real_opt} is not mapped")


def _guard(args: dict, smap: SandboxMap, allowed_envs: tuple[int, ...]) -> None:
    blob = json.dumps(args)
    if str(PRODUCTION_ID) in blob or "prod" in blob.lower():
        raise SandboxError("Production is never touched in the slice")
    env = args.get("environment_pk")
    if env is not None and (env not in allowed_envs or env != smap.environment_id):
        raise SandboxError(f"environment {env} is not the sandbox environment {smap.environment_id}")


def to_real(args: dict, smap: SandboxMap, allowed_envs: tuple[int, ...]) -> dict:
    _guard(args, smap, allowed_envs)
    out = copy.deepcopy(args)
    dummy = out.get("feature_pk")
    if dummy is not None:
        out["feature_pk"] = smap.real_feature(dummy)
        if "feature" in out:
            out["feature"] = out["feature_pk"]
        for m in out.get("multivariate_feature_state_values") or []:
            m["multivariate_feature_option"] = smap.real_option(dummy, m["multivariate_feature_option"])
    return out


def to_dummy_states(res: dict, smap: SandboxMap, dummy_feature: int) -> dict:
    out = copy.deepcopy(res)
    for st in out.get("result", []):
        st["feature"] = dummy_feature
        for m in st.get("multivariate_feature_state_values", []):
            m["multivariate_feature_option"] = smap.dummy_option(dummy_feature, m["multivariate_feature_option"])
    return out


class SandboxMcpBackend:
    """The `mcp` write backend: translates dummy ids to the throwaway flag and calls the real MCP server."""

    def __init__(self, client, smap: SandboxMap, allowed_envs: tuple[int, ...]):
        self.client, self.smap, self.allowed = client, smap, tuple(allowed_envs)
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, copy.deepcopy(args)))
        try:
            real = to_real(args, self.smap, self.allowed)
        except (SandboxError, KeyError) as e:
            return err(400, "Refused", f"sandbox: {e}")
        return self.client.call(tool, real)


class SandboxMgmtBackend:
    """The `mgmt` backend in sandbox mode: experiment routes stay on the fake store (the experiment is simulated); `feature_delete`
    deletes the REAL throwaway flag, and only a mapped `guardian_demo_*` one. Everything is translated from the dummy ids."""

    def __init__(self, fake, smap: SandboxMap, api_key: str, http: Callable[[str, str, str], tuple[int, str]] | None = None):
        self.fake, self.smap, self._key = fake, smap, api_key
        self._http = http or _mgmt_http
        self.calls = fake.calls

    def call(self, tool: str, args: dict) -> ToolResult:
        if tool != "feature_delete":
            return self.fake.call(tool, args)
        self.calls.append((tool, dict(args)))
        info = self.smap.features.get(args.get("id"))
        if info is None or not info["name"].startswith(PREFIX) or args.get("project_pk") != self.smap.project_id:
            return err(400, "Refused", "sandbox: only mapped guardian_demo_* flags of the sandbox project can be deleted")
        code, text = self._http("DELETE", f"/api/v1/projects/{self.smap.project_id}/features/{info['feature_id']}/", self._key)
        if code not in (200, 202, 204):
            return err(code, "Error", f"delete answered {code}")
        return ToolResult(True, {}, "")


class SandboxOverlay:
    """Installed on the fixture source: experiment state comes from the fake store, flag version states from the real server."""

    def __init__(self, store, client, smap: SandboxMap, allowed_envs: tuple[int, ...]):
        self.store, self.client, self.smap, self.allowed = store, client, smap, tuple(allowed_envs)

    def patch_experiment(self, exp: dict) -> dict:
        return self.store.patch_experiment(exp)

    def read(self, tool: str, args: dict) -> ToolResult | None:
        if tool == "list_project_features":                               # the real list, asked for the real (prefixed) name
            real_name = PREFIX + args.get("search", "")
            res = self.client.call(tool, {**args, "search": real_name})
            if not res.ok:
                return res
            rows = [{**f, "name": f["name"][len(PREFIX):]} for f in res.data.get("results", []) if f["name"].startswith(PREFIX)]
            data = {**res.data, "results": rows, "count": len(rows)}
            return ToolResult(True, data, json.dumps(data))
        if tool != "get_environment_feature_version_states":
            return self.store.read(tool, args)
        try:
            real = to_real(args, self.smap, self.allowed)
        except (SandboxError, KeyError) as e:
            return err(400, "Refused", f"sandbox: {e}")
        res = self.client.call(tool, real)
        if not res.ok:
            return res
        data = to_dummy_states(res.data, self.smap, args["feature_pk"])
        return ToolResult(True, data, json.dumps(data))


class EdgeProber:
    """Which variation does the real flag serve this identity right now? Uses the client SDK endpoint (verified in B1)."""

    def __init__(self, smap: SandboxMap, client_env_key: str, fetch: Callable[[str, str], dict] | None = None):
        if not client_env_key and fetch is None:
            raise SandboxError("FLAGSMITH_CLIENT_ENV_KEY is required for the identity probe")
        self.smap, self.key = smap, client_env_key
        self._fetch = fetch or self._http

    @staticmethod
    def _http(key: str, identity: str) -> dict:
        req = urllib.request.Request(f"{EDGE_URL}?identifier={urllib.request.quote(identity)}", headers={"X-Environment-Key": key})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())

    def serve(self, row: dict, identity: str) -> str:
        info = self.smap.features[row["feature_id"]]
        flags = self._fetch(self.key, identity).get("flags", [])
        flag = next((f for f in flags if f["feature"]["id"] == info["feature_id"]), None)
        if flag is None:
            return "?missing"
        value = flag.get("feature_state_value")
        for key, v in info["values"].items():
            if v == value:
                return key
        return f"?{value}"


# ----------------------------------------------------------------------------------------------- seed and teardown (run by a person)
def seed(client, source_docs: dict[int, dict], *, project_id: int, environment_id: int, experiments: tuple[int, ...],
         start_split: float = 50.0, log: Callable[[str], None] = print) -> SandboxMap:
    """Create one throwaway flag per dummy feature (idempotent by name) and make it serve the experiment-like split,
    so approving a rollout visibly changes it in the Flagsmith UI. Only guardian_demo_* names are created."""
    smap = SandboxMap({}, project_id, environment_id)
    for eid in experiments:
        feat = source_docs[eid]["get_experiment"]["feature"]
        name = PREFIX + feat["name"]
        existing = client.call("list_project_features", {"project_pk": project_id, "search": name})
        hit = next((f for f in (existing.data or {}).get("results", []) if f["name"] == name), None) if existing.ok else None
        if hit is None:
            body = {"project_pk": project_id, "name": name, "type": "MULTIVARIATE", "default_enabled": True,
                    "initial_value": "control_value", "description": "Guardian slice throwaway flag (safe to delete)",
                    "multivariate_options": [{"type": "unicode", "string_value": f"{o['key']}_value", "default_percentage_allocation": 0.0}
                                             for o in feat["multivariate_options"]]}
            res = client.call("create_feature", body)
            if not res.ok:
                raise SandboxError(f"create_feature {name}: {res.text[:200]}")
            hit = res.data
            log(f"created {name} (id {hit['id']})")
        else:
            log(f"found   {name} (id {hit['id']})")
        real_opts = hit["multivariate_options"]
        if len(real_opts) != len(feat["multivariate_options"]):
            raise SandboxError(f"{name} has {len(real_opts)} options, expected {len(feat['multivariate_options'])}")
        # options are matched by their string value, never by position
        by_value = {o["string_value"]: o["id"] for o in real_opts}
        options = {o["id"]: by_value[f"{o['key']}_value"] for o in feat["multivariate_options"]}
        smap.features[feat["id"]] = {"name": name, "feature_id": hit["id"], "options": options,
                                     "values": {"control": "control_value", **{o["key"]: f"{o['key']}_value" for o in feat["multivariate_options"]}}}
        _publish_split(client, smap, feat, hit["id"], start_split, log)
    return smap


def _publish_split(client, smap: SandboxMap, feat: dict, real_id: int, split: float, log) -> None:
    env = smap.environment_id
    v = client.call("create_environment_feature_version", {"environment_pk": env, "feature_pk": real_id, "description": "guardian seed"})
    if not v.ok:
        raise SandboxError(f"create version: {v.text[:200]}")
    uid = v.data["uuid"]
    states = client.call("get_environment_feature_version_states", {"environment_pk": env, "feature_pk": real_id, "environment_feature_version_pk": uid})
    base = next(s for s in states.data["result"] if s.get("feature_segment") is None)
    first = feat["multivariate_options"][0]["id"]
    real_first = smap.features[feat["id"]]["options"][first]
    mv = [{"id": m["id"], "multivariate_feature_option": m["multivariate_feature_option"],
           "percentage_allocation": split if m["multivariate_feature_option"] == real_first else 0.0}
          for m in base["multivariate_feature_state_values"]]
    up = client.call("update_environment_feature_version_state",
                     {"environment_pk": env, "feature_pk": real_id, "environment_feature_version_pk": uid, "id__path": base["id"], "id": base["id"],
                      "feature": real_id, "enabled": base["enabled"], "feature_state_value": base["feature_state_value"],
                      "multivariate_feature_state_values": mv})
    if not up.ok:
        raise SandboxError(f"update state: {up.text[:200]}")      # never publish after a failed update (B1 S6)
    pub = client.call("publish_environment_feature_version", {"environment_pk": env, "feature_pk": real_id, "id": uid})
    if not pub.ok:
        raise SandboxError(f"publish: {pub.text[:200]}")
    log(f"        flag {real_id} now serves the first variation to {split}% of identities")


def teardown(smap: SandboxMap, api_key: str, *, confirm: Callable[[str], bool], log: Callable[[str], None] = print,
             http: Callable[[str, str, str], tuple[int, str]] | None = None) -> int:
    """Delete the mapped throwaway flags (DELETE /projects/{p}/features/{id}/, B1). Only names starting guardian_demo_;
    each deletion is confirmed by a person."""
    http = http or _mgmt_http
    n = 0
    for info in smap.features.values():
        if not info["name"].startswith(PREFIX):
            log(f"skipped {info['name']}: not a {PREFIX}* flag")
            continue
        if not confirm(f"delete flag {info['name']} (id {info['feature_id']})? Evaluation data for it is lost"):
            log(f"kept    {info['name']}")
            continue
        code, text = http("DELETE", f"/api/v1/projects/{smap.project_id}/features/{info['feature_id']}/", api_key)
        log(f"{'deleted' if code in (200, 202, 204) else 'FAILED '} {info['name']} ({code})")
        n += code in (200, 202, 204)
    return n


def _mgmt_http(method: str, path: str, key: str) -> tuple[int, str]:
    req = urllib.request.Request(API_BASE + path, method=method, headers={"Authorization": f"Api-Key {key}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]
