"""Management API routes verified in B1 against the instance's own OpenAPI document
(https://api.flagsmith.com/api/v1/swagger.json, recorded in fixtures/real/openapi_swagger.json).
Auth: `Authorization: Api-Key <key>` (verified). Paths are data, never built from guesses.
MCP has NO tool for these (verified against the 54 recorded tools)."""
from __future__ import annotations

BASE_PATH = "/api/v1"

ROUTES = {
    # name: (method, path template, verified_live)
    "experiment_start":    ("POST",   "/environments/{environment_api_key}/experiments/{experiment_id}/start/", True),
    "experiment_pause":    ("POST",   "/environments/{environment_api_key}/experiments/{experiment_id}/pause/", False),
    # ends the experiment AND decides what the feature serves: rollout_decision in {control, variant, disable};
    # rollout_variant = multivariate OPTION id (verified). Removes the experiment's segment override.
    "experiment_complete": ("POST",   "/environments/{environment_api_key}/experiments/{experiment_id}/complete/", True),
    # contain: body needs ALL of enabled, feature_state_value, multivariate_feature_state_values (400 otherwise)
    "experiment_rollout":  ("PATCH",  "/environments/{environment_api_key}/experiments/{experiment_id}/rollout/", True),
    "feature_delete":      ("DELETE", "/projects/{project_pk}/features/{id}/", True),
    # Recompute the experiment's results/exposures from the warehouse. Answered 202 live (I8). These change nothing
    # that is served, so they are NOT in the gateway's WRITE_REGISTRY and can never be a plan step; `guardian refresh`
    # calls them directly (`D-I8-09`).
    "results_refresh":     ("POST",   "/environments/{environment_api_key}/experiments/{experiment_id}/results/refresh/", True),
    "exposures_refresh":   ("POST",   "/environments/{environment_api_key}/experiments/{experiment_id}/exposures/refresh/", True),
}

# Only these may ever be called by the gateway's management adapter.
ALLOWED = frozenset(ROUTES)

def build(name: str, **params) -> tuple[str, str]:
    method, tmpl, _ = ROUTES[name]
    return method, BASE_PATH + tmpl.format(**params)
