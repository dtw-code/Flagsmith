"""`guardian setup`: the first command a person runs (plan section 7.1).

Twelve steps, in order. Each one explains why the value is needed, prompts (secrets with hidden
input, never echoed), validates with a real call, shows a one-line result, and allows retry or
skip. **A skipped step disables only the features that need it**, and the summary says which.

Everything external is injected through `Probes`, so the whole wizard is driven by tests with
scripted input and fake validators and makes no network call (plan section 7.3).

Two rules this module exists to honour:
  * The agent never handles a real credential: it builds this, and the **person** runs it.
  * `APPROVAL_HMAC_SECRET` is **generated**, never asked for (step 11).
"""
from __future__ import annotations

import secrets as _secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from ..stats import FAMILIES, MEAN as MEAN_FAMILY
from . import validators as V
from .config import (Config, DEMO_PROJECT_ID, EnvRef, PROFILES, is_production_name,
                     normalise_api_base, prod_phrase, save as save_config)
from .store import SecretStore, tail

OK, SKIPPED, FAILED = "ok", "skipped", "failed"
MAX_TRIES = 3

# What stops working when a step is skipped. Printed in the summary, and the basis of test W2.
DISABLES = {
    "flagsmith_key": ["live and sandbox reads", "every Flagsmith write", "`guardian report`"],
    "targets":       ["writes to any environment but the sandbox"],
    "client_key":    ["the identity probe, so a traffic shift cannot be verified (P9)"],
    "management_api": ["flag deletion through the API (gate A4)", "the end-experiment fallback"],
    "github":        ["pushing a branch and opening a pull request (gate A3)"],
    "target_repo":   ["code cleanup (gate A2) and the pull request"],
    "llm":           ["model-written cleanup diffs (cleanup becomes report-only)", "the model narrator (templates are used)"],
    "metrics":       ["the drafted per-experiment primary metrics (policy.yaml keeps whatever it already says)"],
    "slack":         ["the Slack channel"],
    "github_login":  ["GitHub login for the web UI (answers are recorded as `local-operator`)"],
}


@dataclass
class StepResult:
    name: str
    status: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == OK


@dataclass
class Probes:
    """Every external call the wizard can make. Tests pass fakes; nothing here is optional."""

    mcp_call: Callable[[str, dict], Any] | None = None          # (tool, args) -> payload
    edge_probe: Callable[[str], Any] | None = None              # (client key) -> payload
    fetch_openapi: Callable[[], Any] | None = None
    github_call: Callable[[str, dict], Any] | None = None       # ("GET /repos/o/n", args) -> payload
    run_cmd: Callable[[list[str]], Any] | None = None           # -> exit code, or captured stdout
    llm_call: Callable[[str], Any] | None = None                # (model id) -> structured dict
    # (text, token, channel) -> payload. Takes the credentials as arguments so step 10 can verify a
    # token and channel the person has just typed and not yet stored, exactly as `mcp_call` does.
    slack_post: Callable[[str, str, str], Any] | None = None


# Routes recorded in B1 that the Management API must still expose (wizard step 5).
REQUIRED_MGMT_PATHS = [
    "/api/v1/environments/{}/experiments/{}/complete/",
    "/api/v1/projects/{}/features/{}/",
]


def _path_example() -> str:
    """An example target-repository path for this platform. Generic on purpose: no real user name."""
    import os
    return "C:/code/my-app" if os.name == "nt" else "/home/you/code/my-app"


DRAFT_HEADER = (
    "# DRAFT written by `guardian setup`. NOTHING here is approved.\n"
    "#\n"
    "# These two blocks are shaped to drop straight into `policy.yaml`: metrics are keyed by\n"
    "# metric ID (not name), and `kind`/`criticality`/`abs_ceiling` use policy.yaml's own\n"
    "# vocabulary, because its loader is strict and refuses anything else (D-I5-03).\n"
    "#\n"
    "# A ceiling is compared against the Wilson LOWER bound, and a ceiling the CONTROL arm\n"
    "# breaches yields SYSTEMIC_FAILURE - which routes to notify_only and produces no rollback\n"
    "# proposal. Check a candidate ceiling against live control rates before approving it.\n"
    "#\n"
    "# `allowed_environments` is the sandbox environment you chose. It is the gateway's own list of\n"
    "# places a write may land, so until policy.yaml names YOUR environment every write is refused.\n"
    "# It deliberately holds the sandbox only: add a target environment by hand, never by setup.\n"
)


class Wizard:
    def __init__(self, channel, store: SecretStore, probes: Probes | None = None, *,
                 root: Path | None = None, config: Config | None = None):
        self.ch, self.store, self.p = channel, store, probes or Probes()
        self.root = root or Path(".")
        self.cfg = config or Config()
        self.results: list[StepResult] = []
        self._env_payload: list[dict] = []
        self._key: str | None = None

    # ------------------------------------------------------------------ plumbing
    def _say(self, text: str) -> None:
        from ..channels.base import Message
        try:
            self.ch.notify(Message(level="info", title="setup", body=text))
        except Exception:
            pass

    def _record(self, name: str, status: str, detail: str = "") -> StepResult:
        r = StepResult(name, status, detail)
        self.results.append(r)
        (self.cfg.completed_steps if status == OK else self.cfg.skipped_steps).append(name)
        self._say(f"[{status}] {name}: {detail}" if detail else f"[{status}] {name}")
        return r

    def _mcp(self, tool: str, args: dict) -> Any:
        """Every MCP call after step 2 goes through here, WITH the stored key.

        Steps 3 and 9 used to call `self.p.mcp_call(tool, args)` directly. The real caller
        (`probes.mcp_caller`) takes the credential as a third argument and raises without it, so
        step 3 failed with "no Flagsmith key given" the first time a person ran it and no
        organisation, project or environment could ever be picked.
        """
        if self.p.mcp_call is None:
            raise RuntimeError("no MCP caller wired")
        key = self._key or self.store.get("FLAGSMITH_API_KEY")
        if _takes_key(self.p.mcp_call):
            return self.p.mcp_call(tool, args, key)
        return self.p.mcp_call(tool, args)

    def _ask_secret(self, name: str, why: str) -> str | None:
        self._say(why)
        v = (self.ch.ask_secret(f"{name} (leave empty to skip this step)") or "").strip()
        return v or None

    # ------------------------------------------------------------------ steps
    def step1_profile(self, preset: str | None = None) -> StepResult:
        why = ("Which world should this install talk to?\n"
               "  demo    - everything fake. No credentials at all, and the regression scenarios run.\n"
               "  sandbox - real Flagsmith reads, throwaway guardian_demo_* flags in Development only.\n"
               "  live    - the configured target project and repository.")
        self._say(why)
        choice = preset or self.ch.ask_choice("Profile", list(PROFILES), "demo")
        was_demo_defaults = (self.cfg.profile == "demo"
                             and self.cfg.flagsmith.project_id == DEMO_PROJECT_ID)
        self.cfg.profile = choice
        if choice != "demo" and was_demo_defaults:
            # Do not carry demo's hard-coded ids into a real profile: they must come from a
            # live list, or they look confirmed without ever having been (D-I2-12).
            self.cfg.flagsmith.organisation_id = None
            self.cfg.flagsmith.project_id = None
            self.cfg.flagsmith.sandbox_environment = EnvRef()
            self.cfg.flagsmith.target_environments = []
            self._say("cleared the demo project and environment ids: they will be picked from the live lists.")
        return self._record("profile", OK, choice)

    def step2_flagsmith_key(self) -> StepResult:
        why = ("The Flagsmith Organisation API key lets the Guardian read experiments through the MCP\n"
               "server. The `Api-Key <key>` header is added for you. Note: this is checked with\n"
               "list_organizations, not tools/list - a bad key still passes tools/list (B0).")
        url = self.ch.ask_text("Flagsmith MCP URL", self.cfg.flagsmith.mcp_url)
        self.cfg.flagsmith.mcp_url = url
        for _ in range(MAX_TRIES):
            key = self._ask_secret("FLAGSMITH_API_KEY", why)
            if key is None:
                return self._record("flagsmith_key", SKIPPED, "no key given")
            if self.p.mcp_call is None:
                return self._record("flagsmith_key", FAILED, "no MCP caller wired")
            self._key = key
            ok, detail = V.flagsmith_key(lambda tool, args: self._mcp(tool, args))
            if ok:
                where = self.store.set("FLAGSMITH_API_KEY", key)
                return self._record("flagsmith_key", OK, f"{detail}; stored in {where} ({tail(key)})")
            self._say(detail + "  Try again, or leave empty to skip.")
        return self._record("flagsmith_key", FAILED, f"rejected {MAX_TRIES} times")

    def step3_targets(self, *, pick: Callable[[str, list[dict]], dict] | None = None) -> StepResult:
        """Organisation, project, sandbox environment, target environments - all picked from live lists."""
        if self.p.mcp_call is None or not (self._key or self.store.get("FLAGSMITH_API_KEY")):
            return self._record("targets", SKIPPED, "no Flagsmith key, so nothing can be listed")
        choose = pick or self._pick
        try:
            orgs = V._results(self._mcp("list_organizations", {}))
            org = choose("organisation", orgs)
            self.cfg.flagsmith.organisation_id = org.get("id")
            projects = V._results(self._mcp("list_projects_in_organization", {"id": org.get("id")}))
            proj = choose("project", projects)
            self.cfg.flagsmith.project_id = proj.get("id")
            envs = V._results(self._mcp("list_project_environments", {"id": proj.get("id")}))
            self._env_payload = envs
        except Exception as e:
            return self._record("targets", FAILED, f"{type(e).__name__}: {e}")
        if not envs:
            return self._record("targets", FAILED, "that project has no environments")
        sandbox = choose("sandbox environment (reads and throwaway flags)", envs)
        self.cfg.flagsmith.sandbox_environment = EnvRef(id=sandbox.get("id"), name=str(sandbox.get("name", "")))
        # Production-named environments are UNTICKED by default and need the typed phrase.
        targets: list[EnvRef] = []
        for e in envs:
            name = str(e.get("name", ""))
            if e.get("id") == sandbox.get("id"):
                continue
            if is_production_name(name):
                self._say(f"{name} looks like production. It is NOT writable unless you type the phrase.")
                if not self.ch.confirm(f"Allow writes to {name}?"):
                    continue
                typed = self.ch.ask_text(f"Type exactly `{prod_phrase(name)}` to allow it", "")
                if typed.strip() != prod_phrase(name):
                    self._say(f"phrase did not match; {name} stays read-only")
                    continue
            elif not self.ch.confirm(f"Allow writes to {name}?"):
                continue
            targets.append(EnvRef(id=e.get("id"), name=name))
        self.cfg.flagsmith.target_environments = targets
        # `allowed_environments` is the gateway's own list of places a write may land, and it is the
        # one policy value a clone cannot discover: inheriting `[119158]` means every write in the
        # new install is refused without that being the stated reason (D-L-03). Drafted here, where
        # the environment was just chosen - and the sandbox only, because widening where a write may
        # land is not something setup should do quietly.
        drafted = ""
        if sandbox.get("id"):
            p = self._merge_policy_draft({"allowed_environments": [sandbox["id"]]})
            # Step 9 says this about the metrics it drafts; this step said nothing, and it is the one
            # whose draft decides whether ANY experiment is monitored. Leave it unmerged and discovery
            # filters every environment out, which looks like a quiet day rather than a broken install.
            drafted = (f"; allowed_environments [{sandbox['id']}] drafted into {p.name} - "
                       "until a person merges it into policy.yaml nothing here is monitored")
        names = ", ".join(t.name for t in targets) or "none (sandbox only)"
        return self._record("targets", OK, f"project {self.cfg.flagsmith.project_id}, "
                                           f"sandbox {sandbox.get('name')}, targets: {names}{drafted}")

    def step4_client_key(self) -> StepResult:
        """Offered from the step-3 payload: B0 shows each environment carries its own api_key."""
        key = None
        sid = self.cfg.flagsmith.sandbox_environment.id
        for e in self._environments():
            if e.get("id") == sid and e.get("api_key"):
                if self.ch.confirm(f"Use the client key already listed for {e.get('name')}?"):
                    key = str(e["api_key"])
                break
        if key is None:
            key = self._ask_secret("FLAGSMITH_CLIENT_ENV_KEY",
                                   "The environment client key is used for the identity probe, which is how a\n"
                                   "traffic shift is verified (P9). It is not the organisation key.")
        if not key:
            return self._record("client_key", SKIPPED, "no client key")
        if self.p.edge_probe is None:
            where = self.store.set("FLAGSMITH_CLIENT_ENV_KEY", key)
            return self._record("client_key", OK, f"stored in {where} ({tail(key)}); not probed (no prober wired)")
        ok, detail = V.client_env_key(self.p.edge_probe, key)
        if not ok:
            return self._record("client_key", FAILED, detail)
        where = self.store.set("FLAGSMITH_CLIENT_ENV_KEY", key)
        return self._record("client_key", OK, f"{detail}; stored in {where} ({tail(key)})")

    def step5_management_api(self) -> StepResult:
        base = self.ch.ask_text("Management API base URL (empty to skip)", self.cfg.flagsmith.api_url or "")
        if not base.strip():
            return self._record("management_api", SKIPPED, "no base URL")
        self.cfg.flagsmith.api_url = normalise_api_base(base)   # a pasted ".../api/v1" would 404 every route
        if self.p.fetch_openapi is None:
            return self._record("management_api", OK, f"{base} recorded; routes not checked (no fetcher wired)")
        ok, detail = V.management_api(self.p.fetch_openapi, REQUIRED_MGMT_PATHS)
        return self._record("management_api", OK if ok else FAILED, detail)

    def step6_github(self) -> StepResult:
        why = ("A pull request needs GitHub. `gh` is not installed on this machine, so a fine-grained\n"
               "token is used: limit it to ONE repository, with Contents and Pull requests read/write.")
        self._say(why)
        repo = self.ch.ask_text("GitHub repo as owner/name (empty to skip)", self.cfg.github.repo or "")
        if not repo.strip():
            return self._record("github", SKIPPED, "no repo")
        self.cfg.github.repo = repo.strip()
        token = self._ask_secret("GITHUB_TOKEN", "Fine-grained personal access token for that one repository.")
        if not token:
            return self._record("github", SKIPPED, "no token")
        if self.p.github_call is None:
            where = self.store.set("GITHUB_TOKEN", token)
            return self._record("github", OK, f"{repo} recorded; stored in {where} ({tail(token)}); not verified")
        call = (lambda path, args: self.p.github_call(path, args, token)) if _takes_key(self.p.github_call) \
            else self.p.github_call
        ok, detail = V.github_token(call, self.cfg.github.repo)
        if not ok:
            return self._record("github", FAILED, detail)
        scoped_ok, scope_detail = V.token_reach(call, self.cfg.github.repo)
        if not scoped_ok:
            self._say(scope_detail)
        m = _branch_from(detail)
        if m:
            self.cfg.github.default_branch = m
        self.cfg.github.auth = "token"
        # The token just answered for this repository, so real GitHub is what this install can do.
        # Leaving the mode at its "fake" default here is how an install ended up opening
        # `fake://github.com/fake-owner/fake-repo/pull/1` while the banner named the real repo.
        self.cfg.github.mode = "real"
        where = self.store.set("GITHUB_TOKEN", token)
        return self._record("github", OK, f"{detail}; stored in {where} ({tail(token)}); "
                                          "pull requests will be opened on real GitHub")

    def step7_target_repo(self) -> StepResult:
        # Said here because this is the moment a person first names the repository a model will edit. A cleanup is
        # judged by running that repository's own tests before and after the edits, so a repository without tests
        # cannot be judged at all and `baseline` refuses it (`D-I12-05`).
        self._say("Before a cleanup may run on a repository, that repository needs a test suite.\n"
                  "  A cleanup is accepted or refused by running YOUR tests before and after the edits, so with no\n"
                  "  tests there is nothing to judge it by, and `guardian cleanup` will refuse the repository.\n"
                  "  If it has none yet: run the prompt in docs/TEST_READINESS_PROMPT.md on it ONCE, with any coding\n"
                  "  agent, before pointing this tool at it. That is a one-off; you do not repeat it per cleanup.")
        self._say("  Give the repository's own folder - its own git top level, whose `origin` is the GitHub repo\n"
                  "  named in the previous step. A folder inside another repository is refused, because a cleanup\n"
                  "  would then be editing the outer one.\n"
                  f"  example: {_path_example()}")
        path = self.ch.ask_text("Local path of the repository to clean up (empty to skip)",
                                self.cfg.target_repo_path or "")
        if not path.strip():
            return self._record("target_repo", SKIPPED, "no path")
        if self.p.run_cmd is None:
            self.cfg.target_repo_path = path.strip()
            return self._record("target_repo", OK, f"{path} recorded; not checked (no runner wired)")
        ok, detail = V.target_repo(path.strip(), self.cfg.github.repo, run=self.p.run_cmd)
        if not ok:
            return self._record("target_repo", FAILED, detail)
        self.cfg.target_repo_path = path.strip()
        suggested = V.suggest_commands(path.strip())
        baselines: dict[str, list[list[str]]] = {}
        for kind in ("lint", "build", "test"):
            for cmd in suggested.get(kind, []):
                if not self.ch.confirm(f"{kind}: run `{' '.join(cmd)}`?"):
                    continue
                bok, bdetail = V.baseline_command(cmd, run=self.p.run_cmd)
                self._say(bdetail)
                baselines.setdefault(kind, []).append(cmd)
                if not bok:
                    self._say("recorded as the baseline anyway: cleanup may only leave it equally red (D-2B-42)")
        self._write_cleanup_yaml(baselines)
        return self._record("target_repo", OK, f"{detail}; commands: "
                            + (", ".join(f"{k}={len(v)}" for k, v in baselines.items()) or "none"))

    def step8_llm(self) -> StepResult:
        why = ("Optional. Without it the narrator uses templates and cleanup is report-only: it finds and\n"
               "reports flag references but proposes no edits. Turning `llm_for_code` on means source\n"
               "snippets from files containing the flag are sent to the model provider.")
        self._say(why)
        key = self._ask_secret("OPENROUTER_API_KEY", "Leave empty to keep the scripted narrator and report-only cleanup.")
        if not key:
            self.cfg.llm.enabled = False
            return self._record("llm", SKIPPED, "no key: scripted narrator, report-only cleanup")
        narrator = self.ch.ask_text("Narrator model id", self.cfg.llm.narrator_model or "")
        coder = self.ch.ask_text("Coder model id", self.cfg.llm.coder_model or "")
        if self.p.llm_call is not None:
            for label, model in (("narrator", narrator), ("coder", coder)):
                if not model:
                    continue
                ok, detail = V.llm_model(self.p.llm_call, model)
                self._say(f"{label}: {detail}")
                if not ok:
                    return self._record("llm", FAILED, f"{label} model rejected: {detail}")
        consent = self.ch.confirm("May real source snippets be sent to the provider (llm_for_code)?")
        self.cfg.llm.enabled, self.cfg.llm.narrator_model = True, narrator
        self.cfg.llm.coder_model, self.cfg.llm.llm_for_code = coder, consent
        where = self.store.set("OPENROUTER_API_KEY", key)
        return self._record("llm", OK, f"narrator={narrator or '-'} coder={coder or '-'} "
                                       f"llm_for_code={consent}; stored in {where} ({tail(key)})")

    def _merge_policy_draft(self, updates: dict) -> Path:
        """Write or extend `policy.draft.yaml`. Never `policy.yaml`: a threshold is approved by a
        person, and a file setup can edit is a file nobody reviews."""
        p = self.root / "policy.draft.yaml"
        body: dict[str, Any] = {}
        if p.exists():
            try:
                body = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except Exception:                                 # noqa: BLE001  (a hand-broken draft is not fatal)
                body = {}
        body.update(updates)
        p.write_text(DRAFT_HEADER + yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
        return p

    def _environments(self) -> list[dict]:
        """The project's environment listing, fetched if this run has not already seen one.

        `_env_payload` is filled by step 3, so a step that needs it works in a full run and silently
        does nothing under `--only`, where step 3 never executes. That hit step 9 in particular:
        `guardian setup --only metrics` - the documented way to draft metric entries without
        re-running the whole wizard - reported "no environment client key in the listing" every time
        and drafted nothing. `guardian.yaml` already records the project, so the listing is one call
        away rather than a reason to give up.
        """
        if self._env_payload:
            return self._env_payload
        pid = self.cfg.flagsmith.project_id
        if self.p.mcp_call is None or not pid:
            return []
        try:
            self._env_payload = V._results(self._mcp("list_project_environments", {"id": pid}))
        except Exception:                                     # noqa: BLE001 - caller reports the skip
            self._env_payload = []
        return self._env_payload

    def step9_metrics(self) -> StepResult:
        """Drafts `policy.draft.yaml`, NOT policy.yaml: the live values are approved at I5."""
        if self.p.mcp_call is None or not self.cfg.flagsmith.sandbox_environment.id:
            return self._record("metrics", SKIPPED, "no Flagsmith key, so experiments cannot be listed")
        sid = self.cfg.flagsmith.sandbox_environment.id
        env_key = next((str(e.get("api_key")) for e in self._environments()
                        if e.get("id") == sid and e.get("api_key")), None)
        if not env_key:
            return self._record("metrics", SKIPPED,
                                f"environment {sid} carries no client key in the project listing")
        try:
            exps = V._results(self._mcp("list_experiments", {"environment_api_key": env_key}))
        except Exception as e:
            return self._record("metrics", FAILED, f"{type(e).__name__}: {e}")
        draft: dict[str, Any] = {"primary_metric_map": {}, "metrics": {}}
        for exp in exps:
            eid = exp.get("id")
            try:
                detail = self._mcp("get_experiment", {"environment_api_key": env_key, "experiment_id": eid})
            except Exception:
                continue
            # The id is what policy.yaml keys on, and the name is what a person can answer about,
            # so carry both and write the id (D-I5-03).
            # `aggregation` comes along because it decides what a ceiling MEANS: on a mean-family
            # metric a ceiling is in the metric's own units, and a draft that said `rate` would load
            # fine and then be refused at evaluation time with ceiling_unit_mismatch.
            metrics = [(str(m.get("metric")), m.get("metric_name") or str(m.get("metric")),
                        str(m.get("expected_direction") or ""), str(m.get("aggregation") or ""))
                       for m in (detail or {}).get("metrics", []) if m.get("metric") is not None]
            if not metrics:
                continue
            labels = [f"{mid} {name}" for mid, name, _, _ in metrics]
            if len(labels) == 1:
                # Nothing to decide. Prompting would print the same string as the only choice and
                # as the default, and wait for an answer that cannot differ.
                chosen = labels[0]
                self._say(f"Experiment {eid} ({exp.get('name')}): one metric, {chosen} - taken as primary")
            else:
                chosen = self.ch.ask_choice(f"Experiment {eid} ({exp.get('name')}) primary metric",
                                            labels, labels[0])
            draft["primary_metric_map"][str(eid)] = chosen.split(" ", 1)[0]
            for mid, name, direction, aggregation in metrics:
                if mid in draft["metrics"]:
                    continue
                units = FAMILIES.get(aggregation) == MEAN_FAMILY
                hint = (f"  {mid} {name}" + (f" (expected {direction})" if direction else "")
                        + (f" [{aggregation}: a per-identity quantity, not a rate]" if units else ""))
                # `kind` and `criticality` use policy.yaml's own vocabulary, not a friendlier one:
                # the strict loader refuses anything else, so a draft in other words cannot merge.
                kind = self.ch.ask_choice(f"{hint}: kind", ["standard", "failure_rate"], "standard")
                crit = self.ch.confirm(f"{hint}: is it critical? (raises priority and alerts)")
                entry: dict[str, Any] = {"kind": kind,
                                         "criticality": "critical" if crit else "standard"}
                if kind == "failure_rate":
                    where = "in the metric's own units" if units else "as a rate in (0,1)"
                    raw = self.ch.ask_text(f"{hint}: abs_ceiling {where}, or blank for none", "")
                    try:
                        entry["abs_ceiling"] = float(raw) if raw.strip() else None
                    except ValueError:
                        entry["abs_ceiling"] = None
                    if entry["abs_ceiling"] is not None and units:
                        entry["ceiling_unit"] = "absolute"
                draft["metrics"][mid] = entry
        p = self._merge_policy_draft(draft)
        return self._record("metrics", OK,
                            f"{len(draft['primary_metric_map'])} experiment(s) and "
                            f"{len(draft['metrics'])} metric(s) drafted into {p.name}; "
                            "nothing is approved until a person merges it into policy.yaml")

    def step10_slack(self) -> StepResult:
        """One-way notices (K1/K2): a message says a gate is open; the person answers in the web UI.

        Off on a bare Enter, like every other optional step. Two things worth knowing:

        * **The channel id, not the name.** `#approvals` can be renamed or point somewhere else later;
          `C0123ABCD` cannot. Slack accepts both and a renamed channel would silently redirect notices.
        * **The token is verified by posting.** It used to be stored unverified, because `cli.py` builds
          `live_probes` without Slack arguments and the poster was always `None` - so a typo surfaced
          as silence weeks later. The poster now takes the token and channel as arguments, the way
          `mcp_caller` takes the key, so the test message goes out before anything is written.
        """
        if not self.ch.confirm("Send Slack notices when an approval is needed? (off by default)"):
            return self._record("slack", SKIPPED, "not requested")
        token = self._ask_secret("SLACK_BOT_TOKEN", "A bot token (xoxb-...) that may post to the review channel.")
        if not token:
            return self._record("slack", SKIPPED, "no token")
        self._say("  The channel ID, not its name: `#approvals` can be renamed or repointed later and notices\n"
                  "  would follow it silently. In Slack, right-click the channel -> View channel details, and it\n"
                  "  is the last line of that panel. It starts with C (or G for a private channel).\n"
                  "  The bot must also be invited to the channel: `/invite @your-app` in it. A bot that was never\n"
                  "  invited gets `not_in_channel`, which is permanent and not retried.\n"
                  "  example: C0123ABCD")
        channel = (self.ch.ask_text("Channel ID (not the name, e.g. C0123ABCD)") or "").strip()
        if not channel:
            return self._record("slack", SKIPPED, "no channel")
        if self.p.slack_post is not None:
            ok, detail = V.slack_token(lambda text: self.p.slack_post(text, token, channel))
            if not ok:
                return self._record("slack", FAILED, detail)
        where = self.store.set("SLACK_BOT_TOKEN", token)
        self.cfg.slack.enabled = True
        self.cfg.slack.channel = channel
        return self._record("slack", OK, f"stored in {where} ({tail(token)}); notices to {channel}: "
                                         + ", ".join(self.cfg.slack.notify))

    def step10b_github_login(self) -> StepResult:
        """The web UI's GitHub login (J5). Optional, and off on a bare Enter like every other extra.

        This step did not exist until L: `guardian run --auth github` read three values that nothing
        ever asked for, so the only way to get a login was to edit `.env` by hand after reading the
        source. The session secret is GENERATED here rather than asked for, the same reasoning as the
        approval secret - a person typing 32 random characters types a weak one.

        Nothing is verified by calling GitHub: an OAuth app cannot be checked without a browser
        round trip through a real redirect, so this stores what it is given and `guardian run` says
        on startup whether login came up. The client secret is never echoed.
        """
        self._say("Optional. The UI is localhost-only and records answers as `local-operator` without it.\n"
                  "  With it, only owners and admins of the configured repository may approve, and every\n"
                  "  approval carries the GitHub login that gave it.\n"
                  "  You need an OAuth app: github.com/settings/developers -> New OAuth App. Its callback URL\n"
                  "  must be exactly <base url>/auth/callback - for a local run that is\n"
                  "  http://127.0.0.1:8765/auth/callback.\n"
                  "  Once these are set, `guardian run` turns login on by itself; no flag is needed.")
        if not self.ch.confirm("Set up GitHub login for the web UI? (off by default)"):
            return self._record("github_login", SKIPPED, "not requested")
        client_id = (self.ch.ask_text("GITHUB_OAUTH_CLIENT_ID (e.g. Iv1.0123456789abcdef, empty to skip)", "") or "").strip()
        if not client_id:
            return self._record("github_login", SKIPPED, "no client id")
        secret = self._ask_secret("GITHUB_OAUTH_CLIENT_SECRET", "The OAuth app's client secret. Not the fine-grained PAT from the GitHub step.")
        if not secret:
            return self._record("github_login", SKIPPED, "no client secret")
        self.store.set("GITHUB_OAUTH_CLIENT_ID", client_id)
        where = self.store.set("GITHUB_OAUTH_CLIENT_SECRET", secret)
        made = ""
        if not self.store.get("GUARDIAN_SESSION_SECRET"):
            self.store.set("GUARDIAN_SESSION_SECRET", _secrets.token_hex(32))
            made = "; session secret generated"
        repo = self.cfg.github.repo
        note = f"logins checked against {repo}" if repo else ("no repository is configured yet, so nothing can be "
                                                              "checked: run the github step, or set GITHUB_REPO")
        return self._record("github_login", OK if repo else FAILED,
                            f"stored in {where} ({tail(secret)}){made}; {note}")

    def step11_approval_secret(self) -> StepResult:
        """GENERATED, never asked for. The one secret the person does not choose."""
        if self.store.get("APPROVAL_HMAC_SECRET"):
            return self._record("approval_secret", OK, "already set, left alone")
        value = _secrets.token_hex(32)
        ok, detail = V.approval_secret(value)
        if not ok:
            return self._record("approval_secret", FAILED, detail)
        where = self.store.set("APPROVAL_HMAC_SECRET", value)
        return self._record("approval_secret", OK, f"generated ({detail}) and stored in {where}")

    def step12_summary(self) -> StepResult:
        lines = ["", "Setup summary", "-------------"]
        for r in self.results:
            lines.append(f"  [{r.status:7s}] {r.name}: {r.detail}")
        present = self.store.names_present()
        lines += ["", "Secrets stored (names and last 4 characters only):"]
        lines += [f"  {n} = {tail(self.store.get(n) or '')}" for n in present] or ["  none"]
        disabled: list[str] = []
        for r in self.results:
            if r.status != OK:
                disabled += DISABLES.get(r.name, [])
        if disabled:
            lines += ["", "Skipped steps disable exactly these features, and nothing else:"]
            lines += [f"  - {d}" for d in dict.fromkeys(disabled)]
        else:
            lines += ["", "Nothing was skipped."]
        self.cfg.completed_steps.append("summary")
        path = save_config(self.cfg, root=self.root)
        if not any(r.name == "metrics" for r in self.results):
            lines += ["", "Not asked, on purpose: per-experiment metric policy. Setup collects credentials, not",
                      "  a survey of your experiments. `guardian setup --only metrics` drafts it if you want it.",
                      "  Until then, `guardian verdicts` says what is missing rather than staying silent:",
                      "  `metric_undeclared` for a metric with no kind or criticality (it is judged as standard,",
                      "  with no absolute ceiling), and `no_primary_metric` for an experiment with SEVERAL goal",
                      "  metrics and no entry - one goal metric is taken as primary on its own."]
        lines += ["", f"Wrote {path.name}. Secrets are NOT in it.", "Now run: guardian run"]
        self._say("\n".join(lines))
        return self._record("summary", OK, f"wrote {path.name}")

    # ------------------------------------------------------------------ driver
    def run(self, *, only: str | None = None, profile: str | None = None) -> int:
        """`guardian setup`, or one group with `--only <group>`."""
        groups = {
            "flagsmith": [self.step2_flagsmith_key, self.step3_targets, self.step4_client_key,
                          self.step5_management_api],
            "github": [self.step6_github, self.step7_target_repo],
            "llm": [self.step8_llm],
            "metrics": [self.step9_metrics],
            "slack": [self.step10_slack],
            "github-login": [self.step10b_github_login],
            "approval": [self.step11_approval_secret],
        }
        if only:
            if only not in groups:
                self._say(f"unknown group {only!r}; known: {sorted(groups)}")
                return 2
            for step in groups[only]:
                step()
            self.step12_summary()
            return 0 if all(r.status != FAILED for r in self.results) else 1

        self.step1_profile(profile)
        if self.cfg.profile == "demo":
            self._say("demo profile: the Flagsmith, GitHub, LLM and metrics steps are skipped and everything\n"
                      "  runs fake. Slack notices are still offered: they need no Flagsmith or GitHub credential,\n"
                      "  and the fake world opens real gates worth being told about.")
            for name in ("flagsmith_key", "targets", "client_key", "management_api",
                         "github", "target_repo", "llm", "metrics"):
                self._record(name, SKIPPED, "demo profile")
            self.step10_slack()
            self.step10b_github_login()
            self.step11_approval_secret()
            self.step12_summary()
            return 0 if all(r.status != FAILED for r in self.results) else 1
        # Deliberately NOT step9_metrics. Setup's job is credentials and the configuration needed
        # to use them; walking every experiment and asking about every metric is a survey of the
        # operator's own data, it is slow, and nothing downstream waits on it. D-L-08 rests on the
        # cost of not asking being VISIBLE, so the verdict has to carry it: `metric_undeclared` for a
        # metric with no policy entry, `no_primary_metric` where several goal metrics leave a real
        # choice unmade. It is there as `--only metrics` for whoever wants the draft (D-L-08).
        for step in (self.step2_flagsmith_key, self.step3_targets, self.step4_client_key,
                     self.step5_management_api, self.step6_github, self.step7_target_repo,
                     self.step8_llm, self.step10_slack,
                     self.step10b_github_login, self.step11_approval_secret):
            step()
        self.step12_summary()
        return 0 if all(r.status != FAILED for r in self.results) else 1

    # ------------------------------------------------------------------ helpers
    def _pick(self, what: str, options: list[dict]) -> dict:
        if not options:
            raise ValueError(f"nothing to pick for {what}")
        if len(options) == 1:
            self._say(f"{what}: only one option, {options[0].get('name', options[0].get('id'))}")
            return options[0]
        labels = [f"{o.get('name', '?')} ({o.get('id')})" for o in options]
        chosen = self.ch.ask_choice(f"Pick the {what}", labels, labels[0])
        return options[labels.index(chosen)]

    def _write_cleanup_yaml(self, baselines: dict[str, list[list[str]]]) -> Path | None:
        """Write `cleanup.yaml` INTO THE TARGET REPOSITORY, in the schema `cleanup.Config` actually accepts.

        It used to write a differently shaped document into this project's own root (`D-I12-07`). Nothing read it:
        `Config.load` reads `<target repo>/cleanup.yaml`, and the keys that file carried - `repo_path`,
        `language_pack`, `limits`, `excluded_globs`, `llm_allowlist` - are rejected outright by the strict loader,
        with `commands` as lists where the loader wants strings. So `guardian setup` appeared to configure a
        repository and in fact configured nothing, and a first cleanup refused it for having no test command.

        An existing file is never overwritten: a hand-tuned `window_lines` or `keep_patterns` is worth more than
        anything guessed here.
        """
        target = (self.cfg.target_repo_path or "").strip()
        if not target:
            return None
        p = Path(target) / "cleanup.yaml"
        if p.exists():
            self._say(f"{p} exists already; left as it is (it travels with the repository and may be hand-tuned)")
            return p
        doc: dict = {
            "sdk_calls": ["get_feature_value", "is_feature_enabled"],
            "exclude": ["**/*.lock"],
            "keep_patterns": ["track_event(", "trackEvent("],
            "window_lines": 15,
            "max_changed_lines": "auto",
            "commands": {k: " ".join(v[0]) for k, v in baselines.items() if v},
        }
        p.write_text("# cleanup.yaml - written by `guardian setup`, safe to edit by hand.\n"
                     "# Read from INSIDE this repository by guardian/cleanup.py Config.load, so it travels with it.\n"
                     "#   sdk_calls       how this app reads flags; a reference is found by these calls\n"
                     "#   keep_patterns   conversion/analytics calls a cleanup must leave untouched\n"
                     "#   window_lines    an edit must sit within this many lines of a flag reference\n"
                     "#   commands        lint/build/test. A `test` command is REQUIRED: a cleanup is judged by\n"
                     "#                   running it before and after the edits, and is refused without it.\n"
                     + yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        if "test" not in doc["commands"]:
            self._say(f"WARNING: no test command was accepted, so {p} has none. `guardian cleanup` will refuse this "
                      "repository until one is added - see docs/TEST_READINESS_PROMPT.md")
        return p


def _takes_key(fn: Callable) -> bool:
    """True if the injected caller wants the credential as a third argument."""
    try:
        import inspect
        return len(inspect.signature(fn).parameters) >= 3
    except Exception:
        return False


def _branch_from(detail: str) -> str:
    m = detail.rsplit("default branch ", 1)
    return m[1].strip() if len(m) == 2 else ""
