"""What a read-only soak must show (plan I6): no write, no duplicate, an intact audit chain.

Reads a run's records back from the database, so the answer comes from what the monitor really did,
not from what it printed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import doctor
from .gateway import toolpolicy
from .store import audit, db


# Calls that reach Flagsmith but change nothing that is served, so they do not make a soak a writing run.
NON_STATE_CHANGING = ("mgmt:results_refresh", "mgmt:exposures_refresh")


@dataclass
class SoakReport:
    cycles: int = 0
    reads: int = 0
    failed_reads: int = 0
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def render(self) -> str:
        head = f"soak: {self.cycles} cycle(s), {self.reads} read(s), {self.failed_reads} failed read(s)"
        lines = [head, *[f"  note: {n}" for n in self.notes]]
        lines += [f"  PROBLEM: {p}" for p in self.problems] or ["  no write, no duplicate, audit chain intact: PASS"]
        return "\n".join(lines)


def check(conn, run_id: str, *, tools: dict[str, dict] | None = None) -> SoakReport:
    tools = tools or {t["name"]: t for t in doctor.load_tools()}
    r = SoakReport()
    r.cycles = conn.execute("SELECT COUNT(*) FROM audit_events WHERE run_id=? AND event_type='CYCLE_DONE'", (run_id,)).fetchone()[0]

    # 1. nothing but reads reached the action log DURING THIS RUN, and nothing is marked as a real (non-dry) write.
    # Scoped by the run's start: the live database outlives one soak, and an earlier command's rows are not this
    # run's doing. `guardian refresh` is allowed by name because it recomputes analytics and changes nothing that
    # is served (`D-I8-09`); any other non-read tool is a real write and fails the soak.
    started = conn.execute("SELECT started_at FROM runs WHERE run_id=?", (run_id,)).fetchone()
    since = started["started_at"] if started else ""
    for row in conn.execute("SELECT tool, status, dry_run, error FROM action_log WHERE ts >= ?", (since,)):
        if row["tool"] in NON_STATE_CHANGING:
            r.notes.append(f"{row['tool']} was requested during the soak (recompute only, nothing served changed)")
            continue
        if toolpolicy.may_read(row["tool"], tools.get(row["tool"]))[0]:
            r.reads += 1
            if row["status"] == "FAILED":
                r.failed_reads += 1
                r.notes.append(f"{row['tool']} failed: {(row['error'] or '')[:100]}")
        else:
            r.problems.append(f"non-read tool in the action log: {row['tool']} ({row['status']})")

    # 2. at most one open proposal per experiment, and no evaluation repeated on identical evidence
    marks = ",".join("?" * len(db.OPEN_STATES))
    for row in conn.execute(f"SELECT experiment_id, COUNT(*) c FROM proposals WHERE status IN ({marks}) "
                            "GROUP BY experiment_id HAVING c > 1", db.OPEN_STATES):
        r.problems.append(f"experiment {row['experiment_id']} has {row['c']} open proposals")
    for row in conn.execute("SELECT experiment_id, evidence_id, policy_hash, COUNT(*) c FROM evaluations WHERE run_id=? "
                            "GROUP BY experiment_id, evidence_id, policy_hash HAVING c > 1", (run_id,)):
        r.problems.append(f"experiment {row['experiment_id']} evaluated {row['c']}x on the same evidence {row['evidence_id']}")

    v = audit.verify(conn)
    if not v.ok:
        r.problems.append(str(v))
    return r
