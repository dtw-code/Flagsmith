"""List experiments for every environment of the project (experiment tools are keyed by env api key)."""
from __future__ import annotations
import json
from pathlib import Path

from .. import mapping
from ..gateway import GatewayError
from ..state import RunError

PAGE_SIZE = 100
MAX_PAGES = 50


def discover_experiments(state, config):
    cfg = config["configurable"]
    holder, run_cfg = cfg["holder"], cfg["run_config"]
    gw = holder.gateway
    errors = list(state.get("errors", []))
    found = {}
    status = (state.get("status_filter") or "").lower() or None
    only = set(state.get("only_experiment_ids") or [])
    raw_dir = Path(run_cfg.out_dir) / "raw"

    for env_id, key in holder.env_keys.items():
        page, raw_pages = 1, []
        while page <= MAX_PAGES:
            try:
                res = gw.call("list_experiments", {"environment_api_key": key, "page": page, "page_size": PAGE_SIZE})
            except GatewayError as e:
                errors.append(RunError(where=f"discover_experiments env={env_id}", message=str(e)[:300]))
                break
            data = res.data or {}
            raw_pages.append(data)
            for raw in data.get("results") or []:
                found[(env_id, raw["id"])] = mapping.to_experiment_summary(raw, env_id, holder.env_names.get(env_id))
            if not data.get("next"):
                break
            page += 1
        if raw_pages:
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / f"list_experiments_env{env_id}.json").write_text(json.dumps(raw_pages, indent=2), encoding="utf-8")

    exps = list(found.values())
    # status filter is applied client-side: server-side filter casing is UNVERIFIED (docs say UPPER, payloads lower)
    if status:
        exps = [e for e in exps if (e.status or "").lower() == status]
    if only:
        exps = [e for e in exps if e.experiment_id in only]
    exps.sort(key=lambda e: (e.environment_id or 0, e.experiment_id))
    return {"experiments": exps, "queue": [e.experiment_id for e in exps], "errors": errors}
