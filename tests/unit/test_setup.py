"""I2: the setup wizard, the credential broker, the config file and the secret canary.

No real key is used anywhere: every value here is obviously fake (`fs_test_FAKE_*`), every
validator is injected, and nothing reaches a network (plan section 7.3).

Acceptance rows covered (plan section 9, "Setup and secrets"):
  W1 a bad key is rejected          W2 a skipped group disables only its own features
  W3 non-interactive missing secret fails closed and monitoring continues
  W4 a production environment needs the typed `PROD <env>`
  W5 the canary finds no secret anywhere - and the canary itself is proved non-vacuous
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from guardian.gateway.redact import Redactor
from guardian.setup import config as C
from guardian.setup.broker import Broker, MissingSecret, is_interactive
from guardian.setup.store import SECRET_NAMES, SecretStore, tail
from guardian.setup.wizard import DISABLES, FAILED, OK, SKIPPED, Probes, Wizard

FAKE_MASTER = "fs_test_FAKE_master_0000"
FAKE_CLIENT = "fs_test_FAKE_client_0000"
FAKE_TOKEN = "github_pat_FAKE_0000000000000000000000"


# --------------------------------------------------------------------------- a scripted channel
class ScriptedSetupChannel:
    """Answers the wizard from queues, and records everything it was told."""

    def __init__(self, secrets=(), texts=(), choices=(), confirms=()):
        self.secrets, self.texts = list(secrets), list(texts)
        self.choices, self.confirms = list(choices), list(confirms)
        self.said: list[str] = []

    def notify(self, message) -> None:
        self.said.append(f"{message.title}: {message.body}")

    def ask_secret(self, prompt: str) -> str:
        return self.secrets.pop(0) if self.secrets else ""

    def ask_text(self, prompt: str, default: str = "") -> str:
        return self.texts.pop(0) if self.texts else default

    def ask_choice(self, prompt: str, choices: list[str], default: str | None = None) -> str:
        return self.choices.pop(0) if self.choices else (default or choices[0])

    def confirm(self, prompt: str, default: bool = False) -> bool:
        """Mirrors CliChannel: an unanswered prompt takes the DEFAULT, which is no.

        The first version of this fake returned False unconditionally, which is why it passed
        while the real channel defaulted to True and would have allowed production on a bare
        Enter. A fake that is kinder than reality hides exactly this class of bug.
        """
        return self.confirms.pop(0) if self.confirms else default

    @property
    def transcript(self) -> str:
        return "\n".join(self.said)


@pytest.fixture(autouse=True)
def _no_secret_leaks_between_tests(monkeypatch):
    """`SecretStore.set` writes to `os.environ` on purpose (D-I2-14), so each test starts clean.

    Without this, one test's fake key is visible to the next through the process environment, and
    tests that assert "no key exists anywhere" pass or fail depending on ordering.
    """
    import os
    for name in SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)
    yield


def store_at(tmp_path: Path) -> SecretStore:
    return SecretStore(path=tmp_path / ".env")


def keyed_store(tmp_path: Path) -> SecretStore:
    """A store that already holds a valid key, as it would after step 2."""
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    return s


ORGS = {"results": [{"id": 41666, "name": "Acme"}]}
PROJECTS = {"result": [{"id": 55611, "name": "Test project"}]}
ENVS = {"result": [{"id": 119158, "name": "Development", "api_key": FAKE_CLIENT},
                   {"id": 119157, "name": "Production", "api_key": "fs_test_FAKE_prod_0000"}]}


def good_mcp(tool: str, args: dict, key: str | None = None):
    """Mirrors `probes.mcp_caller`: it takes the credential and RAISES without one.

    The first version treated a missing key as fine, so every step-3 test passed while the real
    wizard failed with "no Flagsmith key given" and could never list an organisation. A fake that
    is more forgiving than the real caller hides exactly the bug it is meant to catch - the same
    lesson as D-I2-08.
    """
    if not key:
        raise RuntimeError("no Flagsmith key given")
    if key != FAKE_MASTER:
        raise RuntimeError("HTTP error 401: Unauthorized - {'detail': 'Valid Master API Key not found.'}")
    return {"list_organizations": ORGS, "list_projects_in_organization": PROJECTS,
            "list_project_environments": ENVS}[tool]



def metrics_mcp(one_metric: bool = True):
    """`good_mcp` plus the two calls step 9 makes. `one_metric` is the case that used to prompt."""
    two = [{"metric": 9104, "metric_name": "payment_failure", "expected_direction": "decrease"},
           {"metric": 9105, "metric_name": "ticket_rate", "expected_direction": "decrease"}]
    one = two[:1]

    def call(tool: str, args: dict, key: str | None = None):
        if tool == "list_experiments":
            return {"result": [{"id": 9004, "name": "checkout experiment"}]}
        if tool == "get_experiment":
            return {"metrics": one if one_metric else two}
        return good_mcp(tool, args, key)
    return call

# =========================================================================== config
def test_config_round_trips_and_refuses_unknown_keys(tmp_path):
    cfg = C.Config(profile="sandbox")
    cfg.flagsmith.project_id = 55611
    cfg.flagsmith.sandbox_environment = C.EnvRef(id=119158, name="Development")
    p = C.save(cfg, root=tmp_path)
    back = C.load(root=tmp_path)
    assert back.profile == "sandbox" and back.flagsmith.project_id == 55611
    assert back.flagsmith.sandbox_environment.name == "Development"

    p.write_text(p.read_text(encoding="utf-8") + "\nnot_a_real_key: 1\n", encoding="utf-8")
    with pytest.raises(C.ConfigError, match="unknown key"):
        C.load(root=tmp_path)


def test_no_config_file_means_the_2b_demo_world(tmp_path):
    """The regression lock must not change meaning just because guardian.yaml is absent."""
    cfg = C.load(root=tmp_path)
    assert cfg.profile == "demo"
    assert cfg.flagsmith.project_id == C.DEMO_PROJECT_ID == 55611
    assert cfg.writable_environment_ids() == [119158]
    assert cfg.adapter("results") == "fixtures" and cfg.adapter("flags") == "fake"
    assert cfg.setup_complete is True                      # demo needs no credentials


def test_config_never_holds_a_secret(tmp_path):
    cfg = C.Config(profile="live")
    cfg.github.repo = "owner/name"
    C.save(cfg, root=tmp_path)
    text = (tmp_path / "guardian.yaml").read_text(encoding="utf-8")
    for name in SECRET_NAMES:
        assert name not in text, f"{name} must never be written into guardian.yaml"


def test_production_names_are_recognised_by_marker_not_only_by_id():
    assert C.is_production_name("Production") and C.is_production_name("prod-eu")
    assert C.is_production_name("Live") and not C.is_production_name("Development")
    assert C.EnvRef(id=C.PRODUCTION_ENV_ID, name="anything").looks_production


# =========================================================================== store
def test_store_reports_names_never_values(tmp_path):
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    assert s.names_present() == ["FLAGSMITH_API_KEY"]
    assert s.get("FLAGSMITH_API_KEY") == FAKE_MASTER
    assert FAKE_MASTER not in tail(FAKE_MASTER) and tail(FAKE_MASTER).endswith(FAKE_MASTER[-4:])


def test_store_refuses_an_unknown_secret_name(tmp_path):
    with pytest.raises(ValueError, match="unknown secret"):
        store_at(tmp_path).set("NOT_A_SECRET", "x")


def test_store_rewrites_in_place_without_losing_comments(tmp_path):
    p = tmp_path / ".env"
    p.write_text("# a comment\nFLAGSMITH_API_KEY=old\nOTHER=keep\n", encoding="utf-8")
    s = SecretStore(path=p)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    text = p.read_text(encoding="utf-8")
    assert "# a comment" in text and "OTHER=keep" in text and f"FLAGSMITH_API_KEY={FAKE_MASTER}" in text
    assert "old" not in text


# =========================================================================== W1: bad key
def test_w1_a_bad_key_is_rejected_and_never_stored(tmp_path):
    ch = ScriptedSetupChannel(secrets=["wrong-key", "wrong-again", "wrong-once-more"],
                           texts=["https://mcp.flagsmith.com"])
    s = store_at(tmp_path)
    w = Wizard(ch, s, Probes(mcp_call=good_mcp), root=tmp_path)
    r = w.step2_flagsmith_key()
    assert r.status == FAILED
    assert s.get("FLAGSMITH_API_KEY") is None, "a rejected key must never be stored"
    assert "401" in ch.transcript or "Unauthorized" in ch.transcript


def test_w1_a_good_key_is_accepted_and_only_its_tail_is_shown(tmp_path):
    ch = ScriptedSetupChannel(secrets=[FAKE_MASTER], texts=["https://mcp.flagsmith.com"])
    s = store_at(tmp_path)
    r = Wizard(ch, s, Probes(mcp_call=good_mcp), root=tmp_path).step2_flagsmith_key()
    assert r.status == OK and s.get("FLAGSMITH_API_KEY") == FAKE_MASTER
    assert FAKE_MASTER not in ch.transcript, "the key itself must never be echoed"
    assert FAKE_MASTER[-4:] in ch.transcript


def test_the_key_is_validated_with_list_organizations_not_tools_list(tmp_path):
    """B0: tools/list succeeds with a bad key, so validating with it would wave a wrong key through."""
    called: list[str] = []

    def spy(tool: str, args: dict, key: str | None = None):
        called.append(tool)
        return good_mcp(tool, args, key)

    ch = ScriptedSetupChannel(secrets=[FAKE_MASTER], texts=["https://mcp.flagsmith.com"])
    Wizard(ch, store_at(tmp_path), Probes(mcp_call=spy), root=tmp_path).step2_flagsmith_key()
    assert called == ["list_organizations"]
    assert "tools/list" not in called


# =========================================================================== W4: production phrase
def test_w4_a_production_environment_needs_the_typed_phrase(tmp_path):
    """Confirming is not enough: the exact `PROD <name>` phrase must be typed."""
    # one organisation and one project, so those are chosen without a prompt; only the
    # environment pick asks, because there are two.
    ch = ScriptedSetupChannel(choices=["Development (119158)"],
                           confirms=[True],                 # yes, allow writes to Production...
                           texts=["PROD Production"])       # ...and type the phrase correctly
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    r = w.step3_targets()
    assert r.status == OK, r.detail
    assert [e.name for e in w.cfg.flagsmith.target_environments] == ["Production"]


def test_w4_a_wrong_phrase_leaves_production_unwritable(tmp_path):
    ch = ScriptedSetupChannel(choices=["Development (119158)"],
                           confirms=[True], texts=["prod production"])      # wrong case
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    w.step3_targets()
    assert w.cfg.flagsmith.target_environments == []
    assert w.cfg.production_targets() == []


def test_production_is_unticked_by_default(tmp_path):
    """Default answers decline, so a person must opt IN to production, never out."""
    ch = ScriptedSetupChannel(choices=["Development (119158)"])
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    w.step3_targets()
    assert w.cfg.flagsmith.target_environments == []
    assert w.cfg.writable_environment_ids() == [119158]


# =========================================================================== W2: skip paths
def test_w2_the_demo_profile_skips_every_credential_step(tmp_path):
    ch = ScriptedSetupChannel()
    s = store_at(tmp_path)
    w = Wizard(ch, s, Probes(), root=tmp_path)
    assert w.run(profile="demo") == 0
    skipped = {r.name for r in w.results if r.status == SKIPPED}
    assert {"flagsmith_key", "github", "llm", "slack", "metrics"} <= skipped
    # ...but the generated approval secret is still there, because the fake world mints tokens
    assert s.get("APPROVAL_HMAC_SECRET") and len(s.get("APPROVAL_HMAC_SECRET")) >= 32
    assert w.cfg.setup_complete


def test_w2_a_skipped_group_disables_only_its_own_features(tmp_path):
    """Skipping the LLM must not disable GitHub, and vice versa."""
    ch = ScriptedSetupChannel()                  # no secrets queued: every ask_secret returns ""
    w = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path)
    w.step8_llm()
    assert w.results[-1].status == SKIPPED
    w.step12_summary()
    text = ch.transcript
    for feature in DISABLES["llm"]:
        assert feature in text, f"the summary must say that {feature!r} is disabled"
    for feature in DISABLES["github"]:
        assert feature not in text, "skipping the LLM must not disable GitHub"
    assert w.cfg.llm.enabled is False


def test_w2_skipping_the_llm_leaves_cleanup_report_only(tmp_path):
    ch = ScriptedSetupChannel()
    w = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path)
    w.step8_llm()
    assert w.cfg.llm.enabled is False and w.cfg.llm.llm_for_code is False


def test_the_approval_secret_is_generated_and_never_asked_for(tmp_path):
    """Step 11 is the one secret a person does not choose."""
    ch = ScriptedSetupChannel(secrets=["should-never-be-read"])
    s = store_at(tmp_path)
    r = Wizard(ch, s, Probes(), root=tmp_path).step11_approval_secret()
    assert r.status == OK
    assert s.get("APPROVAL_HMAC_SECRET") != "should-never-be-read"
    assert len(s.get("APPROVAL_HMAC_SECRET")) >= 64          # token_hex(32)
    assert ch.secrets == ["should-never-be-read"], "step 11 must not consume a secret prompt"


# =========================================================================== W3: fail closed
def test_w3_a_missing_secret_in_a_non_interactive_run_fails_closed(tmp_path):
    """No prompt, no guess, no silent continue: raise, audit, and name the remedy."""
    b = Broker(store=store_at(tmp_path), interactive=False)
    with pytest.raises(MissingSecret) as e:
        b.require("FLAGSMITH_API_KEY", "read live experiments")
    assert "guardian setup --only flagsmith" in str(e.value)
    assert e.value.remedy == "guardian setup --only flagsmith"
    assert b.skipped == {"FLAGSMITH_API_KEY": "read live experiments"}


def test_w3_the_skip_is_audited_and_a_broken_audit_does_not_crash_the_run(tmp_path):
    from guardian.store import db
    conn = db.open_db(str(tmp_path / "g.db"), synchronous="NORMAL")
    b = Broker(store=store_at(tmp_path), conn=conn, interactive=False)
    with pytest.raises(MissingSecret):
        b.require("GITHUB_TOKEN", "open a pull request")
    rows = conn.execute(
        "select event_type, actor, payload_json from audit_events where event_type='SECRET_MISSING'").fetchall()
    assert rows, "the skip must be audited"
    assert rows[0]["actor"] == "system:broker"
    payload = json.loads(rows[0]["payload_json"])
    assert payload["secret"] == "GITHUB_TOKEN"
    assert payload["remedy"] == "guardian setup --only github"

    class Broken:
        def execute(self, *a, **k):
            raise RuntimeError("database is gone")
    b2 = Broker(store=store_at(tmp_path), conn=Broken(), interactive=False)
    with pytest.raises(MissingSecret):                      # still MissingSecret, not RuntimeError
        b2.require("OPENROUTER_API_KEY", "narrate")


def test_w3_an_interactive_run_prompts_and_an_empty_answer_still_fails_closed(tmp_path):
    ch = ScriptedSetupChannel(secrets=[""])
    b = Broker(store=store_at(tmp_path), channel=ch, interactive=True)
    with pytest.raises(MissingSecret):
        b.require("FLAGSMITH_API_KEY", "read live experiments")
    assert "guardian setup --only flagsmith" in ch.transcript


def test_w3_a_prompted_secret_is_validated_before_it_is_accepted(tmp_path):
    ch = ScriptedSetupChannel(secrets=["bad-value"], confirms=[True])
    b = Broker(store=store_at(tmp_path), channel=ch, interactive=True,
               validators={"FLAGSMITH_API_KEY": lambda v: (False, "rejected: not a key")})
    with pytest.raises(MissingSecret):
        b.require("FLAGSMITH_API_KEY", "read")
    assert "rejected: not a key" in ch.transcript


def test_is_interactive_is_false_when_the_environment_says_so(monkeypatch):
    monkeypatch.setenv("GUARDIAN_NON_INTERACTIVE", "1")
    assert is_interactive() is False


# =========================================================================== the redactor link
def test_the_broker_teaches_the_redactor_every_secret_by_value(tmp_path):
    """This is what makes the canary possible: scrubbing by VALUE, not by key name."""
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    r = Redactor()
    b = Broker(store=s, redactor=r)
    assert r.contains_secret(FAKE_MASTER) is False          # not known yet
    assert b.require("FLAGSMITH_API_KEY", "read") == FAKE_MASTER
    assert r.contains_secret(FAKE_MASTER) is True
    assert FAKE_MASTER not in r.text(f"call failed with key {FAKE_MASTER} attached")
    assert FAKE_MASTER not in json.dumps(r.obj({"nested": {"detail": f"key={FAKE_MASTER}"}}))


def test_a_github_token_is_registered_in_its_base64_form_too(tmp_path):
    """D-2B-48: git's credential helper leaks the token base64-encoded, not verbatim."""
    from guardian.adapters import git as gitmod
    s = store_at(tmp_path)
    s.set("GITHUB_TOKEN", FAKE_TOKEN)
    r = Redactor()
    Broker(store=s, redactor=r).require("GITHUB_TOKEN", "push")
    for form in gitmod.secret_forms(FAKE_TOKEN):
        if form and len(form) >= 6:
            assert r.contains_secret(form), f"the redactor must know the form {form[:12]}..."


def test_broker_names_are_reported_values_are_not(tmp_path):
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    b = Broker(store=s, redactor=Redactor())
    b.require("FLAGSMITH_API_KEY", "read")
    assert b.handed_out() == ["FLAGSMITH_API_KEY"]
    assert FAKE_MASTER not in repr(b.handed_out())


# =========================================================================== W5: the canary
SCAN_SUFFIXES = (".json", ".yaml", ".yml", ".md", ".txt", ".log", ".patch", ".db", ".sql", ".py", ".env", "")


def scan_for_secrets(root: Path, needles: list[str]) -> list[str]:
    """Every file under `root`, read as bytes so a sqlite database is scanned too."""
    hits = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            blob = p.read_bytes()
        except OSError:
            continue
        for n in needles:
            if n.encode() in blob:
                hits.append(f"{p}: {n[:12]}...")
    return hits


def test_w5_the_canary_scanner_is_not_vacuous(tmp_path):
    """Prove the scanner finds a planted secret, so a clean result later means something."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "leak.json").write_text(json.dumps({"k": FAKE_MASTER}), encoding="utf-8")
    (tmp_path / "sub" / "leak.db").write_bytes(b"\x00\x01" + FAKE_CLIENT.encode() + b"\x02")
    hits = scan_for_secrets(tmp_path, [FAKE_MASTER, FAKE_CLIENT])
    assert len(hits) == 2, f"the scanner missed a planted secret: {hits}"


def test_w5_no_secret_reaches_the_store_logs_or_artifacts(tmp_path, monkeypatch):
    """Run a real scenario in a private world with fake secrets loaded, then scan everything."""
    from guardian import scenarios

    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    s.set("FLAGSMITH_CLIENT_ENV_KEY", FAKE_CLIENT)
    s.set("GITHUB_TOKEN", FAKE_TOKEN)
    redactor = Redactor()
    broker = Broker(store=s, redactor=redactor)
    for name in ("FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY", "GITHUB_TOKEN"):
        broker.require(name, "canary")                      # hand them out, as adapters would

    world = tmp_path / "worlds"
    monkeypatch.setattr(scenarios, "ROOT", tmp_path)
    monkeypatch.setattr(scenarios, "DEMO_ROOT", "worlds")
    res = scenarios.run_scenario("S1")
    assert res.ok, f"S1 must pass for the canary to mean anything: {res}"

    needles = [FAKE_MASTER, FAKE_CLIENT, FAKE_TOKEN]
    hits = [h for h in scan_for_secrets(world, needles)] if world.exists() else []
    assert not hits, f"a secret reached an artifact: {hits}"
    # and the .env itself is the ONLY place the values live
    env_hits = scan_for_secrets(tmp_path, needles)
    assert all(h.startswith(str(tmp_path / ".env")) for h in env_hits), \
        f"secrets found outside .env: {[h for h in env_hits if not h.startswith(str(tmp_path / '.env'))]}"


# =========================================================================== doctor
def test_doctor_demo_profile_passes_with_no_secrets_present(tmp_path):
    """The I2 definition of done."""
    from guardian import doctor
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    rows = doctor.check_setup(root=tmp_path, profile="demo")
    by = {name: (ok, msg) for name, ok, msg in rows}
    assert by["config_valid"][0] and by["profile"][0] and by["adapters_resolve"][0]
    assert by["secrets_present"][0], by["secrets_present"][1]
    assert by["gitignore_covers_env"][0] and by["env_file_not_tracked"][0]
    assert by["no_production_target"][0]


def test_doctor_fails_when_gitignore_does_not_cover_env(tmp_path):
    from guardian import doctor
    (tmp_path / ".gitignore").write_text("# nothing useful\n", encoding="utf-8")
    by = {n: ok for n, ok, _ in doctor.check_setup(root=tmp_path, profile="demo")}
    assert by["gitignore_covers_env"] is False


def test_doctor_reports_an_allowed_production_target_as_a_failure(tmp_path):
    from guardian import doctor
    cfg = C.Config(profile="live")
    cfg.flagsmith.target_environments = [C.EnvRef(id=999, name="Production EU")]
    C.save(cfg, root=tmp_path)
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    by = {n: (ok, msg) for n, ok, msg in doctor.check_setup(root=tmp_path)}
    assert by["no_production_target"][0] is False
    assert "Production EU" in by["no_production_target"][1]


# =========================================================================== prompt defaults
def test_the_real_channel_declines_on_a_bare_enter(monkeypatch):
    """Nothing is granted by pressing Enter: not production, not Slack, not saving a secret."""
    import rich.prompt

    from guardian.channels.cli import CliChannel

    seen = {}

    def fake_ask(prompt, *, console=None, default=None, **kw):
        seen["default"] = default
        return default                              # what rich returns for a bare Enter

    monkeypatch.setattr(rich.prompt.Confirm, "ask", staticmethod(fake_ask))
    ch = CliChannel()
    assert ch.confirm("Allow writes to Production?") is False
    assert seen["default"] is False
    assert ch.confirm("Opt out of something?", default=True) is True


def test_production_is_declined_when_the_person_just_presses_enter(tmp_path):
    """End to end through the wizard, with the fake now mirroring the real default."""
    ch = ScriptedSetupChannel(choices=["Development (119158)"])      # no confirms queued at all
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    assert w.step3_targets().status == OK
    assert w.cfg.flagsmith.target_environments == []
    assert w.cfg.writable_environment_ids() == [119158]


def test_slack_is_off_when_the_person_just_presses_enter(tmp_path):
    ch = ScriptedSetupChannel()
    w = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path)
    r = w.step10_slack()
    assert r.status == SKIPPED and "slack" not in w.cfg.channels


# =========================================================================== profile-aware secrets
def test_required_secrets_follow_the_profiles_adapters():
    from guardian.setup.config import required_secrets
    # demo needs NOTHING: the scenario runner brings its own approval secret (D-2B-53),
    # and the I2 DoD is that doctor --profile demo passes with no secrets present.
    assert required_secrets(C.demo_config()) == []
    assert required_secrets(C.Config(profile="sandbox")) == [
        "APPROVAL_HMAC_SECRET", "FLAGSMITH_API_KEY", "FLAGSMITH_CLIENT_ENV_KEY"]
    live = required_secrets(C.Config(profile="live"))
    assert "GITHUB_TOKEN" in live
    slack = C.Config(profile="sandbox")
    slack.channels.append("slack")
    assert "SLACK_BOT_TOKEN" in required_secrets(slack)


def test_doctor_fails_a_sandbox_profile_that_has_no_flagsmith_key(tmp_path):
    """The bug this replaces: `secrets_present` only asked "is ANY secret set", so a sandbox
    profile with nothing but a generated approval secret passed, although it cannot read at all."""
    from guardian import doctor
    cfg = C.Config(profile="sandbox")
    cfg.completed_steps = ["profile", "summary"]
    C.save(cfg, root=tmp_path)
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    s = store_at(tmp_path)
    s.set("APPROVAL_HMAC_SECRET", "x" * 64)
    by = {n: (ok, msg) for n, ok, msg in doctor.check_setup(root=tmp_path)}
    assert by["secrets_present"][0] is False
    assert "FLAGSMITH_API_KEY" in by["secrets_present"][1]
    assert "FLAGSMITH_CLIENT_ENV_KEY" in by["secrets_present"][1]
    # ...and the same store passes under `demo`, which needs no credential
    cfg.profile = "demo"
    C.save(cfg, root=tmp_path)
    by = {n: ok for n, ok, _ in doctor.check_setup(root=tmp_path)}
    assert by["secrets_present"] is True


def test_harden_actually_restricts_the_file_on_this_platform(tmp_path):
    """`os.chmod` alone leaves the NTFS ACL open, so this check could never pass on Windows."""
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    s.harden()
    assert s.is_world_readable() is False, "harden() must make the file unreadable to others"


def test_a_missing_env_file_is_not_reported_as_world_readable(tmp_path):
    assert SecretStore(path=tmp_path / "nope.env").is_world_readable() is False


# =========================================================================== keyed MCP calls
def test_step3_carries_the_key_so_targets_can_actually_be_listed(tmp_path):
    """D-I2-11. Step 3 used to call the MCP caller with no credential, so in real use it failed
    with "no Flagsmith key given" and no project or environment could ever be picked."""
    s = store_at(tmp_path)
    ch = ScriptedSetupChannel(secrets=[FAKE_MASTER], texts=["https://mcp.flagsmith.com"],
                              choices=["Development (119158)"])
    w = Wizard(ch, s, Probes(mcp_call=good_mcp), root=tmp_path)
    assert w.step2_flagsmith_key().status == OK
    r = w.step3_targets()
    assert r.status == OK, f"step 3 must use the stored key: {r.detail}"
    assert w.cfg.flagsmith.organisation_id == 41666
    assert w.cfg.flagsmith.project_id == 55611
    assert w.cfg.flagsmith.sandbox_environment.id == 119158


def test_step3_works_from_a_previously_stored_key(tmp_path):
    """`guardian setup --only flagsmith` reruns step 2, but a bare `--only metrics` must still
    find the key that an earlier run stored."""
    s = store_at(tmp_path)
    s.set("FLAGSMITH_API_KEY", FAKE_MASTER)
    ch = ScriptedSetupChannel(choices=["Development (119158)"])
    w = Wizard(ch, s, Probes(mcp_call=good_mcp), root=tmp_path)
    assert w.step3_targets().status == OK
    assert w.cfg.flagsmith.project_id == 55611


def test_step3_skips_cleanly_when_no_key_exists_anywhere(tmp_path):
    ch = ScriptedSetupChannel()
    w = Wizard(ch, store_at(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    r = w.step3_targets()
    assert r.status == SKIPPED and "no Flagsmith key" in r.detail


# =========================================================================== id provenance
def test_setup_does_not_inherit_the_demo_project_and_environment_ids(tmp_path):
    """D-I2-12. `load(for_setup=True)` must not hand the wizard demo's hard-coded ids: writing
    them into a sandbox profile would claim they were confirmed live when they never were."""
    fresh = C.load(root=tmp_path, for_setup=True)
    assert fresh.flagsmith.project_id is None
    assert fresh.flagsmith.sandbox_environment.id is None
    # the normal path still gives Phase 2b's world, so the regression lock is untouched
    assert C.load(root=tmp_path).flagsmith.project_id == C.DEMO_PROJECT_ID


def test_choosing_a_real_profile_clears_ids_carried_over_from_demo(tmp_path):
    ch = ScriptedSetupChannel()
    w = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path, config=C.demo_config())
    assert w.cfg.flagsmith.project_id == C.DEMO_PROJECT_ID
    w.step1_profile("sandbox")
    assert w.cfg.flagsmith.project_id is None, "demo's ids must not survive into a sandbox profile"
    assert w.cfg.flagsmith.sandbox_environment.id is None
    assert "cleared the demo project" in ch.transcript


def test_choosing_demo_keeps_the_2b_ids(tmp_path):
    w = Wizard(ScriptedSetupChannel(), store_at(tmp_path), Probes(), root=tmp_path,
               config=C.demo_config())
    w.step1_profile("demo")
    assert w.cfg.flagsmith.project_id == C.DEMO_PROJECT_ID


# =========================================================================== client vs server key
def test_a_server_side_key_is_rejected_for_the_identity_probe():
    """D-I2-13. The identities endpoint accepts BOTH kinds, so a server-side key probes fine and
    looks correct - then breaks list_experiments, which needs the client-side `api_key`."""
    from guardian.setup import validators as V
    probed = []

    def probe(key):
        probed.append(key)
        return {"flags": [{"feature": {"id": 1}}] * 7}      # as a real server-side key would

    ok, detail = V.client_env_key(probe, "ser.AbCdEfGhIjKlMnOpQrSt")
    assert ok is False
    assert "SERVER-side" in detail and "client-side" in detail.lower()
    assert probed == [], "it must be rejected on shape, before any call is made"

    ok, detail = V.client_env_key(probe, "PRODFAKE00000000000000")   # 22 chars, no prefix
    assert ok is True and "7 flag" in detail


def test_the_wizard_prefers_the_client_key_from_the_live_payload(tmp_path):
    """Step 4 offers the environment's own `api_key`, which is the right kind by construction -
    the safest route, and why step 3 working matters."""
    s = keyed_store(tmp_path)
    # step 3 asks once ("allow writes to Production?" -> no), step 4 asks once
    # ("use the client key already listed?" -> yes)
    ch = ScriptedSetupChannel(choices=["Development (119158)"], confirms=[False, True])
    w = Wizard(ch, s, Probes(mcp_call=good_mcp,
                             edge_probe=lambda k: {"flags": [{"feature": {"id": 1}}]}),
               root=tmp_path)
    assert w.step3_targets().status == OK
    r = w.step4_client_key()
    assert r.status == OK, r.detail
    assert s.get("FLAGSMITH_CLIENT_ENV_KEY") == FAKE_CLIENT, "it must reuse the payload's api_key"
    assert not s.get("FLAGSMITH_CLIENT_ENV_KEY").startswith("ser.")


# =========================================================================== rotation visibility
def test_a_rotated_secret_is_visible_immediately_even_if_the_old_one_is_in_the_environment(tmp_path, monkeypatch):
    """D-I2-14. `get()` reads os.environ first, and the CLI calls load_dotenv, so without
    set() updating the environment a rotation was invisible for the rest of the process: the
    wizard summary showed the OLD tail, and an adapter built after a --rotate kept the old key."""
    monkeypatch.setenv("FLAGSMITH_CLIENT_ENV_KEY", "ser.OLD_server_side_key")
    s = store_at(tmp_path)
    assert s.get("FLAGSMITH_CLIENT_ENV_KEY") == "ser.OLD_server_side_key"
    s.set("FLAGSMITH_CLIENT_ENV_KEY", FAKE_CLIENT)
    assert s.get("FLAGSMITH_CLIENT_ENV_KEY") == FAKE_CLIENT, "the new value must win at once"
    assert s._read_env_file()["FLAGSMITH_CLIENT_ENV_KEY"] == FAKE_CLIENT
    assert tail(s.get("FLAGSMITH_CLIENT_ENV_KEY")).endswith(FAKE_CLIENT[-4:])


def test_the_wizard_summary_reports_the_key_it_just_stored(tmp_path, monkeypatch):
    """End to end: the symptom the user actually saw."""
    monkeypatch.setenv("FLAGSMITH_CLIENT_ENV_KEY", "ser.OLD_server_side_key")
    s = store_at(tmp_path)
    ch = ScriptedSetupChannel(secrets=[FAKE_CLIENT])
    w = Wizard(ch, s, Probes(edge_probe=lambda k: {"flags": []}), root=tmp_path)
    assert w.step4_client_key().status == OK
    w.step12_summary()
    assert FAKE_CLIENT[-4:] in ch.transcript
    assert "OLD_" not in ch.transcript and "ser." not in ch.transcript


# =========================================================================== step 9, the policy draft
# I5 found that step 9's draft could never be merged into `policy.yaml`: it keyed metrics by NAME,
# wrote `critical`/`ceiling` instead of `criticality`/`abs_ceiling`, offered a `kind` vocabulary
# (`conversion`/`guardrail`) the strict loader does not accept, and carried a `status` key it would
# refuse outright. Every setup test passed anyway, because none of them tried to LOAD the draft.
# These do (D-I5-03).
DRAFT_EXPS = {"results": [{"id": 661, "name": "Guardian Payment Failure Test"}]}
DRAFT_DETAIL = {"id": 661, "metrics": [
    {"metric": 381, "metric_name": "Payment Failure Rate", "expected_direction": "decrease"},
    {"metric": 380, "metric_name": "Payment Success Rate", "expected_direction": "increase"}]}


def draft_mcp(tool: str, args: dict, key: str | None = None):
    if not key:
        raise RuntimeError("no Flagsmith key given")
    if tool == "list_experiments":
        return DRAFT_EXPS
    if tool == "get_experiment":
        return DRAFT_DETAIL
    return good_mcp(tool, args, key)


def _draft_wizard(tmp_path, ch):
    s = keyed_store(tmp_path)
    w = Wizard(ch, s, Probes(mcp_call=draft_mcp), root=tmp_path)
    w.cfg.flagsmith.sandbox_environment = C.EnvRef(id=119158, name="Development")
    w._env_payload = [{"id": 119158, "name": "Development", "api_key": FAKE_CLIENT}]
    return w


def test_step9_writes_a_draft_that_policy_yaml_can_actually_load(tmp_path):
    """The whole point of the draft: a person edits it into policy.yaml. So it must validate.

    This asserts against the real strict loader rather than a shape of our own, so it stays honest
    if the policy schema changes.
    """
    import yaml as Y

    from guardian.policy import load as load_policy

    ch = ScriptedSetupChannel(choices=["381 Payment Failure Rate", "failure_rate", "standard"],
                              confirms=[True, False], texts=["0.60"])
    r = _draft_wizard(tmp_path, ch).step9_metrics()
    assert r.status == OK, r.detail

    draft = Y.safe_load((tmp_path / "policy.draft.yaml").read_text(encoding="utf-8"))
    base = Y.safe_load(Path("policy.yaml").read_text(encoding="utf-8"))
    merged = {**base, "metrics": {**base["metrics"], **draft["metrics"]},
              "primary_metric_map": {**base["primary_metric_map"], **draft["primary_metric_map"]}}
    out = tmp_path / "merged.yaml"
    out.write_text(Y.safe_dump(merged), encoding="utf-8")
    policy = load_policy(out)                       # strict: raises on an unknown key or enum
    assert policy.metrics["381"].kind == "failure_rate"
    assert policy.metrics["381"].criticality == "critical"
    assert policy.metrics["381"].abs_ceiling == 0.60
    assert policy.primary_metric_map["661"] == "381"


def test_the_draft_keys_metrics_by_id_not_by_name(tmp_path):
    """A name is not a stable key and is not what policy.yaml looks up."""
    import yaml as Y

    ch = ScriptedSetupChannel(choices=["381 Payment Failure Rate", "standard", "standard"],
                              confirms=[False, False])
    _draft_wizard(tmp_path, ch).step9_metrics()
    draft = Y.safe_load((tmp_path / "policy.draft.yaml").read_text(encoding="utf-8"))
    assert set(draft["metrics"]) == {"381", "380"}
    assert draft["primary_metric_map"] == {"661": "381"}
    assert "Payment Failure Rate" not in draft["metrics"]


def test_the_draft_says_nothing_is_approved_and_warns_about_the_control_breach(tmp_path):
    """The trap I5 hit: a sane-looking ceiling the control arm breaches masks the harm verdict."""
    ch = ScriptedSetupChannel(choices=["381 Payment Failure Rate", "standard", "standard"],
                              confirms=[False, False])
    _draft_wizard(tmp_path, ch).step9_metrics()
    text = (tmp_path / "policy.draft.yaml").read_text(encoding="utf-8")
    assert "NOTHING here is approved" in text
    assert "SYSTEMIC_FAILURE" in text and "Wilson" in text


def test_a_blank_ceiling_becomes_none_rather_than_a_guess(tmp_path):
    """`ask_text` with no answer must not silently install a ceiling nobody chose."""
    import yaml as Y

    ch = ScriptedSetupChannel(choices=["380 Payment Success Rate", "failure_rate", "failure_rate"],
                              confirms=[False, False], texts=["", ""])
    _draft_wizard(tmp_path, ch).step9_metrics()
    draft = Y.safe_load((tmp_path / "policy.draft.yaml").read_text(encoding="utf-8"))
    assert draft["metrics"]["381"]["abs_ceiling"] is None


# ------------------------------------------------------------------------------------ D-I12-07
def test_setup_writes_a_cleanup_yaml_the_cleanup_loader_accepts(tmp_path, monkeypatch):
    """It used to write a differently shaped file into the PROJECT root, which `Config.load` rejects outright and
    which nothing read: `Config.load` reads `<target repo>/cleanup.yaml`. So setup configured nothing and the first
    cleanup refused the repository for having no test command."""
    from guardian.cleanup import Config
    from guardian.setup.wizard import Wizard
    repo = tmp_path / "app"
    repo.mkdir()
    w = Wizard.__new__(Wizard)                          # only _write_cleanup_yaml is under test
    w.root = tmp_path / "project"
    w.root.mkdir()
    w.cfg = type("C", (), {"target_repo_path": str(repo)})()
    w._say = lambda *a, **k: None
    p = w._write_cleanup_yaml({"lint": [["python", "-m", "compileall", "-q", "."]],
                               "test": [["python", "-m", "pytest", "-q"]]})
    assert p == repo / "cleanup.yaml"                   # in the target repo, not the project root
    assert not (w.root / "cleanup.yaml").exists()
    cfg = Config.load(repo)                             # the strict loader accepts it
    assert cfg.commands["test"] == "python -m pytest -q"
    assert cfg.commands["lint"] == "python -m compileall -q ."
    assert "track_event(" in cfg.keep_patterns and cfg.max_changed_lines == "auto"


def test_setup_never_overwrites_a_hand_tuned_cleanup_yaml(tmp_path):
    from guardian.setup.wizard import Wizard
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "cleanup.yaml").write_text("window_lines: 60\ncommands: {test: 'pytest -q'}\n", encoding="utf-8")
    w = Wizard.__new__(Wizard)
    w.root, w.cfg = tmp_path, type("C", (), {"target_repo_path": str(repo)})()
    said = []
    w._say = lambda m: said.append(m)
    w._write_cleanup_yaml({"test": [["python", "-m", "pytest"]]})
    assert "window_lines: 60" in (repo / "cleanup.yaml").read_text(encoding="utf-8")
    assert any("left as it is" in m for m in said)


def test_setup_warns_when_no_test_command_was_accepted(tmp_path):
    """A repository whose cleanup.yaml has no test command will be refused, so say it at setup time."""
    from guardian.setup.wizard import Wizard
    repo = tmp_path / "app"
    repo.mkdir()
    w = Wizard.__new__(Wizard)
    w.root, w.cfg = tmp_path, type("C", (), {"target_repo_path": str(repo)})()
    said = []
    w._say = lambda m: said.append(m)
    w._write_cleanup_yaml({"lint": [["python", "-m", "compileall", "-q", "."]]})
    assert any("will refuse this repository" in m and "TEST_READINESS_PROMPT" in m for m in said)


# --------------------------------------------------------------------------- L: portable setup
def test_no_default_target_repository_path(tmp_path):
    """`fixtures/demo_app` is a folder INSIDE this project, so offering it as the default meant the
    first Enter named a path the validator rejects - and, had it passed, a cleanup editing the
    guardian itself (`D-L-01`)."""
    assert C.Config().target_repo_path == ""


def test_the_target_repository_prompt_shows_an_example_rather_than_a_default(tmp_path):
    ch = ScriptedSetupChannel(texts=[""])
    r = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path).step7_target_repo()
    assert r.status == SKIPPED
    said = "\n".join(ch.said)
    assert "example:" in said and "git top level" in said
    assert "KIIT" not in said and "Desktop" not in said          # no path from whoever built this


def test_the_secret_store_reports_a_relative_path_not_a_home_directory(tmp_path, monkeypatch):
    """Every transcript of a setup run used to carry the operator's home directory (`D-L-06`)."""
    monkeypatch.chdir(tmp_path)
    where = SecretStore(path=tmp_path / ".env").set("FLAGSMITH_API_KEY", FAKE_MASTER)
    assert where in (".env", "keyring")
    assert str(tmp_path) not in where


def _metrics_wizard(tmp_path, ch, one_metric=True):
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=metrics_mcp(one_metric)), root=tmp_path)
    w.cfg.flagsmith.sandbox_environment = C.EnvRef(id=119158, name="Development")
    w._env_payload = [{"id": 119158, "name": "Development", "api_key": FAKE_CLIENT}]
    return w


def test_one_metric_is_not_a_question(tmp_path):
    """Rich rendered the only choice as both the choices and the default, so the prompt read as a
    question with no possible answer (`D-L-06`). The metric's own `kind` is still asked."""
    ch = ScriptedSetupChannel(choices=["standard"], confirms=[False])
    r = _metrics_wizard(tmp_path, ch, one_metric=True).step9_metrics()
    assert r.status == OK
    assert ch.choices == []                                      # one ask: the kind, not the metric
    assert any("one metric" in s for s in ch.said)               # and it says what it took


def test_two_metrics_are_still_a_question(tmp_path):
    """The prompt must not disappear when there is a real choice to make."""
    ch = ScriptedSetupChannel(choices=["9104 payment_failure", "standard", "standard"], confirms=[False, False])
    r = _metrics_wizard(tmp_path, ch, one_metric=False).step9_metrics()
    assert r.status == OK and ch.choices == []                   # the primary metric WAS asked


def test_choosing_an_environment_drafts_allowed_environments(tmp_path):
    """A clone inherited one person's environment id and every write was then refused (`D-L-03`).
    It is drafted where the environment is chosen, so it survives setup not surveying metrics."""
    import yaml as _yaml
    ch = ScriptedSetupChannel(choices=["Development (119158)"])
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=good_mcp), root=tmp_path)
    assert w.step3_targets().status == OK
    body = _yaml.safe_load((tmp_path / "policy.draft.yaml").read_text(encoding="utf-8"))
    assert body["allowed_environments"] == [119158]               # the sandbox only, never production
    assert 119157 not in body["allowed_environments"]


def test_the_metric_survey_extends_the_draft_rather_than_replacing_it(tmp_path):
    """Two steps write the same file, so the second must not drop what the first wrote."""
    import yaml as _yaml
    w = Wizard(ScriptedSetupChannel(choices=["Development (119158)"]), keyed_store(tmp_path),
               Probes(mcp_call=good_mcp), root=tmp_path)
    w.step3_targets()
    ch = ScriptedSetupChannel(choices=["standard"], confirms=[False])
    w2 = _metrics_wizard(tmp_path, ch, one_metric=True)
    assert w2.step9_metrics().status == OK
    body = _yaml.safe_load((tmp_path / "policy.draft.yaml").read_text(encoding="utf-8"))
    assert body["allowed_environments"] == [119158]               # still there
    assert body["primary_metric_map"] == {"9004": "9104"}         # and the metrics alongside it


def test_setup_does_not_survey_experiments(tmp_path):
    """Setup collects credentials and the configuration to use them. Walking every experiment and
    asking about every metric is the operator's own data, and nothing downstream waits on it
    (`D-L-08`). It stays reachable as `--only metrics`."""
    import inspect
    import re
    src = inspect.getsource(Wizard.run)
    default = re.search(r"for step in \((.*?)\):", src, re.S).group(1)
    assert "step9_metrics" not in default
    groups = re.search(r"groups = \{(.*?)\n        \}", src, re.S).group(1)
    assert "metrics" in groups                                     # still available on request


def test_the_summary_says_the_metric_survey_was_not_asked(tmp_path):
    """A step that silently vanished would read as a bug to anyone who had run setup before.

    The demo profile is not this case: it records `metrics: demo profile`, which says why already.
    """
    ch = ScriptedSetupChannel()
    Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path).step12_summary()
    said = "\n".join(ch.said)
    assert "--only metrics" in said and "no_primary_metric" in said
    assert "Now run: guardian run" in said

    ch2 = ScriptedSetupChannel(confirms=[False, False])
    Wizard(ch2, store_at(tmp_path), Probes(), root=tmp_path).run(profile="demo")
    assert "--only metrics" not in "\n".join(ch2.said)


# --------------------------------------------------------------------------- L: the login step
def test_the_three_login_secrets_are_storable_at_all(tmp_path):
    """They were absent from SECRET_NAMES, so `set` refused them by name and no step could exist
    (`D-L-02`). This is the test that would have caught J5 shipping a login with no way in."""
    for name in ("GITHUB_OAUTH_CLIENT_ID", "GITHUB_OAUTH_CLIENT_SECRET", "GUARDIAN_SESSION_SECRET"):
        assert name in SECRET_NAMES
        SecretStore(path=tmp_path / ".env").set(name, "x" * 40)


def test_github_login_step_generates_the_session_secret(tmp_path):
    ch = ScriptedSetupChannel(secrets=["oauth_client_secret_FAKE"], texts=["Iv1.FAKE0123456789"], confirms=[True])
    s = store_at(tmp_path)
    w = Wizard(ch, s, Probes(), root=tmp_path)
    w.cfg.github.repo = "acme/app"
    r = w.step10b_github_login()
    assert r.status == OK and "acme/app" in r.detail
    assert s.get("GITHUB_OAUTH_CLIENT_ID") == "Iv1.FAKE0123456789"
    assert len(s.get("GUARDIAN_SESSION_SECRET") or "") >= 32      # generated, never typed
    assert "oauth_client_secret_FAKE" not in r.detail             # the value never reaches a report


def test_github_login_is_off_on_a_bare_enter(tmp_path):
    ch = ScriptedSetupChannel(confirms=[False])
    r = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path).step10b_github_login()
    assert r.status == SKIPPED
    assert SecretStore(path=tmp_path / ".env").get("GITHUB_OAUTH_CLIENT_ID") is None


def test_github_login_without_a_repository_is_a_failure_not_a_quiet_success(tmp_path):
    """Nothing can decide who may log in without a repository to check them against."""
    ch = ScriptedSetupChannel(secrets=["oauth_secret_FAKE"], texts=["Iv1.FAKE"], confirms=[True])
    r = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path).step10b_github_login()
    assert r.status == FAILED and "repositor" in r.detail.lower()


def test_the_demo_profile_still_offers_slack_and_the_login(tmp_path):
    """The install a newcomer tries first was the one that could never tell them a gate had
    opened (`D-L-05`)."""
    ch = ScriptedSetupChannel(confirms=[False, False])
    w = Wizard(ch, store_at(tmp_path), Probes(), root=tmp_path)
    w.run(profile="demo")
    names = {r.name: r for r in w.results}
    assert names["slack"].detail == "not requested"               # offered, and declined
    assert names["github_login"].detail == "not requested"
    assert names["flagsmith_key"].detail == "demo profile"        # still skipped wholesale


# ---------------------------------------------------------------- api_url is a host, not a path
def test_api_url_is_normalised_to_the_host():
    """Callers add `/api/v1` themselves, so a stored base that already carries it 404s every route."""
    from guardian.setup.config import normalise_api_base
    assert normalise_api_base("https://api.flagsmith.com/api/v1") == "https://api.flagsmith.com"
    assert normalise_api_base("https://api.flagsmith.com/api/v1/") == "https://api.flagsmith.com"
    assert normalise_api_base("  https://api.flagsmith.com  ") == "https://api.flagsmith.com"
    assert normalise_api_base("https://self.hosted/flagsmith/api/v1") == "https://self.hosted/flagsmith"
    assert normalise_api_base("") == ""


def test_a_stored_api_url_with_the_prefix_is_cleaned_on_load(tmp_path):
    from guardian.setup.config import load
    (tmp_path / "guardian.yaml").write_text(
        "config_version: 1\nprofile: live\nflagsmith:\n  api_url: https://api.flagsmith.com/api/v1\n", encoding="utf-8")
    assert load(root=tmp_path).flagsmith.api_url == "https://api.flagsmith.com"


def test_the_refresh_route_is_built_against_the_host_once(tmp_path):
    """The regression itself: `/api/v1/api/v1/...` is what made every recompute answer 404."""
    from guardian.gateway import mgmt_api
    from guardian.setup.config import load
    (tmp_path / "guardian.yaml").write_text(
        "config_version: 1\nprofile: live\nflagsmith:\n  api_url: https://api.flagsmith.com/api/v1\n", encoding="utf-8")
    base = load(root=tmp_path).flagsmith.api_url
    _, path = mgmt_api.build("results_refresh", environment_api_key="K", experiment_id=1432)
    assert (base + path).count("/api/v1") == 1
    assert base + path == "https://api.flagsmith.com/api/v1/environments/K/experiments/1432/results/refresh/"


def test_the_targets_step_says_the_draft_has_to_be_merged(tmp_path):
    """The one draft that decides whether anything is monitored at all must not go unmentioned."""
    w = Wizard(ScriptedSetupChannel(choices=["Development (119158)"]), keyed_store(tmp_path),
               Probes(mcp_call=good_mcp), root=tmp_path)
    r = w.step3_targets()
    assert r.status == OK and "policy.draft.yaml" in r.detail
    assert "merges it into policy.yaml" in r.detail and "nothing here is monitored" in r.detail


# -------------------------------------------- `--only metrics` has to work on its own, from guardian.yaml
def _standalone_metrics_wizard(tmp_path, ch, one_metric=True):
    """Exactly what `guardian setup --only metrics` builds: a wizard that never ran step 3.

    Every other step-9 test pre-seeds `_env_payload`, which is what step 3 fills. That is why the
    documented standalone path could report "no environment client key in the listing" on every run
    while the suite stayed green.
    """
    w = Wizard(ch, keyed_store(tmp_path), Probes(mcp_call=metrics_mcp(one_metric)), root=tmp_path)
    w.cfg.flagsmith.project_id = 55611                       # as `guardian.yaml` records it
    w.cfg.flagsmith.sandbox_environment = C.EnvRef(id=119158, name="Development")
    assert w._env_payload == [], "the point of this harness: step 3 has not run"
    return w


def test_only_metrics_fetches_the_environment_listing_for_itself(tmp_path):
    ch = ScriptedSetupChannel(choices=["standard"], confirms=[False])
    r = _standalone_metrics_wizard(tmp_path, ch).step9_metrics()
    assert r.status == OK, r.detail
    assert "drafted into policy.draft.yaml" in r.detail


def test_only_metrics_drafts_the_same_thing_a_full_run_would(tmp_path):
    """Standalone must not be a lesser path: the draft is what a person merges either way."""
    import yaml as Y
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _standalone_metrics_wizard(a, ScriptedSetupChannel(choices=["standard"], confirms=[False])).step9_metrics()
    _metrics_wizard(b, ScriptedSetupChannel(choices=["standard"], confirms=[False])).step9_metrics()
    assert Y.safe_load((a / "policy.draft.yaml").read_text(encoding="utf-8")) == \
           Y.safe_load((b / "policy.draft.yaml").read_text(encoding="utf-8"))


def test_the_whole_only_metrics_run_reports_a_draft_not_a_skip(tmp_path):
    """Through `run(only=...)`, the way the CLI calls it."""
    ch = ScriptedSetupChannel(choices=["standard"], confirms=[False])
    w = _standalone_metrics_wizard(tmp_path, ch)
    assert w.run(only="metrics") == 0
    metrics = [r for r in w.results if r.name == "metrics"][0]
    assert metrics.status == OK and "no environment client key" not in metrics.detail


def test_without_a_project_it_skips_and_names_the_environment(tmp_path):
    """A real skip must still say which environment it could not find a key for."""
    ch = ScriptedSetupChannel(choices=["standard"], confirms=[False])
    w = _standalone_metrics_wizard(tmp_path, ch)
    w.cfg.flagsmith.project_id = None
    r = w.step9_metrics()
    assert r.status == SKIPPED and "119158" in r.detail


def test_the_summary_describes_the_reasons_the_verdict_actually_gives(tmp_path):
    """It promised `no_primary_metric` for any unentered experiment; that stopped being true when a
    sole goal metric became inferable, and it never mentioned kind or criticality at all."""
    w = Wizard(ScriptedSetupChannel(), keyed_store(tmp_path), Probes(), root=tmp_path)
    w.step12_summary()
    said = "\n".join(w.ch.said)
    assert "metric_undeclared" in said
    assert "SEVERAL goal" in said and "one goal metric is taken as primary" in said


# ------------------------------------------- which GitHub a pull request reaches is recorded, not assumed
def good_github(path: str, args: dict, token: str | None = None):
    """Enough of the GitHub API for step 6: an identity, and a repo it may push to."""
    if path == "GET /user":
        return {"login": "dtw-code"}
    if path.startswith("GET /repos/"):
        return {"permissions": {"push": True}, "default_branch": "main"}
    return {}


def test_a_verified_token_records_real_github(tmp_path):
    """Setup collected a repo, a token and a default branch, verified them, and then left the mode
    at its "fake" default, so the install opened `fake://` pull requests while every banner named
    the real repository."""
    ch = ScriptedSetupChannel(texts=["dtw-code/experiment_lab"], secrets=["ghp_" + "x" * 30])
    w = Wizard(ch, keyed_store(tmp_path), Probes(github_call=good_github), root=tmp_path)
    assert w.cfg.github.mode == "fake", "the safe default before anything is verified"
    r = w.step6_github()
    assert r.status == OK, r.detail
    assert w.cfg.github.mode == "real"
    assert "real GitHub" in r.detail, "and it says so, rather than leaving it to be discovered"


def test_the_mode_round_trips_through_guardian_yaml(tmp_path):
    cfg = C.Config(profile="live")
    cfg.github.mode = "real"
    C.save(cfg, root=tmp_path)
    assert C.load(root=tmp_path).github.mode == "real"
    assert C.Config().github.mode == "fake", "fake stays the default for a config that says nothing"


def test_the_environment_still_overrides_for_one_run(tmp_path, monkeypatch):
    """GITHUB_MODE was the only way to say this; it stays the one-off override it always was."""
    from guardian.app import github_mode_for
    cfg = C.Config()
    cfg.github.mode = "real"
    assert github_mode_for(cfg) == "real"
    monkeypatch.setenv("GITHUB_MODE", "fake")
    assert github_mode_for(cfg) == "fake"
    monkeypatch.delenv("GITHUB_MODE")
    cfg.github.mode = ""
    assert github_mode_for(cfg) == "fake", "an empty value is not a third mode"
