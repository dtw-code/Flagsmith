"""`guardian report`: what Flagsmith says, and nothing more (plan I3, Mini-Graph 1's B4).

**Read-only, and it reaches no verdict.** That is the point: at the I3 checkpoint a person compares
these numbers against the Flagsmith UI, so the report may not interpret, round away detail, or hide
a missing value. If something is not computed it says so.

It also holds the table behind `guardian verdicts`, which *does* show verdicts - that is the
renderer moved out of `verdicts.py`, where it sat next to the decision engine (`D-I1-09`).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import ExperimentSnapshot, RunError

ROOT = Path(__file__).resolve().parent.parent
NOT_COMPUTED = "not computed yet"


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.2f}%"


def _num(v: float | None, places: int = 4) -> str:
    return "n/a" if v is None else f"{v:.{places}f}"


def age(as_of: str | None, now: datetime | None = None) -> str:
    """How stale the numbers are. A person comparing against the UI needs this first."""
    if not as_of:
        return "unknown"
    from .stats import parse_ts
    try:
        then = parse_ts(as_of)
    except Exception:          # noqa: BLE001
        return "unparseable"
    delta = (now or datetime.now(timezone.utc)) - then
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "under a minute"
    if mins < 60:
        return f"{mins} minute(s)"
    return f"{mins // 60}h {mins % 60}m"


# --------------------------------------------------------------------------- rendering
def experiment_lines(snap: ExperimentSnapshot) -> list[str]:
    """One experiment, number for number, with no judgement attached."""
    e = snap.experiment
    out = [f"Experiment {e.experiment_id}: {e.name or 'n/a'}",
           f"  status      {snap.status or 'n/a'}",
           f"  feature     {e.feature_name or 'n/a'}",
           f"  environment {e.environment_name or e.environment_id or 'n/a'}"]
    if not snap.results_computed:
        out.append(f"  results     {NOT_COMPUTED}")
        if snap.notes:
            out += [f"  note        {n}" for n in snap.notes]
        return out
    out += [f"  as of       {snap.results_as_of or 'n/a'}  (age: {age(snap.results_as_of)})",
            f"  SRM p-value {_num(snap.srm_p_value, 6) if snap.srm_p_value is not None else NOT_COMPUTED}",
            f"  excluded    {snap.excluded_identities if snap.excluded_identities is not None else 'n/a'}"]
    for m in snap.metrics:
        out.append(f"  metric {m.metric_id} {m.metric_name or ''}"
                   f"  (aggregation {m.aggregation or 'n/a'}, expected {m.expected_direction or 'n/a'})")
        if not m.matched_in_details:
            out.append("    ! this metric is not among the experiment's declared metrics")
        for a in m.arms:
            tag = "control" if a.is_control else "variant"
            out.append(f"    {a.variation or '?':<16} {tag:<8} n={a.n if a.n is not None else 'n/a':<7}"
                       f" sum={_num(a.total, 2):<10} value={_pct(a.metric_value)}")
            if a.has_inference:
                out.append(f"      {'':<16} lift={_num(a.lift)}  ci=[{_num(a.ci_low)}, {_num(a.ci_high)}]"
                           f"  chance_to_win={_num(a.win_probability)}")
            elif not a.is_control:
                out.append(f"      {'':<16} inference {NOT_COMPUTED}")
    if snap.notes:
        out += [f"  note        {n}" for n in snap.notes]
    return out


def render(snapshots: list[ExperimentSnapshot], errors: list[RunError] | None = None) -> str:
    head = [f"{len(snapshots)} experiment(s)."
            " Raw Flagsmith numbers only - this report reaches no verdict.", ""]
    body: list[str] = []
    for s in snapshots:
        body += experiment_lines(s) + [""]
    tail: list[str] = []
    for e in errors or []:
        tail.append(f"error  {e.where}: {e.message}"
                    + (f"  (experiment {e.experiment_id})" if e.experiment_id else ""))
    if tail:
        tail.insert(0, "Failures (each one isolated; the other experiments were still read):")
    return "\n".join(head + body + tail).rstrip() + "\n"


def write_json(snapshots: list[ExperimentSnapshot], errors: list[RunError] | None = None,
               *, out_dir: Path | str = "out", project_id: int | None = None) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(out_dir) / f"report_{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_at": stamp,
        "project_id": project_id,
        "verdicts": None,                    # deliberately absent: this report does not judge
        "experiments": [s.model_dump() for s in snapshots],
        "errors": [e.model_dump() for e in (errors or [])],
    }, indent=2, default=str), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- guardian verdicts
# Moved out of `verdicts.py`: it is a view over `stats`, and keeping presentation inside the
# decision engine is what rule 3 keeps apart (D-I1-09).
def dummy_steps(path: Path):
    from . import verdicts
    return verdicts.dummy_steps(path)


def verdict_table(policy: Any | None = None) -> list[dict]:
    from . import verdicts
    return verdicts.table(policy)


def render_verdicts(rows: list[dict]) -> str:
    from . import verdicts
    return verdicts.render(rows)


def verdict_detail(policy: Any | None = None) -> str:
    from . import verdicts
    return verdicts.detail(policy)
