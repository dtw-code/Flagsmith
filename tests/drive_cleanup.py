"""Subprocess driver for cleanup crash tests. Env: DRIVE_DIR, DRIVE_PID, DRIVE_DECISIONS; GUARDIAN_CRASH_AT=<node>:<before|after>."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from guardian.channels.scripted import ScriptedChannel          # noqa: E402
from guardian.review import run_cleanup                         # noqa: E402
from tests.live_helpers import make_cleanup                     # noqa: E402

tmp = Path(os.environ["DRIVE_DIR"])
rt, _, _, _, _ = make_cleanup(tmp, store_path=tmp / "store.json")
rt.channel = ScriptedChannel(json.loads(os.environ["DRIVE_DECISIONS"]))
res = run_cleanup(rt, os.environ["DRIVE_PID"], checkpoint_path=tmp / "cp.db")
print(json.dumps({"outcome": res.get("outcome"), "reason": res.get("reason")}))
