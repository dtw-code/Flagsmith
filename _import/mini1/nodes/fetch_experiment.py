"""STUB until B3: records an empty snapshot so the loop shape and report can be exercised."""
from datetime import datetime, timezone

from ..state import ExperimentSnapshot


def fetch_experiment(state, config=None):
    eid = state["current_id"]
    summary = next(e for e in state["experiments"] if e.experiment_id == eid)
    snaps = dict(state.get("snapshots") or {})
    snaps[eid] = ExperimentSnapshot(
        experiment=summary, fetched_at=datetime.now(timezone.utc).isoformat(),
        notes=["fetch_experiment is a stub until B3: details/exposures/results not fetched"])
    return {"snapshots": snaps}
