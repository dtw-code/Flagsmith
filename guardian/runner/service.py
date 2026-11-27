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


def build_auth(host: str, port: int, base_url: str | None):
    """GitHub login config from the secret store and guardian.yaml. Raises AuthError naming what is missing (names only)."""
    from ..setup.config import load as load_config
    from ..setup.store import SecretStore
    from ..web import auth as authmod
    root = Path(__file__).resolve().parent.parent.parent
    store = SecretStore(path=root / ".env")
    base = (base_url or f"http://{host}:{port}").rstrip("/")
    cfg = authmod.AuthConfig(client_id=store.get("GITHUB_OAUTH_CLIENT_ID") or "", client_secret=store.get("GITHUB_OAUTH_CLIENT_SECRET") or "",
                             session_secret=store.get("GUARDIAN_SESSION_SECRET") or "",
                             repo=os.environ.get("GITHUB_REPO") or load_config(root=root).github.repo or "", base_url=base)
    return authmod.Auth(cfg, authmod.RealGithubApi(cfg.client_id, cfg.client_secret, base + "/auth/callback"))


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
        authmod.check_bind(host, auth_mode == "github")
        if auth_mode not in (None, "github"):
            raise authmod.AuthError(f"--auth must be github, got {auth_mode!r}")
        if auth_mode == "github" and auth is None:
            auth = build_auth(host, port, base_url)
    except authmod.AuthError as e:
        print(f"not starting: {e}")
        return 2
    pf = pf_mod.run()
    print_preflight(pf)
    print("login   " + (f"GitHub: only owners/admins of {auth.cfg.repo}" if auth else "off (localhost only; answers are recorded as local-operator)"))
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


def _kill_file(pf) -> Path:
    from ..policy import load
    return Path(load(Path(__file__).resolve().parent.parent.parent / "policy.yaml").kill_switch_file)
