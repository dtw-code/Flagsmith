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


def serve_app(app, *, host: str, port: int):
    import uvicorn
    if host not in LOCAL:
        raise SystemExit("the UI binds localhost only (GitHub login is not built yet, so a public bind is refused)")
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


def run_service(*, host: str = "127.0.0.1", port: int = 8765, poll_interval: float | None = None) -> int:
    from .. import app as appmod
    from ..store import db
    from ..web.ui import Ui, build_ui

    pf = pf_mod.run()
    print_preflight(pf)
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
        ui = Ui(path, kill_switch=kill, wake=wake, preflight=pf, mode=pf.mode)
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
