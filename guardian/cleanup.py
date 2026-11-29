"""Flag cleanup library (Phase 2 section 11, python pack): find references, apply a model's search/replace edits, and
refuse anything that is not a local, safe, working removal. The model only proposes edits (rule 4); every check here
is plain code.

Edit format (what a coder returns): [{"path": "...", "old": "<exact text, once in the file>", "new": "<replacement>"}].
It is search/replace rather than whole-file output so a diff is exactly what was asked for and cannot wander.
"""
from __future__ import annotations

import ast
import difflib
import fnmatch
import hashlib
import json
import io
import os
import re
import shlex
import subprocess
import tokenize
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .flagscan import DEFAULT_EXCLUDES, key_forms
from .gateway.redact import PATTERNS, Redactor

TEXT_SUFFIXES = {".py", ".md", ".rst", ".txt", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".html", ".js", ".ts", ".dart"}
MAX_FILE_BYTES = 1_000_000
# `max_changed_lines: auto` (D-I9-13): a flag read in more places costs more lines to remove.
AUTO_LINES_FLOOR, AUTO_LINES_PER_REFERENCE, AUTO_LINES_CEILING = 120, 25, 1000
SECRETISH = re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[=:]\s*[\"'][^\"']{8,}[\"']")
CALL_RE = r"(?:{calls})\(\s*[\"']([^\"']+)[\"']"


class CleanupError(Exception):
    pass


@dataclass
class Config:
    sdk_calls: list[str] = field(default_factory=lambda: ["get_feature_value", "is_feature_enabled"])
    exclude: list[str] = field(default_factory=list)
    keep_patterns: list[str] = field(default_factory=list)
    window_lines: int = 15                  # margin either side of the span the flag occupies in a file
    max_changed_lines: "int | str" = "auto"  # "auto" scales with the number of references; an int pins it
    commands: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, repo: str | Path) -> "Config":
        p = Path(repo) / "cleanup.yaml"
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
        known = {f for f in cls.__dataclass_fields__}
        bad = set(raw) - known
        if bad:
            raise CleanupError(f"cleanup.yaml has unknown keys {sorted(bad)}")
        limit = raw.get("max_changed_lines", "auto")
        if not (isinstance(limit, int) and not isinstance(limit, bool)) and limit != "auto":
            raise CleanupError('max_changed_lines must be a whole number or "auto"')
        return cls(**raw)

    @property
    def excludes(self) -> list[str]:
        return [*DEFAULT_EXCLUDES, *self.exclude]


@dataclass
class Problem:
    code: str
    text: str
    path: str | None = None

    def to_dict(self) -> dict:
        return {"code": self.code, "text": self.text, "path": self.path}


# --------------------------------------------------------------------------------------------------- reading the repo
def _excluded(rel: str, patterns) -> bool:
    return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel, p.replace("**/", "")) or fnmatch.fnmatch(rel, p.replace("/**", "/*"))
               or rel.startswith(p.replace("/**", "/")) for p in patterns)


def read_tree(repo: str | Path, cfg: Config) -> dict[str, str]:
    """Every readable text file that cleanup may look at (excluded paths are not read at all)."""
    repo, out = Path(repo), {}
    for root, dirs, files in os.walk(repo):
        rel_root = os.path.relpath(root, repo).replace(os.sep, "/")
        dirs[:] = [d for d in dirs if not _excluded(f"{'' if rel_root == '.' else rel_root + '/'}{d}/x", cfg.excludes) and d != ".git"]
        for fn in files:
            p = Path(root, fn)
            rel = p.relative_to(repo).as_posix()
            if _excluded(rel, cfg.excludes) or p.suffix not in TEXT_SUFFIXES or p.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                out[rel] = p.read_bytes().decode("utf-8")           # bytes as they are: no newline translation
            except (UnicodeDecodeError, OSError):
                continue
    return out


def filter_tree(files: dict[str, str], cfg: Config) -> dict[str, str]:
    """The same filter as read_tree, for files that came from a git ref instead of the disk."""
    return {p: t for p, t in files.items()
            if not _excluded(p, cfg.excludes) and Path(p).suffix in TEXT_SUFFIXES and len(t) <= MAX_FILE_BYTES}


def _bound(f: str) -> str:
    chars = r"A-Za-z0-9_-" if "-" in f else r"A-Za-z0-9_"
    return rf"(?<![{chars}]){re.escape(f)}(?![{chars}])"


def _is_text_line(path: str, line: str) -> bool:
    s = line.strip()
    return Path(path).suffix in (".md", ".rst", ".txt") or s.startswith(("#", "//", "*", "<!--", '"""', "'''"))


def prose_lines(path: str, text: str) -> set[int]:
    """Line numbers that are prose - a comment or a docstring - rather than code, for one file.

    `_is_text_line` only looks at how a line STARTS, so the second and later lines of a docstring read as code. A
    flag named in the middle of a module docstring was therefore a blocking `residual_reference` that no cleanup
    could ever clear, since cleanup must not rewrite prose - the opposite of the intent, which is that mentions in
    comments and docs are reported and not failed (`D-I9-15`).

    For Python this is exact: docstrings are `Expr` statements holding a string constant, comments come from
    `tokenize`. A string used as a value (`get_flag("the_flag")`) stays code, which is the distinction that matters.
    Other suffixes keep the per-line heuristic.
    """
    if Path(path).suffix != ".py":
        return {i for i, line in enumerate(text.splitlines(), 1) if _is_text_line(path, line)}
    out: set[int] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {i for i, line in enumerate(text.splitlines(), 1) if _is_text_line(path, line)}
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):          # Lambda and IfExp hold a single expression here, not a block
            continue
        for child in body:
            if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant) and isinstance(child.value.value, str):
                out.update(range(child.lineno, (child.end_lineno or child.lineno) + 1))
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                out.update(range(tok.start[0], tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError):
        pass
    return out


def find_aliases(files: dict[str, str], key: str) -> list[str]:
    """Constants that hold the flag key (`NAME = "checkout_cta"`): uses of NAME are references too."""
    rx = re.compile(rf"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[\"']{re.escape(key)}[\"']\s*$", re.M)
    return sorted({m.group(1) for text in files.values() for m in rx.finditer(text)})


def find_references(files: dict[str, str], key: str) -> list[dict]:
    """[{path, line, form, kind}] kind: code | text (comment, docs). Aliases found automatically; different flags with a longer
    name (checkout_cta_v2) are NOT matches (identifier boundaries)."""
    forms = sorted(key_forms(key), key=len, reverse=True)
    rx_key = re.compile("|".join(_bound(f) for f in forms))
    aliases = find_aliases(files, key)
    rx_alias = re.compile("|".join(rf"(?<![A-Za-z0-9_]){a}(?![A-Za-z0-9_])" for a in aliases)) if aliases else None
    refs = []
    for path, text in sorted(files.items()):
        prose = prose_lines(path, text)
        for i, line in enumerate(text.splitlines(), 1):
            m = rx_key.search(line) or (rx_alias.search(line) if rx_alias else None)
            if m:
                refs.append({"path": path, "line": i, "form": m.group(0), "kind": "text" if i in prose else "code"})
    return refs


def other_flag_reads(text: str, key: str, cfg: Config) -> set[str]:
    """Literal flag keys read through the SDK in `text` that are not `key`."""
    rx = re.compile(CALL_RE.format(calls="|".join(map(re.escape, cfg.sdk_calls))))
    return {m.group(1) for m in rx.finditer(text)} - key_forms(key)


# --------------------------------------------------------------------------------------------------- edits
def locality_band(ref_lines: list[int], margin: int) -> tuple[int, int]:
    """The region of a file an edit may touch: the span the flag's own references occupy, plus `margin` either side.

    A fixed "within N lines of a reference" cannot fit both a 50-line module and a 650-line one: the number that
    refuses nothing in the small file refuses correct work in the large one (`D-I9-13`). Deriving the band from the
    flag's own footprint scales by itself - tight where the flag appears in one place, wider where it is genuinely
    woven through the file - and it needs no per-repo tuning. The other guards do not move: a file with no reference
    is still untouchable, other flags' reads, the keep patterns, residual references, the syntax check and the
    repo's own tests all still apply.
    """
    if not ref_lines:
        return (0, -1)                                   # no reference: nothing in this file is local
    return (min(ref_lines) - margin, max(ref_lines) + margin)


def code_only(text: str, path: str) -> str:
    """`text` with comments and string literals blanked out, character for character.

    Same length, same line count, same column positions - only the bytes inside comments and strings
    become spaces. Python files only; anything else is returned untouched, which leaves the previous
    behaviour exactly in place for them.
    """
    if not text or not path.endswith(".py"):
        return text
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except Exception:                       # noqa: BLE001 - tokenize raises TokenError, IndentationError, SyntaxError, ValueError
        return text                         # cannot tell code from prose here: assume all of it is code, as before
    hide = {tokenize.COMMENT, tokenize.STRING}
    for name in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END"):        # 3.12+ splits f-strings into their own tokens
        kind = getattr(tokenize, name, None)
        if kind is not None:
            hide.add(kind)
    rows = text.splitlines(keepends=True)
    for tok in toks:
        if tok.type not in hide:
            continue
        (first, start_col), (last, end_col) = tok.start, tok.end
        for r in range(first, last + 1):
            if not 1 <= r <= len(rows):
                continue
            row, nl = rows[r - 1], ""
            if row.endswith("\n"):
                row, nl = row[:-1], "\n"
            a = start_col if r == first else 0
            b = end_col if r == last else len(row)
            a, b = max(0, min(a, len(row))), max(0, min(b, len(row)))
            rows[r - 1] = (row[:a] + " " * (b - a) + row[b:] if b > a else row) + nl
    return "".join(rows)


def keep_pattern_lines(text: str, pattern: str, path: str) -> list[str]:
    """The lines where `pattern` appears in CODE, as they are actually written, sorted.

    Why `code_only` and not a plain substring: `keep_patterns` exists to stop a cleanup touching a
    conversion call, and it compared every line of the file that CONTAINED the pattern - prose
    included. A docstring that merely talks about the pattern was therefore as protected as a call,
    which made the file holding it impossible to remove. `experiment_lab`'s
    `tests/test_exp_pricing_layout.py` said, in its own docstring, that `cleanup.yaml` protects every
    `track_event(` line; that sentence alone made the file undeletable and the pricing_layout cleanup
    failed three attempts running on `keep_pattern_changed`. The call itself is still protected: the
    name and its opening bracket are code, and nothing about them is masked.
    """
    masked = code_only(text, path).splitlines()
    return sorted(line for i, line in enumerate(text.splitlines()) if i < len(masked) and pattern in masked[i])


def changed_line_budget(cfg: "Config", references: int) -> int:
    """How large the diff may be. `max_changed_lines: auto` scales with how many places the flag is read.

    Removing a flag used in one place is a few lines; removing one read in a dozen places legitimately costs more.
    A fixed cap means either refusing honest work or waving through a rewrite, so `auto` grows with the reference
    count and stops at a hard ceiling (`D-I9-13`).
    """
    if isinstance(cfg.max_changed_lines, int):
        return cfg.max_changed_lines
    grown = AUTO_LINES_FLOOR + AUTO_LINES_PER_REFERENCE * max(0, references - 1)
    return min(grown, AUTO_LINES_CEILING)


def match_text(text: str, old: str, new: str) -> tuple[str, str, int]:
    """Find `old` in `text`, tolerating a line-ending mismatch, and return (what matched, replacement, count).

    A model answers with `\\n` while a file checked out on Windows holds `\\r\\n` (git's `core.autocrlf`), so an
    otherwise perfect edit matched zero times and the whole cleanup was refused - on every model, whatever its
    quality (`D-I9-12`). Only the MATCHING is made ending-insensitive: the replacement is rewritten to the file's own
    endings, so the file never gains mixed ones.
    """
    if not old:
        return old, new, 0
    if text.count(old) == 1:
        return old, new, 1
    flat = old.replace("\r\n", "\n")
    crlf = flat.replace("\n", "\r\n")
    for candidate in (crlf, flat):
        if candidate != old and text.count(candidate) == 1:
            replacement = new.replace("\r\n", "\n")
            if "\r\n" in candidate:
                replacement = replacement.replace("\n", "\r\n")
            return candidate, replacement, 1
    return old, new, text.count(old)


def apply_edits(files: dict[str, str], edits: list[dict]) -> tuple[dict[str, str], dict[str, list[tuple[int, int]]], list[Problem]]:
    """Apply search/replace edits to a copy of `files`. Returns (new files, original line spans per path, problems)."""
    problems: list[Problem] = []
    by_path: dict[str, list[dict]] = {}
    for e in edits:
        if not isinstance(e, dict) or not {"path", "old", "new"} <= set(e) or not isinstance(e["old"], str) or not isinstance(e["new"], str):
            problems.append(Problem("bad_edit", "an edit needs path, old and new as text"))
            continue
        by_path.setdefault(e["path"], []).append(e)
    new, spans = dict(files), {}
    for path, es in by_path.items():
        if path not in files:
            problems.append(Problem("out_of_locality", f"{path} is not a file that cleanup may edit (excluded, unknown or outside the repo)", path))
            continue
        text, found = files[path], []
        for e in es:
            old, rep, n = match_text(text, e["old"], e["new"])
            if n != 1:
                problems.append(Problem("edit_not_applicable", f"the text to replace appears {n} times (needs exactly once)", path))
                continue
            found.append((text.index(old), text.index(old) + len(old), rep))
        found.sort()
        if any(a[1] > b[0] for a, b in zip(found, found[1:])):
            problems.append(Problem("overlapping_edits", "two edits overlap", path))
            continue
        out = text
        for s, t, rep in reversed(found):
            out = out[:s] + rep + out[t:]
        new[path] = out
        spans[path] = [(text.count("\n", 0, s) + 1, text.count("\n", 0, t - 1 if t > s else t) + 1) for s, t, _ in found]
    return new, spans, problems


def changed_lines(old: dict[str, str], new: dict[str, str]) -> int:
    n = 0
    for p in new:
        if new[p] != old.get(p):
            d = difflib.unified_diff(old.get(p, "").splitlines(), new[p].splitlines(), lineterm="", n=0)
            n += sum(1 for x in d if x[:1] in "+-" and x[:3] not in ("+++", "---"))
    return n


def unified_diff(old: dict[str, str], new: dict[str, str]) -> str:
    out = []
    for p in sorted(new):
        if new[p] != old.get(p):
            out += list(difflib.unified_diff(old.get(p, "").splitlines(), new[p].splitlines(), f"a/{p}", f"b/{p}", lineterm=""))
    return "\n".join(out) + "\n"


def diff_hash(diff_text: str) -> str:
    return hashlib.sha256(diff_text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------------------- validation (all plain code)
def validate(old: dict[str, str], new: dict[str, str], spans: dict[str, list[tuple[int, int]]], key: str, cfg: Config,
             redactor: Redactor | None = None) -> tuple[list[Problem], list[dict]]:
    """Returns (blocking problems, residual non-code references). Empty problems means the diff is acceptable."""
    problems: list[Problem] = []
    refs_before = find_references(old, key)
    ref_lines: dict[str, list[int]] = {}
    for r in refs_before:
        ref_lines.setdefault(r["path"], []).append(r["line"])
    changed = [p for p in new if new[p] != old.get(p)]
    if not changed:
        problems.append(Problem("no_change", "the edits change nothing"))
    for p in changed:
        # (1) locality: only files with a reference, only near one
        if p not in ref_lines:
            problems.append(Problem("out_of_locality", f"{p} has no reference to the flag, so it must not be edited", p))
            continue
        lo, hi = locality_band(ref_lines[p], cfg.window_lines)
        for a, b in spans.get(p, []):
            if not (lo <= a and b <= hi):
                problems.append(Problem("out_of_locality", f"the edit at lines {a}-{b} is outside lines {lo}-{hi}, "
                                        f"the span this flag occupies in the file plus {cfg.window_lines} lines", p))
        # (2) never another flag
        removed = _removed_text(old[p], new[p])
        others = other_flag_reads(removed, key, cfg)
        if others:
            problems.append(Problem("touches_other_flag", f"the edit removes or changes reads of other flags: {sorted(others)}", p))
        # (3) conversion and other keep patterns unchanged
        for pat in cfg.keep_patterns:
            if keep_pattern_lines(old[p], pat, p) != keep_pattern_lines(new[p], pat, p):
                problems.append(Problem("keep_pattern_changed", f"lines of code containing {pat!r} must not change", p))
        # (4) no secrets in what was added
        added = _added_text(old[p], new[p])
        if SECRETISH.search(added) or any(rx.search(added) for rx in PATTERNS) or (redactor and redactor.contains_secret(added)):
            problems.append(Problem("secret_in_diff", "the added text looks like a secret or credential", p))
        # (5) still parses
        if p.endswith(".py"):
            try:
                ast.parse(new[p])
            except SyntaxError as e:
                problems.append(Problem("syntax_error", f"{p} no longer parses: {e.msg} (line {e.lineno})", p))
    budget = changed_line_budget(cfg, len(refs_before))
    if changed_lines(old, new) > budget:
        problems.append(Problem("too_large", f"more than {budget} changed lines"
                                             f"{'' if isinstance(cfg.max_changed_lines, int) else f' (auto, from {len(refs_before)} references)'}"))
    # (6) nothing may still read the flag; mentions in comments and docs are reported, not failed or edited
    residual_code, residual_text = [], []
    for r in find_references(new, key):
        (residual_code if r["kind"] == "code" else residual_text).append(r)
    for r in residual_code:
        problems.append(Problem("residual_reference", f"code still refers to the flag at {r['path']}:{r['line']} ({r['form']})", r["path"]))
    return problems, residual_text


def _removed_text(old: str, new: str) -> str:
    sm = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False)
    lines = old.splitlines()
    return "\n".join(l for tag, i1, i2, *_ in sm.get_opcodes() if tag in ("delete", "replace") for l in lines[i1:i2])


def _added_text(old: str, new: str) -> str:
    sm = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False)
    lines = new.splitlines()
    return "\n".join(l for tag, _, _, j1, j2 in sm.get_opcodes() if tag in ("insert", "replace") for l in lines[j1:j2])


# --------------------------------------------------------------------------------------------------- verification (lint, build, tests)
def run_checks(worktree: str | Path, cfg: Config, redactor: Redactor | None = None, timeout: int = 300) -> dict:
    out = {}
    for name in ("lint", "build", "test"):
        cmd = cfg.commands.get(name)
        if not cmd:
            out[name] = {"skipped": True, "rc": 0}
            continue
        argv = [sys.executable if t == "{python}" else t for t in shlex.split(cmd)]          # no shell: quoting behaves the same everywhere
        p = subprocess.run(argv, cwd=str(worktree), capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "GUARDIAN_CLEANUP": "1"})
        text = (p.stdout + p.stderr)[-20000:]
        text = redactor.text(text) if redactor else text
        res = {"command": cmd, "rc": p.returncode, "output": text}
        if name == "test":
            res["failed"] = sorted(set(re.findall(r"^FAILED (\S+)", text, re.M)) | set(re.findall(r"^ERROR (\S+)", text, re.M)))
            # Counts are read from the runner's own summary, never from a model. `skipped` matters as much as
            # `passed`: a cleanup can turn passing tests into skips and nothing else would notice (`D-I12-05`).
            for key in ("passed", "skipped", "xfailed", "deselected"):
                m = re.search(rf"(\d+) {key}", text)
                res[key] = int(m.group(1)) if m else 0
            res["ran"] = res["passed"] + len(res["failed"]) + res["skipped"] + res["xfailed"]
        out[name] = res
    return out


def compare(baseline: dict, after: dict) -> list[Problem]:
    """'Green against baseline': nothing that passed before may fail now, and a green baseline must stay fully green."""
    bad: list[Problem] = []
    for name in ("lint", "build"):
        if after[name]["rc"] != 0 and baseline[name]["rc"] == 0:
            bad.append(Problem(f"{name}_failed", f"{name} passed before the cleanup and fails after it"))
    b, a = baseline["test"], after["test"]
    new_failures = sorted(set(a.get("failed", [])) - set(b.get("failed", [])))
    if new_failures:
        bad.append(Problem("tests_failed", f"tests that passed before now fail: {new_failures}"))
    if a["rc"] != 0 and not a.get("failed"):
        bad.append(Problem("tests_error", "the test run did not complete (collection or runner error)"))
    if b["rc"] == 0 and a["rc"] != 0 and not new_failures and a.get("failed") is not None and not bad:
        bad.append(Problem("tests_failed", "the tests were green before and are not now"))
    if a["rc"] == 0 and a.get("passed", 0) == 0 and b.get("passed", 0) > 0:
        bad.append(Problem("tests_vanished", "no tests ran after the cleanup"))
    return bad
