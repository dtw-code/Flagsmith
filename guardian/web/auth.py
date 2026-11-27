"""GitHub login for the web UI (plan phase 5): only an owner or admin of the target repository gets in.

* Login is the standard OAuth web flow. The user's token is used for exactly two reads (who am I, am I an admin of the
  repo) and is then discarded: it is never stored, logged or put in the session.
* The session is a signed cookie (HMAC-SHA256 over login + expiry): no server state, expires on its own, and a cookie
  minted for another secret or another login does not verify.
* `GithubApi` is a seam. Tests (and nobody else) substitute a fake; the real one talks to github.com.
* Auth off is the default and is localhost only. `check_bind` refuses any other bind without auth.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
SESSION_COOKIE, STATE_COOKIE = "guardian_session", "guardian_oauth_state"
STATE_TTL = 600
AUTHORIZE, TOKEN, API = "https://github.com/login/oauth/authorize", "https://github.com/login/oauth/access_token", "https://api.github.com"


class AuthError(Exception):
    pass


class NotAuthorised(AuthError):
    """Logged in with GitHub, but not an owner or admin of the target repository."""


def check_bind(host: str, auth_enabled: bool) -> None:
    if host not in LOCAL_HOSTS and not auth_enabled:
        raise AuthError(f"refusing to bind {host}: the UI has no login on this bind. Configure GitHub login "
                        "(`guardian setup --only github-login`, or GITHUB_OAUTH_CLIENT_ID, "
                        "GITHUB_OAUTH_CLIENT_SECRET and GUARDIAN_SESSION_SECRET in .env) or bind 127.0.0.1")


@dataclass(frozen=True)
class AuthConfig:
    client_id: str
    client_secret: str
    session_secret: str
    repo: str                          # owner/name: who may log in is decided against this repository
    base_url: str                      # where the browser reaches this UI, e.g. http://127.0.0.1:8765
    ttl_minutes: int = 480
    scope: str = "repo"                # `repo` is needed to read permissions on a private repository; token is discarded

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    def problems(self) -> list[str]:
        out = [f"{n} is not set" for n, v in (("GITHUB_OAUTH_CLIENT_ID", self.client_id), ("GITHUB_OAUTH_CLIENT_SECRET", self.client_secret),
                                              ("GUARDIAN_SESSION_SECRET", self.session_secret)) if not v]
        if len(self.session_secret or "") < 32:
            out.append("GUARDIAN_SESSION_SECRET must be at least 32 characters")
        if "/" not in (self.repo or ""):
            out.append("the target repository (GITHUB_REPO or guardian.yaml github.repo) must be owner/name")
        return out


class GithubApi(Protocol):
    def exchange_code(self, code: str) -> str: ...
    def login_of(self, token: str) -> str: ...
    def is_admin(self, token: str, repo: str) -> bool: ...


class RealGithubApi:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str):
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri

    def exchange_code(self, code: str) -> str:
        import httpx
        r = httpx.post(TOKEN, data={"client_id": self.client_id, "client_secret": self.client_secret, "code": code,
                                    "redirect_uri": self.redirect_uri}, headers={"Accept": "application/json"}, timeout=15)
        tok = (r.json() or {}).get("access_token") if r.status_code == 200 else None
        if not tok:
            raise AuthError("GitHub did not accept the login code")
        return tok

    def _get(self, token: str, path: str):
        import httpx
        return httpx.get(API + path, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, timeout=15)

    def login_of(self, token: str) -> str:
        r = self._get(token, "/user")
        login = (r.json() or {}).get("login") if r.status_code == 200 else None
        if not login:
            raise AuthError("could not read the GitHub user")
        return str(login)

    def is_admin(self, token: str, repo: str) -> bool:
        """`permissions.admin` on the repository, as seen by THIS user's token: true for the owner and for admins."""
        r = self._get(token, f"/repos/{repo}")
        return r.status_code == 200 and bool(((r.json() or {}).get("permissions") or {}).get("admin"))


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Auth:
    def __init__(self, cfg: AuthConfig, api: GithubApi):
        bad = cfg.problems()
        if bad:
            raise AuthError("; ".join(bad))
        self.cfg, self.api = cfg, api

    # ------------------------------------------------------------------ signed values
    def _sign(self, payload: dict) -> str:
        body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        mac = hmac.new(self.cfg.session_secret.encode(), body.encode(), hashlib.sha256).digest()
        return body + "." + _b64(mac)

    def _verify(self, value: str | None) -> dict | None:
        if not value or "." not in value:
            return None
        body, _, mac = value.partition(".")
        want = _b64(hmac.new(self.cfg.session_secret.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, want):
            return None
        try:
            p = json.loads(_unb64(body))
        except ValueError:
            return None
        return p if isinstance(p, dict) and float(p.get("exp", 0)) > time.time() else None

    def make_session(self, login: str) -> str:
        return self._sign({"u": login, "exp": time.time() + self.cfg.ttl_minutes * 60, "r": self.cfg.repo})

    def user_of(self, cookie: str | None) -> str | None:
        p = self._verify(cookie)
        return p["u"] if p and p.get("r") == self.cfg.repo and p.get("u") else None

    # ------------------------------------------------------------------ the OAuth flow
    def start(self) -> tuple[str, str]:
        """(redirect url, state cookie value). The state ties the callback to the browser that started the flow."""
        nonce = secrets.token_urlsafe(24)
        q = urlencode({"client_id": self.cfg.client_id, "redirect_uri": self.cfg.base_url.rstrip("/") + "/auth/callback",
                       "scope": self.cfg.scope, "state": nonce, "allow_signup": "false"})
        return f"{AUTHORIZE}?{q}", self._sign({"n": nonce, "exp": time.time() + STATE_TTL})

    def finish(self, code: str | None, state: str | None, state_cookie: str | None) -> str:
        """Returns the login of an authorised admin, else raises. The user's token never leaves this function."""
        st = self._verify(state_cookie)
        if not code or not state or not st or not hmac.compare_digest(str(st.get("n")), state):
            raise AuthError("the login did not start here or has expired; try again")
        token = self.api.exchange_code(code)
        login = self.api.login_of(token)
        if not self.api.is_admin(token, self.cfg.repo):
            raise NotAuthorised(login)
        return login
