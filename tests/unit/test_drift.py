"""I3 contract test: the live responses must keep the same key structure as `fixtures/real/`.

The check compares *shapes*, not values, so new experiments and changed numbers are not drift
while a renamed or vanished field is. Driven here through `FixtureTransport`, so it needs no
network - and with a planted difference, so a clean result elsewhere means something.
"""
from __future__ import annotations

import json
from pathlib import Path

from guardian import doctor
from guardian.gateway.mcp_client import FixtureTransport
from guardian.sources.mcp import McpResultsSource

ROOT = Path(__file__).resolve().parent.parent.parent
REAL = ROOT / "fixtures" / "real"
PROJECT = 55611


def _source(fixtures: Path | None = None) -> McpResultsSource:
    return McpResultsSource(transport=FixtureTransport(fixtures or REAL), project_id=PROJECT)


def test_the_recorded_payloads_do_not_drift_from_themselves():
    """A sanity floor: replaying the fixtures must agree with the fixtures."""
    src = _source()
    key = FixtureTransport(REAL).exp_env_key
    rows = doctor.check_drift(src, project_id=PROJECT, env_api_key=key)
    failed = [(n, m) for n, ok, m in rows if not ok]
    assert not failed, f"the fixtures disagree with themselves: {failed}"
    assert len(rows) == 3 and all("skipped" not in m for _, _, m in rows), rows


def test_drift_is_actually_detected_when_a_field_disappears(tmp_path):
    """Non-vacuous: drop a key from the recorded copy and the check must say so."""
    for name in ("meta.json", "tools_list.json", "call_list_organizations.json",
                 "call_list_project_environments.json", "call_list_experiments.json"):
        (tmp_path / name).write_text((REAL / name).read_text(encoding="utf-8"), encoding="utf-8")

    doc = json.loads((tmp_path / "call_list_organizations.json").read_text(encoding="utf-8"))
    sc = doc.get("structured_content", doc)
    removed = None
    for row in (sc.get("results") or sc.get("result") or []):
        if isinstance(row, dict) and row:
            removed = sorted(row)[0]
            row.pop(removed)
            break
    assert removed, "the fixture had no field to remove, so this test would prove nothing"
    (tmp_path / "call_list_organizations.json").write_text(json.dumps(doc), encoding="utf-8")

    # live = the pristine recording, recorded = the damaged copy
    rows = doctor.check_drift(_source(), project_id=PROJECT, fixtures=tmp_path)
    by = {n: (ok, m) for n, ok, m in rows}
    assert by["drift_list_organizations"][0] is False, "a removed field must be reported as drift"
    assert "difference" in by["drift_list_organizations"][1]


def test_changed_numbers_are_not_drift(tmp_path):
    """Shape, not values: a different conversion count must NOT be reported."""
    for name in ("meta.json", "tools_list.json", "call_list_organizations.json",
                 "call_list_project_environments.json", "call_list_experiments.json"):
        (tmp_path / name).write_text((REAL / name).read_text(encoding="utf-8"), encoding="utf-8")
    p = tmp_path / "call_list_organizations.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    sc = doc.get("structured_content", doc)
    for row in (sc.get("results") or sc.get("result") or []):
        if isinstance(row, dict) and "id" in row:
            row["id"] = 999999
            break
    p.write_text(json.dumps(doc), encoding="utf-8")
    rows = doctor.check_drift(_source(), project_id=PROJECT, fixtures=tmp_path)
    by = {n: ok for n, ok, _ in rows}
    assert by["drift_list_organizations"] is True, "a changed value is not a shape change"


def test_a_failed_live_call_is_reported_not_swallowed():
    class Broken:
        def call(self, tool, args=None):
            from guardian.sources.base import err
            return err(401, "Unauthorized", "Valid Master API Key not found.")

    rows = doctor.check_drift(Broken(), project_id=PROJECT, env_api_key="k")
    assert all(not ok for _, ok, _ in rows)
    assert all("live call failed" in m for _, _, m in rows)


def test_missing_inputs_skip_cleanly_rather_than_failing():
    rows = doctor.check_drift(_source(), project_id=None, env_api_key=None)
    by = {n: (ok, m) for n, ok, m in rows}
    assert by["drift_list_project_environments"] == (True, "skipped: no project id")
    assert by["drift_list_experiments"][0] is True and "skipped" in by["drift_list_experiments"][1]
