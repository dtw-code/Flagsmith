"""S3 (milestone I4): which direction is `chance_to_win` reported in?

Records the raw evidence for the two experiments the person created in the Flagsmith UI and runs
the real `stats.evaluate` over it under BOTH candidate semantics. The decrease metric is what
separates them: for an `increase` metric "probability the variant is better" and "probability the
metric is higher" are the same sentence (I3), so no amount of increase-metric traffic can settle it.

Read-only. Uses the broker, so no credential is read from `.env` by this script (rule 6).

    python spikes/s3_semantics.py 661 657
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian import mapping, stats                                    # noqa: E402
from guardian.gateway.mcp_client import McpTransport                   # noqa: E402
from guardian.policy import load as load_policy                        # noqa: E402
from guardian.setup.broker import Broker, is_interactive               # noqa: E402
from guardian.setup.config import load as load_config                  # noqa: E402
from guardian.setup.store import SecretStore                           # noqa: E402
from guardian.sources.mcp import McpResultsSource                      # noqa: E402

SEMANTICS = ("good_direction", "metric_higher")


def record(ids: list[int]) -> dict[int, dict]:
    cfg = load_config(root=ROOT)
    broker = Broker(store=SecretStore(path=ROOT / ".env"), interactive=is_interactive())
    key = broker.require("FLAGSMITH_API_KEY", "record the S3 evidence")
    transport = McpTransport(os.environ.get("FLAGSMITH_MCP_URL", "") or cfg.flagsmith.mcp_url, key)
    out = {}
    try:
        src = McpResultsSource(transport=transport, project_id=cfg.flagsmith.project_id)
        now = datetime.now(timezone.utc).isoformat()
        wanted = {s.experiment_id: s for s in src.discover_experiments(cfg.flagsmith.project_id)}
        for eid in ids:
            s = wanted.get(eid)
            if s is None:
                print(f"experiment {eid} not found in the project listing")
                continue
            out[eid] = src.fetch_evidence(s, now=now)
        for e in src.errors:
            print(f"error: {e}")
    finally:
        transport.close()
    return out


def describe(evidence: dict) -> None:
    snap = mapping.to_evidence_snapshot(evidence)
    print(f"  status {snap.experiment.status}  feature {snap.experiment.feature_name}")
    for m in snap.metrics:
        print(f"  metric {m.metric_id} {m.metric_name}  expected {m.expected_direction}")
        c = m.control
        if c:
            print(f"    control    n={c.n:<6} sum={c.total:<7} value={c.metric_value:.4%}")
        for t in m.treatments:
            print(f"    {str(t.variation):<10} n={t.n:<6} sum={t.total:<7} value={t.metric_value:.4%}")
            if t.has_inference:
                print(f"               lift={t.lift:+.4f} ci=[{t.ci_low:+.4f},{t.ci_high:+.4f}] "
                      f"chance_to_win={t.win_probability:.4f}")
            else:
                print("               inference not computed yet")


def main(ids: list[int]) -> int:
    base = load_policy(ROOT / "policy.yaml")
    recorded = record(ids)
    for eid, evidence in recorded.items():
        path = ROOT / "fixtures" / "real" / f"i4_s3_evidence_{eid}.json"
        path.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        print(f"\n=== experiment {eid} -> {path.name}")
        describe(evidence)
        for sem in SEMANTICS:
            v = stats.evaluate(evidence, replace(base, win_probability_semantics=sem))
            rows = [r for r in v.rows if r.get("win_n") is not None]
            shown = ", ".join(f"{r['arm']}: lift_n={r['lift_n']:+.4f} win_n={r['win_n']:.4f}"
                              for r in rows)
            print(f"  [{sem:<14}] verdict={v.verdict:<18} codes={sorted(v.codes())}")
            if shown:
                print(f"                   {shown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main([int(x) for x in sys.argv[1:]] or [661, 657]))
