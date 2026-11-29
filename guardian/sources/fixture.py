"""FixtureResultsSource: the `fake` results adapter (plan section 5 adapter table).

Serves the same response envelopes as the recorded real calls (B0), including timelines
driven by a clock, so the graphs cannot tell fixtures from the live MCP source.
Split out of the single 2b `sources.py` at I1; the seam itself is in `base.py`.
"""
from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..stats import parse_ts
from .base import ROOT, ToolResult, err


class FixtureClock:
    """One step per monitor cycle (or `guardian fixtures advance`). Optionally persisted to a small json file."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self._step = 0

    @property
    def step(self) -> int:
        if self.path and self.path.exists():
            return json.loads(self.path.read_text())["step"]
        return self._step

    def _set(self, n: int) -> None:
        self._step = n
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"step": n}))

    def advance(self) -> int:
        self._set(self.step + 1)
        return self.step

    def reset(self) -> None:
        self._set(0)


class FixtureResultsSource:
    """Serves the Development environment tree: org -> project -> environments -> dummy experiments."""

    def __init__(self, fixtures_dir: str | Path = ROOT / "fixtures" / "dummy", real_dir: str | Path = ROOT / "fixtures" / "real",
                 clock: FixtureClock | None = None):
        self.dir, self.real = Path(fixtures_dir), Path(real_dir)
        self.clock = clock or FixtureClock()
        self.docs: dict[int, dict] = {}
        for p in sorted(self.dir.glob("E*.json")):
            doc = json.loads(p.read_text(encoding="utf-8"))
            self.docs[doc["get_experiment"]["id"]] = doc
        self._orgs = self._real("call_list_organizations.json")
        self._projects = self._real("call_list_projects.json")
        self._envs = self._real("call_list_project_environments.json")
        self.env_keys = {e["api_key"]: e["id"] for e in self._envs["result"]}
        self.project_id = self._projects["result"][0]["id"]      # the fixture world has one project; named, not re-derived (`D-I10-01`)
        self._inject: list[dict] = []
        self.overlay = None            # a FakeFlagStore: live flag/experiment state laid over the static fixtures
        self.calls: list[tuple[str, dict]] = []

    def monitored_environments(self, policy) -> tuple[int, ...]:
        """This world's own non-production environment ids, by the same name markers live uses.

        The fixture world is a closed simulation - nothing here reaches Flagsmith - but it still has
        environment ids of its own, and they are not the ones `policy.allowed_environments` names.
        That key is about where a REAL write may land, so it follows whichever Flagsmith project this
        install is pointed at; borrowing it for the fixtures meant that changing project silently
        emptied the entire fixture world. Production is excluded here exactly as it is live, so the
        allow-list is still being demonstrated rather than bypassed.
        """
        marks = tuple(str(m).lower() for m in policy.prod_name_markers)
        return tuple(e["id"] for e in self._envs["result"]
                     if not any(m in str(e.get("name", "")).lower() for m in marks))

    def _real(self, name: str) -> dict:
        return json.loads((self.real / name).read_text(encoding="utf-8"))["structured_content"]

    # -- test hooks ------------------------------------------------------------------------------------------
    def inject_error(self, tool: str, status: int, times: int = 1) -> None:
        self._inject.append({"tool": tool, "status": status, "times": times})

    def now(self) -> str:
        """The moment 'now' for evidence evaluated at the current clock step: latest as_of plus two minutes."""
        latest = None
        for doc in self.docs.values():
            res = self._step(doc)["results"]["results"]
            if res:
                t = parse_ts(res["as_of"])
                latest = t if latest is None or t > latest else latest
        return ((latest or parse_ts("2026-11-25T12:00:00+00:00")) + timedelta(minutes=2)).isoformat()

    def _step(self, doc: dict) -> dict:
        return doc["steps"][min(self.clock.step, len(doc["steps"]) - 1)]

    # -- ResultsSource interface -----------------------------------------------------------------------------
    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, copy.deepcopy(args)))
        for inj in self._inject:
            if inj["tool"] == tool and inj["times"] > 0:
                inj["times"] -= 1
                return err(inj["status"], "Injected", "fixture fault")
        if self.overlay is not None:
            hit = self.overlay.read(tool, args)
            if hit is not None:
                return hit
        fn = getattr(self, f"_t_{tool}", None)
        if fn is None:
            return err(404, "Not Found", f"fixture source has no tool {tool}")
        return fn(args)

    def _ok(self, data: Any) -> ToolResult:
        data = copy.deepcopy(data)
        return ToolResult(True, data, json.dumps(data))

    def _t_list_organizations(self, a):
        return self._ok(self._orgs)

    def _t_list_projects_in_organization(self, a):
        if a.get("id") != self._projects["result"][0]["organisation"]:
            return err(404, "Not Found", "No Organisation matches the given query.")
        return self._ok(self._projects)

    def _t_list_project_environments(self, a):
        if a.get("id") != self._envs["result"][0]["project"]:
            return err(404, "Not Found", "No Project matches the given query.")
        return self._ok(self._envs)

    def _docs_for(self, key: str) -> list[dict] | None:
        if key not in self.env_keys:
            return None
        env_id = self.env_keys[key]
        return [d for d in self.docs.values() if d["environment_id"] == env_id]

    def _t_list_experiments(self, a):
        docs = self._docs_for(a.get("environment_api_key", ""))
        if docs is None:
            return err(404, "Not Found", "No Environment matches the given query.")
        items = []
        for d in docs:
            e = self._live(copy.deepcopy(d["get_experiment"]))
            e.pop("experiment_rollout", None)           # B0 finding 9: only in get_experiment, not in the list
            items.append(e)
        counts = {s: sum(1 for e in items if e["status"] == s) for s in ("created", "running", "paused", "completed")}
        status = (a.get("status") or "").lower()
        if status:
            items = [e for e in items if e["status"] == status]
        q = (a.get("q") or "").lower()
        if q:
            items = [e for e in items if q in e["name"].lower()]
        size = int(a.get("page_size") or 50)
        page = int(a.get("page") or 1)
        chunk = items[(page - 1) * size: page * size]
        nxt = f"fixture://experiments/?page={page + 1}" if page * size < len(items) else None
        prev = f"fixture://experiments/?page={page - 1}" if page > 1 else None
        return self._ok({"count": len(items), "next": nxt, "previous": prev, "results": chunk, "status_counts": counts})

    def _t_get_feature_code_references(self, a):
        return self._ok({"result": []})              # real shape (B1 S7): no Code References workflow installed

    def _doc(self, a) -> dict | None:
        docs = self._docs_for(a.get("environment_api_key", ""))
        if docs is None:
            return None
        for d in docs:
            if d["get_experiment"]["id"] == a.get("experiment_id"):
                return d
        return None

    def _t_get_experiment(self, a):
        d = self._doc(a)
        return self._ok(self._live(copy.deepcopy(d["get_experiment"]))) if d else err(404, "Not Found", "No Experiment matches the given query.")

    def _live(self, exp: dict) -> dict:
        return self.overlay.patch_experiment(exp) if self.overlay is not None else exp

    def _t_get_experiment_results(self, a):
        d = self._doc(a)
        return self._ok(self._step(d)["results"]) if d else err(404, "Not Found", "No Experiment matches the given query.")

    def _t_get_experiment_exposures(self, a):
        d = self._doc(a)
        return self._ok(self._step(d)["exposures"]) if d else err(404, "Not Found", "No Experiment matches the given query.")
