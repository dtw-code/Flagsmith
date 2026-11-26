"""Create the MCP client, read tools/list, build the read-only allow-list, resolve project -> environments."""
from __future__ import annotations
import json

from ..gateway import Gateway, GatewayError, build_allowed_tools
from ..state import RunError


def _fail(state, msg, hint=None):
    errs = list(state.get("errors", [])) + [RunError(where="bootstrap_clients", message=msg + (f" Fix: {hint}" if hint else ""))]
    return {"errors": errs, "tools_ok": False}


def bootstrap_clients(state, config):
    cfg = config["configurable"]
    run_cfg, holder = cfg["run_config"], cfg["holder"]
    try:
        transport = run_cfg.make_transport()
        tools = transport.list_tools()
    except Exception as e:  # noqa: BLE001
        return _fail(state, f"cannot connect/list tools: {type(e).__name__}: {e}"[:300],
                     "check FLAGSMITH_MCP_URL and that the API key is sent as 'Api-Key <key>'")

    saved = run_cfg.fixtures_dir / "tools_list.json"
    if not run_cfg.offline and not saved.exists():
        saved.write_text(json.dumps(tools, indent=2, default=str), encoding="utf-8")

    allowed, missing = build_allowed_tools(tools)
    if missing:
        return _fail(state, f"required read-only tools missing or not read-only: {missing}")

    gw = Gateway(transport, allowed, secrets=[run_cfg.api_key] if run_cfg.api_key else [],
                 record_dir=(run_cfg.fixtures_dir if run_cfg.record else None))
    holder.gateway = gw
    try:
        res = gw.call("list_project_environments", {"id": state["project_id"]})
    except GatewayError as e:
        hint = ("API key must be an organisation API key sent as 'Api-Key <key>'"
                if e.status in (401, 403) else "check --project-id")
        return _fail(state, str(e)[:300], hint)

    envs = (res.data or {}).get("result") or []
    if state.get("environment_id") is not None:
        envs = [e for e in envs if e.get("id") == state["environment_id"]]
    holder.env_keys = {e["id"]: e["api_key"] for e in envs}
    holder.env_names = {e["id"]: e.get("name") for e in envs}
    if not envs:
        return _fail(state, "no environments found for this project/environment filter")
    return {"allowed_tools": allowed, "tools_ok": True,
            "environments": [{"id": e["id"], "name": e.get("name")} for e in envs]}
