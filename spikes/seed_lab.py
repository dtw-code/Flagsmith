"""Provision the LearnLoop experiment lab in Flagsmith (project 56888 / Development 121707).

Creates, idempotently:
  * 5 MULTIVARIATE experiment flags, each control + one variant (50/50)
  * 6 metrics (5 occurrence + 1 mean)
  * 5 experiments, each with its metric(s) attached inline, then STARTED

Each experiment is shaped to land on one verdict of the guardian's ladder:
  pricing_layout  -> WINNER             quiz_timer     -> HARMFUL_VARIANT
  help_widget     -> SYSTEMIC_FAILURE   lesson_loading -> SEVERE_HARM (the mean metric)
  streak_reminder -> INCONCLUSIVE       (two goal metrics, no primary named in policy.yaml)

    python spikes/seed_lab.py            # plan only
    python spikes/seed_lab.py --apply    # create what is missing
    python spikes/seed_lab.py --start    # start every experiment that exists

Writes the id map to out/lab_ids.json. Production (121708 / kmU6...) is refused by name.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
KEY = os.environ["FLAGSMITH_API_KEY"]
MCP_URL = os.environ.get("FLAGSMITH_MCP_URL") or "https://mcp.flagsmith.com"
API_URL = "https://api.flagsmith.com"

PROJECT = 56888
ENV_KEY = "SJTZFtitdsoxVjYjbLuqp2"          # Development 121707
PROD_MARKERS = ("121708", "kmU6cCFCwkBgTHtW92DALh")

# ---------------------------------------------------------------- what to create
# slug: (name, event, aggregation, direction, expected_direction, description)
METRICS = {
    "subscription_started": ("subscription_started", "subscription_started", "occurrence", "up", "increase",
                             "A learner upgraded to Pro. Primary goal of the pricing-layout test."),
    "quiz_passed": ("quiz_passed", "quiz_passed", "occurrence", "up", "increase",
                    "A learner passed the quiz. Primary goal of the quiz-timer test."),
    "support_ticket_opened": ("support_ticket_opened", "support_ticket_opened", "occurrence", "down", "decrease",
                              "A learner clicked Contact support. Lower is better; declared a failure_rate "
                              "with an absolute ceiling in policy.yaml."),
    "lesson_load_ms": ("lesson_load_ms", "lesson_load_ms", "mean", "down", "decrease",
                       "Lesson load time in ms, the MEAN of a numeric event value. Lower is better."),
    "daily_return": ("daily_return", "daily_return", "occurrence", "up", "increase",
                     "A learner came back the next day."),
    "streak_continued": ("streak_continued", "streak_continued", "occurrence", "up", "increase",
                         "A learner kept the streak alive the same day."),
}

EXPERIMENTS = [
    {
        "slug": "winner",
        "flag": "pricing_layout",
        "initial_value": "monthly_first",
        "variants": [("Variant_1", "annual_first")],
        "name": "E1 pricing layout",
        "hypothesis": "Showing the annual plan first lifts upgrades. Expected verdict: WINNER.",
        "metrics": ["subscription_started"],
    },
    {
        "slug": "harmful",
        "flag": "quiz_timer",
        "initial_value": "none",
        "variants": [("Variant_1", "30")],
        "name": "E2 quiz timer",
        "hypothesis": "A 30-second timer raises the pass rate. Expected verdict: HARMFUL_VARIANT.",
        "metrics": ["quiz_passed"],
    },
    {
        "slug": "systemic",
        "flag": "help_widget",
        "initial_value": "link",
        "variants": [("Variant_1", "chat_hint")],
        "name": "E3 help widget",
        "hypothesis": "A chat hint deflects support tickets. Expected verdict: SYSTEMIC_FAILURE - "
                      "the ticket rate breaches its ceiling on control too.",
        "metrics": ["support_ticket_opened"],
    },
    {
        "slug": "severe",
        "flag": "lesson_loading",
        "initial_value": "eager",
        "variants": [("Variant_1", "prefetch")],
        "name": "E4 lesson loading",
        "hypothesis": "Prefetching the next lesson makes this one load faster. Expected verdict: "
                      "SEVERE_HARM, on the MEAN metric.",
        "metrics": ["lesson_load_ms"],
    },
    {
        "slug": "inconclusive",
        "flag": "streak_reminder",
        "initial_value": "none",
        "variants": [("Variant_1", "gentle")],
        "name": "E5 streak reminder",
        "hypothesis": "A gentle nudge brings learners back. Expected verdict: INCONCLUSIVE - two goal "
                      "metrics, neither named primary, and neither effect clears the bar.",
        "metrics": ["daily_return", "streak_continued"],
    },
]

OUT = ROOT / "out" / "lab_ids.json"


# ---------------------------------------------------------------- transports
class Mcp:
    def __init__(self, session):
        self.s = session

    async def call(self, name: str, args: dict):
        if any(m in json.dumps(args) for m in PROD_MARKERS):
            sys.exit(f"REFUSED: Production named in {name} args")
        res = (await self.s.call_tool(name, args)).model_dump(mode="json")
        if res.get("is_error"):
            raise RuntimeError(f"{name} failed: {json.dumps(res.get('content'))[:900]}")
        sc = res.get("structured_content")
        return sc if sc is not None else res


def mgmt(method: str, path: str, body=None):
    if any(m in path for m in PROD_MARKERS):
        sys.exit("REFUSED: Production named in path")
    req = urllib.request.Request(
        API_URL + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Api-Key {KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


# ---------------------------------------------------------------- steps
async def ensure_metrics(mcp: Mcp, apply: bool) -> dict[str, int]:
    have: dict[str, int] = {}
    page = 1
    while True:
        res = await mcp.call("list_metrics", {"environment_api_key": ENV_KEY, "page": page, "page_size": 100})
        for m in res.get("results", []):
            have[m["name"]] = m["id"]
        if not res.get("next"):
            break
        page += 1
    ids: dict[str, int] = {}
    for slug, (name, event, agg, direction, _expected, desc) in METRICS.items():
        if name in have:
            ids[slug] = have[name]
            print(f"  metric {name:24s} exists  id={have[name]}")
            continue
        if not apply:
            print(f"  metric {name:24s} WOULD CREATE ({agg}/{direction}, event {event})")
            continue
        # The MCP `create_metric` tool does not declare `definition`, so the server strips it and the
        # API answers 400 "This field is required." The Management API route takes the whole body.
        code, txt = mgmt("POST", f"/api/v1/environments/{ENV_KEY}/experiment-metrics/", {
            "name": name, "description": desc, "aggregation": agg, "direction": direction,
            "definition": {"event": event, "version": 1}})
        if code >= 300:
            raise RuntimeError(f"create metric {name} -> {code} {txt[:400]}")
        created = json.loads(txt)
        ids[slug] = created["id"]
        print(f"  metric {name:24s} CREATED id={created['id']} ({agg}/{direction})")
    return ids


async def ensure_flags(mcp: Mcp, apply: bool) -> dict[str, dict]:
    res = await mcp.call("list_project_features", {"project_pk": PROJECT, "page_size": 200})
    have = {f["name"]: f for f in res.get("results", [])}
    out: dict[str, dict] = {}
    for spec in EXPERIMENTS:
        name = spec["flag"]
        if name in have:
            f = have[name]
            print(f"  flag   {name:24s} exists  id={f['id']} mv="
                  f"{[(o.get('key'), o.get('string_value')) for o in f.get('multivariate_options', [])]}")
            out[name] = f
            continue
        if not apply:
            print(f"  flag   {name:24s} WOULD CREATE control={spec['initial_value']} "
                  f"variants={[v for _, v in spec['variants']]}")
            continue
        alloc = round(100 / (len(spec["variants"]) + 1), 2)
        created = await mcp.call("create_feature", {
            "project_pk": PROJECT, "name": name, "type": "MULTIVARIATE",
            "default_enabled": True, "initial_value": spec["initial_value"],
            "description": spec["hypothesis"],
            "multivariate_options": [
                {"type": "unicode", "string_value": value, "key": key,
                 "default_percentage_allocation": alloc}
                for key, value in spec["variants"]],
        })
        print(f"  flag   {name:24s} CREATED id={created['id']} mv="
              f"{[(o.get('key'), o.get('string_value'), o['id']) for o in created.get('multivariate_options', [])]}")
        out[name] = created
    return out


async def ensure_variant_keys(mcp: Mcp, flags: dict, apply: bool) -> None:
    """`create_feature` ignores `multivariate_options[].key` and stores null (B1 finding, still true).

    The key matters: the SDK sends an exposure only when `flag.variant` is set, and Flagsmith keys the
    results arms by it (`control`, `Variant_1`, ...). `update_feature_multivariate_option` does take it,
    so the key is set in a second pass. A null key here means no experiment data at all.
    """
    for spec in EXPERIMENTS:
        feature = flags.get(spec["flag"])
        if not feature:
            continue
        want = dict(spec["variants"])                      # key -> string_value
        by_value = {v: k for k, v in want.items()}
        for o in feature.get("multivariate_options", []):
            key = by_value.get(o.get("string_value"))
            if key is None or o.get("key") == key:
                continue
            if not apply:
                print(f"  key    {spec['flag']:24s} option {o['id']} WOULD SET key={key}")
                continue
            updated = await mcp.call("update_feature_multivariate_option", {
                "project_pk": PROJECT, "feature_pk": feature["id"], "id__path": o["id"],
                "feature": feature["id"], "type": o.get("type") or "unicode",
                "string_value": o.get("string_value"),
                "default_percentage_allocation": o.get("default_percentage_allocation") or 0.0,
                "key": key})
            o["key"] = updated.get("key")
            print(f"  key    {spec['flag']:24s} option {o['id']} key={updated.get('key')}")


async def ensure_experiments(mcp: Mcp, flags: dict, metrics: dict[str, int], apply: bool) -> dict[str, int]:
    res = await mcp.call("list_experiments", {"environment_api_key": ENV_KEY, "page_size": 100})
    have = {e["name"]: e for e in res.get("results", [])}
    out: dict[str, int] = {}
    for spec in EXPERIMENTS:
        name = spec["name"]
        if name in have:
            e = have[name]
            print(f"  exp    {name:24s} exists  id={e['id']} status={e.get('status')}")
            out[spec["slug"]] = e["id"]
            continue
        feature = flags.get(spec["flag"])
        if not feature:
            print(f"  exp    {name:24s} SKIPPED (flag not created yet)")
            continue
        mv = feature.get("multivariate_options", [])
        alloc = round(100 / (len(mv) + 1), 2)
        body = {
            "environment_api_key": ENV_KEY,
            "feature": feature["id"],
            "name": name,
            "hypothesis": spec["hypothesis"],
            "metrics": [{"metric": str(metrics[m]), "expected_direction": METRICS[m][4]}
                        for m in spec["metrics"] if m in metrics],
            "experiment_rollout": {
                "enabled": True,
                "rollout_percentage": 100.0,
                "feature_state_value": {"type": "string", "value": spec["initial_value"]},
                "multivariate_feature_state_values": [
                    {"multivariate_feature_option": o["id"], "percentage_allocation": alloc} for o in mv],
            },
        }
        if not apply:
            print(f"  exp    {name:24s} WOULD CREATE metrics={json.dumps(body['metrics'])}")
            continue
        created = await mcp.call("create_experiment", body)
        out[spec["slug"]] = created["id"]
        print(f"  exp    {name:24s} CREATED id={created['id']} metrics="
              f"{[(m.get('metric'), m.get('metric_name'), m.get('aggregation'), m.get('expected_direction')) for m in created.get('metrics', [])]}")
    return out


async def main() -> None:
    apply = "--apply" in sys.argv
    start = "--start" in sys.argv
    async with create_mcp_http_client(headers={"Authorization": f"Api-Key {KEY}"}) as http, \
            streamable_http_client(MCP_URL, http_client=http) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            mcp = Mcp(session)
            print(f"project {PROJECT} / Development {ENV_KEY}  apply={apply} start={start}\n")
            print("metrics")
            metrics = await ensure_metrics(mcp, apply)
            print("\nflags")
            flags = await ensure_flags(mcp, apply)
            print("\nvariant keys")
            await ensure_variant_keys(mcp, flags, apply)
            print("\nexperiments")
            exps = await ensure_experiments(mcp, flags, metrics, apply)

            if start and exps:
                print("\nstart")
                for spec in EXPERIMENTS:
                    eid = exps.get(spec["slug"])
                    if not eid:
                        continue
                    code, txt = mgmt("POST", f"/api/v1/environments/{ENV_KEY}/experiments/{eid}/start/")
                    try:
                        detail = json.loads(txt).get("status")
                    except ValueError:
                        detail = txt[:200]
                    print(f"  exp {eid} {spec['name']:24s} start -> {code} {detail}")

            if apply or start:
                OUT.parent.mkdir(exist_ok=True)
                OUT.write_text(json.dumps({
                    "project": PROJECT, "environment_api_key": ENV_KEY,
                    "metrics": metrics, "experiments": exps,
                    "flags": {n: {"id": f["id"], "initial_value": f.get("initial_value"),
                                  "multivariate_options": [{"id": o["id"], "key": o.get("key"),
                                                            "string_value": o.get("string_value")}
                                                           for o in f.get("multivariate_options", [])]}
                              for n, f in flags.items()},
                }, indent=2), encoding="utf-8")
                print(f"\nwrote {OUT}")


asyncio.run(main())
