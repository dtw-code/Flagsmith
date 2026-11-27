"""One process of `guardian run` in the fake world: tick the runner, answer open asks the way the UI would, report.

Env: DRIVE_DIR (the world), DRIVE_STOP (a proposal status to stop at), GUARDIAN_CRASH_AT (kill -9 equivalent at a graph node).
Answers go through AskStore.answer, the same code the web route calls.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian.runner.asks import AskRefused, AskStore  # noqa: E402
from guardian.runner.loop import Runner  # noqa: E402
from guardian.store import db  # noqa: E402
from tests.live_helpers import make_cleanup  # noqa: E402

tmp = Path(os.environ["DRIVE_DIR"])
rt, conn, _, _, _ = make_cleanup(tmp, store_path=tmp / "store.json")
runner = Runner(lambda ch: rt, db_path=str(tmp / "guardian.db"), checkpoint_path=tmp / "cp.db")
runner.rt = rt
runner.channel.bind(conn)
rt.channel = runner.channel
runner.asks = runner.channel.store
stop = os.environ.get("DRIVE_STOP", "CLEANUP_OFFERED")
answered = 0
for _ in range(12):
    runner.tick(300.0)
    for a in AskStore(conn).open_asks():
        req = json.loads(a["payload_json"])
        if req["experiment_id"] != 9001:
            continue                                         # only the proposal under test is answered
        form = {"decision": "approve", "typed_phrase": req.get("typed_phrase") or "", "ack": "1"}
        try:
            AskStore(conn).answer(a["id"], form, "local-operator")
            answered += 1
        except AskRefused:
            pass
    row = conn.execute("SELECT status FROM proposals WHERE experiment_id=9001").fetchone()
    if row and row["status"] == stop:
        break
print(json.dumps({"status": conn.execute("SELECT status FROM proposals WHERE experiment_id=9001").fetchone()["status"], "answered": answered}))
