"""Deterministic wording for proposals and alerts (Phase 2 section 6.10). Numbers come only from the verdict rows.

The LLM narrator (B7) may paraphrase around these, and `numbers_match` rejects any text whose numbers were not
produced by the formatters below.
"""
from __future__ import annotations

import re

from .stats import Verdict

DIRECTION_WORDS = {
    "increase": "higher is better", "decrease": "lower is better",
    "not_decrease": "guardrail: should not decrease", "not_increase": "guardrail: should not increase",
}


def pct(x: float, signed: bool = False) -> str:
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.2f}%"


def prob(x: float) -> str:
    return f"{x * 100:.1f}%"


def units(x: float) -> str:
    """A mean-family value, in the metric's own units. Fixed places, never exponent notation, so
    that `NUMBER` below can find it again and `numbers_match` stays able to check the narrator."""
    return f"{x:.4f}"


def value(row: dict, x: float) -> str:
    """Format a per-identity value the way its family means it.

    `rate_control`, `rate_arm` and `ceiling` are a proportion for an occurrence metric and a
    quantity in the metric's units for a mean one. Running a mean of 240 ms through `pct` prints
    "24000.00%", which is not merely ugly: `allowed_numbers` would then publish that string and
    `numbers_match` would reject the correct wording while accepting the wrong one.
    """
    return pct(x) if row.get("family", "proportion") == "proportion" else units(x)


def noun(row: dict) -> str:
    return "rate" if row.get("family", "proportion") == "proportion" else "value"


def _row(v: Verdict, arm: str | None = None, metric: str | None = None) -> dict | None:
    for r in v.rows:
        if (arm is None or r["arm"] == arm) and (metric is None or r["metric"] == metric):
            return r
    return None


def _went(row: dict) -> str:
    """'went down' for a value that fell, 'went up' for one that rose: the wording follows the data, not the goal."""
    return "went down" if row["rate_arm"] < row["rate_control"] else "went up"


def winner_lines(v: Verdict, min_identities: int) -> list[str]:
    lines = []
    guard = ", ".join(sorted({r["metric_name"] for r in v.rows if r["role"] == "guardrail"})) or "none"
    for arm in v.candidates:
        r = _row(v, arm, v.primary_metric)
        lines.append(f"Variation {arm} beat control on {r['metric_name']} ({DIRECTION_WORDS[r['direction']]}). "
                     f"The {noun(r)} {_went(r)} from {value(r, r['rate_control'])} to {value(r, r['rate_arm'])}. "
                     f"Lift {pct(r['lift'], True)}, 95% credible interval {pct(r['ci_low'], True)} to {pct(r['ci_high'], True)}, "
                     f"chance to beat control {prob(r['win_n'])}.")
    lines.append(f"Every arm has at least {min_identities} identities, sample ratio mismatch: "
                 f"{'unknown' if v.srm_warning is None else ('yes' if v.srm_warning else 'no')}, "
                 f"{v.comparisons} comparison{'s' if v.comparisons != 1 else ''} in this experiment, guardrails: {guard}.")
    lines.append("This does not show the effect will persist, and it does not compare variations with each other.")
    return lines


def harm_lines(v: Verdict) -> list[str]:
    lines = []
    for r in [x for x in v.rows if x["arm"] in v.harmful_arms and x["win_n"] <= _harm_cut(v)] or \
             [x for x in v.rows if x["arm"] in v.harmful_arms]:
        ceil = ""
        if r["ceiling"] is not None:
            ceil = f" Absolute ceiling {value(r, r['ceiling'])}: {'breached' if r['breach_arm'] else 'not breached'}."
        lines.append(f"Variation {r['arm']} looks worse than control on {r['metric_name']}: {value(r, r['rate_control'])} against "
                     f"{value(r, r['rate_arm'])}, lift {pct(r['lift'], True)}, interval {pct(r['ci_low'], True)} to {pct(r['ci_high'], True)}, "
                     f"chance it is better {prob(r['win_n'])}.{ceil}")
    lines.append(f"Safe state proposed: {v.safe_state}. Nothing has been changed.")
    return lines


def _harm_cut(v: Verdict) -> float:
    return v.thresholds.get("harm_max_win_probability", 1.0)


def not_actionable_line(v: Verdict) -> str:
    r = v.reasons[0] if v.reasons else {"text": "no reason recorded"}
    return f"{v.verdict.replace('_', ' ').lower()}: {r['text']}"


def metric_names(v: Verdict, ids: list[str]) -> str:
    names = {r["metric"]: r["metric_name"] for r in v.rows}
    return ", ".join(names.get(i, i) for i in ids)


def headline(v: Verdict) -> str:
    """Approval and alert text opens with CRITICAL when a critical metric is involved (slice section 3)."""
    return f"CRITICAL metric: {metric_names(v, v.critical_metrics)}" if v.critical_metrics else v.verdict.replace("_", " ").title()


def alert_text(v: Verdict, proposal_id: str | None, experiment_name: str) -> tuple[str, str]:
    title = f"{headline(v)}: {v.verdict.replace('_', ' ').lower()} in {experiment_name}"
    body = "\n".join(harm_lines(v) if v.verdict in ("SEVERE_HARM", "HARMFUL_VARIANT") else [not_actionable_line(v)])
    if proposal_id:
        body += f"\nA rollback proposal is waiting: run `guardian review {proposal_id}`."
    return title, body


# ---------------------------------------------------------------- number validation (used by the LLM narrator, B7)
NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?%?")


def allowed_numbers(v: Verdict) -> set[str]:
    out: set[str] = set()
    for r in v.rows:
        for key in ("rate_control", "rate_arm"):
            out.add(value(r, r[key]))
        out |= {pct(r["lift"], True), pct(r["ci_low"], True), pct(r["ci_high"], True), prob(r["win_n"])}
        if r["ceiling"] is not None:
            out.add(value(r, r["ceiling"]))
    out.add(str(v.comparisons))
    return out


def numbers_match(text: str, v: Verdict, extra: set[str] | None = None) -> bool:
    allowed = allowed_numbers(v) | (extra or set())
    return all(n in allowed or n.lstrip("+-") in {a.lstrip("+-") for a in allowed} for n in NUMBER.findall(text))
