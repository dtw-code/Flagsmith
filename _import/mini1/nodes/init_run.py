import uuid
from datetime import datetime, timezone


def init_run(state, config=None):
    if not isinstance(state.get("project_id"), int):
        raise ValueError("project_id (int) is required")
    now = datetime.now(timezone.utc)
    return {
        "run_id": uuid.uuid4().hex[:12],
        "started_at": now.isoformat(),
        "experiments": [], "queue": [], "snapshots": {}, "errors": [],
        "environments": [], "allowed_tools": [], "tools_ok": False,
        "current_id": None, "report_path": None,
        "only_experiment_ids": state.get("only_experiment_ids") or [],
    }
