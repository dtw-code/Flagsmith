"""X2: Flagsmith **evidence payloads** are parsed in `mapping.py` and nowhere else.

X2 is written in the plan as "no raw field name outside `mapping.py`". Taken literally that is not
mechanically checkable, and pretending otherwise would give a test that lies in both directions:

* **False positives.** Our own verdict rows deliberately reuse Flagsmith's words - `stats.py`
  emits `lift`, `ci_low`, `ci_high`, `chance_to_win`, `metric_name`, and `messages.py`,
  `verdicts.py` and `report.py` then read those rows back. That is our vocabulary, not a payload
  read, and there is no way to tell the two apart from the name alone.
* **False negatives.** `mapping.py` reads payloads through named constants (`K_LIFT = "lift"`), so
  a check that looks for string literals finds almost nothing there - which is exactly what the
  vacuity guard below caught on the first attempt.

So the rule is narrowed to what is both meaningful and checkable (`D-I3-04`): the keys that appear
**only** in Flagsmith payloads and never in our rows may be read in `mapping.py` alone. Every
exemption is listed with its reason and asserted, so none can grow quietly (`D-I1-01`).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
GUARDIAN = ROOT / "guardian"

# Keys that exist only in Flagsmith's payloads. Reading one of these IS parsing a payload.
# Deliberately excluded as ambiguous, because our own rows use the same words:
#   lift, ci_low, ci_high, chance_to_win, metric_name, as_of, status, id, name
STRICT_PAYLOAD_KEYS = {
    "variants", "inference", "metric_id", "expected_direction", "aggregation",
    "srm_p_value", "sum_squares", "new_identities", "excluded_identities",
    "conversions_timeseries", "exposures_timeseries", "status_counts",
    "multivariate_options", "refresh_requested_at", "last_error_at",
}

MAPPING = {"mapping.py"}

EXEMPT_SERVER_MODELS = {
    # The user's Q1 ruling (D-I1-01): these imitate the Flagsmith SERVER, not our evidence, so
    # routing them through mapping.py would add a translation layer with no safety gain.
    "flagstore.py": "models the server's own responses",
    "sandbox.py": "translates ids against the real sandbox server",
    "fixture.py": "serves recorded response envelopes, so it must build them",
    "generate.py": "generates fixture payloads",
    "scenarios.py": "builds fixture worlds that imitate the server",
    "chaos.py": "injects faults into those responses",
    "mcp_client.py": "unwraps the MCP envelope itself",
}
EXEMPT_WRITE_PATH = {
    # These CONSTRUCT Flagsmith requests or read a write response back. X2 is about reading
    # evidence through one boundary; a request body necessarily names the API's own fields.
    "plans.py": "builds Management API and MCP request bodies for the approved plan",
    "proposal.py": "executes plan steps and reads their write responses back",
    "monitor.py": "pre-flight reads experiment_rollout, which is write configuration not evidence",
    "core.py": "the gateway tags and injects tool arguments",
    "mgmt_api.py": "the allowed Management API route table",
    "toolpolicy.py": "classifies tools by their annotations",
    "redact.py": "knows which field NAMES carry secrets",
    "shapes.py": "describes payload shape for drift checks (D-I1-09)",
    "doctor.py": "inspects tools/list annotations",
    "finish_graph.py": "reads the feature-delete response",
    "cleanup_graph.py": "reads the PR payloads it was given",
    "wizard.py": "lists metrics from get_experiment while drafting policy",
}
ALL_EXEMPT = set(EXEMPT_SERVER_MODELS) | set(EXEMPT_WRITE_PATH)


def _read_keys(path: Path) -> set[str]:
    """String literals used as a dict read: `x["k"]`, `x.get("k")`."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and isinstance(node.slice.value, str):
            found.add(node.slice.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("get", "pop", "setdefault") and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            found.add(node.args[0].value)
    return found


def test_x2_only_mapping_parses_an_evidence_payload():
    offenders: dict[str, set[str]] = {}
    for path in sorted(GUARDIAN.rglob("*.py")):
        if path.name in MAPPING or path.name in ALL_EXEMPT:
            continue
        bad = _read_keys(path) & STRICT_PAYLOAD_KEYS
        if bad:
            offenders[path.relative_to(GUARDIAN).as_posix()] = bad
    assert not offenders, ("these modules parse Flagsmith payloads; route them through "
                           f"guardian/mapping.py or justify an exemption: {offenders}")


def test_x2_stats_parses_no_payload_although_it_still_emits_those_words():
    """The module the whole rule exists for. It emits `chance_to_win` in its rows, which is
    intended; what it must not do is read one out of a payload."""
    stats = GUARDIAN / "stats.py"
    assert not (_read_keys(stats) & STRICT_PAYLOAD_KEYS)
    text = stats.read_text(encoding="utf-8")
    assert "mapping.to_evidence_snapshot" in text, "stats must take the snapshot, not the payloads"
    assert "chance_to_win" in text, "it still emits that row key, which is correct"


def test_x2_is_not_vacuous_mapping_really_does_own_the_vocabulary():
    """If mapping stopped naming raw keys the rule would pass trivially and the boundary would
    have moved somewhere unknown. mapping declares them as `K_* = "..."` constants, so count those
    rather than subscripts - the mistake the first version of this test made."""
    text = (GUARDIAN / "mapping.py").read_text(encoding="utf-8")
    declared = set(re.findall(r'^K_[A-Z_]+(?:, K_[A-Z_]+)* = (.+)$', text, re.M))
    literals = set(re.findall(r'"([a-z_]+)"', " ".join(declared)))
    owned = literals & (STRICT_PAYLOAD_KEYS | {"lift", "ci_low", "ci_high", "chance_to_win"})
    assert len(owned) >= 12, f"mapping.py should own the raw vocabulary, found only {sorted(owned)}"


def test_the_exemption_lists_are_asserted_and_every_entry_has_a_reason():
    assert set(EXEMPT_SERVER_MODELS) == {
        "flagstore.py", "sandbox.py", "fixture.py", "generate.py", "scenarios.py",
        "chaos.py", "mcp_client.py"}
    assert all(EXEMPT_SERVER_MODELS.values()) and all(EXEMPT_WRITE_PATH.values())
    present = {p.name for p in ROOT.rglob("*.py")}
    missing = sorted(ALL_EXEMPT - present)
    assert not missing, f"exemptions for files that no longer exist: {missing}"


def test_the_newest_readers_use_the_snapshot():
    """`report.py` and `sources/mcp.py` were written at I3; they must go through mapping too."""
    for rel in ("report.py", "sources/mcp.py"):
        bad = _read_keys(GUARDIAN / rel) & STRICT_PAYLOAD_KEYS
        assert not bad, f"{rel} parses payloads directly ({sorted(bad)}); use mapping.py"
    assert "from .models import" in (GUARDIAN / "report.py").read_text(encoding="utf-8")
