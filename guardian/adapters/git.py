"""Real git (slice section 2). The gateway reaches it as backend `git`:
tools `worktree_add` and `commit` (gate A2: local only, nothing leaves the machine) and `push` (gate A3).

`push` never forces, only pushes `guardian/` branches and only to the configured remote, authenticates through the environment
of the child process (the token is in no argument, no URL, no log), and then asks the remote what it holds (`ls-remote`) so the
head sha is verified, not assumed.

Safety: the repo must be its own top level (never the guardian repo that happens to contain a fixture), worktrees live
only under the configured root, branch names must start with `guardian/`, and `base_sha` must be a full commit id.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path

from ..sources import ToolResult

BRANCH_RE = re.compile(r"^guardian/[A-Za-z0-9._\-/]{1,100}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
IDENT = ["-c", "user.name=Experiment Guardian", "-c", "user.email=guardian@localhost", "-c", "commit.gpgsign=false"]


class GitError(Exception):
    pass


def run(args: list[str], cwd: str | Path, timeout: int = 120, env: dict | None = None) -> str:
    # `text=True` alone decodes with the LOCALE encoding, which on Windows is cp1252. git emits
    # UTF-8, so one emoji in a source file (a `⏱` in the target app did it) made the decode
    # raise inside subprocess's reader thread - where the exception is printed and dropped, leaving
    # `p.stdout` as None rather than any error we could see. `git diff` then died on `.strip()`
    # with AttributeError, nowhere near the cause. Decode as UTF-8 and never fail on a stray byte:
    # this output is read for a diff and a sha, not round-tripped.
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, timeout=timeout,
                       encoding="utf-8", errors="replace",
                       env={**os.environ, **env} if env else None)
    if p.returncode != 0:
        raise GitError((p.stderr or p.stdout or "").strip()[:500])
    return (p.stdout or "").strip()


def toplevel(repo: str | Path) -> Path:
    return Path(run(["rev-parse", "--show-toplevel"], repo)).resolve()


def check_repo(repo: str | Path) -> Path:
    """The repo must be a git top level of its own: a folder inside another repository is refused."""
    repo = Path(repo).resolve()
    if not repo.is_dir():
        raise GitError(f"{repo} is not a folder")
    try:
        top = toplevel(repo)
    except GitError as e:
        raise GitError(f"{repo} is not a git repository ({e})") from e
    if top != repo:
        raise GitError(f"{repo} is inside the repository {top}; point at a repository of its own (see `guardian demo init-repo`)")
    return repo


def head_sha(repo: str | Path) -> str:
    return run(["rev-parse", "HEAD"], repo)


def is_clean(repo: str | Path) -> bool:
    return run(["status", "--porcelain"], repo) == ""


def current_branch(repo: str | Path) -> str:
    """Whatever is checked out right now. NOT the repository's default branch.

    It was called `default_branch`, and the A3 step believed the name: it used this as the base of
    the pull request. A target repo sitting on a local working branch therefore proposed that branch
    as the base, and since an unpushed branch is on no remote, every PR attempt failed. The default
    branch is a property of the REMOTE; `guardian.yaml` already records it, read from the GitHub API
    by setup, and `github.base_branch` is now where a caller gets it.
    """
    return run(["rev-parse", "--abbrev-ref", "HEAD"], repo)


def diff(worktree: str | Path, base_sha: str) -> str:
    return run(["diff", "--no-color", base_sha], worktree)


def auth_env(remote_url: str, token: str | None) -> dict:
    """Credentials for one git command, passed in the environment of the child process only (like the Actions checkout does)."""
    if not token or not remote_url.startswith("https://"):
        return {"GIT_TERMINAL_PROMPT": "0"}
    host = re.match(r"https://([^/]+)/", remote_url).group(1)
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}


def secret_forms(token: str | None) -> list[str]:
    """Every form the token can take in output, for the redactor."""
    return [token, base64.b64encode(f"x-access-token:{token}".encode()).decode()] if token else []


def ls_remote(remote_url: str, branch: str, token: str | None = None, cwd: str | Path = ".") -> str | None:
    out = run(["ls-remote", remote_url, f"refs/heads/{branch}"], cwd, env=auth_env(remote_url, token))
    return out.split()[0] if out else None


def read_tree_at(repo: str | Path, ref: str) -> dict[str, str]:
    """Text files of a commit as a mapping path -> text (nothing is checked out)."""
    out = {}
    for path in run(["ls-tree", "-r", "--name-only", ref], repo).splitlines():
        p = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=str(repo), capture_output=True)
        try:
            out[path] = p.stdout.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return out


def init_bare(path: str | Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / "HEAD").exists():
        run(["init", "-q", "--bare", "-b", "main"], path)
    return path.resolve()


def init_demo_repo(src: str | Path, dest: str | Path) -> Path:
    """Copy the demo app into a fresh repository of its own (never inside the guardian repo)."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest, onerror=_force)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    for p in dest.rglob("*"):                                              # edits are exact-text search/replace: line endings must be LF
        if p.is_file() and b"\r\n" in p.read_bytes():                      # (a Windows checkout may have turned them into CRLF)
            try:
                p.write_bytes(p.read_bytes().decode("utf-8").replace("\r\n", "\n").encode("utf-8"))
            except UnicodeDecodeError:
                pass
    run(["init", "-q", "-b", "main"], dest)
    run(["config", "core.autocrlf", "false"], dest)                        # files stay byte for byte as they are
    run(["add", "-A"], dest)
    run([*IDENT, "commit", "-q", "-m", "demo app"], dest)
    return dest.resolve()


def _force(func, path, _exc):
    import os
    import stat
    os.chmod(path, stat.S_IWRITE)
    func(path)


class GitBackend:
    """Write backend for the gateway. `calls` records what was asked, like the other backends."""

    def __init__(self, worktree_root: str | Path, remote_url: str | None = None, token: str | None = None):
        self.root = Path(worktree_root).resolve()
        self.remote_url, self._token = remote_url, token
        self.calls: list[tuple[str, dict]] = []

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, dict(args)))
        try:
            data = getattr(self, f"_t_{tool}")(args)
            return ToolResult(True, data, str(data))
        except (GitError, AttributeError, KeyError, OSError, subprocess.SubprocessError) as e:
            return ToolResult(False, None, f"git {tool} failed: {e}", "HTTP_ERROR")

    def _inside_root(self, path: str) -> Path:
        p = Path(path).resolve()
        if self.root not in p.parents:
            raise GitError(f"worktree path must be under {self.root}")
        return p

    def _t_worktree_add(self, a: dict) -> dict:
        repo = check_repo(a["repo"])
        path = self._inside_root(a["path"])
        if not BRANCH_RE.match(a["branch"]) or not SHA_RE.match(a["base_sha"]):
            raise GitError("branch must start with guardian/ and base_sha must be a full commit id")
        if path.exists():                                                           # idempotent: the same worktree again is fine
            if (path / ".git").exists() and current_branch(path) == a["branch"]:
                return {"path": str(path), "branch": a["branch"], "already": True}
            raise GitError(f"{path} exists and is not this worktree")
        path.parent.mkdir(parents=True, exist_ok=True)
        run(["worktree", "add", "-q", "-b", a["branch"], str(path), a["base_sha"]], repo)
        return {"path": str(path), "branch": a["branch"], "already": False}

    def _t_push(self, a: dict) -> dict:
        """Push one guardian/ branch, never forced, then verify with the remote that it holds the expected commit."""
        if not self.remote_url:
            raise GitError("no remote is configured (GITHUB_REPO / GITHUB_REMOTE_URL)")
        if not BRANCH_RE.match(a["branch"]) or not SHA_RE.match(a["head_sha"]):
            raise GitError("only guardian/ branches and full commit ids can be pushed")
        if a.get("remote", "origin") != "origin":
            raise GitError("only the configured remote can be used")
        repo = check_repo(a["repo"])
        if run(["rev-parse", f"refs/heads/{a['branch']}"], repo) != a["head_sha"]:
            raise GitError("the local branch is not at the approved commit; refusing to push something else")
        env = auth_env(self.remote_url, self._token)
        have = ls_remote(self.remote_url, a["branch"], self._token, repo)
        if have != a["head_sha"]:
            run(["push", "--no-verify", self.remote_url, f"refs/heads/{a['branch']}:refs/heads/{a['branch']}"], repo, timeout=300, env=env)
        got = ls_remote(self.remote_url, a["branch"], self._token, repo)
        if got != a["head_sha"]:
            raise GitError(f"the remote holds {got!r} after the push, expected {a['head_sha']}")
        return {"branch": a["branch"], "head_sha": got, "already": have == a["head_sha"]}

    def _t_commit(self, a: dict) -> dict:
        path = self._inside_root(a["path"])
        run(["add", "-A"], path)
        if run(["status", "--porcelain"], path) == "":
            if run(["rev-parse", "HEAD"], path) != a.get("base_sha", ""):           # already committed (replay): report it
                return {"head_sha": head_sha(path), "already": True}
            raise GitError("nothing to commit")
        run([*IDENT, "commit", "-q", "-m", a["message"]], path)
        return {"head_sha": head_sha(path), "already": False}
