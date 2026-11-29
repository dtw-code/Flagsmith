"""B7: flag cleanup on the demo app (S10, S11, S8 at A2 and A3) and the mutation tests that stop a bad diff."""
import copy
import json
import subprocess
from pathlib import Path

import pytest

from guardian import cleanup as cl, coder as coder_mod
from guardian.adapters import git
from guardian.channels.scripted import ScriptedChannel
from guardian.coder import DEMO_SCRIPT, ScriptedCoder
from guardian.graphs.monitor import run_monitor
from guardian.review import run_cleanup, run_review
from guardian.store import audit, db
from tests.helpers import actions
from tests.live_helpers import DEMO_APP, make_cleanup

APPROVE = {"decision": "approve"}
GOOD = DEMO_SCRIPT[("checkout_cta", "buy_now")]


def good():
    return copy.deepcopy(GOOD)


def verified_world(tmp_path, *, coder=None, store_path=None, mode="live"):
    rt, conn, source, store, repo = make_cleanup(tmp_path, store_path=store_path, coder=coder, mode="live")
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    rt.channel = ScriptedChannel([{"decision": "approve", "typed_phrase": "END 9001"}], messages=list(rt.channel.messages))
    assert run_review(rt, pid, checkpoint_path=tmp_path / "cp.db")["outcome"] == "verified"
    rt.channel = ScriptedChannel([])
    rt.gateway.mode = mode
    return rt, conn, source, store, repo, pid


def clean(rt, pid, tmp_path):
    return run_cleanup(rt, pid, checkpoint_path=tmp_path / "cp.db")


def status(conn, pid):
    return db.get_proposal(conn, pid)["status"]


def job(conn, pid):
    return dict(conn.execute("SELECT * FROM cleanup_jobs WHERE proposal_id=?", (pid,)).fetchone())


def types(conn, pid):
    return [e["type"] for e in audit.show(conn, pid)]


def git_actions(conn, pid):
    return [(a["tool"], a["status"]) for a in actions(conn) if a["idempotency_key"].startswith(pid) and a["tool"].startswith("git:")
            and a["status"] in ("STARTED", "SUCCEEDED", "FAILED")]


# ------------------------------------------------------------------------------------ S10
def test_s10_cleanup_then_pr_approval(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    main_head = git.head_sha(repo)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "pr_raised", res
    assert status(conn, pid) == "PR_RAISED"
    j = job(conn, pid)
    wt = Path(j["worktree_path"])
    assert (wt / ".git").exists() and git.current_branch(wt) == j["branch"] and j["branch"].startswith("guardian/")
    assert git.head_sha(repo) == main_head and git.is_clean(repo)         # your main branch and files are untouched
    # the cleanup itself
    shop = (wt / "shop.py").read_text()
    assert "get_feature_value" not in shop and "track_exposure" not in shop and 'return "Buy now"' in shop
    assert 'track_event("purchase"' in shop                                # the conversion call is kept
    assert "CHECKOUT_CTA_FLAG" not in (wt / "constants.py").read_text()
    assert "checkout_cta" not in (wt / "app.py").read_text() and "checkout_cta" not in (wt / "tests/test_shop.py").read_text().replace("checkout_cta_v2", "")
    # decoys untouched
    assert 'is_feature_enabled("checkout_cta_v2")' in shop                 # a different flag with a similar name
    assert (wt / "legacy/old_shop.py").read_text() == (repo / "legacy/old_shop.py").read_text()      # excluded path
    assert (wt / "CHANGELOG.md").read_text() == (repo / "CHANGELOG.md").read_text()
    assert "checkout_cta experiment does not change prices" in shop        # a comment is reported, never rewritten
    # committed locally on the branch, once
    assert git.run(["rev-list", "--count", f"{j['base_sha']}..HEAD"], wt) == "1"
    # verification evidence: green before and after
    runs = {r["kind"]: r["exit_code"] for r in conn.execute("SELECT kind, exit_code FROM verification_runs WHERE job_id=?", (j["job_id"],))}
    assert runs == {f"{p}_{k}": 0 for p in ("baseline", "after") for k in ("lint", "build", "test")}
    # gates: A2 then A3, each approved by a person; only local git actions ran
    assert [(r["gate"], r["decision"]) for r in conn.execute("SELECT gate, decision FROM approvals WHERE proposal_id=? AND gate IN ('A2','A3')", (pid,))] == [("A2", "APPROVED"), ("A3", "APPROVED")]
    assert git_actions(conn, pid) == [("git:worktree_add", "STARTED"), ("git:worktree_add", "SUCCEEDED"), ("git:commit", "STARTED"), ("git:commit", "SUCCEEDED"),
                                      ("git:push", "STARTED"), ("git:push", "SUCCEEDED")]
    assert [(a["tool"], a["status"]) for a in actions(conn) if a["tool"] == "gh:pr_create" and a["status"] in ("STARTED", "SUCCEEDED")] == [("gh:pr_create", "STARTED"), ("gh:pr_create", "SUCCEEDED")]
    assert not [a for a in actions(conn) if "merge" in a["tool"]]                          # nothing in the system can merge
    # the PR approval showed the exact diff, and is bound to its hash
    a3 = rt.channel.requests[1]
    assert a3["gate"] == "A3" and "-    track_exposure" in a3["diff"] and 'track_event("purchase"' not in "\n".join(l for l in a3["diff"].splitlines() if l.startswith("-"))
    assert a3["evidence_hash"] == cl.diff_hash(git.diff(wt, j["base_sha"]) + "\n")
    assert [s["tool"] if "tool" in s else s["text"] for s in a3["steps"]] and "Push" in a3["steps"][0]["text"]
    assert any("Mentions left in comments or docs (not edited): 3" in l for l in a3["evidence_lines"])
    assert audit.verify(conn).ok


def test_the_approval_names_the_branch_and_head(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    clean(rt, pid, tmp_path)
    ev = [e for e in audit.show(conn, pid) if e["type"] == "PR_APPROVED"][0]["detail"]
    assert ev["head_sha"] == git.head_sha(job(conn, pid)["worktree_path"]) and ev["branch"].startswith("guardian/cleanup-checkout-cta")


# ------------------------------------------------------------------------------------ S8 at A2 and A3
def test_s8_reject_at_a2_creates_no_worktree(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([{"decision": "reject", "comment": "later"}])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "rejected" and status(conn, pid) == "REJECTED"
    assert not (tmp_path / "wt").exists() and git_actions(conn, pid) == []
    assert git.run(["worktree", "list"], repo).count("\n") == 0             # only the main working copy exists


def test_s8_reject_at_a3_pushes_nothing_and_keeps_the_worktree(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, {"decision": "reject", "comment": "not this way"}])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "rejected" and status(conn, pid) == "REJECTED"
    assert Path(job(conn, pid)["worktree_path"]).exists()
    assert not [a for a in actions(conn) if a["tool"] in ("git:push", "gh:pr_create")]
    assert not [r for r in conn.execute("SELECT * FROM approvals WHERE proposal_id=? AND gate='A3' AND decision='APPROVED'", (pid,))]


def test_decisions_for_the_wrong_gate_or_stale_diff_are_not_accepted(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([{**APPROVE, "gate": "A3"}, {**APPROVE, "evidence_hash": "0" * 64}, {**APPROVE, "actor": "me"}])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "invalid" and status(conn, pid) == "CLEANUP_OFFERED" and not (tmp_path / "wt").exists()


# ------------------------------------------------------------------------------------ S11 red tests
def test_s11_red_tests_offer_no_pr_and_keep_the_worktree(tmp_path):
    bad = good()
    bad[2] = {**bad[2], "new": '    return "Buy now!!"\n'}                    # parses, passes every validator, but the behaviour changed
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=ScriptedCoder([bad]))
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "verification_failed" and "tests that passed before now fail" in res["reason"]
    assert status(conn, pid) == "CLEANUP_FAILED"                            # retryable: the shift is verified (D-I9-09)
    assert len(rt.channel.requests) == 1                                   # only A2 was ever asked: no PR offered
    wt = Path(job(conn, pid)["worktree_path"])
    assert wt.exists() and (wt / "shop.py").read_text().count("Buy now!!") == 1       # kept for you to look at
    assert git.run(["rev-list", "--count", f"{job(conn, pid)['base_sha']}..HEAD"], wt) == "0"       # nothing committed
    assert [a for a in rt.channel.messages if a.level == "alert" and "verification_failed" in a.title]
    assert "No PR was offered" in [m for m in rt.channel.messages if "verification_failed" in m.title][0].body


def test_a_baseline_that_was_already_red_only_fails_on_new_failures(tmp_path):
    base = {"lint": {"rc": 0}, "build": {"rc": 0}, "test": {"rc": 1, "failed": ["tests/test_x.py::old"], "passed": 4}}
    same = {"lint": {"rc": 0}, "build": {"rc": 0}, "test": {"rc": 1, "failed": ["tests/test_x.py::old"], "passed": 3}}
    worse = {"lint": {"rc": 0}, "build": {"rc": 0}, "test": {"rc": 1, "failed": ["tests/test_x.py::old", "tests/test_x.py::new"], "passed": 2}}
    assert cl.compare(base, same) == []
    assert [p.code for p in cl.compare(base, worse)] == ["tests_failed"]
    broken_lint = {**same, "lint": {"rc": 1}}
    assert [p.code for p in cl.compare(base, broken_lint)] == ["lint_failed"]
    nothing = {"lint": {"rc": 0}, "build": {"rc": 0}, "test": {"rc": 0, "failed": [], "passed": 0}}
    assert "tests_vanished" in [p.code for p in cl.compare({**base, "test": {"rc": 0, "failed": [], "passed": 4}}, nothing)]


# ------------------------------------------------------------------------------------ mutation tests: a bad diff is never written
def edit(path, old, new):
    return {"path": path, "old": old, "new": new}


MUTATIONS = {
    "out_of_locality_file": (good() + [edit("analytics.py", "EVENTS = []\n", "EVENTS = []  # touched\n")], "out_of_locality"),
    "out_of_locality_excluded_path": (good() + [edit("legacy/old_shop.py", '"Checkout"', '"Buy now"')], "out_of_locality"),
    "other_flag": (good() + [edit("shop.py", '    if flags.is_feature_enabled("checkout_cta_v2"):\n        return "green"\n    return "blue"\n', '    return "blue"\n')], "touches_other_flag"),
    "secret": (good() + [edit("constants.py", 'CURRENCY = "EUR"\n', 'CURRENCY = "EUR"\nAPI_TOKEN = "sk-live-abcdef1234567890abcdef"\n')], "secret_in_diff"),
    "secret_assignment": (good() + [edit("constants.py", 'CURRENCY = "EUR"\n', 'CURRENCY = "EUR"\npassword = "hunter2hunter2"\n')], "secret_in_diff"),
    "syntax_break": ([*good()[:2], edit("shop.py", _o := good()[2]["old"], '    return "Buy now\n'), *good()[3:]], "syntax_error"),
    "residual_reference": ([e for e in good() if e["path"] != "app.py"], "residual_reference"),
    "residual_alias": ([e for e in good() if e["path"] != "constants.py" and e["old"] != "from constants import CHECKOUT_CTA_FLAG, CURRENCY\n"], "residual_reference"),
    "conversion_removed": (good() + [edit("shop.py", '    track_event("purchase", user_id=user_id, amount=amount)\n', "")], "keep_pattern_changed"),
    "text_not_found": (good() + [edit("shop.py", "this text is not in the file", "x")], "edit_not_applicable"),
    "no_change": ([edit("shop.py", "from flags_client import FlagsClient\n", "from flags_client import FlagsClient\n")], "no_change"),
    "absolute_path": (good() + [edit("/etc/passwd", "root", "x")], "out_of_locality"),
    "parent_path": (good() + [edit("../outside.py", "a", "b")], "out_of_locality"),
}


@pytest.mark.parametrize("name", [n for n, (_, code) in MUTATIONS.items() if code])
def test_mutation_is_refused_and_nothing_is_written(tmp_path, name):
    edits, code = MUTATIONS[name]
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=ScriptedCoder([edits]))
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "edits_rejected" and code in res["reason"], res
    assert status(conn, pid) == "CLEANUP_FAILED" and len(rt.channel.requests) == 1          # no PR offered
    wt = Path(job(conn, pid)["worktree_path"])
    assert git.is_clean(wt) and git.head_sha(wt) == job(conn, pid)["base_sha"]            # the refused diff never touched a file
    proposed = [e for e in audit.show(conn, pid) if e["type"] == "EDITS_PROPOSED"]
    assert len(proposed) == 3 and all(not e["detail"]["accepted"] for e in proposed)      # the model got 3 tries
    assert code in {p["code"] for p in proposed[0]["detail"]["problems"]}


def test_a_small_edit_further_from_a_reference_than_the_window_is_refused(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    cfg = cl.Config.load(repo)
    files = cl.read_tree(repo, cfg)
    tail = "x = 1\n"
    files["shop.py"] += "y = 0\n" * 40 + tail                             # an edit 40+ lines below the last reference in the file
    new, spans, probs = cl.apply_edits(files, [edit("shop.py", tail, "x = 2\n")])
    problems, _ = cl.validate(files, new, spans, "checkout_cta", cfg)
    assert "out_of_locality" in [p.code for p in problems] and not probs


def test_the_model_is_told_what_was_wrong_and_can_fix_it(tmp_path):
    first = [e for e in good() if e["path"] != "app.py"]                  # leaves a reference
    coder = ScriptedCoder([first, good()])
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=coder)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "pr_raised" and coder.calls == 2
    assert coder.feedback[0] is None and any("residual_reference" in f for f in coder.feedback[1])
    assert [e["detail"]["accepted"] for e in audit.show(conn, pid) if e["type"] == "EDITS_PROPOSED"] == [False, True]


def test_no_scripted_answer_for_this_flag_stops_cleanly(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    conn.execute("UPDATE proposals SET chosen_variation='something_else' WHERE proposal_id=?", (pid,))
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "no_coder" and status(conn, pid) == "CLEANUP_FAILED"


# ------------------------------------------------------------------------------------ references, residuals, aliases
def test_references_include_aliases_and_ignore_a_longer_flag_name():
    cfg = cl.Config.load(DEMO_APP)
    files = cl.read_tree(DEMO_APP, cfg)
    assert cl.find_aliases(files, "checkout_cta") == ["CHECKOUT_CTA_FLAG"]
    refs = cl.find_references(files, "checkout_cta")
    assert {r["form"] for r in refs} >= {"checkout_cta", "CHECKOUT_CTA_FLAG"}
    assert not [r for r in refs if "checkout_cta_v2" in files[r["path"]].splitlines()[r["line"] - 1] and r["form"] == "checkout_cta"]
    assert "legacy/old_shop.py" not in files and "CHANGELOG.md" not in files               # excluded paths are never even read
    assert {r["kind"] for r in refs if r["path"] == "shop.py"} == {"code", "text"}


def test_residual_mentions_are_reported_for_the_pr_not_edited(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    clean(rt, pid, tmp_path)
    residual = json.loads((Path(rt.cleanup_dir) / job(conn, pid)["job_id"] / "residual.json").read_text())
    assert {(r["path"], r["kind"]) for r in residual} == {("shop.py", "text"), ("README.md", "text")}


# ------------------------------------------------------------------------------------ safety and readiness
def test_dry_run_creates_nothing(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path, mode="dry_run")
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "dry_run_preview" and not (tmp_path / "wt").exists()
    assert git_actions(conn, pid) == [] and status(conn, pid) == "CLEANUP_RUNNING"
    assert [a["status"] for a in actions(conn) if a["tool"] == "git:worktree_add"] == ["PLANNED"]


def test_a_folder_inside_another_repository_is_refused(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.repo_path = str(DEMO_APP)                                          # inside the guardian repository itself
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "bad_repo" and "inside the repository" in res["reason"]
    assert not (tmp_path / "wt").exists() and status(conn, pid) == "VERIFIED"


def test_a_dirty_repo_is_refused(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    (repo / "shop.py").write_text((repo / "shop.py").read_text() + "\n# local change\n")
    assert clean(rt, pid, tmp_path)["outcome"] == "repo_dirty"


def test_cleanup_needs_a_verified_proposal(tmp_path):
    rt, conn, source, store, repo = make_cleanup(tmp_path)
    run_monitor(rt)
    pid = conn.execute("SELECT proposal_id FROM proposals WHERE experiment_id=9001").fetchone()[0]
    rt.channel = ScriptedChannel([APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "not_ready" and "PENDING_APPROVAL" in res["reason"]
    assert run_cleanup(rt, "prop_nope", checkpoint_path=tmp_path / "cp.db")["outcome"] == "not_found"


def test_a_crlf_checkout_of_the_demo_app_still_cleans_up(tmp_path):
    """A fresh clone on Windows turns the demo app into CRLF; the exact-text edits must still apply (found by the clean-checkout run)."""
    import shutil
    crlf = tmp_path / "crlf_app"
    shutil.copytree(DEMO_APP, crlf, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    for p in crlf.rglob("*"):
        if p.is_file():
            p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert b"\r\n" in (crlf / "shop.py").read_bytes()
    repo = git.init_demo_repo(crlf, tmp_path / "repo2")
    assert all(b"\r" not in p.read_bytes() for p in repo.rglob("*.py"))
    cfg = cl.Config.load(repo)
    files = cl.read_tree(repo, cfg)
    new, spans, probs = cl.apply_edits(files, good())
    assert not probs and not cl.validate(files, new, spans, "checkout_cta", cfg)[0]


def test_the_git_adapter_refuses_paths_branches_and_shas_it_should_not_touch(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    be = git.GitBackend(tmp_path / "wt")
    sha = git.head_sha(repo)
    ok = {"repo": str(repo), "branch": "guardian/x", "path": str(tmp_path / "wt" / "a"), "base_sha": sha}
    for bad in ({**ok, "path": str(tmp_path / "elsewhere")}, {**ok, "branch": "main"}, {**ok, "base_sha": "HEAD"},
                {**ok, "repo": str(DEMO_APP)}):
        assert not be.call("worktree_add", bad).ok
    assert not (tmp_path / "wt").exists() or not any((tmp_path / "wt").iterdir())
    assert be.call("worktree_add", ok).ok and be.call("worktree_add", ok).data["already"] is True      # idempotent


def test_openrouter_coder_will_not_send_source_without_permission(monkeypatch):
    monkeypatch.setenv("LLM_MODEL_CODER", "some/model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k" * 20)
    monkeypatch.delenv("ALLOW_SOURCE_TO_LLM", raising=False)
    with pytest.raises(coder_mod.NoScript, match="not allowed"):
        coder_mod.OpenRouterCoder()
    monkeypatch.setenv("ALLOW_SOURCE_TO_LLM", "1")
    seen = {}

    def post(url, headers, body):
        seen.update(body=body)
        return '{"edits": [{"path": "a.py", "old": "x", "new": "y"}]}'
    c = coder_mod.OpenRouterCoder(post=post)
    out = c.edits({"flag": "f", "retained": "v", "references": [], "reference_files": ["a.py"], "sdk_calls": []},
                  {"a.py": "x", "secret.py": "TOP"}, ["residual_reference: x"])
    assert out == [{"path": "a.py", "old": "x", "new": "y"}]
    sent = json.dumps(seen["body"])
    assert "TOP" not in sent and "residual_reference" in sent             # only files that contain a reference are sent


# --------------------------------------------------------------------------- a failed cleanup is retryable (D-I9-09)
def test_a_failed_cleanup_can_be_retried_and_a_failed_rollout_cannot(tmp_path):
    """`FAILED` used to be terminal AND the only outcome of a cleanup error, so one bad worktree path, red baseline or
    empty model answer blocked that flag from ever being cleaned up again - while the traffic shift it depends on was
    already VERIFIED. A cleanup error is now CLEANUP_FAILED, which may go back to CLEANUP_OFFERED; a ROLLOUT that
    failed stays terminal and must never reach cleanup."""
    from guardian.store.db import TRANSITIONS, InvalidTransition
    assert "CLEANUP_OFFERED" in TRANSITIONS["CLEANUP_FAILED"]
    assert TRANSITIONS.get("FAILED", ()) == (), "a failed rollout stays terminal"
    assert "CLEANUP_FAILED" not in TRANSITIONS["APPLIED"] and "CLEANUP_FAILED" not in TRANSITIONS["SHIFTING"]

    # the real path: a cleanup stopped by a refused diff, then retried with a coder that behaves
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=ScriptedCoder([MUTATIONS["conversion_removed"][0]]))
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "edits_rejected"
    assert status(conn, pid) == "CLEANUP_FAILED"

    rt.coder = ScriptedCoder()                                              # the canned, correct demo edits
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] in ("pr_approved", "dry_run_preview", "pr_raised"), res
    assert status(conn, pid) != "CLEANUP_FAILED", "the retry got past the stage that failed"
    with pytest.raises(InvalidTransition):
        db.transition(conn, pid, "CLEANUP_FAILED", actor="t", node="t")      # not from here


# ------------------------------------------------------------------------------------ I10: what reaches the commit, and surviving lost artefacts
class DirtyCoder(ScriptedCoder):
    """Stands in for a verification run that writes into the working copy: the canned edits, plus byproducts."""

    def __init__(self, worktree):
        super().__init__()
        self.wt = Path(worktree)

    def edits(self, job, files, feedback):
        out = super().edits(job, files, feedback)
        (self.wt / "junk.log").write_text("left behind by a test run\n", encoding="utf-8")
        with (self.wt / "pytest.ini").open("a", encoding="utf-8") as f:
            f.write("# touched by a test run\n")
        return out


def test_the_commit_holds_the_approved_edits_only_not_test_byproducts(tmp_path):
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.coder = DirtyCoder(Path(rt.worktree_root) / f"job_{pid}")
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    j = job(conn, pid)
    wt = Path(j["worktree_path"])
    edited = sorted(r[0] for r in conn.execute("SELECT path FROM file_edits WHERE job_id=?", (j["job_id"],)))
    in_commit = sorted(git.run(["diff", "--name-only", j["base_sha"], "HEAD"], wt).splitlines())
    assert in_commit == edited, in_commit
    assert "junk.log" not in in_commit and "pytest.ini" not in in_commit
    assert not (wt / "junk.log").exists()                                    # removed, not merely left unstaged
    assert "# touched by a test run" not in (wt / "pytest.ini").read_text(encoding="utf-8")
    dropped = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "BYPRODUCTS_DISCARDED"][0]
    assert dropped["removed"] == ["junk.log"] and dropped["restored"] == ["pytest.ini"]
    assert git.is_clean(wt)


def test_a_lost_cleanup_dir_does_not_wedge_an_approved_job_at_a3(tmp_path):
    """The artefacts are files, not rows: losing them must not strand a verified commit. The recovered numbers have to
    rebuild the SAME plan, or the A3 approval would no longer bind what was shown."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE])                                  # A2 only: A3 is asked and aborts
    assert clean(rt, pid, tmp_path)["outcome"] == "aborted"
    assert status(conn, pid) == "PR_PENDING_APPROVAL"
    asked = rt.channel.requests[-1]
    d = Path(rt.cleanup_dir) / job(conn, pid)["job_id"]
    for f in d.iterdir():
        f.unlink()
    rt.channel = ScriptedChannel([APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    assert status(conn, pid) == "PR_RAISED"
    again = rt.channel.requests[-1] if rt.channel.requests else asked
    assert again["plan_hashes"] == asked["plan_hashes"] and again["evidence_hash"] == asked["evidence_hash"]
    rec = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "ARTEFACTS_RECOVERED"]
    assert rec and sorted(rec[0]["recovered"]) == ["after", "baseline", "residual"]


# ------------------------------------------------------------------------------------ I12: repository readiness
def _rewrite_cleanup_yaml(repo, **changes):
    """Change the target repo's cleanup.yaml and commit it, so the worktree the job cuts carries the change."""
    p = Path(repo) / "cleanup.yaml"
    cfg = __import__("yaml").safe_load(p.read_text(encoding="utf-8"))
    cfg.update(changes)
    p.write_text(__import__("yaml").safe_dump(cfg, sort_keys=False), encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "change cleanup.yaml"], repo)


def test_a_repo_with_no_test_command_is_refused_before_any_edit(tmp_path):
    """Readiness (`D-I12-05`): lint and build cannot tell whether a cleanup changed behaviour, so a repository
    without tests is not a repository a model may be let loose on. The old check only refused when ALL THREE
    commands were missing."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    _rewrite_cleanup_yaml(repo, commands={"lint": "{python} -m compileall -q ."})
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "no_test_command", res
    assert "configures no `test` command" in res["reason"]           # the rest of the sentence is truncated at 300
    assert status(conn, pid) == "CLEANUP_FAILED"
    assert not conn.execute("SELECT COUNT(*) FROM file_edits").fetchone()[0]        # nothing was edited


def test_a_repo_whose_tests_collect_nothing_is_refused(tmp_path):
    """A cleanup verified against an empty suite is not verified."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    _rewrite_cleanup_yaml(repo, commands={"lint": "{python} -m compileall -q .",
                                          "test": "{python} -m pytest -q -p no:cacheprovider --collect-only -k zzz_nothing"})
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "no_tests", res
    assert "no test was collected" in res["reason"]
    assert status(conn, pid) == "CLEANUP_FAILED"


def test_the_baseline_records_skipped_as_well_as_passed(tmp_path):
    """`skipped` has to be measured, or a cleanup that turns passing tests into skips cannot be seen at all."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    base = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "BASELINE_DONE"][0]
    after = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "VERIFICATION_DONE"][0]
    for rec in (base, after):
        assert isinstance(rec["tests_skipped"], int) and isinstance(rec["tests_ran"], int)
    assert base["tests_ran"] >= base["tests_passed"] > 0


def test_the_pr_body_states_the_test_counts_before_and_after(tmp_path):
    """What a code owner reads before merging. Deterministic: parsed from the runner's output, never a model's word."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    shown = {}

    def a3(req):
        shown["body"] = req
        return APPROVE

    rt.channel = ScriptedChannel([APPROVE, a3])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    pr = rt.github.find_pr(job(conn, pid)["branch"])
    body = pr["body"]
    base = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "BASELINE_DONE"][0]
    after = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "VERIFICATION_DONE"][0]
    assert "| | before | after |" in body
    assert f"| passed | {base['tests_passed']} | {after['tests_passed']}" in body
    assert f"| skipped | {base['tests_skipped']} | {after['tests_skipped']}" in body
    assert "not summarised by a model" in body
    # the demo cleanup really does drop two passing tests, so the warning must be there and must name the numbers
    assert after["tests_passed"] < base["tests_passed"]
    assert f"fewer tests pass than before this change** ({base['tests_passed']} to {after['tests_passed']}" in body
    assert "lost coverage rather than a regression" in body
    assert "fewer tests pass" in " ".join(shown["body"]["evidence_lines"])      # and the A3 gate said it too


# ------------------------------- the PR base is the remote's default branch, and must be related
def test_the_pr_opens_against_the_configured_base_not_the_local_head(tmp_path):
    """`git.default_branch` returned `rev-parse HEAD`, and A3 believed the name. A target repo on a
    working branch proposed that branch as the base, and an unpushed branch is on no remote, so
    every PR attempt failed with "base branch ... is not on the remote"."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    base = rt.github.base_branch
    git.run(["checkout", "-q", "-b", "test-suite"], repo)         # exactly the operator's situation
    assert git.current_branch(repo) == "test-suite" != base
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    clean(rt, pid, tmp_path)
    cmd = next(c for c in json.loads(Path(rt.github.path).read_text())["commands"] if "pr create" in c)
    assert f"--base {base}" in cmd, cmd
    assert "test-suite" not in cmd, "the checked-out branch must not become the PR base"


def test_a_cleanup_branched_off_an_unrelated_branch_is_refused(tmp_path):
    """The cleanup branches from the target repo's HEAD. If that is not on the base branch, the PR
    would carry every commit by which the two diverged alongside the flag removal."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    base = rt.github.base_branch
    git.run(["checkout", "-q", "-b", "working"], repo)
    (Path(repo) / "unrelated.txt").write_text("unrelated work by someone else", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-m", "unrelated work"], repo)  # now `working` is ahead of base
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "base_branch_unrelated", res
    assert base in res["reason"] and "working" in res["reason"]
    assert "run the cleanup again" in res["reason"]


def test_a_base_branch_with_no_local_copy_does_not_block(tmp_path):
    """Nothing to compare against is not evidence of a problem."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    git.run(["branch", "-m", "only-branch"], repo)                # the base name now exists nowhere
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] != "base_branch_unrelated", res


# ------------------------------- an expired A3 approval must lead back to the question, not a wall
def test_an_expired_a3_approval_asks_again_instead_of_wedging(tmp_path):
    """Routing asked "is there an approval", `push_branch` asked "is there a FRESH one". Once the
    hour was up the graph went to `push_branch` for ever, which refused with a message promising
    "ask again" that nothing ever honoured: the proposal became unapprovable."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    clean(rt, pid, tmp_path)                                       # through A2 and A3, PR raised
    conn.execute("UPDATE approvals SET issued_at=? WHERE proposal_id=? AND gate='A3'",
                 ("2000-01-01T00:00:00+00:00", pid))               # the approval is now ancient
    conn.execute("UPDATE proposals SET status='PR_PENDING_APPROVAL' WHERE proposal_id=?", (pid,))
    conn.commit()
    rt.channel = ScriptedChannel([])                               # nobody is there to answer
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] != "approval_expired", res
    assert res["stage"] == "request_a3", f"it must route back to the question, not to the push: {res}"
    assert status(conn, pid) == "PR_PENDING_APPROVAL", "and stay answerable"


def test_a_fresh_a3_approval_still_goes_straight_to_the_push(tmp_path):
    """The routing shortcut must survive: an approval inside its ttl is not re-asked."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    clean(rt, pid, tmp_path)
    conn.execute("UPDATE proposals SET status='PR_PENDING_APPROVAL' WHERE proposal_id=?", (pid,))
    conn.commit()
    rt.channel = ScriptedChannel([])
    res = clean(rt, pid, tmp_path)
    assert res["stage"] == "push_branch", f"a valid approval must not be re-asked: {res}"


# ------------------------------------------------------------------------------------ a red suite is feedback, not the end
def _red():
    """A diff that passes every validator and still changes behaviour, so the repo's own tests catch it."""
    bad = good()
    bad[2] = {**bad[2], "new": '    return "Buy now!!"\n'}
    return bad


def test_a_red_suite_is_fed_back_to_the_model_and_a_second_try_can_succeed(tmp_path):
    """`verify` had no retry: one collateral test ended the cleanup even where the fix was legal and
    the model was never told. Removing a flag invalidates assumptions in shared tests that never name
    it, which is exactly when another go is worth having."""
    coder = ScriptedCoder([_red(), good()])                     # first diff goes red, second is the real one
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=coder)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "pr_raised", res                   # it recovered instead of failing
    assert coder.calls == 2
    told = coder.feedback[1]                                    # what the second attempt was given
    assert any("tests that passed before now fail" in f for f in told), told
    retries = [e["detail"] for e in audit.show(conn, pid) if e["type"] == "VERIFICATION_RETRY"]
    assert len(retries) == 1 and retries[0]["left"] == 2 and retries[0]["failed_tests"]
    # the losing attempt left nothing behind: the accepted diff is the only thing committed
    wt = Path(job(conn, pid)["worktree_path"])
    assert "Buy now!!" not in (wt / "shop.py").read_text()
    assert git.run(["rev-list", "--count", f"{job(conn, pid)['base_sha']}..HEAD"], wt) == "1"


def test_the_checks_run_once_when_the_first_diff_is_already_green(tmp_path):
    """The retry must not cost a second suite run on the normal path: `verify` reuses what
    `generate_edits` already recorded rather than running everything again."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path)
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    assert clean(rt, pid, tmp_path)["outcome"] == "pr_raised"
    done = [e for e in audit.show(conn, pid) if e["type"] == "VERIFICATION_DONE"]
    assert len(done) == 1 and done[0]["detail"]["problems"] == []
    runs = {r["kind"] for r in conn.execute("SELECT kind FROM verification_runs WHERE job_id=?", (f"job_{pid}",))}
    assert runs == {f"{p}_{k}" for p in ("baseline", "after") for k in ("lint", "build", "test")}


def test_a_failing_test_in_a_file_the_cleanup_may_not_touch_says_so(tmp_path):
    """Fix 3: a file with no reference to the flag is untouchable by rule, so the model must not burn
    attempts on it and the operator needs to know the failure is theirs."""
    rt, conn, source, store, repo, pid = verified_world(tmp_path, coder=ScriptedCoder([_red()]))
    rt.channel = ScriptedChannel([APPROVE, APPROVE])
    res = clean(rt, pid, tmp_path)
    assert res["outcome"] == "verification_failed"
    hint = [f for f in rt.coder.feedback[1] if "no reference to" in f or "mentions" in f]
    assert hint, rt.coder.feedback[1]
    assert "checkout_cta" in hint[0]
