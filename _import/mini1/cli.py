from __future__ import annotations
import argparse, os, sys
from pathlib import Path

from dotenv import load_dotenv

from .graph import build_graph
from .runtime import Holder, RunConfig, missing_env

ROOT = Path(__file__).resolve().parent.parent


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="mini1", description="Read-only: discover Flagsmith experiments and fetch results.")
    p.add_argument("--project-id", type=int, required=True)
    p.add_argument("--environment-id", type=int)
    p.add_argument("--status", help="client-side filter, e.g. running (payload values are lowercase)")
    p.add_argument("--experiment-id", type=int, action="append", default=[])
    p.add_argument("--out", help="JSON report path (default out/report_<timestamp>.json)")
    p.add_argument("--offline", action="store_true", help="replay fixtures/ instead of calling MCP")
    p.add_argument("--narrate", action="store_true")
    p.add_argument("--record", action="store_true", help="save raw responses into fixtures/")
    return p.parse_args(argv)


def main(argv=None) -> int:
    load_dotenv(ROOT / ".env")
    a = parse_args(argv)
    if not a.offline:
        miss = missing_env()
        if miss:
            print(f"Missing environment variables: {', '.join(miss)} (see .env.example)", file=sys.stderr)
            return 2
    run_cfg = RunConfig(offline=a.offline, fixtures_dir=ROOT / "fixtures", out_dir=ROOT / "out",
                        mcp_url=os.environ.get("FLAGSMITH_MCP_URL"), api_key=os.environ.get("FLAGSMITH_API_KEY"),
                        record=a.record)
    holder = Holder()
    graph = build_graph()
    try:
        graph.invoke(
            {"project_id": a.project_id, "environment_id": a.environment_id, "status_filter": a.status,
             "only_experiment_ids": a.experiment_id, "offline": a.offline, "narrate": a.narrate,
             "out_path": a.out},
            config={"configurable": {"run_config": run_cfg, "holder": holder}, "recursion_limit": 500})
    finally:
        if holder.gateway:
            holder.gateway.close()
    return 0
