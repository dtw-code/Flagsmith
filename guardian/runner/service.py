"""`guardian run`: the lock, the preflight, the worker and the web server in one process."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from . import preflight as pf_mod
from .lock import AlreadyRunning, InstanceLock
from .loop import Runner

LOCAL = ("127.0.0.1", "localhost", "::1")


def auth_config(host: str, port: int, base_url: str | None):
    """The GitHub login config as the secret store and `guardian.yaml` describe it.

    Reads only; it decides nothing. `AuthConfig.problems()` is what says whether login can work,
    and it names missing secrets by NAME, never by value.
    """
    from ..setup.config import load as load_config
    from ..setup.store import SecretStore
    from ..web import auth as authmod
    root = Path(__file__).resolve().parent.parent.parent
    store = SecretStore(path=root / ".env")
    base = (base_url or f"http://{host}:{port}").rstrip("/")
    return authmod.AuthConfig(client_id=store.get("GITHUB_OAUTH_CLIENT_ID") or "", client_secret=store.get("GITHUB_OAUTH_CLIENT_SECRET") or "",
                              session_secret=store.get("GUARDIAN_SESSION_SECRET") or "",
                              repo=os.environ.get("GITHUB_REPO") or load_config(root=root).github.repo or "", base_url=base)


def build_auth(host: str, port: int, base_url: str | None):
    """GitHub login. Raises AuthError naming what is missing (names only)."""
    from ..web import auth as authmod
    cfg = auth_config(host, port, base_url)
    return authmod.Auth(cfg, authmod.RealGithubApi(cfg.client_id, cfg.client_secret, cfg.base_url + "/auth/callback"))


def resolve_auth(host: str, port: int, base_url: str | None, auth_mode: str | None):
    """Decide whether the UI has a login, and say why in one line.

    `guardian run` is meant to be the only command an operator types, so login follows what is
    configured rather than a flag they must remember: if the three GitHub OAuth values are there and
    the repository is known, login is ON. This is safe to do silently in the one direction only -
    turning login on never widens what anyone can reach, and who may log in is still decided against
    the repository's owners and admins.

    `--auth github` demands it and fails loudly if it cannot work, because someone who asked for a
    login must never be handed an open UI. `--no-auth` is the way back to the local-operator UI.
    """
    from ..web import auth as authmod
    if auth_mode == "none":
        return None, "off by --no-auth (localhost only; answers are recorded as local-operator)"
    if auth_mode not in (None, "github"):
        raise authmod.AuthError(f"--auth must be github, got {auth_mode!r}")
    cfg = auth_config(host, port, base_url)
    problems = cfg.problems()
    if auth_mode == "github" and problems:
        raise authmod.AuthError("GitHub login was asked for but cannot work: " + "; ".join(problems))
    if problems:
        why = problems[0] if len(problems) == 1 else f"{problems[0]} (+{len(problems) - 1} more)"
        return None, f"off ({why}; answers are recorded as local-operator)"
    auth = authmod.Auth(cfg, authmod.RealGithubApi(cfg.client_id, cfg.client_secret, cfg.base_url + "/auth/callback"))
    return auth, f"GitHub: only owners/admins of {cfg.repo}" + ("" if auth_mode == "github" else "  (configured, so on by default)")


def serve_app(app, *, host: str, port: int):
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, name="guardian-web", daemon=True)
    thread.start()
    for _ in range(200):
        if getattr(server, "started", False):
            break
        if not thread.is_alive():
            raise SystemExit(f"could not bind {host}:{port} (is another process using it?)")
        time.sleep(0.05)
    return server, thread


def print_preflight(pf) -> None:
    print(f"mode    {pf.mode.upper()}" + ("   <-- approvals WRITE to the real service" if pf.live else "   (nothing can be written)"))
    print(f"source  {pf.source}   target: {pf.target}")
    print(f"kill switch: {'ON' if pf.kill_switch else 'off'}")
    for c in pf.checks:
        print(f"  [{'ok' if c.ok else 'FAIL'}] {c.name}: {c.detail}")


def run_service(*, host: str = "127.0.0.1", port: int = 8765, poll_interval: float | None = None,
                auth_mode: str | None = None, base_url: str | None = None, auth=None) -> int:
    from .. import app as appmod
    from ..store import db
    from ..web.ui import Ui, build_ui

    from ..web import auth as authmod
    try:                                                              # fail closed, before anything listens or runs
        why = "supplied by the caller"
        if auth is None:
            auth, why = resolve_auth(host, port, base_url, auth_mode)
        authmod.check_bind(host, auth is not None)
    except authmod.AuthError as e:
        print(f"not starting: {e}")
        return 2
    pf = pf_mod.run()
    print_preflight(pf)
    print("login   " + why)
    print("notices " + _notices_line())
    lock = InstanceLock(os.environ.get("GUARDIAN_LOCK_PATH", ".guardian/runner.lock"))
    try:
        lock.acquire()
    except AlreadyRunning as e:
        print(e)
        return 2
    stop, wake = threading.Event(), threading.Event()
    server = worker = None
    try:
        path = appmod.db_path()
        db.open_db(path).close()                                       # the schema exists before anything reads it
        kill = _kill_file(pf)
        ui = Ui(path, kill_switch=kill, wake=wake, preflight=pf, mode=pf.mode, auth=auth)
        server, _ = serve_app(build_ui(ui), host=host, port=port)
        print(f"web UI  http://{host}:{port}/   (localhost only)")
        if pf.ok:
            runner = Runner(lambda ch: appmod.build_runtime(channel=ch), db_path=path,
                            checkpoint_path=os.environ.get("CHECKPOINT_DB_PATH", ".guardian/checkpoints.db"), poll_interval=poll_interval)
            worker = threading.Thread(target=runner.run, args=(stop, wake), name="guardian-runner", daemon=True)
            worker.start()
            print("runner  started. Ctrl-C to stop. It never approves anything: it stops at every gate and waits for you.")
        else:
            print("runner  NOT started: fix the failed checks above (the UI shows them too).")
        while True:
            lock.heartbeat()
            time.sleep(2.0)
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        stop.set()
        wake.set()
        if worker:
            worker.join(timeout=10)
        if server:
            server.should_exit = True
        lock.release()
    return 0


def _notices_line() -> str:
    """One line on the Slack notifier, built the same way the runner builds it. Never raises."""
    try:
        from .. import app as appmod
        from ..gateway.redact import Redactor
        from ..setup.broker import Broker
        from ..setup.config import load as load_config
        from ..setup.store import SecretStore
        root = Path(__file__).resolve().parent.parent.parent
        if not (root / "guardian.yaml").exists():
            # A fresh clone has no config at all, and "slack.enabled is false in guardian.yaml"
            # names a file that is not there - which reads as a setting to go and change.
            return "off: no guardian.yaml yet, so run `guardian setup`"
        broker = Broker(store=SecretStore(path=root / ".env"), redactor=Redactor(), interactive=False)
        n = appmod.build_notices(load_config(root=root), broker)
        return f"{n.state}: {n.reason}"
    except Exception as e:                                             # noqa: BLE001
        return f"unknown ({type(e).__name__})"


def _kill_file(pf) -> Path:
    from ..policy import load
    return Path(load(Path(__file__).resolve().parent.parent.parent / "policy.yaml").kill_switch_file)
