"""One `guardian run` per database. A lock file with a pid and a heartbeat; a dead owner's lock is taken over."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

STALE_AFTER = 30.0


class AlreadyRunning(Exception):
    pass


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)                       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259                       # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class InstanceLock:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.held = False

    def _read(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                cur = self._read()
                alive = bool(cur) and pid_alive(int(cur.get("pid", 0))) and time.time() - float(cur.get("heartbeat", 0)) < STALE_AFTER
                if alive:
                    raise AlreadyRunning(f"another `guardian run` (pid {cur['pid']}) holds {self.path}; "
                                         "stop it first, or remove the file if you are sure it is gone")
                try:
                    self.path.unlink()
                except OSError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps({"pid": os.getpid(), "started": time.time(), "heartbeat": time.time()}))
            self.held = True
            return
        raise AlreadyRunning(f"could not take {self.path}")

    def heartbeat(self) -> None:
        if self.held:
            try:
                self.path.write_text(json.dumps({"pid": os.getpid(), "started": 0, "heartbeat": time.time()}), encoding="utf-8")
            except OSError:
                pass

    def release(self) -> None:
        if self.held:
            cur = self._read()
            if cur and cur.get("pid") == os.getpid():
                try:
                    self.path.unlink()
                except OSError:
                    pass
            self.held = False
