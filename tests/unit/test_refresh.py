"""`guardian refresh`: the verified recompute routes, guarded (plan I8, `D-I8-09`)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from guardian.refresh import RefreshRefused, request_recompute
from guardian.store import db

ROOT = Path(__file__).resolve().parent.parent.parent
DEV_KEY, DEV_ID = "fs_test_FAKE_0000", 119158
BASE = "https://api.flagsmith.test"


class Http:
    def __init__(self, status=202):
        self.status, self.sent = status, []

    def __call__(self, method, url, *, headers, body=None, timeout=60.0):
        self.sent.append((method, url, body, headers))
        return self.status, ""


def _args(conn=None, **kw):
    return {"api_base": BASE, "api_key": "fs_master_FAKE_0000", "environment_key": DEV_KEY,
            "environment_id": DEV_ID, "experiment_ids": [661], "allowed_environments": (DEV_ID,),
            "conn": conn, **kw}


def test_it_asks_both_verified_routes_with_an_empty_body():
    http = Http()
    rep = request_recompute(**_args(http=http))
    assert rep.ok and [s for _, _, s in rep.asked] == [202, 202]
    urls = [u for _, u, _, _ in http.sent]
    assert urls == [f"{BASE}/api/v1/environments/{DEV_KEY}/experiments/661/results/refresh/",
                    f"{BASE}/api/v1/environments/{DEV_KEY}/experiments/661/exposures/refresh/"]
    assert all(m == "POST" for m, _, _, _ in http.sent)
    assert all(b == {} for _, _, b, _ in http.sent), "never a populated Experiment body: it could overwrite the experiment"
    assert all(h["Authorization"] == "Api-Key fs_master_FAKE_0000" for _, _, _, h in http.sent)


def test_production_and_unlisted_environments_are_refused_without_sending():
    http = Http()
    with pytest.raises(RefreshRefused, match="allowed_environments"):
        request_recompute(**_args(http=http, environment_id=119157, allowed_environments=(119157,)))
    with pytest.raises(RefreshRefused, match="allowed_environments"):
        request_recompute(**_args(http=http, environment_id=999))
    assert http.sent == []


def test_the_kill_switch_stops_it(tmp_path):
    http = Http()
    ks = tmp_path / ".guardian_stop"
    ks.write_text("stop")
    with pytest.raises(RefreshRefused):
        request_recompute(**_args(http=http, kill_switch=ks))
    assert http.sent == []


def test_a_bad_status_is_a_problem_not_a_crash(tmp_path):
    rep = request_recompute(**_args(http=Http(status=500)))
    assert not rep.ok and "answered 500" in rep.problems[0]


def test_it_is_audited_and_logged(tmp_path):
    conn = db.open_db(tmp_path / "x.db", synchronous="NORMAL")
    request_recompute(**_args(conn=conn, http=Http()))
    events = [dict(r) for r in conn.execute("SELECT * FROM audit_events WHERE event_type='RESULTS_REFRESH_REQUESTED'")]
    assert len(events) == 2 and json.loads(events[0]["payload_json"])["experiment_id"] == 661
    tools = [r["tool"] for r in conn.execute("SELECT tool FROM action_log")]
    assert tools == ["mgmt:results_refresh", "mgmt:exposures_refresh"]


def test_refresh_can_never_be_a_plan_step():
    """It needs no approval, so it must be impossible to smuggle into an approved plan."""
    from guardian.gateway.core import WRITE_REGISTRY
    assert ("mgmt", "results_refresh") not in WRITE_REGISTRY
    assert ("mgmt", "exposures_refresh") not in WRITE_REGISTRY


def test_the_live_write_backend_refuses_them_too():
    from guardian.adapters.live import MgmtBackend
    be = MgmtBackend(BASE, "k" * 8, allowed_envs=(DEV_ID,), http=Http())
    assert "no live caller" in be.call("results_refresh", {"environment_id": DEV_ID, "experiment_id": 661}).text


def test_a_cooldown_429_is_a_note_not_a_failure(tmp_path):
    """The real route is rate limited ~120 s per experiment and says how long is left. A 429 means a recompute is
    already under way, which is the caller's goal, so the command must not report failure (I8, first live 429)."""
    conn = db.open_db(tmp_path / "x.db", synchronous="NORMAL")

    class Cooldown(Http):
        def __call__(self, method, url, *, headers, body=None, timeout=60.0):
            super().__call__(method, url, headers=headers, body=body)
            return 429, '{"detail":"A refresh was requested recently. Try again later. Expected available in 102 seconds."}'

    rep = request_recompute(**_args(conn=conn, http=Cooldown()))
    assert rep.ok and not rep.problems
    assert "already requested recently" in rep.notes[0] and "102 seconds" in rep.notes[0]
    assert [r["status"] for r in conn.execute("SELECT status FROM action_log")] == ["SUCCEEDED", "SUCCEEDED"]
