"""Throwaway-flag v2 shift: shift_v2.py <allocation 0..100>  (flag 303919 / env 119158 only). Stops at first error."""
import asyncio, json, os, sys
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
load_dotenv(); ENV, FEAT, OPT = 119158, 303919, 36781
async def main(alloc):
    async with create_mcp_http_client(headers={"Authorization": "Api-Key " + os.environ["FLAGSMITH_API_KEY"]}) as h, \
            streamable_http_client(os.environ["FLAGSMITH_MCP_URL"], http_client=h) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            async def c(n, a):
                res = await s.call_tool(n, a)
                if res.is_error: sys.exit(f"STOP {n}: {res.content[0].text}")
                return res.structured_content
            v = (await c("create_environment_feature_version", {"environment_pk": ENV, "feature_pk": FEAT}))["uuid"]
            states = (await c("get_environment_feature_version_states", {"environment_pk": ENV, "feature_pk": FEAT, "environment_feature_version_pk": v}))["result"]
            base = [x for x in states if x["feature_segment"] is None][0]
            mv = base["multivariate_feature_state_values"][0]
            await c("update_environment_feature_version_state", {"environment_pk": ENV, "feature_pk": FEAT, "environment_feature_version_pk": v,
                "id__path": base["id"], "id": base["id"], "feature": FEAT, "enabled": True, "feature_state_value": {"type": "unicode", "string_value": "control_value"},
                "multivariate_feature_state_values": [{"id": mv["id"], "multivariate_feature_option": OPT, "percentage_allocation": alloc}]})
            await c("publish_environment_feature_version", {"environment_pk": ENV, "feature_pk": FEAT, "id": v})
            print("published", v, "states:", len(states), "alloc", alloc)
asyncio.run(main(float(sys.argv[1])))
