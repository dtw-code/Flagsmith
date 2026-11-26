"""Key-set / type shape comparison, used by `guardian doctor --fixtures` and the contract tests.

A fake payload must have the same keys as the real recorded one. Nulls match any leaf type (a field that is
null in one payload and a string in another is the same field); empty containers match any container.
"""
from __future__ import annotations

from typing import Any

DYNAMIC = {"variants", "inference", "new_identities", "converted_identities"}   # keys are arm names
EMPTY = "<empty>"


def shape(x: Any, key: str | None = None) -> Any:
    if isinstance(x, dict):
        if key in DYNAMIC:
            return {"*": shape(next(iter(x.values())))} if x else EMPTY
        return {k: shape(v, k) for k, v in sorted(x.items())} if x else EMPTY
    if isinstance(x, list):
        return [shape(x[0])] if x else EMPTY
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, (int, float)):
        return "num"
    return type(x).__name__


def diff(a: Any, b: Any, path: str = "") -> list[str]:
    """Differences between shapes a (fake) and b (real). Empty list means compatible."""
    if a == EMPTY or b == EMPTY or a == "null" or b == "null":
        return []
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}/{k}: missing in fake")
            elif k not in b:
                out.append(f"{path}/{k}: not in real payload")
            else:
                out += diff(a[k], b[k], f"{path}/{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        return diff(a[0], b[0], path + "[]")
    return [] if a == b else [f"{path}: type {a!r} vs real {b!r}"]
