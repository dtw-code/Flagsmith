"""B9: the scenario runner, the chaos harness (and proof that the harness can actually catch something), and the README."""
import json
import re
from pathlib import Path

import pytest

from guardian import chaos, cli, scenarios
from guardian.graphs.monitor import run_monitor
from guardian.review import run_review
from guardian.store import db

ROOT = Path(__file__).resolve().parent.parent.parent


def test_every_scenario_is_listed_and_resolves_by_id_and_by_name():
    assert list(scenarios.SCENARIOS) == [f"S{i}" for i in range(1, 15)]
    for sid, (name, title, fn) in scenarios.SCENARIOS.items():
        assert scenarios.resolve(sid) == sid and scenarios.resolve(name) == sid and scenarios.resolve(sid.lower()) == sid
    assert scenarios.resolve("nonsense") is None
    assert scenarios.run(["list"]) == 0 and scenarios.run(["nope"]) == 2


# The scenarios cheap enough to run in-process here. The rest need real subprocesses or git
# worktrees and are covered only by `guardian demo run all` - see PYTEST_ONLY/RUNNER_ONLY below.
PYTEST_ONLY = ["S1", "S4", "S5", "S6", "S7", "S9"]
RUNNER_ONLY = {
    "S2": "two winners: drives the full proposal graph twice",
    "S3": "lower-better win: full proposal graph",
    "S8": "rejections at A1/A2/A3: needs the cleanup worktree",
    "S10": "cleanup then PR: real git worktree plus the demo app's own test run",
    "S11": "red tests: same, with a deliberately failing build",
    "S12": "flag deletion: full chain through finish",
    "S13": "crash safety: kill -9 through the real command line",
    "S14": "audit: the whole story end to end",
}


def test_the_pytest_subset_and_the_runner_only_set_together_cover_every_scenario():
    """D-I1-05. This file is NOT the S1-S14 lock, although its name suggests it.

    It parametrises six scenarios; the other eight run only under `guardian demo run all`.
    That gap was invisible until I1, so this test makes it explicit: adding a scenario to
    scenarios.SCENARIOS fails here until someone says which gate covers it.
    """
    covered = set(PYTEST_ONLY) | set(RUNNER_ONLY)
    registered = set(scenarios.SCENARIOS)
    assert covered == registered, (
        "every scenario must be named in PYTEST_ONLY or RUNNER_ONLY. "
        f"unlisted: {sorted(registered - covered)}; stale: {sorted(covered - registered)}"
    )
    assert not (set(PYTEST_ONLY) & set(RUNNER_ONLY)), "a scenario cannot be in both sets"


@pytest.mark.parametrize("sid", PYTEST_ONLY)
def test_fast_scenarios_pass(sid, tmp_path, monkeypatch):
    monkeypatch.setattr(scenarios, "ROOT", tmp_path)                  # keep the worlds out of the project folder
    monkeypatch.setattr(scenarios, "DEMO_ROOT", "worlds")
    res = scenarios.run_scenario(sid)
    assert res.ok, (res.error, [(c.name, c.detail) for c in res.checks if not c.ok])
    assert len(res.checks) >= 2


def test_a_scenario_cannot_reach_real_services(tmp_path, monkeypatch):
    for k in ("FLAGSMITH_API_KEY", "GITHUB_TOKEN", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(k, "real-looking-value-0123456789")
    monkeypatch.setenv("GITHUB_MODE", "real")
    monkeypatch.setenv("FLAG_BACKEND", "sandbox")
    import os
    with scenarios.world("probe", root=tmp_path):
        assert not any(os.environ.get(k) for k in ("FLAGSMITH_API_KEY", "GITHUB_TOKEN", "OPENROUTER_API_KEY"))
        assert (os.environ["GITHUB_MODE"], os.environ["FLAG_BACKEND"], os.environ["RESULTS_SOURCE"], os.environ["CODER"]) == ("fake", "fake", "fixtures", "scripted")
        assert Path.cwd() == (tmp_path / "probe").resolve()
    assert os.environ["GITHUB_MODE"] == "real" and os.environ["FLAGSMITH_API_KEY"]              # restored afterwards
    assert Path.cwd() != (tmp_path / "probe").resolve()


def test_a_crashing_scenario_is_reported_as_failing_with_the_reason(monkeypatch):
    def boom(c):
        raise RuntimeError("something broke")
    monkeypatch.setitem(scenarios.SCENARIOS, "S5", ("harm_noncritical", "x", boom))
    res = scenarios.run_scenario("S5")
    assert not res.ok and "RuntimeError: something broke" in res.error
    assert "FAIL" in scenarios.render([res])


# ------------------------------------------------------------------------------------ chaos
def test_chaos_is_deterministic_and_keeps_every_invariant(tmp_path, monkeypatch):
    monkeypatch.setattr(scenarios, "ROOT", tmp_path)
    monkeypatch.setattr(scenarios, "DEMO_ROOT", "worlds")
    a = [chaos.run_one(i, seed=5) for i in range(12)]
    b = [chaos.run_one(i, seed=5) for i in range(12)]
    assert [(r["exp"], r["fault"], r["status"]) for r in a] == [(r["exp"], r["fault"], r["status"]) for r in b]      # same seed, same faults
    assert [r for r in a if r["violations"]] == []
    assert len({r["fault"].split(":")[0] for r in a}) >= 5                                                          # it really varies


def test_the_chaos_checks_are_not_vacuous(tmp_path):
    """Break the world on purpose and make sure each invariant notices."""
    import os
    with scenarios.world("meta", root=tmp_path):
        c = scenarios.Ctx(False)
        rt, chan = c.runtime(cycles=2, advance=True)
        run_monitor(rt)
        conn = c.conn()
        pid = c.pid(conn, 9001)
        rt, chan = c.runtime([scenarios.approve(9001)])
        assert run_review(rt, pid, checkpoint_path=os.environ["CHECKPOINT_DB_PATH"])["outcome"] == "verified"
        probe = lambda e, i: rt.prober.store.served(e, i)                                                          # noqa: E731
        assert chaos._violations(c, conn, pid, 9001, "buy_now", probe) == []
        assert any(v.startswith("I4") for v in chaos._violations(c, conn, pid, 9001, "something_else", probe))   # VERIFIED but not what was approved
        store_file = Path(os.environ["FAKE_STORE_PATH"])
        d = json.loads(store_file.read_text())
        d["effects"]["experiment_complete"] = 2
        store_file.write_text(json.dumps(d))
        assert any(v.startswith("I2") for v in chaos._violations(c, conn, pid, 9001, "buy_now", probe))           # a write took effect twice
        d["effects"]["experiment_complete"] = 1
        store_file.write_text(json.dumps(d))
        conn.execute("DELETE FROM approvals WHERE proposal_id=?", (pid,))
        assert any(v.startswith("I1") for v in chaos._violations(c, conn, pid, 9001, "buy_now", probe))           # a write with no approval
        conn.execute("UPDATE proposals SET status='SHIFTING' WHERE proposal_id=?", (pid,))
        assert any(v.startswith("I3") for v in chaos._violations(c, conn, pid, 9001, None, probe))                # stuck half way


# ---------------------------------------------------------------------------- README and docs
# The user-facing docs are README.md plus docs/*.md (docs/dev/ is build history and is not checked).
# Every command they print must exist, every scenario must be described somewhere, and every
# environment key they name in backticks must be in .env.example.
DOC_FILES = ["README.md", "docs/RUNBOOK.md", "docs/CONFIGURATION.md", "docs/TESTING.md", "docs/PROMPTS.md",
             "docs/ARCHITECTURE.md", "docs/TEST_READINESS_PROMPT.md"]
STATE_WORDS = ("GUARDIAN_MODE", "PENDING_APPROVAL", "APPROVED", "SHIFTING", "APPLIED", "VERIFIED", "CLEANUP_OFFERED",
               "CLEANUP_RUNNING", "PR_PENDING_APPROVAL", "PR_RAISED", "PR_MERGED", "FLAG_DELETED", "REJECTED",
               "SUPERSEDED", "PARTIAL", "FAILED", "UNVERIFIED", "SIMULATED", "DATA_UNTRUSTED", "SYSTEMIC_FAILURE",
               "DELETE", "HIGH", "MIT")


def _docs() -> dict[str, str]:
    out = {}
    for rel in DOC_FILES:
        f = ROOT / rel
        assert f.exists(), f"{rel} is linked from the docs set but does not exist"
        out[rel] = f.read_text(encoding="utf-8")
    return out


def test_every_command_in_the_docs_exists():
    docs = _docs()
    text = "\n".join(docs.values())
    commands = re.findall(r"-m guardian ([a-z\-]+)(?: ([a-z\-]+))?", text)
    assert len(commands) >= 15
    known = set(re.findall(r"(?:^|\| )([a-z\-]+)(?= |\[|$)", cli.USAGE.replace("usage: guardian ", "")))
    for cmd, sub in commands:
        assert cmd in known, f"the docs use `guardian {cmd}` which the CLI does not list"


def test_every_scenario_is_described_in_the_docs():
    text = "\n".join(_docs().values())
    for sid, (name, _, _) in scenarios.SCENARIOS.items():
        assert f"| {sid} |" in text, f"the docs do not describe {sid}"
        assert name in text, f"the docs do not name scenario {name}"


def test_the_readme_starts_a_new_user_off():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "requirements.txt" in readme and (ROOT / "requirements.txt").exists()
    # The three commands the README promises as the whole live path.
    for step in ("-m guardian setup", "-m guardian refresh", "-m guardian run --live"):
        assert step in readme, f"the README no longer shows `{step}`"
    for linked in ("docs/RUNBOOK.md", "docs/CONFIGURATION.md", "docs/TESTING.md", "LICENSE"):
        assert linked in readme and (ROOT / linked).exists()


# Only the docs that tell a person which keys to set: ARCHITECTURE and the prompts talk about
# states and node names in the same shape, and are not a key reference.
KEY_DOCS = ["README.md", "docs/CONFIGURATION.md", "docs/RUNBOOK.md"]


def test_every_env_key_named_in_the_docs_is_in_env_example():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for rel, text in ((rel, t) for rel, t in _docs().items() if rel in KEY_DOCS):
        for key in re.findall(r"`([A-Z][A-Z_]{4,})`", text):
            assert key in example or key in STATE_WORDS, f"{rel} names `{key}`, which .env.example does not"
