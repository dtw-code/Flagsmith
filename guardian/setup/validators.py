"""Validators: each checks one value with one real call, and returns `(ok, one_line_detail)`.

Every validator takes its caller as an argument, so tests drive the wizard with fakes and no
network (plan section 7.3). Nothing here stores or logs a value; the detail line is for a person.

**The important one:** a Flagsmith key is validated with `list_organizations`, **never**
`tools/list`. B0 found that `tools/list` succeeds with a bad key and only call-time fails, so
`tools/list` would wave a wrong key through (plan section 7, wizard step 2).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Protocol

Result = tuple[bool, str]

# A call that returns a dict payload, or raises. Signature: (tool_or_path, args) -> dict
Caller = Callable[[str, dict], Any]


class Unavailable(Exception):
    """The check could not be made (offline, tool missing). Not the same as 'the value is wrong'."""


def _results(payload: Any) -> list[dict]:
    """B0: plain lists come back wrapped in `result`, paginated ones in `results`."""
    if isinstance(payload, dict):
        for key in ("results", "result"):
            v = payload.get(key)
            if isinstance(v, list):
                return v
    return payload if isinstance(payload, list) else []


# --------------------------------------------------------------------------- Flagsmith
def flagsmith_key(call: Caller) -> Result:
    """Wizard step 2. Must list at least one organisation."""
    try:
        orgs = _results(call("list_organizations", {}))
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    if not orgs:
        return False, "rejected: the key works but no organisation is visible to it"
    names = ", ".join(str(o.get("name", o.get("id"))) for o in orgs[:3])
    return True, f"ok: {len(orgs)} organisation(s) visible ({names})"


def project_environments(call: Caller, project_id: int) -> Result:
    """Wizard step 3. Environments are listed per project; each carries its own client api_key (B0)."""
    try:
        envs = _results(call("list_project_environments", {"id": project_id}))
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    if not envs:
        return False, f"rejected: project {project_id} has no environments"
    return True, f"ok: {len(envs)} environment(s): " + ", ".join(str(e.get("name")) for e in envs[:4])


SERVER_SIDE_PREFIX = "ser."


def client_env_key(probe: Callable[[str], Any], key: str) -> Result:
    """Wizard step 4. One client-SDK flag evaluation against the edge endpoint (B1 'client probe').

    **It must be the CLIENT-side environment key, not a server-side one.** The distinction is easy
    to miss because the identities endpoint accepts both, so a server-side key probes successfully
    and looks correct - but the same value is what `list_experiments(environment_api_key=...)`
    needs (B0 Q1), and that is the environment's `api_key` field: 22 characters, no prefix. A
    server-side key (`ser....`) would therefore pass setup and then break every experiment read.
    It is also over-privileged: the client-side key is safe to expose, a server-side key is not.
    """
    if not key:
        return False, "rejected: empty"
    if key.startswith(SERVER_SIDE_PREFIX):
        return False, ("rejected: that is a SERVER-side key (it starts with `ser.`). The client-side "
                       "environment key is needed - the `api_key` field of the environment, about 22 "
                       "characters with no prefix. It is the same value `list_experiments` takes, and "
                       "unlike a server-side key it is safe to expose. In the Flagsmith UI: "
                       "Environment settings > Keys > 'Client-side Environment Key'.")
    try:
        payload = probe(key)
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    if payload is None:
        return False, "rejected: the endpoint returned nothing"
    n = len(payload.get("flags", [])) if isinstance(payload, dict) else 0
    return True, f"ok: identity evaluated, {n} flag(s) served"


def management_api(fetch_openapi: Callable[[], Any], required_paths: list[str]) -> Result:
    """Wizard step 5. Confirm the B1 routes exist in the instance's own OpenAPI document."""
    try:
        doc = fetch_openapi()
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    paths = set((doc or {}).get("paths", {})) if isinstance(doc, dict) else set()
    if not paths:
        return False, "rejected: no paths in the OpenAPI document"
    missing = [p for p in required_paths if not _path_present(p, paths)]
    if missing:
        return False, f"rejected: route(s) not in this instance: {missing}"
    return True, f"ok: {len(required_paths)} route(s) present of {len(paths)}"


def _path_present(wanted: str, paths: set[str]) -> bool:
    """Compare ignoring parameter NAMES: /experiments/{id}/ matches /experiments/{experiment_pk}/."""
    norm = lambda p: re.sub(r"\{[^}]*\}", "{}", p).rstrip("/")
    target = norm(wanted)
    return any(norm(p) == target for p in paths)


# --------------------------------------------------------------------------- GitHub
def github_token(call: Caller, repo: str) -> Result:
    """Wizard step 6. Identity, then repo read, push permission and the default branch."""
    if not repo or repo.count("/") != 1:
        return False, "rejected: repo must be owner/name"
    try:
        user = call("GET /user", {})
        info = call(f"GET /repos/{repo}", {})
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    perms = (info or {}).get("permissions") or {}
    if not perms.get("push", False):
        return False, f"rejected: no push permission on {repo} (Contents: read/write is needed)"
    branch = (info or {}).get("default_branch") or ""
    if not branch:
        return False, f"rejected: could not read the default branch of {repo}"
    who = (user or {}).get("login", "?")
    return True, f"ok: {who} can push to {repo}, default branch {branch}"


def token_reach(call: Caller, repo: str) -> Result:
    """Warn if a token can reach more than the one repo (plan section 7, step 6 note)."""
    try:
        repos = _results(call("GET /user/repos", {"per_page": 100}))
    except Exception:
        return True, "could not list the token's repositories; assuming it is correctly scoped"
    names = {r.get("full_name") for r in repos if isinstance(r, dict)}
    extra = sorted(n for n in names if n and n != repo)
    if extra:
        return False, f"warning: this token reaches {len(names)} repositories, not just {repo} (e.g. {extra[:3]})"
    return True, f"ok: scoped to {repo} only"


# --------------------------------------------------------------------------- local repo
def target_repo(path: str, expected_remote: str, *, run: Callable[[list[str]], Any]) -> Result:
    """Wizard step 7. A git top level of its own whose `origin` matches the configured repo."""
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return False, f"rejected: {path} does not exist"
    try:
        top = str(run(["git", "-C", str(p), "rev-parse", "--show-toplevel"]) or "").strip()
    except Exception as e:
        return False, f"rejected: not a git repository ({type(e).__name__})"
    if not top:
        return False, f"rejected: {path} is not a git top level"
    if expected_remote:
        try:
            origin = str(run(["git", "-C", str(p), "remote", "get-url", "origin"]) or "").strip()
        except Exception:
            origin = ""
        if expected_remote.lower() not in origin.lower():
            return False, f"rejected: origin is {origin or '(none)'}, which does not match {expected_remote}"
    return True, f"ok: git top level at {top}"


def baseline_command(cmd: list[str], *, run: Callable[[list[str]], Any]) -> Result:
    """Wizard step 7. Run each lint/build/test command once and record whether it starts green."""
    if not cmd:
        return False, "rejected: empty command"
    try:
        code = run(cmd)
    except FileNotFoundError:
        return False, f"rejected: {cmd[0]} is not on PATH"
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    ok = (code == 0)
    return ok, (f"ok: `{' '.join(cmd)}` exits 0 (green baseline)" if ok
                else f"baseline is RED: `{' '.join(cmd)}` exits {code}. Allowed, but cleanup may only keep it equally red")


def suggest_commands(repo_path: str) -> dict[str, list[list[str]]]:
    """Suggest lint/build/test from the files present. The person confirms; nothing is assumed.

    Only the Python pack exists (D-2B-08, user's Q2 answer), so Dart/Node are suggestions for later.
    """
    from pathlib import Path
    p, out = Path(repo_path), {}
    if (p / "pubspec.yaml").exists():
        out = {"lint": [["dart", "analyze"]], "build": [], "test": [["flutter", "test"], ["dart", "test"]]}
    elif (p / "package.json").exists():
        out = {"lint": [["npm", "run", "lint"]], "build": [["npm", "run", "build"]], "test": [["npm", "test"]]}
    elif (p / "pytest.ini").exists() or (p / "pyproject.toml").exists() or any(p.glob("*.py")):
        out = {"lint": [], "build": [], "test": [["python", "-m", "pytest", "-q"]]}
    return out


# --------------------------------------------------------------------------- LLM, Slack
def llm_model(structured_call: Callable[[str], Any], model: str) -> Result:
    """Wizard step 8. One tiny structured-output call per model id."""
    if not model:
        return False, "rejected: empty model id"
    try:
        out = structured_call(model)
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    if not isinstance(out, dict):
        return False, f"rejected: {model} did not return structured output"
    return True, f"ok: {model} answered with structured output"


def slack_token(post: Callable[[str], Any]) -> Result:
    """Wizard step 10. Post one test message."""
    try:
        res = post("Experiment Guardian: setup test message.")
    except Exception as e:
        return False, f"rejected: {type(e).__name__}: {e}"
    if isinstance(res, dict) and not res.get("ok", True):
        return False, f"rejected: {res.get('error')}"
    return True, "ok: test message posted"


def approval_secret(value: str) -> Result:
    """Wizard step 11. Generated, never asked for; this only checks what was generated."""
    return (len(value or "") >= 32, f"{len(value or '')} characters"
            if len(value or "") >= 32 else "too short: 32 or more characters are needed")
