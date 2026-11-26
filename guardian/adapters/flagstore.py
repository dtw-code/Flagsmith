"""Fake flag store (slice section 2, `fake` mode): a small model of what Flagsmith does with a running experiment,
following the behaviour recorded in B1 (SPIKE_FINDINGS):

* a running experiment is a segment override that outranks the base state (S9): while it runs, a share of identities
  (rollout_percentage) is split by the experiment's own allocation, the rest sees the base state;
* `experiment_complete` ends the experiment AND serves the chosen option (variant, allocation 100) or control (all 0)
  to everyone (S4, S6);
* `experiment_rollout` needs the FULL body or answers 400 (S5); 0% contains the split;
* v2 flag states: create draft, update (needs `feature_state_value`, else 400), publish. A failed update does not
  stop a later publish (S6), so callers must stop at the first failed step.

The store serves the same envelopes as the real calls so graphs and gateway cannot tell it apart. It implements
three things: write backends (`mgmt`, `mcp`), read tools through `read()`, and an identity probe `served()`.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import uuid as uuidlib
from dataclasses import dataclass, field
from typing import Any

from ..sources import ToolResult, err

ENDED_AT = "2026-11-25T13:00:00.000000Z"
READ_TOOLS = ("get_environment_feature_version_states", "get_environment_feature_versions", "list_project_features")
CONTROL = "control"


@dataclass
class Fault:
    tool: str
    status: int = 500
    times: int = 1
    after_effect: bool = False          # the call took effect but the answer was an error (response lost)
    skip: int = 0                       # let this many calls through first
    noop: bool = False                  # answer success but change nothing (a silent failure)
    initial: int = -1                   # how many calls it was armed for (so a harness can tell it fired)

    def __post_init__(self):
        self.initial = self.times


@dataclass
class ExpState:
    env_id: int
    env_key: str
    feature: dict
    status: str
    ended_at: str | None
    rollout_decision: str | None
    rollout_variant: int | None
    rollout: dict | None
    base: dict[int, float]              # option id -> allocation of the base (live) state
    base_state_id: int
    mv_ids: dict[int, int]


class FakeFlagStore:
    def __init__(self, docs: dict[int, dict], path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.exps: dict[int, ExpState] = {}
        self.versions: dict[str, dict] = {}
        self.faults: list[Fault] = []
        self.deleted: set[int] = set()                               # feature ids deleted through feature_delete
        self.effects: dict[str, int] = {}                            # tool -> how many calls really took effect (survives restarts)
        self.calls: list[tuple[str, str, dict]] = []                 # (backend, tool, args) as received
        self._seq = 0
        for eid, d in docs.items():
            e = d["get_experiment"]
            opts = e["feature"]["multivariate_options"]
            self.exps[eid] = ExpState(
                d["environment_id"], d["environment_api_key"], copy.deepcopy(e["feature"]), e["status"], e["ended_at"],
                e["rollout_decision"], e["rollout_variant"], copy.deepcopy(e.get("experiment_rollout")),
                {o["id"]: 0.0 for o in opts}, 880000 + eid, {o["id"]: 990000 + o["id"] for o in opts})

        self._load()

    # ----------------------------------------------------------------------------------------------- persistence (separate CLI processes share one fake world)
    def _load(self) -> None:
        if not (self.path and self.path.exists()):
            return
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        for eid, d in saved["exps"].items():
            s = self.exps[int(eid)]
            s.status, s.ended_at, s.rollout_decision, s.rollout_variant, s.rollout = (
                d["status"], d["ended_at"], d["rollout_decision"], d["rollout_variant"], d["rollout"])
            s.base = {int(k): v for k, v in d["base"].items()}
        self.versions = saved["versions"]
        self.effects = saved.get("effects", {})
        self.deleted = set(saved.get("deleted", []))

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"exps": {str(e): {"status": s.status, "ended_at": s.ended_at, "rollout_decision": s.rollout_decision,
                                  "rollout_variant": s.rollout_variant, "rollout": s.rollout, "base": s.base}
                         for e, s in self.exps.items()}, "versions": self.versions, "effects": self.effects, "deleted": sorted(self.deleted)}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    # ----------------------------------------------------------------------------------------------- lookups
    def _by_key(self, key: str, exp_id: int) -> ExpState | None:
        s = self.exps.get(exp_id)
        return s if s and s.env_key == key else None

    def _by_feature(self, feature_id: int) -> tuple[int, ExpState] | None:
        for eid, s in self.exps.items():
            if s.feature["id"] == feature_id:
                return eid, s
        return None

    def inject(self, tool: str, status: int = 500, times: int = 1, after_effect: bool = False, skip: int = 0, noop: bool = False) -> None:
        self.faults.append(Fault(tool, status, times, after_effect, skip, noop))

    def _fault(self, tool: str) -> Fault | None:
        for f in self.faults:
            if f.tool == tool and f.times > 0:
                if f.skip > 0:
                    f.skip -= 1
                    continue
                f.times -= 1
                return f
        return None

    # ----------------------------------------------------------------------------------------------- read overlay for the fixture source
    def patch_experiment(self, exp: dict) -> dict:
        s = self.exps.get(exp["id"])
        if s:
            exp.update(status=s.status, ended_at=s.ended_at, rollout_decision=s.rollout_decision, rollout_variant=s.rollout_variant)
            if "experiment_rollout" in exp:
                exp["experiment_rollout"] = copy.deepcopy(s.rollout)
        return exp

    def read(self, tool: str, args: dict) -> ToolResult | None:
        if tool == "list_project_features":
            seen, rows = set(), []
            for s in self.exps.values():
                f = s.feature
                if f["id"] in self.deleted or f["id"] in seen or args.get("search", "") not in f["name"]:
                    continue
                seen.add(f["id"])
                rows.append({"id": f["id"], "name": f["name"], "type": f["type"]})
            return _ok({"count": len(rows), "next": None, "previous": None, "results": rows})
        if tool == "get_environment_feature_version_states":
            v = self.versions.get(args.get("environment_feature_version_pk"))
            hit = self._by_feature(args.get("feature_pk"))
            if not hit:
                return err(404, "Not Found", "No Feature matches the given query.")
            if v is None:
                return err(404, "Not Found", "No Version matches the given query.")
            return _ok({"result": [copy.deepcopy(v["state"])]})
        return None

    # ----------------------------------------------------------------------------------------------- probe
    @staticmethod
    def _bucket(*parts: Any) -> float:
        return int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:8], 16) % 10000 / 100.0

    @staticmethod
    def _pick(alloc: dict[int, float], b: float) -> int | None:
        acc = 0.0
        for opt, pct in alloc.items():
            acc += pct
            if b < acc:
                return opt
        return None

    def served(self, exp_id: int, identity: str) -> str:
        """The variation key this identity would be served now ('control' for the original state)."""
        s = self.exps[exp_id]
        keys = {o["id"]: o["key"] for o in s.feature["multivariate_options"]}
        if s.status == "running" and s.rollout and s.rollout.get("enabled") and s.rollout.get("rollout_percentage", 0) > 0 \
                and self._bucket("in", exp_id, identity) < s.rollout["rollout_percentage"]:
            alloc = {m["multivariate_feature_option"]: m["percentage_allocation"] for m in s.rollout["multivariate_feature_state_values"]}
            opt = self._pick(alloc, self._bucket("arm", exp_id, identity))
            return keys[opt] if opt is not None else CONTROL
        opt = self._pick(s.base, self._bucket("base", exp_id, identity))
        return keys[opt] if opt is not None else CONTROL

    def base_allocation(self, exp_id: int) -> dict[str, float]:
        s = self.exps[exp_id]
        return {o["key"]: s.base[o["id"]] for o in s.feature["multivariate_options"]}

    # ----------------------------------------------------------------------------------------------- write backends
    def backend(self, name: str) -> "StoreBackend":
        return StoreBackend(self, name)

    def _mgmt(self, tool: str, a: dict) -> ToolResult:
        if tool == "feature_delete":
            hit = self._by_feature(a.get("id"))
            if hit is None or a["id"] in self.deleted:
                return err(404, "Not Found", "No Feature matches the given query.")
            self.deleted.add(a["id"])
            return _ok({})
        s = self._by_key(a.get("environment_api_key", ""), a.get("experiment_id"))
        if s is None:
            return err(404, "Not Found", "No Experiment matches the given query.")
        body = a.get("body") or {}
        if tool == "experiment_rollout":
            missing = [k for k in ("enabled", "rollout_percentage", "feature_state_value", "multivariate_feature_state_values") if k not in body]
            if missing:
                return err(400, "Bad Request", {k: ["This field is required."] for k in missing})
            s.rollout = {**(s.rollout or {}), **copy.deepcopy(body)}
            return _ok(self._exp_doc(a["experiment_id"]))
        if tool == "experiment_complete":
            if s.status != "running":
                return err(400, "Bad Request", {"detail": f"Experiment is {s.status}, only running experiments can be completed."})
            decision = body.get("rollout_decision")
            if decision not in ("control", "variant", "disable"):
                return err(400, "Bad Request", {"rollout_decision": ["not a valid choice"]})
            opt = body.get("rollout_variant")
            if decision == "variant" and opt not in s.base:
                return err(400, "Bad Request", {"rollout_variant": ["unknown option"]})
            s.status, s.ended_at, s.rollout_decision, s.rollout_variant = "completed", ENDED_AT, decision, opt
            s.base = {o: (100.0 if decision == "variant" and o == opt else 0.0) for o in s.base}
            return _ok(self._exp_doc(a["experiment_id"]))
        return err(404, "Not Found", f"fake store has no route {tool}")

    def _exp_doc(self, exp_id: int) -> dict:
        s = self.exps[exp_id]
        return {"id": exp_id, "status": s.status, "ended_at": s.ended_at, "rollout_decision": s.rollout_decision,
                "rollout_variant": s.rollout_variant, "feature": copy.deepcopy(s.feature)}

    def _mcp(self, tool: str, a: dict) -> ToolResult:
        hit = self._by_feature(a.get("feature_pk"))
        if hit is None:
            return err(404, "Not Found", "No Feature matches the given query.")
        eid, s = hit
        if a.get("environment_pk") != s.env_id:
            return err(404, "Not Found", "No Environment matches the given query.")
        if tool == "create_environment_feature_version":
            vid = str(uuidlib.UUID(hashlib.sha256(f"v{len(self.versions)}:{eid}".encode()).hexdigest()[:32]))
            self.versions[vid] = {"exp": eid, "published": False, "state": self._base_state(eid)}
            return _ok({"created_at": ENDED_AT, "updated_at": ENDED_AT, "published": False, "live_from": None, "uuid": vid,
                        "is_live": False, "published_by": None, "created_by": None, "description": a.get("description")})
        v = self.versions.get(a.get("environment_feature_version_pk") or a.get("id"))
        if v is None:
            return err(404, "Not Found", "No Version matches the given query.")
        if tool == "update_environment_feature_version_state":
            if "feature_state_value" not in a:
                return err(400, "Bad Request", {"feature_state_value": ["This field is required."]})
            mv = a.get("multivariate_feature_state_values")
            if mv is not None:
                known = {m["id"] for m in v["state"]["multivariate_feature_state_values"]}
                if any(m.get("id") not in known for m in mv):
                    return err(400, "Bad Request", {"multivariate_feature_state_values": ["unknown value id"]})
                v["state"]["multivariate_feature_state_values"] = copy.deepcopy(mv)
            if "enabled" in a:
                v["state"]["enabled"] = a["enabled"]
            return _ok(copy.deepcopy(v["state"]))
        if tool == "publish_environment_feature_version":
            s.base = {m["multivariate_feature_option"]: m["percentage_allocation"] for m in v["state"]["multivariate_feature_state_values"]}
            v["published"] = True
            return _ok({"live_from": ENDED_AT})
        return err(404, "Not Found", f"fake store has no tool {tool}")

    def _base_state(self, eid: int) -> dict:
        s = self.exps[eid]
        return {"id": s.base_state_id, "feature": s.feature["id"], "enabled": True,
                "feature_state_value": {"type": "unicode", "string_value": "control_value", "integer_value": None, "boolean_value": None},
                "feature_segment": None, "environment": s.env_id,
                "multivariate_feature_state_values": [{"id": s.mv_ids[o], "multivariate_feature_option": o, "percentage_allocation": p}
                                                      for o, p in s.base.items()]}


class FakeProber:
    """Identity probe over the fake store: which variation would this identity be served right now?"""

    def __init__(self, store: FakeFlagStore):
        self.store = store

    def serve(self, row: dict, identity: str) -> str:
        return self.store.served(row["experiment_id"], identity)


def _ok(data: Any) -> ToolResult:
    return ToolResult(True, data, json.dumps(data))


class StoreBackend:
    """One write backend (`mgmt` or `mcp`) over the store, with fault injection and a call record."""

    def __init__(self, store: FakeFlagStore, name: str):
        self.store, self.name = store, name
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, copy.deepcopy(args)))
        self.store.calls.append((self.name, tool, copy.deepcopy(args)))
        fault = self.store._fault(tool)
        if fault and fault.noop:
            return _ok({})
        if fault and not fault.after_effect:
            return err(fault.status, "Injected", "fault")
        res = self.store._mgmt(tool, args) if self.name == "mgmt" else self.store._mcp(tool, args)
        if res.ok:
            self.store.effects[tool] = self.store.effects.get(tool, 0) + 1
        self.store.save()
        if fault and fault.after_effect:
            return err(fault.status, "Injected", "response lost after the call took effect")
        return res
