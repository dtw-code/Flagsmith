"""Phase 5: GitHub login. A fake GithubApi stands in for github.com; everything else is the real code."""
import inspect
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from guardian.runner.asks import DbChannel, Waiting
from guardian.store import db
from guardian.web import auth as authmod
from guardian.web.ui import Ui, build_ui
from tests.unit.test_runner import EV, PH, request

BASE = "http://testserver"
SECRET = "s" * 40


class FakeApi:
    def __init__(self, login="octo", admin=True):
        self.login, self.admin, self.tokens_seen = login, admin, []

    def exchange_code(self, code):
        if code != "good":
            raise authmod.AuthError("GitHub did not accept the login code")
        return "user-token-never-stored"

    def login_of(self, token):
        self.tokens_seen.append(token)
        return self.login

    def is_admin(self, token, repo):
        return self.admin


def cfg(**over):
    d = dict(client_id="cid", client_secret="csec", session_secret=SECRET, repo="octo/app", base_url=BASE)
    d.update(over)
    return authmod.AuthConfig(**d)


@pytest.fixture
def world(tmp_path):
    path = str(tmp_path / "g.db")
    conn = db.open_db(path, synchronous="OFF")
    pid = db.create_proposal(conn, kind="ROLLBACK", experiment_id=1, environment_id=2, feature_id=3, feature_name="f", verdict="SEVERE_HARM",
                             priority="HIGH", plan_hash=PH, evidence_hash=EV)
    db.update_proposal_fields(conn, pid, to_state_json=json.dumps({"plan_hashes": {"control": PH}}))
    return path, conn, pid


def make(world, tmp_path, api=None):
    path, conn, pid = world
    a = authmod.Auth(cfg(), api or FakeApi())
    ui = Ui(path, kill_switch=str(tmp_path / ".stop"), auth=a)
    return ui, a, TestClient(build_ui(ui), follow_redirects=False)


def login(client, code="good"):
    r = client.get("/auth/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    return client.get(f"/auth/callback?code={code}&state={state}")


def test_a_public_bind_without_login_is_refused():
    with pytest.raises(authmod.AuthError, match="refusing to bind"):
        authmod.check_bind("0.0.0.0", False)
    authmod.check_bind("0.0.0.0", True)
    authmod.check_bind("127.0.0.1", False)


def test_config_problems_are_named_without_values():
    bad = authmod.AuthConfig("", "x", "short", "noslash", BASE).problems()
    text = " ".join(bad)
    assert "GITHUB_OAUTH_CLIENT_ID" in text and "32 characters" in text and "owner/name" in text and "short" not in text
    with pytest.raises(authmod.AuthError):
        authmod.Auth(authmod.AuthConfig("", "", "", "", BASE), FakeApi())


def test_session_cookie_is_signed_expiring_and_bound_to_the_repo():
    a = authmod.Auth(cfg(), FakeApi())
    c = a.make_session("octo")
    assert a.user_of(c) == "octo"
    body, _, mac = c.partition(".")
    assert a.user_of(body + "." + mac[:-2] + "AA") is None                        # tampered
    assert a.user_of(authmod.Auth(cfg(session_secret="t" * 40), FakeApi()).make_session("octo")) is None   # other secret
    assert a.user_of(authmod.Auth(cfg(repo="octo/other"), FakeApi()).make_session("octo")) is None         # other repo
    assert a.user_of(authmod.Auth(cfg(ttl_minutes=-1), FakeApi()).make_session("octo")) is None            # expired
    assert a.user_of(None) is None and a.user_of("garbage") is None


def test_unauthenticated_requests_get_the_login_page_and_nothing_else(world, tmp_path):
    ui, a, c = make(world, tmp_path)
    r = c.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/trace").status_code == 303 and c.get("/experiments").status_code == 303
    assert c.get("/api/version").status_code == 401
    assert c.post("/killswitch/on", data={"csrf_token": ui.csrf}).status_code == 401
    assert c.post("/asks/1/answer", data={"csrf_token": ui.csrf, "decision": "reject"}).status_code == 401
    page = c.get("/login").text
    assert "Sign in with GitHub" in page and "checkout" not in page
    assert not ui.kill_switch.exists()


def test_login_flow_for_an_admin_then_answer_is_recorded_under_their_login(world, tmp_path):
    path, conn, pid = world
    api = FakeApi(login="octo", admin=True)
    ui, a, c = make(world, tmp_path, api)
    ch = DbChannel(conn)
    with pytest.raises(Waiting):
        ch.ask(request(pid))
    start = c.get("/auth/start")
    q = parse_qs(urlparse(start.headers["location"]).query)
    assert start.headers["location"].startswith("https://github.com/login/oauth/authorize")
    assert q["client_id"] == ["cid"] and q["redirect_uri"] == [BASE + "/auth/callback"] and q["scope"] == ["repo"]
    assert "httponly" in start.headers["set-cookie"].lower()
    r = c.get(f"/auth/callback?code=good&state={q['state'][0]}")
    assert r.status_code == 303 and authmod.SESSION_COOKIE in r.headers["set-cookie"]
    assert "HttpOnly" in r.headers["set-cookie"] and "samesite=lax" in r.headers["set-cookie"].lower()
    assert "user-token-never-stored" not in r.headers["set-cookie"] and "user-token-never-stored" not in json.dumps(
        [dict(x) for x in conn.execute("SELECT * FROM audit_events")], default=str)
    page = c.get("/")
    assert page.status_code == 200 and "signed in as" in page.text and "octo" in page.text
    ask = conn.execute("SELECT id FROM pending_asks").fetchone()[0]
    ok = c.post(f"/asks/{ask}/answer", data={"csrf_token": ui.csrf, "decision": "approve", "typed_phrase": "END 1"})
    assert ok.status_code == 303
    row = conn.execute("SELECT answered_by, answer_json FROM pending_asks WHERE id=?", (ask,)).fetchone()
    assert row["answered_by"] == "octo" and json.loads(row["answer_json"])["actor"] == "human:octo"
    ev = conn.execute("SELECT actor FROM audit_events WHERE event_type IN ('ASK_ANSWERED','AUTH_LOGIN')").fetchall()
    assert [e["actor"] for e in ev] == ["human:octo", "human:octo"]
    assert c.post("/killswitch/on", data={"csrf_token": ui.csrf}).status_code == 303
    assert conn.execute("SELECT actor FROM audit_events WHERE event_type='KILL_SWITCH_ON'").fetchone()[0] == "human:octo"
    assert c.post("/logout", data={"csrf_token": ui.csrf}).status_code == 303
    assert c.get("/").status_code == 303                                           # the session cookie was cleared


def test_a_non_admin_is_told_not_authorised_and_gets_no_session(world, tmp_path):
    ui, a, c = make(world, tmp_path, FakeApi(login="intruder", admin=False))
    r = login(c)
    assert r.status_code == 403 and "Not authorised" in r.text and authmod.SESSION_COOKIE not in r.headers.get("set-cookie", "")
    assert c.get("/").status_code == 303
    assert ui.conn().execute("SELECT actor FROM audit_events WHERE event_type='AUTH_DENIED'").fetchone()[0] == "github:intruder"


def test_a_callback_with_the_wrong_state_or_code_is_refused(world, tmp_path):
    ui, a, c = make(world, tmp_path)
    c.get("/auth/start")
    assert c.get("/auth/callback?code=good&state=forged").status_code == 400
    assert TestClient(build_ui(ui), follow_redirects=False).get("/auth/callback?code=good&state=x").status_code == 400   # no state cookie
    start = c.get("/auth/start")
    st = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    assert c.get(f"/auth/callback?code=bad&state={st}").status_code == 400
    assert c.get("/").status_code == 303


def test_a_cross_origin_post_is_refused_even_when_logged_in(world, tmp_path):
    ui, a, c = make(world, tmp_path)
    assert login(c).status_code == 303
    r = c.post("/killswitch/on", data={"csrf_token": ui.csrf}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403 and not ui.kill_switch.exists()
    assert c.post("/killswitch/on", data={}).status_code == 403                    # logged in but no CSRF token


def test_every_post_route_goes_through_the_owner_check():
    ui = Ui(":memory:", auth=authmod.Auth(cfg(), FakeApi()))
    app = build_ui(ui)
    posts = [r for r in app.routes if "POST" in (r.methods or ())]
    assert {r.path for r in posts} >= {"/logout", "/killswitch/{state}", "/asks/{ask_id:int}/answer"}
    assert all("_guard(request)" in inspect.getsource(r.endpoint) for r in posts)
    src = inspect.getsource(build_ui)
    guard = src[src.index("async def _guard"):src.index("async def home")]
    assert "require_owner(request)" in guard and guard.index("require_owner(request)") < guard.index("await request.form()")


# --------------------------------------------------------------------------- L: login resolution
def _auth_env(monkeypatch, tmp_path, *, client_id="Iv1.FAKE", secret="shh_FAKE", session="s" * 40, repo="acme/app"):
    """Point `resolve_auth` at a throwaway .env and config, with nothing inherited from the machine."""
    from guardian.runner import service as svc
    cfg = type("C", (), {"github": type("G", (), {"repo": repo})()})()
    store = {"GITHUB_OAUTH_CLIENT_ID": client_id, "GITHUB_OAUTH_CLIENT_SECRET": secret,
             "GUARDIAN_SESSION_SECRET": session}

    def fake_config(host, port, base_url):
        from guardian.web import auth as a
        return a.AuthConfig(client_id=store.get("GITHUB_OAUTH_CLIENT_ID", ""),
                            client_secret=store.get("GITHUB_OAUTH_CLIENT_SECRET", ""),
                            session_secret=store.get("GUARDIAN_SESSION_SECRET", ""),
                            repo=cfg.github.repo, base_url=base_url or f"http://{host}:{port}")
    monkeypatch.setattr(svc, "auth_config", fake_config)
    return svc, store, cfg


def test_login_is_on_when_it_is_configured_with_no_flag(monkeypatch, tmp_path):
    """An operator who set up a login used to get a UI without one, because they had not also
    remembered `--auth github` (`D-L-04`)."""
    svc, _, _ = _auth_env(monkeypatch, tmp_path)
    auth, why = svc.resolve_auth("127.0.0.1", 8765, None, None)
    assert auth is not None
    assert "acme/app" in why and "on by default" in why


def test_login_turning_itself_on_only_ever_narrows_who_may_approve(monkeypatch, tmp_path):
    """The reason it is safe to do silently: the alternative is anyone who can reach the port."""
    svc, _, _ = _auth_env(monkeypatch, tmp_path)
    auth, _ = svc.resolve_auth("127.0.0.1", 8765, None, None)
    assert auth.cfg.repo == "acme/app"                       # owners and admins of this, nobody else


def test_a_half_configured_login_reports_the_missing_name_and_starts_without_it(monkeypatch, tmp_path):
    svc, store, _ = _auth_env(monkeypatch, tmp_path)
    store["GITHUB_OAUTH_CLIENT_SECRET"] = ""
    auth, why = svc.resolve_auth("127.0.0.1", 8765, None, None)
    assert auth is None
    assert "GITHUB_OAUTH_CLIENT_SECRET" in why               # the NAME, never a value
    assert "local-operator" in why


def test_a_login_that_was_asked_for_and_cannot_work_refuses_to_start(monkeypatch, tmp_path):
    """Someone who asked for a login must never be handed an open UI instead."""
    from guardian.web.auth import AuthError
    svc, store, _ = _auth_env(monkeypatch, tmp_path)
    store["GUARDIAN_SESSION_SECRET"] = "too-short"
    with pytest.raises(AuthError) as e:
        svc.resolve_auth("127.0.0.1", 8765, None, "github")
    assert "GUARDIAN_SESSION_SECRET" in str(e.value)


def test_no_auth_turns_it_off_even_when_everything_is_configured(monkeypatch, tmp_path):
    svc, _, _ = _auth_env(monkeypatch, tmp_path)
    auth, why = svc.resolve_auth("127.0.0.1", 8765, None, "none")
    assert auth is None and "--no-auth" in why


def test_an_unknown_auth_mode_is_refused(monkeypatch, tmp_path):
    from guardian.web.auth import AuthError
    svc, _, _ = _auth_env(monkeypatch, tmp_path)
    with pytest.raises(AuthError):
        svc.resolve_auth("127.0.0.1", 8765, None, "basic")


def test_a_public_bind_still_needs_a_login(monkeypatch, tmp_path):
    """Automatic login must not become a way to bind 0.0.0.0 by accident."""
    from guardian.web.auth import AuthError, check_bind
    svc, store, _ = _auth_env(monkeypatch, tmp_path)
    auth, _ = svc.resolve_auth("0.0.0.0", 8765, "http://example.test", None)
    check_bind("0.0.0.0", auth is not None)                  # configured: allowed
    store["GITHUB_OAUTH_CLIENT_ID"] = ""
    auth, _ = svc.resolve_auth("0.0.0.0", 8765, "http://example.test", None)
    with pytest.raises(AuthError):
        check_bind("0.0.0.0", auth is not None)
