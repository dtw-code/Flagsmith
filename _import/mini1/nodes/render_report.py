"""B2 version: experiments list + errors + JSON file. Full per-metric report arrives in B4."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.table import Table


def render_report(state, config):
    run_cfg = config["configurable"]["run_config"]
    console = config["configurable"].get("console") or Console()
    exps = state.get("experiments") or []
    errors = state.get("errors") or []
    snaps = state.get("snapshots") or {}

    console.print(f"[bold]Experiment Guardian mini-graph 1[/bold]  project={state.get('project_id')}  "
                  f"run={state.get('run_id')}  found={len(exps)}  fetched={len(snaps)}  errors={len(errors)}")
    if not exps and not errors:
        console.print("No experiments found for this project.")
    if exps:
        t = Table(title="Experiments")
        for c in ("ID", "Name", "Status", "Feature", "Environment"):
            t.add_column(c)
        for e in exps:
            t.add_row(str(e.experiment_id), e.name or "n/a", e.status or "n/a", e.feature_name or "n/a",
                      e.environment_name or str(e.environment_id or "n/a"))
        console.print(t)
    for err in errors:
        console.print(f"[red]error[/red] {err.where}: {err.message}")

    out = state.get("out_path") or str(Path(run_cfg.out_dir) /
                                       f"report_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": state.get("run_id"), "started_at": state.get("started_at"),
        "project_id": state.get("project_id"), "environments": state.get("environments"),
        "experiments": [e.model_dump() for e in exps],
        "snapshots": {str(k): v.model_dump() for k, v in snaps.items()},
        "errors": [e.model_dump() for e in errors],
    }
    Path(out).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    console.print(f"JSON report: {out}")
    return {"report_path": out}
