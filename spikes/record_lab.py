"""Record the live payloads for the LearnLoop lab experiments into fixtures/real/.

    python spikes/record_lab.py 1724 1725 1726 1727 1728

Writes `call_get_experiment{,_results,_exposures}_<id>.json` in the shape `verdicts.real_evidence`
reads, so `tests/fixtures/test_lab_verdicts.py` can replay each verdict with no network. The API key
is redacted out of every file before it is written. Read-only: it calls three GET tools and nothing else.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
KEY = os.environ["FLAGSMITH_API_KEY"]
MCP_URL = os.environ.get("FLAGSMITH_MCP_URL") or "https://mcp.flagsmith.com"
ENV_KEY = "SJTZFtitdsoxVjYjbLuqp2"          # Development 121707
OUT = ROOT / "fixtures" / "real"

TOOLS = ("get_experiment", "get_experiment_results", "get_experiment_exposures")


async def main(ids: list[int]) -> None:
    async with create_mcp_http_client(headers={"Authorization": f"Api-Key {KEY}"}) as http, \
            streamable_http_client(MCP_URL, http_client=http) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for eid in ids:
                for tool in TOOLS:
                    res = (await s.call_tool(tool, {"environment_api_key": ENV_KEY,
                                                    "experiment_id": eid})).model_dump(mode="json")
                    if res.get("is_error"):
                        raise SystemExit(f"{tool} {eid} failed: {json.dumps(res.get('content'))[:400]}")
                    path = OUT / f"call_{tool}_{eid}.json"
                    path.write_text(json.dumps(res, indent=2).replace(KEY, "***"), encoding="utf-8")
                    print(f"  wrote {path.name}")


asyncio.run(main([int(a) for a in sys.argv[1:]] or [1724, 1725, 1726, 1727, 1728]))
