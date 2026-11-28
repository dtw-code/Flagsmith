"""GitHub for the slice (section 2): `fake` and `real` behind one small port.

The port can do four things: read a branch, find a PR, create a PR, read a PR. It has NO merge, NO close and NO force push:
those do not exist in this code, so no plan, prompt or bug can use them (rule 1: the agent never merges).

* `RealGithub` talks to the REST API with a fine-grained token. The token is sent only in the Authorization header and is
  never put in a URL, an argument, an error message or a return value.
* `FakeGithub` pushes to a local bare repository (real git) and keeps pull requests in a JSON file, recording the `gh`
  command it would have run. `fake_merge` stands in for YOU merging on GitHub; it is not part of the port and only the
  CLI command `guardian github fake-merge` and tests call it.
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any, Callable

from ..sources import ToolResult
from . import git

API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$")


class GithubError(Exception):
    pass


DEFAULT_BASE = "main"


class RealGithub:
    def __init__(self, repo: str, token: str, *, api: str = API, base_branch: str = DEFAULT_BASE,
                 http: Callable[[str, str, dict | None], tuple[int, Any]] | None = None):
        if not REPO_RE.match(repo or ""):
            raise GithubError("GITHUB_REPO must look like owner/name")
        if not token:
            raise GithubError("GITHUB_TOKEN is required for the real GitHub adapter")
        self.repo, self._token, self.api = repo, token, api.rstrip("/")
        self._http = http or self._httpx
        self.remote_url = f"https://github.com/{repo}.git"
        self.configured = True
        # The branch a pull request opens against. It belongs to the remote, not to whatever the
        # local checkout happens to be on, so it comes from `guardian.yaml` (setup reads it from the
        # GitHub API) rather than from `rev-parse HEAD`.
        self.base_branch = base_branch or DEFAULT_BASE

    def _httpx(self, method: str, path: str, body: dict | None) -> tuple[int, Any]:
        import httpx
        r = httpx.request(method, self.api + path, json=body, timeout=60,
                          headers={"Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "experiment-guardian"})
        try:
            data = r.json()
        except ValueError:
            data = {"message": r.text[:200]}
        return r.status_code, data

    def _call(self, method: str, path: str, body: dict | None = None, ok: tuple[int, ...] = (200, 201)) -> Any:
        code, data = self._http(method, path, body)
        if code not in ok:
            msg = (data or {}).get("message", "") if isinstance(data, dict) else ""
            raise GithubError(f"GitHub {method} {path.split('?')[0]} answered {code}: {msg[:200]}".replace(self._token, "***"))
        return data

    def branch_sha(self, branch: str) -> str | None:
        code, data = self._http("GET", f"/repos/{self.repo}/git/ref/heads/{branch}", None)
        if code in (404, 409):                                      # 409: the repository is empty
            return None
        if code != 200:
            raise GithubError(f"GitHub answered {code} reading branch {branch}")
        return data["object"]["sha"]

    def _shape(self, pr: dict) -> dict:
        return {"number": pr["number"], "url": pr["html_url"], "state": pr["state"], "merged": bool(pr.get("merged")),
                "head_sha": pr["head"]["sha"], "head_ref": pr["head"]["ref"], "merge_sha": pr.get("merge_commit_sha")}

    def find_pr(self, head: str) -> dict | None:
        owner = self.repo.split("/")[0]
        data = self._call("GET", f"/repos/{self.repo}/pulls?head={owner}:{head}&state=all")
        return self._shape(data[0]) if data else None

    def create_pr(self, base: str, head: str, title: str, body: str) -> dict:
        return self._shape(self._call("POST", f"/repos/{self.repo}/pulls", {"title": title, "head": head, "base": base, "body": body}))

    def get_pr(self, number: int) -> dict:
        return self._shape(self._call("GET", f"/repos/{self.repo}/pulls/{number}"))


class FakeGithub:
    configured = True

    def __init__(self, state_path: str | Path, remote_path: str | Path, repo: str = "fake-owner/fake-repo",
                 base_branch: str = DEFAULT_BASE):
        self.path, self.repo = Path(state_path), repo
        self.remote_url = str(git.init_bare(remote_path))
        self.token = None
        self.base_branch = base_branch or DEFAULT_BASE

    def _load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"prs": {}, "commands": []}

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")

    def branch_sha(self, branch: str) -> str | None:
        return git.ls_remote(self.remote_url, branch)

    def find_pr(self, head: str) -> dict | None:
        return next((p for p in self._load()["prs"].values() if p["head_ref"] == head), None)

    def create_pr(self, base: str, head: str, title: str, body: str) -> dict:
        sha = self.branch_sha(head)
        if sha is None:
            raise GithubError(f"branch {head} is not on the remote")
        if self.branch_sha(base) is None:
            raise GithubError(f"base branch {base} is not on the remote")
        d = self._load()
        n = len(d["prs"]) + 1
        d["commands"].append("gh pr create " + " ".join(shlex.quote(x) for x in ["--repo", self.repo, "--base", base, "--head", head, "--title", title, "--body", body[:60] + "..."]))
        d["prs"][str(n)] = {"number": n, "url": f"fake://github.com/{self.repo}/pull/{n}", "state": "open", "merged": False, "head_sha": sha,
                            "head_ref": head, "base": base, "merge_sha": None, "title": title, "body": body}
        self._save(d)
        return d["prs"][str(n)]

    def get_pr(self, number: int) -> dict:
        pr = self._load()["prs"].get(str(number))
        if pr is None:
            raise GithubError(f"no pull request {number}")
        return pr

    def fake_merge(self, number: int) -> dict:
        """Stands in for a person merging on GitHub: fast-forward the base branch of the fake remote to the PR head."""
        d = self._load()
        pr = d["prs"][str(number)]
        base_sha = self.branch_sha(pr["base"])
        try:
            git.run(["merge-base", "--is-ancestor", base_sha, pr["head_sha"]], self.remote_url, timeout=60)
        except git.GitError as e:
            raise GithubError("the fake merge only fast-forwards; the base moved on") from e
        git.run(["update-ref", f"refs/heads/{pr['base']}", pr["head_sha"]], self.remote_url)
        pr.update(state="closed", merged=True, merge_sha=pr["head_sha"])
        self._save(d)
        return pr


def seed_base(port, repo_path: str | Path, branch: str = "main", token: str | None = None) -> str:
    """Push the local base branch to the remote ONCE, so PR branches share history with it. A normal push, never forced; if the
    remote already has that branch at another commit it is left alone and an error says so."""
    local = git.run(["rev-parse", f"refs/heads/{branch}"], repo_path)
    remote = port.branch_sha(branch)
    if remote == local:
        return "already there"
    if remote is not None:
        raise GithubError(f"the remote already has {branch} at {remote[:10]}, different from the local {local[:10]}; not touching it")
    git.run(["push", "--no-verify", port.remote_url, f"refs/heads/{branch}:refs/heads/{branch}"], repo_path, timeout=300,
            env=git.auth_env(port.remote_url, token))
    if port.branch_sha(branch) != local:
        raise GithubError("the remote does not hold the pushed commit")
    return "pushed"


class GhBackend:
    """Write backend `gh` for the gateway: only `pr_create`. It reuses an open PR for the same branch instead of failing."""

    def __init__(self, port):
        self.port = port
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, dict(args)))
        if tool != "pr_create":
            return ToolResult(False, None, f"gh {tool} is not available", "HTTP_ERROR")
        try:
            if not git.BRANCH_RE.match(args["head"]):
                raise GithubError("only guardian/ branches can have a pull request")
            existing = self.port.find_pr(args["head"])
            if existing and existing["state"] == "open":
                data = {**existing, "already": True}
            else:
                data = {**self.port.create_pr(args["base"], args["head"], args["title"], args["body"]), "already": False}
            return ToolResult(True, data, str(data["url"]))
        except (GithubError, KeyError) as e:
            return ToolResult(False, None, f"gh pr_create failed: {e}", "HTTP_ERROR")
