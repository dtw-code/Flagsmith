"""Verdict table over the dummy and real fixtures (B2 deliverable)."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from . import stats
from .policy import Policy, load

ROOT = Path(__file__).resolve().parent.parent


def dummy_steps(path: Path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    for i, st in enumerate(doc["steps"]):
        res, expo = st["results"]["results"], st["exposures"]["exposures"]
        now = (stats.parse_ts(res["as_of"]) + timedelta(minutes=2)).isoformat() if res else "2026-11-25T12:02:00+00:00"
        yield doc["scenario"], i, {"experiment": doc["get_experiment"], "results": res, "exposures": expo, "now": now}, st.get("expected", {})


def real_evidence(exp_id: int) -> dict:
    d = ROOT / "fixtures" / "real"
    sc = lambda n: json.loads((d / n).read_text(encoding="utf-8"))["structured_content"]
    res = sc(f"call_get_experiment_results_{exp_id}.json")["results"]
    expo = sc(f"call_get_experiment_exposures_{exp_id}.json")["exposures"]
    now = (stats.parse_ts(res["as_of"]) + timedelta(minutes=2)).isoformat() if res else "2026-11-25T12:00:00+00:00"
    return {"experiment": sc(f"call_get_experiment_{exp_id}.json"), "results": res, "exposures": expo, "now": now}


def table(policy: Policy | None = None) -> list[dict]:
    policy = policy or load(ROOT / "policy.yaml")
    out = []
    for p in sorted((ROOT / "fixtures" / "dummy").glob("E*.json")):
        prior = 0
        for sid, i, ev, exp in dummy_steps(p):
            pol = replace(policy, confirmation_cycles=2) if sid == "E14" else policy   # cycle-stability scenario
            v = stats.evaluate(ev, pol, prior_consecutive=prior)
            out.append({"id": f"{sid}.{i + 1}" if sid == "E14" else sid, "source": "dummy", "verdict": v.verdict,
                        "priority": v.priority, "next": v.next_node, "candidates": v.candidates, "alert": v.alert,
                        "reasons": v.codes(), "expected": exp.get("verdict")})
            prior = prior + 1 if v.winner_seen else 0
    for exp_id in (438, 410):
        v = stats.evaluate(real_evidence(exp_id), policy)
        out.append({"id": f"real-{exp_id}", "source": "real", "verdict": v.verdict, "priority": v.priority,
                    "next": v.next_node, "candidates": v.candidates, "alert": v.alert, "reasons": v.codes(), "expected": None})
    return out


def render(rows: list[dict]) -> str:
    head = f"{'id':9} {'verdict':17} {'prio':6} {'next node':24} {'alert':5} reasons"
    lines = [head, "-" * len(head)]
    for r in rows:
        lines.append(f"{r['id']:9} {r['verdict']:17} {r['priority']:6} {r['next']:24} {str(r['alert']):5} "
                     f"{','.join(r['reasons'])}" + (f"  cand={r['candidates']}" if r["candidates"] else ""))
    return "\n".join(lines)


def detail(policy: Policy | None = None) -> str:
    """Per metric and arm numbers behind every verdict, for the human threshold review."""
    policy = policy or load(ROOT / "policy.yaml")
    lines = []
    for p in sorted((ROOT / "fixtures" / "dummy").glob("E*.json")):
        for sid, i, ev, exp in dummy_steps(p):
            if sid == "E14" and i != 1:
                continue
            v = stats.evaluate(ev, policy)
            lines.append(f"{sid}: {v.verdict} ({v.priority})")
            for r in v.rows:
                ceil = f" ceiling={r['ceiling']:.3f} wilson_arm={r['wilson_low_arm']:.4f} wilson_ctrl={r['wilson_low_control']:.4f}" if r["ceiling"] else ""
                lines.append(f"    {r['metric_name']} [{r['direction']}, {r['role']}] {r['arm']}: "
                             f"{r['rate_control']:.4f} -> {r['rate_arm']:.4f} lift={r['lift']:+.3f} "
                             f"ci=[{r['ci_low']:+.3f},{r['ci_high']:+.3f}] chance={r['chance_to_win']:.3f} "
                             f"win_n={r['win_n']:.3f}{ceil}")
            for rs in v.reasons:
                lines.append(f"    - {rs['code']}: {rs['text']}")
    return "\n".join(lines)
