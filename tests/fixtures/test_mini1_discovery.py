import io
import json
from pathlib import Path

import pytest
from rich.console import Console

from mini1.graph import build_graph
from mini1.runtime import Holder, RunConfig
from mini1.transport import FixtureTransport
from mini1.gateway import ToolResult

FIX = Path(__file__).resolve().parent.parent.parent / "fixtures" / "real"


class Variant(FixtureTransport):
    """FixtureTransport with hooks to break things."""

    def __init__(self, drop_tools=(), fail_envs=None, empty=False):
        super().__init__(FIX)
        self.drop_tools, self.fail_envs, self.empty = set(drop_tools), fail_envs, empty

    def list_tools(self):
        t = super().list_tools()
        t["tools"] = [x for x in t["tools"] if x["name"] not in self.drop_tools]
        return t

    def call_tool(self, name, args, timeout):
        if name == "list_project_environments" and self.fail_envs:
            return ToolResult(True, None, f"HTTP error {self.fail_envs}: nope", {})
        if name == "list_experiments" and self.empty:
            e = {"count": 0, "next": None, "results": []}
            return ToolResult(False, e, "", {})
        return super().call_tool(name, args, timeout)


def run(tmp_path, transport, **state):
    cfg = RunConfig(offline=True, fixtures_dir=FIX, out_dir=tmp_path)
    cfg.make_transport = lambda: transport
    holder = Holder()
    buf = io.StringIO()
    base = {"project_id": 55611, "environment_id": None, "status_filter": None,
            "only_experiment_ids": [], "offline": True, "narrate": False, "out_path": str(tmp_path / "r.json")}
    base.update(state)
    out = build_graph().invoke(base, config={"configurable": {
        "run_config": cfg, "holder": holder, "console": Console(file=buf, width=120)}})
    return out, buf.getvalue()


def test_happy_path_loops_all_experiments(tmp_path):
    out, text = run(tmp_path, FixtureTransport(FIX))
    assert [e.experiment_id for e in out["experiments"]] == [410, 438]
    assert set(out["snapshots"]) == {410, 438} and out["queue"] == []
    assert out["errors"] == [] and Path(out["report_path"]).exists()
    assert "payment_broski" in text
    report = json.loads(Path(out["report_path"]).read_text())
    assert len(report["experiments"]) == 2


def test_tools_missing_routes_to_report(tmp_path):
    out, text = run(tmp_path, Variant(drop_tools=["get_experiment_results"]))
    assert out["tools_ok"] is False and out["experiments"] == []
    assert "get_experiment_results" in out["errors"][0].message and Path(out["report_path"]).exists()


def test_auth_failure_routes_to_report_with_hint(tmp_path):
    out, text = run(tmp_path, Variant(fail_envs=401))
    assert out["tools_ok"] is False
    assert "Api-Key" in out["errors"][0].message


def test_no_experiments(tmp_path):
    out, text = run(tmp_path, Variant(empty=True))
    assert out["experiments"] == [] and "No experiments found" in text


def test_filters(tmp_path):
    out, _ = run(tmp_path, FixtureTransport(FIX), status_filter="RUNNING")
    assert [e.experiment_id for e in out["experiments"]] == [438]
    out, _ = run(tmp_path, FixtureTransport(FIX), only_experiment_ids=[410])
    assert [e.experiment_id for e in out["experiments"]] == [410]
    out, _ = run(tmp_path, FixtureTransport(FIX), environment_id=119157)  # Production: none
    assert out["experiments"] == []


def test_narrate_branch(tmp_path):
    out, _ = run(tmp_path, FixtureTransport(FIX), narrate=True)
    assert out["report_path"]


def test_no_secret_in_outputs(tmp_path, master_key):
    out, text = run(tmp_path, FixtureTransport(FIX))
    blob = text + Path(out["report_path"]).read_text() + repr({k: v for k, v in out.items()})
    assert master_key not in blob
