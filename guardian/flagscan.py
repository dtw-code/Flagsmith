"""`guardian flags stale`: read-only report of flags that were rolled out (proposal reached VERIFIED or later) and are
still referenced in the target repo. Union of MCP code references and a local scan. It never edits anything.
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

from .gateway import Gateway, GatewayError

REACHED = ("VERIFIED", "CLEANUP_OFFERED", "CLEANUP_RUNNING", "CLEANUP_FAILED", "PR_PENDING_APPROVAL",
           "PR_RAISED", "PR_MERGED")   # a flag whose cleanup failed is still a stale flag (`D-I9-09`)
DEFAULT_EXCLUDES = ("**/.env*", "**/build/**", "**/node_modules/**", "**/*.lock", "**/.git/**", "**/.venv/**",
                    "**/__pycache__/**", "**/.guardian/**")
MAX_FILE_BYTES = 1_000_000


def key_forms(name: str) -> set[str]:
    """The flag key as written and in snake, kebab, camel and Pascal case (Phase 2 section 11.1)."""
    words = [w for w in re.split(r"[_\-\s]+|(?<=[a-z0-9])(?=[A-Z])", name) if w]
    low = [w.lower() for w in words]
    if not low:
        return {name}
    return {name, "_".join(low), "-".join(low), low[0] + "".join(w.title() for w in low[1:]), "".join(w.title() for w in low)}


def _excluded(rel: str, patterns) -> bool:
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel, p.replace("**/", "")) or fnmatch.fnmatch("/" + rel, p.replace("**/", "*/")):
            return True
    return False


def scan_repo(repo: str | Path, name: str, exclude=DEFAULT_EXCLUDES) -> list[dict]:
    repo = Path(repo)
    forms = sorted(key_forms(name), key=len, reverse=True)
    # identifier boundaries: a longer name such as checkout_cta_v2 is a different flag and must not match
    def bound(f: str) -> str:
        chars = r"A-Za-z0-9_-" if "-" in f else r"A-Za-z0-9_"
        return rf"(?<![{chars}]){re.escape(f)}(?![{chars}])"
    rx = re.compile("|".join(bound(f) for f in forms))
    hits = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs
                   if not _excluded(os.path.relpath(os.path.join(root, d), repo).replace(os.sep, "/") + "/x", exclude)]
        for fn in files:
            p = Path(root, fn)
            rel = p.relative_to(repo).as_posix()
            if _excluded(rel, exclude) or p.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                m = rx.search(line)
                if m:
                    hits.append({"path": rel, "line": i, "form": m.group(0)})
    return hits


def stale_flags(conn, gateway: Gateway, repo: str | Path | None, project_id: int) -> list[dict]:
    marks = ",".join("?" * len(REACHED))
    out = []
    for p in conn.execute(f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY created_at", REACHED):
        try:
            refs = gateway.read("get_feature_code_references",
                                {"feature_pk": p["feature_id"], "project_pk": project_id}).get("result", [])
        except GatewayError:
            refs = []
        if repo:                                                   # the repo's own cleanup.yaml says what is excluded
            from .cleanup import Config
            local = scan_repo(repo, p["feature_name"], Config.load(repo).excludes)
        else:
            local = []
        out.append({"proposal_id": p["proposal_id"], "feature": p["feature_name"], "status": p["status"],
                    "mcp_references": len(refs), "local_hits": local, "stale": bool(refs or local)})
    return out
