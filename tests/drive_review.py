"""Subprocess driver for crash tests: one review run in its own process.

Env: DRIVE_DIR, DRIVE_PID, DRIVE_DECISIONS; optional DRIVE_LIVE=1 (live mode over a fake flag store persisted in
DRIVE_DIR/store.json); GUARDIAN_CRASH_AT=<node>:<before|after> (the process dies without cleanup, like kill -9);
DRIVE_CRASH_CALL=<tool>:<before|after> (dies around that backend call, after it took effect or before).
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from guardian.channels.scripted import ScriptedChannel          # noqa: E402
from guardian.review import run_review                          # noqa: E402
from tests.helpers import make_runtime                          # noqa: E402
from tests.live_helpers import make_live                        # noqa: E402

tmp = Path(os.environ["DRIVE_DIR"])
if os.environ.get("DRIVE_REPLAY"):
    from tests.helpers import make_replay_runtime            # noqa: E402
    rt, _, _ = make_replay_runtime(tmp)
elif os.environ.get("DRIVE_LIVE"):
    rt, _, _, store = make_live(tmp, store_path=tmp / "store.json")
    spec = os.environ.get("DRIVE_CRASH_CALL")
    if spec:
        tool, when = spec.split(":")
        inner = rt.gateway.backends["mgmt"]

        class Dies:
            calls = inner.calls

            def call(self, t, args):
                if t == tool:
                    if when == "after":
                        inner.call(t, args)
                    os._exit(137)
                return inner.call(t, args)
        rt.gateway.backends["mgmt"] = Dies()
else:
    rt, _, _, _, _ = make_runtime(tmp)
rt.channel = ScriptedChannel(json.loads(os.environ["DRIVE_DECISIONS"]))
res = run_review(rt, os.environ["DRIVE_PID"], checkpoint_path=tmp / "cp.db")
print(json.dumps({"outcome": res.get("outcome"), "reason": res.get("reason")}))
