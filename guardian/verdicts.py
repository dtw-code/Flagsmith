"""The verdict table: the ladder's reading of evidence, over fixtures or over live Flagsmith data.

Three sources end up in the same evaluator, which is the point - a verdict must not depend on where
the evidence came from:

* `table()`     - the dummy scenarios plus two recorded real payloads (the B2 deliverable).
* `live_rows()` - evidence fetched from Flagsmith now (I5). The ladder is unchanged; only the
                  source differs, so a disagreement between the two is a real bug.
* `detail()` / `live_detail()` - the per-metric numbers behind each verdict. This is the artefact a
                  person reads to approve the thresholds, so it prints what was compared against
                  what, not just the outcome.

**Nothing here decides anything.** Every verdict comes from `stats.evaluate` (rule 4).
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from . import stats
from .policy import Policy, load

ROOT = Path(__file__).resolve().parent.parent


def dummy_files() -> list[Path]:
    """Every ladder fixture: the demo world (E) and the mean-family scenarios (M).

    `sources/fixture.py` globs `E*.json` alone, because that set IS the demo world it serves. The
    verdict table is a different question - it asks what the ladder makes of each recorded payload -
    so it reads both, and each M fixture brings the policy it needs (D-N-05).
    """
    d = ROOT / "fixtures" / "dummy"
    return sorted([*d.glob("E*.json"), *d.glob("M*.json")])


def fixture_policy(path: Path, policy: Policy) -> Policy:
    """`policy.yaml`, with whatever the fixture declares it needs in `policy_overrides`.

    A scenario that only reaches its verdict under a different threshold has to say so somewhere.
    It used to be said in code - `replace(policy, confirmation_cycles=2) if sid == "E14"` in three
    places - which meant the fixture and its policy lived apart and a second such scenario needed a
    second special case. Now the fixture carries it, and the mean-family scenarios use the same door
    to switch `supported_aggregations` on without widening the repo's approved policy.
    """
    ov = (json.loads(path.read_text(encoding="utf-8")).get("policy_overrides") or {}).items()
    # Tuple-typed policy fields arrive from JSON as lists; everything else is already the right type.
    return replace(policy, **{k: tuple(v) if isinstance(getattr(policy, k), tuple) else v for k, v in ov})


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


def _row(rid: str, source: str, v, expected=None) -> dict:
    return {"id": rid, "source": source, "verdict": v.verdict, "priority": v.priority,
            "next": v.next_node, "candidates": v.candidates, "alert": v.alert,
            "reasons": v.codes(), "expected": expected}


def live_rows(evidence_by_id: dict[int, dict], policy: Policy | None = None) -> list[dict]:
    """The ladder over evidence just fetched from Flagsmith (I5).

    `evidence_by_id` is what `McpResultsSource.fetch_evidence` returns, keyed by experiment id.
    An experiment whose results are not computed yet is NOT skipped: the ladder's own
    integrity gates are what should report that, and silently dropping it would hide the case.
    """
    policy = policy or load(ROOT / "policy.yaml")
    return [_row(f"live-{eid}", "live", stats.evaluate(ev, policy))
            for eid, ev in sorted(evidence_by_id.items())]


def table(policy: Policy | None = None) -> list[dict]:
    policy = policy or load(ROOT / "policy.yaml")
    out = []
    for p in dummy_files():
        prior = 0
        pol = fixture_policy(p, policy)
        for sid, i, ev, exp in dummy_steps(p):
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
    for p in dummy_files():
        pol = fixture_policy(p, policy)
        prior = 0
        for sid, i, ev, exp in dummy_steps(p):
            # Every step is evaluated so `prior_consecutive` accumulates exactly as it does in
            # `table()` and in the monitor; only the chosen step is printed. Before fixtures carried
            # their own policy this loop used the base policy and no prior count, so a multi-cycle
            # scenario was shown under thresholds it never runs under: E14's confirmed winner read as
            # a winner here only because `confirmation_cycles` was silently 1 in this view and 2
            # everywhere else. This is the artefact a person signs thresholds off against, so the
            # numbers in it have to come from the policy the scenario actually runs under.
            v = stats.evaluate(ev, pol, prior_consecutive=prior)
            prior = prior + 1 if v.winner_seen else 0
            if sid == "E14" and i != 1:
                continue
            lines.extend(explain(sid, v))
    return "\n".join(lines)


def explain(label: str, v) -> list[str]:
    """One verdict, with every number the ladder compared and every reason it recorded.

    Returns lines rather than printing, so the same view serves the fixture review, the live
    review and any test that wants to assert on what a person would actually see.
    """
    out = [f"{label}: {v.verdict} ({v.priority}) -> {v.next_node}"
           + (f"  candidates={v.candidates}" if v.candidates else "")
           + ("  ALERT" if v.alert else "")]
    if v.primary_metric is not None:
        out.append(f"    primary metric: {v.primary_metric}")
    for r in v.rows:
        # A proportion row keeps the Wilson wording it has always had; a mean row says `bound_`,
        # because the number is the end of a mean's interval and calling it Wilson would misname it.
        word = "wilson" if r.get("family", "proportion") == "proportion" else "bound"
        ceil = (f" ceiling={r['ceiling']:.3f} {word}_arm={r['bound_arm']:.4f}"
                f" {word}_ctrl={r['bound_control']:.4f}"
                + ("  BREACH" if r.get("breach_arm") else "")) if r["ceiling"] is not None else ""
        inf = (f"lift={r['lift']:+.3f} ci=[{r['ci_low']:+.3f},{r['ci_high']:+.3f}] "
               f"chance={r['chance_to_win']:.3f} win_n={r['win_n']:.3f}"
               if r.get("win_n") is not None else "inference not computed yet")
        # Say so when the numbers are ours rather than Flagsmith's: this view is what a person reads
        # to approve a threshold, and the provenance of a number is part of what they are approving.
        src = "" if r.get("inference_source", "flagsmith") == "flagsmith" else "  [computed by guardian]"
        out.append(f"    metric {r['metric']} {r['metric_name']} [{r['direction']}, {r['role']}] "
                   f"{r['arm']}: n={r['n_control']}/{r['n_arm']} "
                   f"{r['rate_control']:.4f} -> {r['rate_arm']:.4f} {inf}{ceil}{src}")
    for rs in v.reasons:
        out.append(f"    - {rs['code']}: {rs['text']}")
    return out


def live_detail(evidence_by_id: dict[int, dict], policy: Policy | None = None) -> str:
    """The threshold-review view over live evidence (I5).

    This is what a person signs off: every live experiment, the numbers behind its verdict, and
    the reason codes. Read it next to `policy.yaml` - a threshold nobody can point at in this
    output is a threshold nobody has approved.
    """
    policy = policy or load(ROOT / "policy.yaml")
    out = []
    for eid, ev in sorted(evidence_by_id.items()):
        out.extend(explain(f"experiment {eid}", stats.evaluate(ev, policy)))
        out.append("")
    return "\n".join(out)
