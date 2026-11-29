"""The two cleanup limits adapt to the code instead of being tuned per repository (plan I9, `D-I9-13`).

A fixed "within N lines of a reference" and a fixed changed-line cap cannot fit both a 50-line module and a
650-line one: the numbers that refuse nothing in the small file refuse correct work in the large one. The locality
band is derived from the span the flag occupies in each file, and `max_changed_lines: auto` grows with how many
places read the flag.
"""
from __future__ import annotations

import dataclasses

import pytest

from guardian.cleanup import (AUTO_LINES_CEILING, AUTO_LINES_FLOOR, CleanupError, Config, apply_edits,
                              changed_line_budget, locality_band, validate)


def cfg(**kw) -> Config:
    return dataclasses.replace(Config(sdk_calls=["get_flag"]), **kw)


# --------------------------------------------------------------------------- the locality band
def test_the_band_is_the_flags_own_span_plus_a_margin():
    assert locality_band([45, 175, 361, 585], 15) == (30, 600)
    assert locality_band([12, 18], 15) == (-3, 33)
    assert locality_band([100], 0) == (100, 100)


def test_a_file_with_no_reference_has_an_empty_band():
    lo, hi = locality_band([], 15)
    assert lo > hi, "nothing can satisfy it"


def test_the_same_distance_is_local_in_a_woven_file_and_not_in_a_tight_one():
    """The point of deriving it: 60 lines from a reference is fine where the flag spans the file, and wrong where
    the flag appears in one spot."""
    woven = locality_band([45, 585], 15)
    tight = locality_band([45, 50], 15)
    edit_at = 230
    assert woven[0] <= edit_at <= woven[1]
    assert not (tight[0] <= edit_at <= tight[1])


def test_an_edit_outside_the_band_is_still_refused_with_a_readable_reason():
    old = {"a.py": "\n".join(["get_flag('f')"] + ["pad"] * 60 + ["target"]) + "\n"}
    new = dict(old)
    new["a.py"] = old["a.py"].replace("target", "changed")
    spans = {"a.py": [(62, 62)]}
    problems, _ = validate(old, new, spans, "f", cfg(window_lines=5))
    local = [p for p in problems if p.code == "out_of_locality"]
    assert local, [p.code for p in problems]
    assert "the span this flag occupies" in local[0].text

    # the same edit inside a band widened by the flag's own footprint is accepted
    old2 = {"a.py": old["a.py"].replace("pad", "pad", 1).replace("target", "get_flag('f')\ntarget")}
    new2 = {"a.py": old2["a.py"].replace("target", "changed")}
    ok, _ = validate(old2, new2, {"a.py": [(63, 63)]}, "f", cfg(window_lines=5))
    assert [p.code for p in ok if p.code == "out_of_locality"] == []


# --------------------------------------------------------------------------- the changed-line budget
def test_auto_grows_with_the_number_of_references_and_stops():
    c = cfg()
    assert c.max_changed_lines == "auto", "auto is the default so a new repo needs no tuning"
    assert changed_line_budget(c, 1) == AUTO_LINES_FLOOR
    assert changed_line_budget(c, 6) > changed_line_budget(c, 2) > AUTO_LINES_FLOOR
    assert changed_line_budget(c, 10_000) == AUTO_LINES_CEILING, "a cleanup may never rewrite the world"
    assert changed_line_budget(c, 0) == AUTO_LINES_FLOOR


def test_a_pinned_number_still_wins():
    assert changed_line_budget(cfg(max_changed_lines=40), 99) == 40


def test_too_large_still_fires_and_names_the_budget():
    body = "\n".join(["get_flag('f')"] + [f"line {i}" for i in range(200)]) + "\n"
    old = {"a.py": body}
    new = {"a.py": body.replace("line", "changed")}
    problems, _ = validate(old, new, {"a.py": [(1, 201)]}, "f", cfg(max_changed_lines=10))
    assert any(p.code == "too_large" and "10 changed lines" in p.text for p in problems)


def test_auto_says_so_in_the_refusal():
    body = "\n".join(["get_flag('f')"] + [f"line {i}" for i in range(400)]) + "\n"
    old = {"a.py": body}
    new = {"a.py": body.replace("line", "changed")}
    problems, _ = validate(old, new, {"a.py": [(1, 401)]}, "f", cfg())
    assert any(p.code == "too_large" and "auto, from 1 references" in p.text for p in problems)


# --------------------------------------------------------------------------- the loader
def test_the_loader_takes_auto_or_a_number_and_refuses_anything_else(tmp_path):
    (tmp_path / "cleanup.yaml").write_text("max_changed_lines: auto\n", encoding="utf-8")
    assert Config.load(tmp_path).max_changed_lines == "auto"
    (tmp_path / "cleanup.yaml").write_text("max_changed_lines: 250\n", encoding="utf-8")
    assert Config.load(tmp_path).max_changed_lines == 250
    (tmp_path / "cleanup.yaml").write_text("max_changed_lines: plenty\n", encoding="utf-8")
    with pytest.raises(CleanupError, match="whole number"):
        Config.load(tmp_path)


def test_a_repo_with_no_cleanup_yaml_gets_the_adaptive_defaults(tmp_path):
    c = Config.load(tmp_path)
    assert c.max_changed_lines == "auto" and c.window_lines == 15


def test_apply_edits_is_unchanged_by_any_of_this():
    files = {"a.py": "x = 1\n"}
    new, spans, probs = apply_edits(files, [{"path": "a.py", "old": "x = 1", "new": "x = 2"}])
    assert probs == [] and new["a.py"] == "x = 2\n" and spans["a.py"] == [(1, 1)]


# ------------------------------------------------------------------ keep_patterns guards CODE, not prose
from guardian.cleanup import code_only, keep_pattern_lines   # noqa: E402

PROSE_FILE = '''"""E1 pricing_layout.

The conversion event outlives the flag: `cleanup.yaml` protects every `track_event(` line.
"""


def test_one():
    assert 1 == 1
'''

CALL_FILE = '''def checkout(uid):
    # track_event( is mentioned here in a comment
    note = "see track_event( in the docs"
    if get_flag("pricing_layout"):
        note = "annual"
    track_event("purchase", uid)
    return note
'''


def test_a_docstring_that_merely_mentions_the_pattern_is_not_protected():
    """experiment_lab's tests/test_exp_pricing_layout.py said in its own docstring that cleanup.yaml
    protects every `track_event(` line. That sentence made the file undeletable and the pricing_layout
    cleanup failed three attempts running on keep_pattern_changed."""
    assert "track_event(" in PROSE_FILE
    assert keep_pattern_lines(PROSE_FILE, "track_event(", "tests/test_exp_pricing_layout.py") == []


def test_a_real_call_is_still_protected_and_a_comment_is_not():
    got = keep_pattern_lines(CALL_FILE, "track_event(", "shop.py")
    assert got == ['    track_event("purchase", uid)']            # the call only: not the comment, not the string


def test_removing_the_prose_is_allowed_but_removing_the_call_is_not():
    cfg_ = cfg(keep_patterns=["track_event("])
    old = {"a.py": PROSE_FILE}
    gone = {"a.py": ""}                                           # the whole file emptied, as a removal would
    probs, _ = validate(old, gone, {"a.py": [(1, len(PROSE_FILE.splitlines()))]}, "pricing_layout", cfg_)
    assert "keep_pattern_changed" not in {p.code for p in probs}

    old2 = {"shop.py": CALL_FILE}
    new2 = {"shop.py": CALL_FILE.replace('    track_event("purchase", uid)\n', "")}
    probs2, _ = validate(old2, new2, {"shop.py": [(6, 6)]}, "pricing_layout", cfg(keep_patterns=["track_event("]))
    assert "keep_pattern_changed" in {p.code for p in probs2}


def test_a_file_that_is_not_python_keeps_the_old_behaviour():
    js = "// track_event( in a comment\ntrackEvent('buy');\n"
    assert code_only(js, "app.js") == js
    assert len(keep_pattern_lines(js, "track_event(", "app.js")) == 1       # the comment still counts, as before


def test_python_that_will_not_tokenize_falls_back_to_counting_every_line():
    broken = 'def f(:\n    # track_event( here\n'
    assert code_only(broken, "b.py") == broken
    assert len(keep_pattern_lines(broken, "track_event(", "b.py")) == 1


def test_masking_preserves_every_line_and_column():
    masked = code_only(CALL_FILE, "shop.py")
    assert len(masked) == len(CALL_FILE)
    assert masked.splitlines()[0] == CALL_FILE.splitlines()[0]              # code untouched
    assert masked.splitlines()[1].strip() == ""                             # the comment is blank
