"""The runner's pure parts: the NEXT_STEP table, the ask store's refusals, the instance lock, preflight."""
import json

import pytest

from guardian.runner import nextstep
from guardian.runner.asks import AskRefused, AskStore, DbChannel, Waiting, ack_required, current_approver, plan_digest
from guardian.runner.lock import AlreadyRunning, InstanceLock
from guardian.runner.preflight import environments_check, required_secrets
from guardian.store import db

EV, PH = "e" * 64, "p" * 64


def test_every_state_has_a_next_step_decision():
    assert nextstep.missing_states() == [], "a new proposal state must say what the runner does with it"
    assert set(nextstep.NEXT_STEP) == set(db.STATES)
    assert all(nextstep.NEXT_STEP[s] is None for s in nextstep.TERMINAL)


def make_world(status="PENDING_APPROVAL"):
    conn = db.open_db(":memory:", synchronous="OFF")
    pid = db.create_proposal(conn, kind="ROLLBACK", experiment_id=1, environment_id=2, feature_id=3, feature_name="f", verdict="SEVERE_HARM",
                             priority="HIGH", plan_hash=PH, evidence_hash=EV)
    db.update_proposal_fields(conn, pid, to_state_json=json.dumps({"plan_hashes": {"control": PH}}))
    return conn, pid


def request(pid, **over):
    r = {"proposal_id": pid, "gate": "A1", "kind": "ROLLBACK", "headline": "h", "priority": "HIGH", "alert": True, "verdict": "SEVERE_HARM",
         "experiment_id": 1, "experiment_name": "x", "feature_name": "f", "environment_id": 2, "mode": "dry_run", "evidence_hash": EV,
         "evidence_lines": [], "candidates": ["control"], "choose_required": False, "plan_hashes": {"control": PH},
         "typed_phrase": "END 1", "steps": [], "steps_by_candidate": {}, "ttl_minutes": 60}
    r.update(over)
    return r


def test_ask_opens_once_and_answer_needs_the_typed_phrase():
    conn, pid = make_world()
    ch = DbChannel(conn)
    for _ in range(3):                                           # asking again while open is a no-op, never a second row
        with pytest.raises(Waiting):
            ch.ask(request(pid))
    assert len(ch.store.open_asks()) == 1
    ask = ch.store.open_asks()[0]
    with pytest.raises(AskRefused, match="END 1"):
        ch.store.answer(ask["id"], {"decision": "approve", "typed_phrase": "end 1"}, current_approver())
    assert ch.store.get(ask["id"])["status"] == "open"
    ok = ch.store.answer(ask["id"], {"decision": "approve", "typed_phrase": "END 1"}, "local-operator")
    assert ok.ok and not ok.duplicate
    again = ch.store.answer(ask["id"], {"decision": "reject"}, "local-operator")      # double submit: the first answer stands
    assert again.duplicate and json.loads(ch.store.get(ask["id"])["answer_json"])["decision"] == "approve"
    d = ch.ask(request(pid))                                      # the graph gets the decision back, with hashes from the request
    assert d["decision"] == "approve" and d["actor"] == "human:local-operator" and d["plan_hash"] == PH and d["evidence_hash"] == EV


def test_changed_evidence_withdraws_the_ask_and_refuses_the_answer():
    conn, pid = make_world()
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ask = ch.store.open_asks()[0]
    db.update_proposal_fields(conn, pid, evidence_hash="f" * 64)
    with pytest.raises(AskRefused, match="changed"):
        ch.store.answer(ask["id"], {"decision": "approve", "typed_phrase": "END 1"}, "local-operator")
    assert ch.store.get(ask["id"])["status"] == "withdrawn"
    with pytest.raises(Waiting):                                  # and the graph's next ask is a new row with the new hash
        ch.ask(request(pid, evidence_hash="f" * 64))
    assert [a["status"] for a in ch.store.for_proposal(pid)] == ["withdrawn", "open"]


def test_a_changed_plan_replaces_the_open_ask():
    conn, pid = make_world()
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    with pytest.raises(Waiting):
        ch.ask(request(pid, plan_hashes={"control": "q" * 64}))
    assert [a["status"] for a in ch.store.for_proposal(pid)] == ["withdrawn", "open"]


def test_orphans_are_withdrawn_when_the_proposal_leaves_the_gate():
    conn, pid = make_world()
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    db.transition(conn, pid, "SUPERSEDED", actor="system")
    assert ch.store.withdraw_orphans() == 1 and ch.store.open_asks() == []
    with pytest.raises(AskRefused):
        ch.store.answer(ch.store.for_proposal(pid)[0]["id"], {"decision": "reject"}, "local-operator")


def test_an_answer_the_graph_rejects_becomes_a_fresh_question():
    conn, pid = make_world()
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    ch.store.answer(ch.store.open_asks()[0]["id"], {"decision": "reject"}, "local-operator")
    ch.ask(request(pid))                                          # served once
    with pytest.raises(Waiting):                                  # asked again: the spent answer is consumed, a new ask opens
        ch.ask(request(pid))
    assert [a["status"] for a in ch.store.for_proposal(pid)] == ["answered", "open"]


def test_a3_with_fewer_passing_tests_needs_the_tick():
    conn, pid = make_world("CLEANUP_RUNNING")
    r = request(pid, gate="A3", typed_phrase=None, evidence_lines=["5 fewer tests pass than before (12 to 7)."])
    assert ack_required(r) and not ack_required(request(pid, gate="A3"))
    assert plan_digest(r) == plan_digest(request(pid))


def test_lock_refuses_a_second_instance_and_survives_a_dead_owner(tmp_path):
    a = InstanceLock(tmp_path / "x.lock")
    a.acquire()
    with pytest.raises(AlreadyRunning):
        InstanceLock(tmp_path / "x.lock").acquire()
    a.release()
    InstanceLock(tmp_path / "x.lock").acquire()                   # released: free again
    (tmp_path / "y.lock").write_text(json.dumps({"pid": 2 ** 22 + 12345, "heartbeat": 9e12}))
    InstanceLock(tmp_path / "y.lock").acquire()                   # fresh heartbeat but no such process: taken over


def test_preflight_names_the_secrets_each_mode_needs():
    assert required_secrets("dry_run", "fixtures", "fake") == ["APPROVAL_HMAC_SECRET"]
    live = required_secrets("live", "mcp", "real")
    assert {"FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY", "APPROVAL_HMAC_SECRET", "GITHUB_TOKEN"} <= set(live)


# ------------------------------------------------- preflight: guardian.yaml and policy.yaml must agree
def _cfg(sandbox_id, targets=()):
    from guardian.setup.config import Config, EnvRef
    c = Config()
    c.flagsmith.sandbox_environment = EnvRef(id=sandbox_id, name="Development") if sandbox_id else EnvRef()
    c.flagsmith.target_environments = [EnvRef(id=i, name=f"t{i}") for i in targets]
    return c


def _policy(*allowed):
    from dataclasses import replace
    from guardian.policy import Policy
    return replace(Policy(), allowed_environments=tuple(allowed))


def test_an_environment_policy_does_not_allow_fails_preflight(tmp_path):
    """The silent killer: a new Flagsmith project's ids against policy.yaml's old ones."""
    c = environments_check(_cfg(121707), _policy(119158), tmp_path)
    assert not c.ok and "121707" in c.detail and "119158" in c.detail


def test_the_matching_case_passes(tmp_path):
    assert environments_check(_cfg(119158), _policy(119158), tmp_path).ok


def test_a_target_environment_counts_as_a_match(tmp_path):
    assert environments_check(_cfg(121707, targets=(119158,)), _policy(119158), tmp_path).ok


def test_an_empty_allow_list_fails_before_anything_else(tmp_path):
    c = environments_check(_cfg(121707), _policy(), tmp_path)
    assert not c.ok and "empty" in c.detail


def test_a_config_naming_no_environment_is_not_called_wrong(tmp_path):
    """Nothing to compare is not a mismatch: say so rather than invent a failure."""
    assert environments_check(_cfg(None), _policy(119158), tmp_path).ok


def test_the_draft_is_pointed_at_when_one_exists(tmp_path):
    (tmp_path / "policy.draft.yaml").write_text("allowed_environments:\n- 121707\n", encoding="utf-8")
    c = environments_check(_cfg(121707), _policy(119158), tmp_path)
    assert not c.ok and "policy.draft.yaml" in c.detail
    assert "merge it into policy.yaml" in c.detail


# ------------------------------------------------- `--live` means live: reads AND writes
def _flags(argv, cmd="run", monkeypatch=None):
    """What `apply_source_flags` leaves in the environment. It is deliberately not `main`:
    driving `main(["run", ...])` dispatches the command and starts a real server."""
    import os
    from unittest import mock
    from guardian.cli import apply_source_flags
    with mock.patch.dict(os.environ, {}, clear=False):
        for k in ("RESULTS_SOURCE", "GUARDIAN_MODE", "GUARDIAN_REPLAY_DIR"):
            os.environ.pop(k, None)
        rest = apply_source_flags(cmd, [cmd, *argv])
        return os.environ.get("RESULTS_SOURCE"), os.environ.get("GUARDIAN_MODE"), rest


def test_live_arms_writes_not_only_reads():
    """It set RESULTS_SOURCE alone, so `run --live` printed DRY_RUN and applied nothing."""
    src, mode, _ = _flags(["--live"])
    assert (src, mode) == ("mcp", "live")


def test_dry_run_is_the_explicit_way_back_to_live_reads_only():
    """Watching live numbers without arming anything stays available, by saying so."""
    assert _flags(["--live", "--dry-run"])[:2] == ("mcp", "dry_run")


def test_a_replay_never_arms_writes():
    """`preflight` refuses a replay in live mode; the flag must not manufacture that clash."""
    src, mode, _ = _flags(["--replay"])
    assert src == "mcp" and mode is None


def test_replay_wins_over_live_rather_than_arming_both():
    src, mode, _ = _flags(["--replay", "--live"])
    assert src == "mcp" and mode is None


def test_without_a_flag_nothing_is_armed():
    assert _flags([])[:2] == (None, None)


def test_the_flags_are_consumed_before_the_command_sees_them():
    assert _flags(["--live", "--dry-run", "--port", "8765"])[2] == ["run", "--port", "8765"]


def test_watch_keeps_its_own_copy_of_the_flags():
    """`watch` parses them itself, so they must survive for it."""
    assert "--live" in _flags(["--live"], cmd="watch")[2]


def test_a_command_that_takes_no_source_flag_is_untouched():
    src, mode, rest = _flags(["--live"], cmd="doctor")
    assert (src, mode) == (None, None) and rest == ["doctor", "--live"]


# ------------------------------------------------- the live chain: the recompute and what preflight demands
def test_a_configured_coder_makes_its_key_required():
    """`build_coder` falls back to the SCRIPTED coder when the key is missing, so without this the
    cleanup is approved at A2 and then stops at `generate_edits` - after a person has said yes."""
    assert "OPENROUTER_API_KEY" not in required_secrets("live", "mcp", "real")
    assert "OPENROUTER_API_KEY" in required_secrets("live", "mcp", "real", coder=True)


def test_the_target_repository_is_checked_at_startup(tmp_path):
    from guardian.adapters import git
    from guardian.runner.preflight import repo_check
    from guardian.setup.config import Config

    cfg = Config()
    cfg.target_repo_path = ""
    assert repo_check(cfg).ok                                   # no cleanup configured is not a failure
    cfg.target_repo_path = str(tmp_path / "nope")
    assert not repo_check(cfg).ok
    repo = tmp_path / "r"
    repo.mkdir()
    git.run(["init", "-q", "-b", "main"], repo)
    (repo / "a.txt").write_text("x", encoding="utf-8")
    git.run(["add", "-A"], repo)
    git.run([*git.IDENT, "commit", "-q", "-m", "one"], repo)
    cfg.target_repo_path = str(repo)
    assert repo_check(cfg).ok and "main" in repo_check(cfg).detail
    (repo / "b.txt").write_text("y", encoding="utf-8")
    assert "uncommitted changes" in repo_check(cfg).detail      # a cleanup would refuse: say so now


class _Src:
    def __init__(self, ids):
        self.ids = ids

    def discover_experiments(self, project_id=None, *, environment_id=None, statuses=None):
        return [type("S", (), {"experiment_id": i})() for i in self.ids.get(environment_id, [])]


class _Rt:
    def __init__(self, conn, recompute, envs, ids):
        from dataclasses import replace

        from guardian.policy import Policy
        self.conn, self.recompute, self.source = conn, recompute, _Src(ids)
        self.policy = replace(Policy(), allowed_environments=tuple(envs))


def _runner(rt):
    from guardian.runner.loop import Runner
    r = Runner(lambda ch: rt, db_path=":memory:", checkpoint_path=":memory:")
    r.rt = rt
    return r


def test_the_cycle_asks_for_a_recompute_before_it_reads():
    """On a real project results carry an `as_of` from the last recompute only, so without this every
    verdict is DATA_UNTRUSTED on stale_results and `guardian run --live` never raises an alert."""
    conn, _ = make_world()
    seen = []

    class Rep:
        problems: list = []
    _runner(_Rt(conn, lambda env, ids: (seen.append((env, ids)), Rep())[1], [7, 8], {7: [1, 2], 8: []}))._recompute()
    assert seen == [(7, [1, 2])]                                 # the empty environment is not asked about


def test_a_recompute_that_fails_never_stops_the_cycle():
    conn, _ = make_world()

    def boom(env, ids):
        raise RuntimeError("502 from the warehouse")
    r = _runner(_Rt(conn, boom, [7], {7: [1]}))
    r._recompute()                                               # does not raise: the staleness gate still protects us
    assert r.errors and r.errors[-1]["where"] == "recompute"


def test_no_recompute_port_is_not_an_error():
    conn, _ = make_world()
    _runner(_Rt(conn, None, [7], {7: [1]}))._recompute()
