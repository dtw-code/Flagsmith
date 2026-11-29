"""Shared builders for gateway, approval and store tests."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataclasses import replace

from guardian import approvals, doctor
from guardian.adapters.fakes import RecordingBackend
from guardian.gateway import Gateway
from guardian.policy import load
from guardian.gateway.redact import Redactor
from guardian.sources import FixtureClock, FixtureResultsSource
from guardian.store import db

ROOT = Path(__file__).resolve().parent.parent
SECRET = "unit-test-hmac-secret-0123456789"
CANARY = "FLAGSMITH-API-KEY-CANARY-9f3a1c77d2"
# The fixture and replay worlds' own environments. They are NOT whichever Flagsmith project the
# operator is pointed at today: `policy.yaml` names a live environment, and a test that inherited it
# started failing the moment the live account changed - 150-odd of them at once. The gateway's
# allow-list is still exercised, by the tests that set `allowed_environments` themselves.
DEV_ID, PROD_ID = 119158, 119157
REPLAY_ENV_ID = 119158


class Crash(BaseException):
    """Simulates the process dying mid-call: not an Exception, so the gateway cannot record an outcome."""


def plan(env_id: int = DEV_ID) -> list[dict]:
    return [
        {"n": 1, "backend": "mgmt", "tool": "experiment_complete", "reversible": False,
         "args": {"environment_id": env_id, "experiment_id": 9001, "body": {"rollout_decision": "variant", "rollout_variant": 50010}}},
        {"n": 2, "backend": "mcp", "tool": "create_environment_feature_version", "reversible": True,
         "args": {"environment_pk": env_id, "feature_pk": 400001}},
        {"n": 3, "backend": "mcp", "tool": "publish_environment_feature_version", "reversible": True,
         "args": {"environment_pk": env_id, "feature_pk": 400001, "id": "${version_uuid}"}},
    ]


def make_gateway(tmp_path, *, mode="dry_run", secret=SECRET, backends=None, now=None, redactor=None, tools=None,
                 db_name="guardian.db", **kw):
    policy = replace(load(ROOT / "policy.yaml"), allowed_environments=(DEV_ID,))
    conn = db.open_db(tmp_path / db_name, synchronous="NORMAL")   # tests: process-crash safe, much faster than FULL
    source = FixtureResultsSource(clock=FixtureClock())
    be = backends if backends is not None else {"mcp": RecordingBackend(), "mgmt": RecordingBackend()}
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()} if tools is None else tools,
                 results_source=source, backends=be, mode=mode, hmac_secret=secret,
                 redactor=redactor or Redactor([CANARY, *source.env_keys]), kill_switch_path=tmp_path / ".guardian_stop",
                 now=now, **kw)
    return gw, conn, source, be


def token_for(plan_, *, proposal_id="prop_t1", gate="A1", scope=(1, 2, 3), evidence_hash="evh", actor="human:test",
              ttl=60, now=None, secret=SECRET, nonce=None):
    return approvals.mint(secret, proposal_id=proposal_id, gate=gate, plan_hash=approvals.plan_hash(plan_),
                          evidence_hash=evidence_hash, actor=actor, scope=list(scope), ttl_minutes=ttl, now=now, nonce=nonce)


def actions(conn, key=None):
    q = "SELECT * FROM action_log" + (" WHERE idempotency_key=?" if key else "") + " ORDER BY action_id"
    return [dict(r) for r in conn.execute(q, (key,) if key else ())]


def db_bytes(conn, path: Path) -> bytes:
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    out = b""
    for suffix in ("", "-wal"):
        p = Path(str(path) + suffix)
        if p.exists():
            out += p.read_bytes()
    return out


def make_runtime(tmp_path, *, policy=None, mode="dry_run", max_cycles=1, advance_clock=False, **kw):
    from guardian.channels.base import RecordingChannel
    from guardian.graphs.monitor import Runtime
    gw, conn, source, be = make_gateway(tmp_path, mode=mode)
    if policy is not None:
        gw.policy = policy
    chan = RecordingChannel()
    rt = Runtime(policy=gw.policy, conn=conn, gateway=gw, channel=chan, source=source, evidence_dir=tmp_path / "evidence",
                 sleep=lambda s: None, advance_clock=advance_clock, wait_between_cycles=False, max_cycles=max_cycles, **kw)
    return rt, chan, conn, source, be


REPLAY = ROOT / "fixtures" / "replay_661"


def make_replay_runtime(tmp_path, *, now=None, channel=None, mode="dry_run"):
    """The monitor/proposal runtime over `McpResultsSource` + the recorded live experiment 661 (I7).

    The same classes `guardian watch --replay` builds, minus the credential broker, so a test never touches a keyring.
    """
    from guardian import app
    from guardian.channels.base import RecordingChannel
    from guardian.gateway.mcp_client import FixtureTransport
    from guardian.graphs.monitor import Runtime
    from guardian.sources.mcp import McpResultsSource
    policy = replace(load(ROOT / "policy.yaml"), allowed_environments=(REPLAY_ENV_ID,))
    conn = db.open_db(tmp_path / "replay.db", synchronous="NORMAL")
    source = McpResultsSource(transport=FixtureTransport(REPLAY), project_id=55611, fixed_now=now or app._replay_now(str(REPLAY)))
    gw = Gateway(policy=policy, conn=conn, tools={t["name"]: t for t in doctor.load_tools()}, results_source=source, backends={},
                 mode=mode, hmac_secret=SECRET, redactor=Redactor([CANARY]), env_keys={}, kill_switch_path=tmp_path / ".guardian_stop",
                 sleep=lambda s: None)
    chan = channel or RecordingChannel()
    rt = Runtime(policy=policy, conn=conn, gateway=gw, channel=chan, source=source, evidence_dir=tmp_path / "evidence",
                 sleep=lambda s: None, wait_between_cycles=False, max_cycles=1)
    return rt, chan, conn
