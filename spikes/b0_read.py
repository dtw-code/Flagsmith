"""B0 spike: connect to Flagsmith MCP, list tools, save raw responses to fixtures/. No graph."""
import asyncio, json, os, sys
from pathlib import Path
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

load_dotenv()
URL = os.environ["FLAGSMITH_MCP_URL"]
KEY = os.environ["FLAGSMITH_API_KEY"]
FIX = Path("fixtures"); FIX.mkdir(exist_ok=True)

def scrub(s: str) -> str:
    return s.replace(KEY, "***")

def save(name, obj):
    (FIX / name).write_text(scrub(json.dumps(obj, indent=2, default=str)), encoding="utf-8")

async def main():
    headers = {"Authorization": f"Api-Key {KEY}"}
    async with create_mcp_http_client(headers=headers) as http, streamable_http_client(URL, http_client=http) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            save("tools_list.json", tools.model_dump(mode="json"))
            print(len(tools.tools), "tools")
            for t in tools.tools:
                print("-", t.name)
            if len(sys.argv) > 1:
                name = sys.argv[1]
                args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
                res = await s.call_tool(name, args)
                out = res.model_dump(mode="json")
                save(sys.argv[3] if len(sys.argv) > 3 else f"call_{name}.json", out)
                print(scrub(json.dumps(out, indent=2))[:4000])

asyncio.run(main())
