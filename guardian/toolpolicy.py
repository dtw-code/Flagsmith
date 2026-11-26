"""Tool classification (B1). Writes need annotation AND an explicit allow-list (slice finding #11).

A tool with a missing annotation is treated as write. A tool not on an allow-list is refused
even if its annotation says it is read-only-safe.
"""
from __future__ import annotations

# Read tools the slice uses (all verified in fixtures/real/tools_list.json).
READ_ALLOWLIST = frozenset({
    "list_organizations", "list_projects_in_organization", "list_project_environments",
    "list_experiments", "get_experiment", "get_experiment_results", "get_experiment_exposures",
    "get_feature_flag", "list_project_features", "list_feature_segments",
    "get_feature_code_references", "get_feature_evaluation_data",
    "get_environment_feature_versions", "get_environment_feature_version_states",
    "list_feature_multivariate_options", "get_project",
})

# Write tools that a proposal may ever call. Which of these is actually used for
# "serve one variation to everyone" is decided by spike S6 (UNVERIFIED until then).
WRITE_ALLOWLIST = frozenset({
    "update_environment_feature_state",            # v1 sequence
    "create_environment_feature_version",          # v2 sequence
    "update_environment_feature_version_state",
    "publish_environment_feature_version",
})

# Used only by the B6 seed script for guardian_demo_* flags.
SEED_WRITE_ALLOWLIST = frozenset({"create_feature", "create_feature_multivariate_option", "create_metric", "create_experiment"})


def is_read_only(tool: dict) -> bool:
    ann = tool.get("annotations")
    if not isinstance(ann, dict) or "read_only_hint" not in ann:
        return False  # missing annotation => write
    return ann["read_only_hint"] is True


def classify(tools: list[dict]) -> dict[str, str]:
    """name -> READ | WRITE (by annotation only)."""
    return {t["name"]: ("READ" if is_read_only(t) else "WRITE") for t in tools}


def may_call(name: str, tool: dict | None, *, write_ok: set[str] | frozenset[str] = WRITE_ALLOWLIST) -> tuple[bool, str]:
    if tool is None:
        return False, "unknown_tool"
    if is_read_only(tool):
        return (name in READ_ALLOWLIST, "ok" if name in READ_ALLOWLIST else "read_not_allowlisted")
    return (name in write_ok, "write_allowlisted" if name in write_ok else "write_not_allowlisted")


def may_read(name: str, tool: dict | None) -> tuple[bool, str]:
    """Reads need BOTH the read-only annotation and a place on the read allow-list. A write tool is never a read."""
    if tool is None:
        return False, "unknown_tool"
    if not is_read_only(tool):
        return False, "not_read_only"
    return (name in READ_ALLOWLIST, "ok" if name in READ_ALLOWLIST else "read_not_allowlisted")
