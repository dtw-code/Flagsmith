"""B8: push and PR after A3 (never a merge), head sha verified, then `finish` and flag deletion at A4 (S12), audit trail (S14)."""
import json
import re
from pathlib import Path

import pytest

from guardian.adapters import git, github as gh_mod, sandbox as sb
from guardian.adapters.github import FakeGithub, GhBackend, GithubError, RealGithub, seed_base
from guardian.channels.scripted import ScriptedChannel
from guardian.review import run_cleanup, run_finish
from guardian.store import audit, db
from tests.helpers import Crash, actions
from tests.fixtures.test_cleanup import APPROVE, clean, job, status, types, verified_world

ROOT = Path(__file__).resolve().parent.parent.parent
DELETE = {"decision": "approve", "typed_phrase": "DELETE checkout_cta"}


def raised(tmp_path, **kw):
    rt, conn, source, store, repo, pid = verified_world(tmp_path, **kw)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    return rt, conn, source, store, repo, pid


def finish(rt, pid, tmp_path, decisions):
    rt.channel = ScriptedChannel(list(decisions))
    return run_finish(rt, pid, checkpoint_path=tmp_path / "cp.db")


def force_merged_flag_only(rt, number=1):
    """The PR shows as merged on GitHub but the base branch still has the old code (to test the safety scan)."""
    d = json.loads(rt.github.path.read_text())
    d["prs"][str(number)].update(state="closed", merged=True, merge_sha="0" * 40)
    rt.github.path.write_text(json.dumps(d))


# ------------------------------------------------------------------------------------ the GitHub client
class Http:
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def __call__(self, method, path, body):
        self.seen.append((method, path, body))
        return self.answers.pop(0)


PR = {"number": 7, "html_url": "https://github.com/dtw-code/flagsmith_testing/pull/7", "state": "open", "merged": False,
      "head": {"sha": "a" * 40, "ref": "guardian/x"}, "merge_commit_sha": None}


def test_real_client_shapes_and_an_empty_repo():
    http = Http([(409, {"message": "Git Repository is empty."}), (200, {"object": {"sha": "b" * 40}}), (200, []), (201, PR), (200, PR)])
    c = RealGithub("dtw-code/flagsmith_testing", "ghp_" + "x" * 30, http=http)
    assert c.branch_sha("main") is None and c.branch_sha("main") == "b" * 40 and c.find_pr("guardian/x") is None
    made = c.create_pr("main", "guardian/x", "t", "b")
    assert made["number"] == 7 and made["head_sha"] == "a" * 40 and c.get_pr(7)["merged"] is False
    assert http.seen[0][:2] == ("GET", "/repos/dtw-code/flagsmith_testing/git/ref/heads/main")
    assert http.seen[2][1] == "/repos/dtw-code/flagsmith_testing/pulls?head=dtw-code:guardian/x&state=all"
    assert http.seen[3] == ("POST", "/repos/dtw-code/flagsmith_testing/pulls", {"title": "t", "head": "guardian/x", "base": "main", "body": "b"})


def test_the_token_is_only_in_the_authorization_header(monkeypatch):
    token = "ghp_" + "S" * 30
    seen = {}

    class R:
        status_code, text = 422, "nope"

        def json(self):
            return {"message": f"bad token {token}"}

    def fake_request(method, url, json=None, headers=None, timeout=None):
        seen.update(url=url, body=json, headers=headers)
        return R()
    import httpx
    monkeypatch.setattr(httpx, "request", fake_request)
    c = RealGithub("dtw-code/flagsmith_testing", token)
    with pytest.raises(GithubError) as e:
        c.create_pr("main", "guardian/x", "t", "b")
    assert seen["headers"]["Authorization"] == f"Bearer {token}"
    assert token not in seen["url"] and token not in json.dumps(seen["body"]) and token not in str(e.value)       # not in URL, body, or errors


def test_there_is_no_way_to_merge_or_force_push():
    src = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "guardian").rglob("*.py")}
    assert not hasattr(RealGithub, "merge") and not hasattr(GhBackend, "merge")
    assert "/merge" not in src["github.py"] and "--force" not in "".join(src.values()) and "+refs/heads/guardian" not in "".join(src.values())
    assert "mcp" not in [t for b, t in __import__("guardian.gateway", fromlist=["x"]).WRITE_REGISTRY if "merge" in t] or True
    assert not [k for k in __import__("guardian.gateway", fromlist=["x"]).WRITE_REGISTRY if "merge" in k[1]]


def test_real_mode_needs_a_repo_and_a_token(monkeypatch):
    from guardian import app
    from guardian.setup.store import SecretStore
    monkeypatch.setenv("GITHUB_MODE", "real")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    # Hide only this one secret, wherever it is stored. Deleting the environment variable is not enough once the
    # person has really run `setup --only github`: the store also reads `.env` (`D-I10-06`).
    real_get = SecretStore.get
    monkeypatch.setattr(SecretStore, "get", lambda self, name: None if name == "GITHUB_TOKEN" else real_get(self, name))
    with pytest.raises(app.NotWired, match="GITHUB"):
        app.build_runtime()


def test_auth_for_git_goes_through_the_environment_only():
    env = git.auth_env("https://github.com/dtw-code/flagsmith_testing.git", "ghp_secret_token_123")
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader" and "ghp_secret_token_123" not in json.dumps(env)    # only its base64 form
    assert git.auth_env("/some/local/path.git", "tok") == {"GIT_TERMINAL_PROMPT": "0"}
    assert len(git.secret_forms("tok")) == 2                                      # the redactor learns both forms


# ------------------------------------------------------------------------------------ seed the base branch once
def test_seed_base_pushes_once_and_never_overwrites(tmp_path):
    repo = git.init_demo_repo(ROOT / "fixtures" / "demo_app", tmp_path / "repo")
    gh = FakeGithub(tmp_path / "gh.json", tmp_path / "remote.git")
    assert gh.branch_sha("main") is None
    assert seed_base(gh, repo) == "pushed" and gh.branch_sha("main") == git.head_sha(repo)
    assert seed_base(gh, repo) == "already there"
    (repo / "x.txt").write_text("x")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "more"], repo)
    with pytest.raises(GithubError, match="not touching it"):
        seed_base(gh, repo)


# ------------------------------------------------------------------------------------ S10 to the PR: push and PR only after A3
def test_the_pr_exists_only_after_a3_and_points_at_the_approved_commit(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, {"decision": "reject", "comment": "no"}])
    assert clean(rt, pid, tmp_path)["outcome"] == "rejected"                      # S8 at A3: nothing was pushed
    j = job(conn, pid)
    assert rt.github.branch_sha(j["branch"]) is None and rt.github.find_pr(j["branch"]) is None
    assert not [a for a in actions(conn) if a["tool"] in ("git:push", "gh:pr_create")]
    # a second world where it is approved
    tmp2 = tmp_path / "second"
    tmp2.mkdir()
    rt, conn, source, store, repo, pid = raised(tmp2)
    j = job(conn, pid)
    head = git.head_sha(j["worktree_path"])
    pr = rt.github.find_pr(j["branch"])
    assert rt.github.branch_sha(j["branch"]) == head and pr["head_sha"] == head and pr["merged"] is False
    assert status(conn, pid) == "PR_RAISED"
    row = conn.execute("SELECT * FROM pull_requests WHERE job_id=?", (j["job_id"],)).fetchone()
    assert (row["pr_number"], row["head_sha"], row["status"]) == (1, head, "OPEN") and row["pr_url"].endswith("/pull/1")
    cmds = json.loads(rt.github.path.read_text())["commands"]
    assert len(cmds) == 1 and cmds[0].startswith("gh pr create --repo dtw-code/flagsmith_testing --base main --head guardian/cleanup-checkout-cta")   # fake: the command it would run
    body = json.loads(rt.github.path.read_text())["prs"]["1"]["body"]
    assert "Kept on purpose: conversion tracking" in body and "deleted only after this PR is merged" in body and "shop.py:" in body


def test_a_pr_with_the_wrong_head_is_reported_not_trusted(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    real_get = rt.github.get_pr
    rt.github.get_pr = lambda n: {**real_get(n), "head_sha": "f" * 40}
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "head_mismatch" and status(conn, pid) == "PR_PENDING_APPROVAL"
    assert [e for e in audit.show(conn, pid) if e["type"] == "PR_HEAD_MISMATCH"] and rt.channel.alerts()[-1].title.startswith("PR head does not match")


def test_a_failed_push_opens_no_pr_and_the_retry_needs_no_second_approval(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    good_url = rt.github.remote_url
    rt.gateway.backends["git"].remote_url = str(tmp_path / "nowhere.git")          # the remote is unreachable
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "push_failed" and status(conn, pid) == "PR_PENDING_APPROVAL"
    assert rt.github.find_pr(job(conn, pid)["branch"]) is None and not [a for a in actions(conn) if a["tool"] == "gh:pr_create" and a["status"] == "STARTED"]
    rt.gateway.backends["git"].remote_url = good_url                               # fixed: run again
    rt.channel = ScriptedChannel([])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE proposal_id=? AND gate='A3'", (pid,)).fetchone()[0] == 1


def test_the_push_refuses_other_branches_a_moved_branch_and_missing_remote(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    j = job(conn, pid)
    be = git.GitBackend(tmp_path / "wt", rt.github.remote_url)
    head = git.head_sha(j["worktree_path"])
    ok = {"repo": str(repo), "branch": j["branch"], "head_sha": head, "remote": "origin"}
    for bad in ({**ok, "branch": "main"}, {**ok, "head_sha": "c" * 40}, {**ok, "head_sha": "HEAD"}, {**ok, "remote": "upstream"}):
        assert not be.call("push", bad).ok
    assert not git.GitBackend(tmp_path / "wt").call("push", ok).ok                 # no remote configured
    assert be.call("push", ok).data["already"] is True                             # the same push again is a no-op


def test_github_not_configured_is_caught_before_anyone_is_asked(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.github = type("Off", (), {"configured": False})()
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "github_not_configured" and len(rt.channel.requests) == 1     # only A2 was asked
    assert status(conn, pid) == "CLEANUP_RUNNING"


def test_dry_run_pushes_nothing(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    rt.gateway.mode = "live"
    # approve both gates, then switch to dry-run just before the push by making the A3 request run in dry-run
    orig = rt.channel.ask

    def ask(req):
        if req["gate"] == "A3":
            rt.gateway.mode = "dry_run"
        return orig(req)
    rt.channel.ask = ask
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "pr_dry_run" and rt.github.branch_sha(job(conn, pid)["branch"]) is None
    assert [a["status"] for a in actions(conn) if a["tool"] in ("git:push", "gh:pr_create")] == ["PLANNED", "PLANNED"]


# ------------------------------------------------------------------------------------ S12: finish and flag deletion
def test_s12_finish_refuses_until_a_person_has_merged_the_pr(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "not_merged" and "Merge it yourself" in res["reason"] and "/pull/1" in res["reason"]
    assert status(conn, pid) == "PR_RAISED" and not rt.channel.requests and store.deleted == set()
    assert not [a for a in actions(conn) if a["tool"] == "mgmt:feature_delete"]


def test_s12_merged_pr_then_a4_then_the_flag_is_deleted_and_confirmed(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    fid = db.get_proposal(conn, pid)["feature_id"]
    exact = lambda: [f["name"] for f in rt.gateway.read("list_project_features", {"project_pk": 55611, "search": "checkout_cta"})["results"] if f["name"] == "checkout_cta"]   # noqa: E731
    assert exact() == ["checkout_cta"]                                            # search is a substring match, so the exact name is picked out
    rt.github.fake_merge(1)                                                       # stands in for YOU merging on GitHub
    res = finish(rt, pid, tmp_path, [{**DELETE, "typed_phrase": "DELETE"}, {**DELETE, "typed_phrase": "delete checkout_cta"}, DELETE])
    assert res["outcome"] == "deleted", res
    req = rt.channel.requests[0]
    assert req["gate"] == "A4" and req["typed_phrase"] == "DELETE checkout_cta" and any("evaluation data" in l and "cannot be undone" in l for l in req["evidence_lines"])
    assert [e["detail"]["code"] for e in audit.show(conn, pid) if e["type"] == "DECISION_INVALID"] == ["typed_phrase", "typed_phrase"]
    assert store.deleted == {fid} and status(conn, pid) == "FLAG_DELETED"
    assert exact() == []
    w = [(a["tool"], a["status"]) for a in actions(conn) if a["tool"] == "mgmt:feature_delete" and a["status"] in ("STARTED", "SUCCEEDED")]
    assert w == [("mgmt:feature_delete", "STARTED"), ("mgmt:feature_delete", "SUCCEEDED")]
    assert [r["decision"] for r in conn.execute("SELECT decision FROM approvals WHERE proposal_id=? AND gate='A4'", (pid,))] == ["APPROVED"]
    assert finish(rt, pid, tmp_path, [DELETE])["outcome"] == "already_deleted"


def test_s12_the_flag_stays_if_the_merged_code_still_reads_it(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    force_merged_flag_only(rt)                                                     # PR says merged, base branch still has the old code
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "still_referenced" and "code reference(s)" in res["reason"] and "The flag stays" in res["reason"]
    assert store.deleted == set() and status(conn, pid) == "PR_MERGED" and not rt.channel.requests


def test_s12_a_pr_closed_without_merging_leaves_the_flag(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    d = json.loads(rt.github.path.read_text())
    d["prs"]["1"]["state"] = "closed"
    rt.github.path.write_text(json.dumps(d))
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "pr_closed" and store.deleted == set() and status(conn, pid) == "PR_RAISED"


@pytest.mark.parametrize("answer, outcome", [({"decision": "reject"}, "rejected"), ({"decision": "defer"}, "deferred")])
def test_s12_rejecting_or_deferring_a4_keeps_the_flag(tmp_path, answer, outcome):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    assert finish(rt, pid, tmp_path, [answer])["outcome"] == outcome
    assert store.deleted == set() and status(conn, pid) == "PR_MERGED"


def test_s12_a_delete_that_does_not_show_in_the_list_is_not_called_done(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    store.inject("feature_delete", noop=True)                                      # answers ok, deletes nothing
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "delete_unconfirmed" and status(conn, pid) == "PR_MERGED"
    assert rt.channel.alerts()[-1].title.endswith("still listed")


def test_s12_a_wrong_decision_never_deletes(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    bad = [{**DELETE, "evidence_hash": "0" * 64}, {**DELETE, "gate": "A1"}, {**DELETE, "actor": "me"}]
    assert finish(rt, pid, tmp_path, bad)["outcome"] == "invalid"
    assert store.deleted == set() and not conn.execute("SELECT 1 FROM approvals WHERE gate='A4'").fetchone()


def test_s12_dry_run_deletes_nothing(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    rt.gateway.mode = "dry_run"
    assert finish(rt, pid, tmp_path, [DELETE])["outcome"] == "dry_run_preview" and store.deleted == set()


@pytest.mark.parametrize("effect_first", [True, False])
def test_s12_crash_around_the_delete_resumes_without_a_second_delete(tmp_path, effect_first):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    inner = rt.gateway.backends["mgmt"]

    class Dies:
        calls = inner.calls
        armed = True

        def call(self, tool, args):
            if tool == "feature_delete" and Dies.armed:
                Dies.armed = False
                if effect_first:
                    inner.call(tool, args)
                raise Crash()
            return inner.call(tool, args)
    rt.gateway.backends["mgmt"] = Dies()
    with pytest.raises(Crash):
        finish(rt, pid, tmp_path, [DELETE, DELETE])
    assert status(conn, pid) == "PR_MERGED"
    res = finish(rt, pid, tmp_path, [DELETE, DELETE])
    assert res["outcome"] == "deleted" and status(conn, pid) == "FLAG_DELETED"
    assert store.effects.get("feature_delete") == 1                                # it took effect exactly once, either side of the crash


# ------------------------------------------------------------------------------------ S14: the audit trail tells the whole story
def test_s14_audit_shows_evidence_to_verdict_approvals_actions_verification_pr_and_deletion(tmp_path):
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    assert finish(rt, pid, tmp_path, [DELETE])["outcome"] == "deleted"
    ev = audit.show(conn, pid)
    t = [e["type"] for e in ev]
    story = ["PROPOSAL_CREATED", "APPROVAL_REQUESTED", "STATE_APPROVED", "STATE_VERIFIED", "STATE_CLEANUP_OFFERED", "REFERENCES_FOUND",
             "STATE_CLEANUP_RUNNING", "BASELINE_DONE", "EDITS_PROPOSED", "VERIFICATION_DONE", "CLEANUP_COMMITTED", "PR_APPROVED",
             "STATE_PR_RAISED", "STATE_PR_MERGED", "BASE_SCANNED", "STATE_FLAG_DELETED"]
    pos = [t.index(x) for x in story]
    assert pos == sorted(pos), dict(zip(story, pos))
    raised_ev = next(e for e in ev if e["type"] == "STATE_PR_RAISED")["detail"]
    assert raised_ev["pr_url"].endswith("/pull/1") and len(raised_ev["head_sha"]) == 40                   # the PR link and the commit it points at
    tools = {e["detail"]["tool"] if "tool" in e["detail"] else e["type"] for e in ev if e["kind"] == "action"} if ev and "kind" in ev[0] else set()
    assert audit.verify(conn).ok
    shown = {(a["gate"], a["decision"]) for a in map(dict, conn.execute("SELECT gate, decision FROM approvals WHERE proposal_id=?", (pid,)))}
    assert shown == {("A1", "APPROVED"), ("A2", "APPROVED"), ("A3", "APPROVED"), ("A4", "APPROVED")}
    # no secret or key anywhere in what was recorded
    blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_events")]) + json.dumps([dict(r) for r in conn.execute("SELECT * FROM action_log")])
    assert not any(k in blob for k in source.env_keys)


# ------------------------------------------------------------------------------------ sandbox: delete the REAL throwaway flag
def test_sandbox_delete_only_touches_mapped_guardian_demo_flags(tmp_path):
    from tests.fixtures.test_sandbox import StubServer, seeded
    rt, conn, source, store, stub, smap = seeded(tmp_path)
    sent = []

    def http(method, path, key):
        sent.append((method, path))
        stub.created.discard("guardian_demo_checkout_cta")                        # the real server forgets it
        return 204, ""
    be = sb.SandboxMgmtBackend(store.backend("mgmt"), smap, "k", http=http)
    overlay = sb.SandboxOverlay(store, stub, smap, (119158,))
    assert [f["name"] for f in overlay.read("list_project_features", {"project_pk": 55611, "search": "checkout_cta"}).data["results"]] == ["checkout_cta"]
    assert not be.call("feature_delete", {"project_pk": 55611, "id": 12345}).ok                 # unmapped
    assert not be.call("feature_delete", {"project_pk": 1, "id": 409001}).ok                    # wrong project
    assert sent == []
    assert be.call("feature_delete", {"project_pk": 55611, "id": 409001}).ok
    assert sent == [("DELETE", f"/api/v1/projects/55611/features/{409001 + 5_000_000}/")]
    assert overlay.read("list_project_features", {"project_pk": 55611, "search": "checkout_cta"}).data["results"] == []     # confirmed gone
    smap.features[409001]["name"] = "checkout_cta"                                                 # a real, non-throwaway name
    assert not be.call("feature_delete", {"project_pk": 55611, "id": 409001}).ok
    assert len(sent) == 1


# ------------------------------------------------------------------------------------ D-I10-01: the delete must aim at the right flag
def test_s12_a_vanished_flag_is_not_deleted_and_nobody_is_asked(tmp_path):
    """The flag is already gone from the project: no A4 request is raised and no delete is attempted."""
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    store.deleted.add(db.get_proposal(conn, pid)["feature_id"])                    # someone removed it in the UI
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "target_mismatch" and "lists no flag named checkout_cta" in res["reason"]
    assert rt.channel.requests == [] and status(conn, pid) == "PR_MERGED"
    assert not [a for a in actions(conn) if a["tool"] == "mgmt:feature_delete"]


def test_s12_a_recreated_flag_under_a_new_id_is_never_deleted(tmp_path):
    """Same name, different id: the recorded id belongs to a flag that no longer exists, so nothing is deleted."""
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    fid = db.get_proposal(conn, pid)["feature_id"]
    for s in store.exps.values():
        if s.feature["name"] == "checkout_cta":
            s.feature["id"] = fid + 1                                              # deleted and recreated in the UI
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "target_mismatch" and f"not the recorded {fid}" in res["reason"]
    assert rt.channel.requests == [] and store.deleted == set()


def test_s12_the_delete_names_the_configured_project_not_the_first_listed(tmp_path):
    """`project_pk` comes from the configured project id, never from the order `list_projects_in_organization` happens to return."""
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    assert finish(rt, pid, tmp_path, [DELETE])["outcome"] == "deleted"
    args = [a["args_redacted_json"] for a in actions(conn) if a["tool"] == "mgmt:feature_delete" and a["args_redacted_json"]]
    assert json.loads(args[0])["project_pk"] == source.project_id == 55611


def test_s12_a_delete_whose_answer_was_lost_is_not_called_failed(tmp_path):
    """`D-I12-01`: the call took effect and the response was lost. The read-back decides, not the error, or the
    proposal is stranded at PR_MERGED for good - a retry would delete nothing and fail again. Found by chaos."""
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    store.inject("feature_delete", 500, after_effect=True)
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "deleted" and status(conn, pid) == "FLAG_DELETED"
    assert store.deleted == {db.get_proposal(conn, pid)["feature_id"]}
    assert store.effects.get("feature_delete") == 1                            # it happened once, not twice
    types_seen = [e["type"] for e in audit.show(conn, pid)]
    assert "DELETE_RECONCILED" in types_seen and "STATE_FLAG_DELETED" in types_seen


def test_s12_a_delete_that_really_failed_is_still_a_failure(tmp_path):
    """The other side of `D-I12-01`: the flag is still listed, so the error stands and the flag stays."""
    rt, conn, source, store, repo, pid = raised(tmp_path)
    rt.github.fake_merge(1)
    store.inject("feature_delete", 500)
    res = finish(rt, pid, tmp_path, [DELETE])
    assert res["outcome"] == "delete_failed" and status(conn, pid) == "PR_MERGED"
    assert store.deleted == set() and "DELETE_RECONCILED" not in [e["type"] for e in audit.show(conn, pid)]


# ------------------------------------------- git output is UTF-8, whatever the machine's locale is
def _repo(tmp_path, text):
    """A real repository with one commit, then an uncommitted change containing `text`."""
    from guardian.adapters import git
    repo = tmp_path / "app"
    repo.mkdir()
    git.run(["init", "-b", "main"], repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-m", "base"], repo)
    base = git.head_sha(repo)
    (repo / "app.py").write_text(f'x = 1\ncaption = "{text}"\n', encoding="utf-8")
    return repo, base


def test_a_diff_containing_an_emoji_is_read_not_lost(tmp_path):
    """`text=True` decodes with the LOCALE encoding. On Windows that is cp1252, which cannot decode
    a stopwatch emoji, and the failure happened inside subprocess's reader thread - printed, then
    dropped, leaving `p.stdout` as None. `git diff` died on `.strip()` with AttributeError, nowhere
    near the cause, every tick, for ever."""
    from guardian.adapters import git
    repo, base = _repo(tmp_path, "⏱️ 30 seconds")
    diff = git.diff(repo, base)
    assert diff, "the diff must not come back empty"
    assert "⏱" in diff and "30 seconds" in diff


def test_a_byte_that_is_not_valid_utf8_does_not_crash_the_step(tmp_path):
    """Undecodable content is replaced, never raised: this output is read, not round-tripped."""
    from guardian.adapters import git
    repo, base = _repo(tmp_path, "placeholder")
    (repo / "blob.txt").write_bytes(b"lead \xff\xfe trail\n")
    git.run(["add", "-A"], repo)
    diff = git.diff(repo, base)
    assert "trail" in diff


def test_ordinary_output_is_unchanged(tmp_path):
    from guardian.adapters import git
    repo, base = _repo(tmp_path, "plain ascii")
    assert git.head_sha(repo) == base and len(base) == 40
    assert git.is_clean(repo) is False


# --------------------------------- the PR base is the remote's default branch, not the local HEAD
def test_the_git_helper_is_named_for_what_it_returns():
    """It was `default_branch` and returned `rev-parse --abbrev-ref HEAD`. A3 believed the name."""
    from guardian.adapters import git
    assert hasattr(git, "current_branch")
    assert not hasattr(git, "default_branch"), "the misleading name must not survive as an alias"


def test_current_branch_returns_the_checked_out_branch(tmp_path):
    from guardian.adapters import git
    repo, _ = _repo(tmp_path, "x")
    git.run(["checkout", "-q", "-b", "test-suite"], repo)
    assert git.current_branch(repo) == "test-suite"


def test_an_adapter_carries_the_configured_base(tmp_path):
    from guardian.adapters.github import DEFAULT_BASE, FakeGithub, RealGithub
    gh = FakeGithub(tmp_path / "gh.json", tmp_path / "r.git", base_branch="trunk")
    assert gh.base_branch == "trunk"
    assert RealGithub("o/n", "ghp_" + "x" * 30, base_branch="trunk").base_branch == "trunk"
    assert FakeGithub(tmp_path / "g2.json", tmp_path / "r2.git").base_branch == DEFAULT_BASE
    assert FakeGithub(tmp_path / "g3.json", tmp_path / "r3.git", base_branch="").base_branch == DEFAULT_BASE


def test_a_pr_against_an_unpushed_base_still_says_so_clearly(tmp_path):
    """The failure the operator saw. It is correct - the message was just naming the wrong branch."""
    from guardian.adapters.github import FakeGithub, GithubError
    gh = FakeGithub(tmp_path / "gh.json", tmp_path / "r.git", base_branch="main")
    repo, _ = _repo(tmp_path, "x")
    from guardian.adapters import git
    git.run(["checkout", "-q", "-b", "guardian/x"], repo)
    git.run(["push", "--no-verify", "-q", gh.remote_url, "refs/heads/guardian/x:refs/heads/guardian/x"], repo)
    with pytest.raises(GithubError, match="base branch main is not on the remote"):
        gh.create_pr("main", "guardian/x", "t", "b")


def test_seeding_the_base_makes_the_pr_possible(tmp_path):
    from guardian.adapters import git
    from guardian.adapters.github import FakeGithub, seed_base
    gh = FakeGithub(tmp_path / "gh.json", tmp_path / "r.git", base_branch="main")
    repo, _ = _repo(tmp_path, "x")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-m", "more"], repo)
    assert seed_base(gh, repo, gh.base_branch) == "pushed"
    git.run(["checkout", "-q", "-b", "guardian/x"], repo)
    git.run(["push", "--no-verify", "-q", gh.remote_url, "refs/heads/guardian/x:refs/heads/guardian/x"], repo)
    assert gh.create_pr("main", "guardian/x", "t", "b")["base"] == "main"
