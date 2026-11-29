"""One-shot MCP call for B1 spikes: python spikes/call.py <tool> '<json args>' <fixture_name>
Saves the redacted raw response to fixtures/real/<fixture_name>.json. Refuses tools not on an allow-list
and refuses anything naming Production (119157 / PHdJ...)."""
import asyncio, json, os, sys
from pathlib import Path
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from guardian.gateway import toolpolicy as tp
load_dotenv()
KEY = os.environ["FLAGSMITH_API_KEY"]; URL = os.environ["FLAGSMITH_MCP_URL"]
PROD_MARKERS = ("119157", "PRODFAKE00000000000000")
EXTRA_WRITES = {"create_feature", "create_feature_multivariate_option", "create_metric", "create_experiment", "update_feature"}

async def main(name, args, out):
    if any(m in json.dumps(args) for m in PROD_MARKERS):
        sys.exit("REFUSED: Production named in args")
    async with create_mcp_http_client(headers={"Authorization": f"Api-Key {KEY}"}) as http, \
            streamable_http_client(URL, http_client=http) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name: t.model_dump(mode="json") for t in (await s.list_tools()).tools}
            ok, why = tp.may_call(name, tools.get(name), write_ok=tp.WRITE_ALLOWLIST | EXTRA_WRITES)
            if not ok:
                sys.exit(f"REFUSED: {name} {why}")
            res = (await s.call_tool(name, args)).model_dump(mode="json")
    txt = json.dumps(res, indent=2).replace(KEY, "***")
    Path("fixtures/real", out + ".json").write_text(txt, encoding="utf-8")
    sc = res.get("structured_content")
    print("is_error:", res.get("is_error")); print(json.dumps(sc, indent=1)[:3500] if sc else txt[:3500])

asyncio.run(main(sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]))
