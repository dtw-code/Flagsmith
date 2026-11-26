"""Approval tokens (Phase 2 section 8): HMAC-SHA256 signed claims bound to the plan hash and evidence hash.

Token = base64url(json claims) + "." + base64url(hmac). Only the node that handles a validated human decision
mints one (check_decision, B5); the gateway verifies before every write. Tokens are never stored: the database
keeps only their sha256 (db.record_approval).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

MIN_SECRET_LEN = 16
GATES = ("A1", "A2", "A3", "A4")


class ApprovalError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Claims:
    proposal_id: str
    gate: str
    plan_hash: str
    evidence_hash: str
    actor: str
    scope: tuple[int, ...]
    issued_at: str
    expires_at: str
    nonce: str
    kind: str = "human"          # "policy" for the optional auto-rollback token


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def plan_hash(plan: list[dict]) -> str:
    """Hash of the exact plan shown to the person (I5: what is approved is what is executed)."""
    return hashlib.sha256(canonical(plan).encode("utf-8")).hexdigest()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())


def _check_secret(secret: str | None) -> str:
    if not secret or len(secret) < MIN_SECRET_LEN:
        raise ApprovalError("bad_secret", f"APPROVAL_HMAC_SECRET must be set and at least {MIN_SECRET_LEN} characters")
    return secret


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def mint(secret: str, *, proposal_id: str, gate: str, plan_hash: str, evidence_hash: str, actor: str,
         scope: list[int] | tuple[int, ...], ttl_minutes: float, now: datetime | None = None, nonce: str | None = None,
         kind: str = "human") -> str:
    _check_secret(secret)
    if gate not in GATES:
        raise ApprovalError("bad_gate", gate)
    if not scope:
        raise ApprovalError("empty_scope", "a token must name at least one step")
    now = now or datetime.now(timezone.utc)
    claims = {"proposal_id": proposal_id, "gate": gate, "plan_hash": plan_hash, "evidence_hash": evidence_hash,
              "actor": actor, "scope": sorted(int(s) for s in scope), "issued_at": _ts(now),
              "expires_at": _ts(now + timedelta(minutes=ttl_minutes)), "nonce": nonce or secrets.token_hex(16), "kind": kind}
    body = _b64(canonical(claims).encode("utf-8"))
    return f"{body}.{_sign(secret, body)}"


def verify(secret: str, token: str | None, *, proposal_id: str, gate: str, plan_hash: str, step_no: int,
           evidence_hash: str | None = None, now: datetime | None = None) -> Claims:
    """Every check from section 8 except nonce use (see consume)."""
    _check_secret(secret)
    if not token or not isinstance(token, str):
        raise ApprovalError("no_token", "a write needs an approval token")
    try:
        body, sig = token.split(".")
        claims = json.loads(_unb64(body))
    except Exception as e:  # noqa: BLE001
        raise ApprovalError("bad_format", "token is not well formed") from e
    if not hmac.compare_digest(sig, _sign(secret, body)):
        raise ApprovalError("bad_signature", "signature does not match")
    try:
        c = Claims(claims["proposal_id"], claims["gate"], claims["plan_hash"], claims["evidence_hash"], claims["actor"],
                   tuple(claims["scope"]), claims["issued_at"], claims["expires_at"], claims["nonce"], claims.get("kind", "human"))
    except KeyError as e:
        raise ApprovalError("bad_format", f"missing claim {e}") from e
    now = now or datetime.now(timezone.utc)
    if now >= datetime.fromisoformat(c.expires_at):
        raise ApprovalError("expired", f"token expired at {c.expires_at}")
    if c.proposal_id != proposal_id:
        raise ApprovalError("wrong_proposal", "token belongs to another proposal")
    if c.gate != gate:
        raise ApprovalError("wrong_gate", f"token is for gate {c.gate}, not {gate}")
    if c.plan_hash != plan_hash:
        raise ApprovalError("plan_hash_mismatch", "the plan changed after it was approved")
    if evidence_hash is not None and c.evidence_hash != evidence_hash:
        raise ApprovalError("evidence_hash_mismatch", "the evidence changed after it was approved")
    if step_no not in c.scope:
        raise ApprovalError("step_out_of_scope", f"step {step_no} is not in the approved scope {list(c.scope)}")
    return c


def consume(conn, claims: Claims, step_no: int, *, used_at: str) -> None:
    """Record that this nonce was used for this step. A second use is refused (replayed approval)."""
    import sqlite3
    try:
        conn.execute("INSERT INTO token_uses(nonce,step_no,proposal_id,used_at) VALUES (?,?,?,?)",
                     (claims.nonce, step_no, claims.proposal_id, used_at))
    except sqlite3.IntegrityError as e:
        raise ApprovalError("nonce_reused", f"this approval was already used for step {step_no}") from e
