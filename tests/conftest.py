import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_generator():
    spec = importlib.util.spec_from_file_location("dummy_generate", ROOT / "fixtures" / "dummy" / "generate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

# ----------------------------------------------------------------------------- marks (I1)
# Plan section 9 marks, plus `slow` (D-I1-03). Assigned by file so that the gate is
# visible in one place and a new test file is one line here, not a decorator per test.
#
#   unit      pure logic, no credentials, no subprocess, no git
#   fixtures  real graphs over fixture data and fake adapters, still no credentials
#   slow      spawns real processes or git worktrees (minutes) -> milestone gate only
#   sandbox   needs sandbox credentials (none yet; arrives with I4)
#   live      needs target credentials (none yet; arrives with I6)
#
# A file listed nowhere is an error, so a new test file cannot silently escape the gate.
MARKS = {
    "unit": {
        "test_stats.py", "test_policy.py", "test_approvals.py", "test_store.py",
        "test_gateway.py", "test_sources.py", "test_b1.py",
    },
    "fixtures": {
        "test_fixtures.py", "test_monitor.py", "test_proposal.py", "test_apply.py",
        # the sandbox ADAPTERS are tested against a stub of the real server (D-2B-37),
        # so this needs no credentials and is not the `sandbox` mark
        "test_sandbox.py",
        "test_scenarios.py",
    },
    "slow": {
        "test_cleanup.py", "test_publish.py",
        "test_apply_crash.py", "test_cleanup_crash.py", "test_finish_crash.py",
        "test_proposal_crash.py",
    },
    "sandbox": set(),
    "live": set(),
}
_BY_FILE = {f: m for m, files in MARKS.items() for f in files}


def pytest_collection_modifyitems(config, items):
    import pytest
    unknown = set()
    for item in items:
        name = Path(str(item.fspath)).name
        mark = _BY_FILE.get(name)
        if mark is None:
            unknown.add(name)
            continue
        item.add_marker(getattr(pytest.mark, mark))
    if unknown:
        raise pytest.UsageError(
            "these test files are not listed in tests/conftest.py MARKS, so they would "
            "escape the regression gate: " + ", ".join(sorted(unknown))
        )
