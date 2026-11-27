"""Where secrets live: the OS keyring when available, else `.env` with mode 0600 (plan section 7.2).

Only `guardian setup` and the broker write here. Nothing else in the build reads `.env` directly:
the operating contract (rule 6) says this build never reads `.env` or the keyring on its own
initiative, and `doctor` fails if `.env` is tracked by git or readable by others.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

# Every secret this build knows about. The name is all that is ever logged or printed.
SECRET_NAMES = (
    "FLAGSMITH_API_KEY",            # organisation / master key, for MCP and the Management API
    "FLAGSMITH_CLIENT_ENV_KEY",     # environment client key, for the identity probe
    "GITHUB_TOKEN",                 # fine-grained PAT, repo-scoped
    "OPENROUTER_API_KEY",
    "SLACK_BOT_TOKEN",
    "GITHUB_OAUTH_CLIENT_ID",       # web UI login (J5): the OAuth app, not the PAT above
    "GITHUB_OAUTH_CLIENT_SECRET",
    "GUARDIAN_SESSION_SECRET",      # generated, never asked for: signs the session cookie
    "APPROVAL_HMAC_SECRET",         # generated, never asked for (wizard step 11)
)
# Which wizard group each secret belongs to, so a missing one can name its own `--only` flag.
SECRET_GROUP = {
    "FLAGSMITH_API_KEY": "flagsmith", "FLAGSMITH_CLIENT_ENV_KEY": "flagsmith",
    "GITHUB_TOKEN": "github", "OPENROUTER_API_KEY": "llm",
    "SLACK_BOT_TOKEN": "slack", "APPROVAL_HMAC_SECRET": "approval",
    "GITHUB_OAUTH_CLIENT_ID": "github-login", "GITHUB_OAUTH_CLIENT_SECRET": "github-login",
    "GUARDIAN_SESSION_SECRET": "github-login",
}
LINE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*$")


def tail(value: str, n: int = 4) -> str:
    """The only form of a secret that may be shown: its last 4 characters (wizard step 12)."""
    v = value or ""
    return ("*" * 8 + v[-n:]) if len(v) > n else "*" * 8


@dataclass
class SecretStore:
    """`.env`-backed store. `use_keyring` is honoured only if the `keyring` module imports."""

    path: Path
    use_keyring: bool = False
    service: str = "experiment-guardian"

    # ------------------------------------------------------------------ keyring
    def _keyring(self):
        if not self.use_keyring:
            return None
        try:
            import keyring
            return keyring
        except Exception:
            return None

    # ------------------------------------------------------------------ .env
    def _read_env_file(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        out: dict[str, str] = {}
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            m = LINE.match(raw.split(" #")[0])
            if m:
                out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
        return out

    def _write_env_file(self, values: dict[str, str]) -> None:
        existing = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
        seen, lines = set(), []
        for raw in existing:                       # keep comments and ordering
            m = LINE.match(raw.split(" #")[0]) if raw.strip() and not raw.lstrip().startswith("#") else None
            if m and m.group(1) in values:
                lines.append(f"{m.group(1)}={values[m.group(1)]}")
                seen.add(m.group(1))
            else:
                lines.append(raw)
        for k, v in values.items():
            if k not in seen:
                lines.append(f"{k}={v}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        self.harden()

    def harden(self) -> None:
        """Restrict the file to this user only.

        POSIX: 0600. Windows: `os.chmod` only toggles the read-only bit and leaves the NTFS ACL
        wide open, so `icacls` is used to drop inheritance and grant this user alone. Without
        this, the permission check below could never pass on Windows.
        """
        try:
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        if os.name != "nt":
            return
        user = os.environ.get("USERNAME") or ""
        if not user:
            return
        try:
            subprocess.run(["icacls", str(self.path), "/inheritance:r", "/grant:r", f"{user}:F"],
                           capture_output=True, text=True, timeout=20)
        except Exception:
            pass

    # ------------------------------------------------------------------ api
    def get(self, name: str) -> str | None:
        """Environment first (so a shell export and the scenario runner both win), then the store."""
        if os.environ.get(name):
            return os.environ[name]
        kr = self._keyring()
        if kr is not None:
            try:
                v = kr.get_password(self.service, name)
                if v:
                    return v
            except Exception:
                pass
        return self._read_env_file().get(name) or None

    def set(self, name: str, value: str) -> str:
        """Store it and say where it went ('keyring' or the file path).

        Also updates `os.environ`, because `get()` reads the environment first and something
        earlier in the process may have loaded the OLD `.env` (the CLI calls `load_dotenv`). Without
        this, a rotation is invisible for the rest of the run: the wizard summary reported the
        previous key's last 4 characters, and - far worse - any adapter built after a `--rotate`
        would have kept using the old secret.
        """
        if name not in SECRET_NAMES:
            raise ValueError(f"unknown secret {name!r}; known: {list(SECRET_NAMES)}")
        kr = self._keyring()
        where = None
        if kr is not None:
            try:
                kr.set_password(self.service, name, value)
                where = "keyring"
            except Exception:
                where = None
        if where is None:
            self._write_env_file({name: value})
            where = self.display_path()
        os.environ[name] = value
        return where

    def display_path(self) -> str:
        """The store's path as a reader should see it: relative to where they are standing.

        Setup prints this, and an absolute path is both noise and a detail of one machine - a
        transcript or a screenshot of someone's install should not carry their home directory.
        """
        try:
            rel = os.path.relpath(self.path, Path.cwd())
        except (ValueError, OSError):                 # different drive on Windows, or no cwd
            return self.path.name
        return self.path.name if rel.startswith("..") else rel.replace(os.sep, "/")

    def names_present(self) -> list[str]:
        """Names only - never values. This is what `doctor` and the wizard summary print."""
        return [n for n in SECRET_NAMES if self.get(n)]

    # ------------------------------------------------------------------ hygiene
    def is_tracked_by_git(self) -> bool:
        """`doctor` hard-fails on this: a committed `.env` is the one unrecoverable mistake."""
        if not self.path.exists():
            return False
        try:
            r = subprocess.run(["git", "ls-files", "--error-unmatch", str(self.path)],
                               capture_output=True, text=True, cwd=self.path.parent, timeout=15)
            return r.returncode == 0
        except Exception:
            return False

    # ACL entries that mean "someone other than this user can read it".
    BROAD_PRINCIPALS = (r"Everyone", r"BUILTIN\Users", r"Authenticated Users", r"BUILTIN\Administrators")

    def is_world_readable(self) -> bool:
        """True when somebody other than this user can read the file.

        On POSIX this is the group/other read bits. On Windows those bits are meaningless - the
        mode always reports them - so the real ACL is read with `icacls`. Getting this wrong
        turned the doctor check into a permanent failure on Windows, which is how it was found.
        """
        if not self.path.exists():
            return False
        if os.name != "nt":
            try:
                return bool(self.path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH))
            except OSError:
                return False
        try:
            r = subprocess.run(["icacls", str(self.path)], capture_output=True, text=True, timeout=20)
        except Exception:
            return False                      # cannot tell; do not cry wolf
        if r.returncode != 0:
            return False
        return any(pr in r.stdout for pr in self.BROAD_PRINCIPALS)

    def gitignore_covers_env(self, root: Path | None = None) -> bool:
        gi = (root or self.path.parent) / ".gitignore"
        if not gi.exists():
            return False
        return any(line.strip() in (".env", ".env*", "*.env", ".env.*")
                   for line in gi.read_text(encoding="utf-8").splitlines())
