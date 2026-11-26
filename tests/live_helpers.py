"""Live mode over the FAKE flag store (B6): the fixture source is overlaid with the store, writes go to its backends."""
from guardian.adapters.flagstore import FakeFlagStore, FakeProber
from guardian.channels.base import RecordingChannel
from guardian.graphs.monitor import Runtime
from tests.helpers import make_gateway


def make_live(tmp_path, *, store_path=None, max_cycles=1, mode="live", db_name="guardian.db", advance_clock=False):
    gw, conn, source, _ = make_gateway(tmp_path, mode=mode, db_name=db_name)
    store = FakeFlagStore(source.docs, path=store_path)
    source.overlay = store
    gw.backends = {"mgmt": store.backend("mgmt"), "mcp": store.backend("mcp")}
    rt = Runtime(policy=gw.policy, conn=conn, gateway=gw, channel=RecordingChannel(), source=source, evidence_dir=tmp_path / "evidence",
                 sleep=lambda s: None, advance_clock=advance_clock, wait_between_cycles=False, max_cycles=max_cycles,
                 prober=FakeProber(store))
    return rt, conn, source, store


# ---------------------------------------------------------------------------------------------------- cleanup (B7)
from pathlib import Path as _P                                    # noqa: E402

DEMO_APP = _P(__file__).resolve().parent.parent / "fixtures" / "demo_app"


def make_cleanup(tmp_path, *, store_path=None, coder=None, mode="live"):
    """Live world plus a throwaway git repository of the demo app, a worktree root and a coder."""
    from guardian.adapters import git
    from guardian.adapters.git import GitBackend
    from guardian.coder import ScriptedCoder
    rt, conn, source, store = make_live(tmp_path, store_path=store_path, mode=mode)
    repo = tmp_path / "repo"
    if not repo.exists():
        git.init_demo_repo(DEMO_APP, repo)
    wt = tmp_path / "wt"
    rt.repo_path, rt.worktree_root, rt.cleanup_dir = str(repo), str(wt), str(tmp_path / "cleanup")
    rt.coder = coder or ScriptedCoder()
    from guardian.adapters.github import FakeGithub, GhBackend, seed_base
    gh = FakeGithub(tmp_path / "gh.json", tmp_path / "remote.git", repo="dtw-code/flagsmith_testing")
    if gh.branch_sha("main") is None:
        seed_base(gh, repo, "main")                              # the fake remote has the base branch, like the real test repo will
    rt.github = gh
    rt.gateway.backends["git"] = GitBackend(wt, gh.remote_url)
    rt.gateway.backends["gh"] = GhBackend(gh)
    return rt, conn, source, store, repo
