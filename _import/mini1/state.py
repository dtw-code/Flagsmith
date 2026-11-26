from __future__ import annotations
from typing import TypedDict
from pydantic import BaseModel, Field


class ExperimentSummary(BaseModel):
    experiment_id: int
    name: str | None = None
    status: str | None = None
    feature_name: str | None = None
    environment_id: int | None = None
    environment_name: str | None = None
    raw: dict = Field(default_factory=dict)


class ArmResult(BaseModel):
    variation: str | None = None
    is_control: bool | None = None
    exposures: int | None = None
    metric_value: float | None = None   # sum / n (a rate for 'occurrence'), derived
    lift: float | None = None           # relative vs control, as reported
    ci_low: float | None = None
    ci_high: float | None = None
    win_probability: float | None = None  # 'chance_to_win' as reported
    raw: dict = Field(default_factory=dict)


class MetricResult(BaseModel):
    metric_id: str | int | None = None
    metric_name: str | None = None
    is_primary: bool | None = None
    expected_direction: str | None = None
    collecting_data: bool | None = None
    arms: list[ArmResult] = Field(default_factory=list)
    raw: dict = Field(default_factory=dict)


class ExperimentSnapshot(BaseModel):
    experiment: ExperimentSummary
    fetched_at: str
    results_as_of: str | None = None
    results_computed: bool = False
    srm_warning: bool | None = None
    excluded_identities: int | None = None
    metrics: list[MetricResult] = Field(default_factory=list)
    raw_details_ref: str | None = None
    raw_exposures_ref: str | None = None
    raw_results_ref: str | None = None
    notes: list[str] = Field(default_factory=list)


class RunError(BaseModel):
    where: str
    message: str
    experiment_id: int | None = None


class GraphState(TypedDict, total=False):
    run_id: str
    started_at: str
    project_id: int
    environment_id: int | None
    status_filter: str | None
    only_experiment_ids: list[int]
    offline: bool
    narrate: bool
    allowed_tools: list[str]
    environments: list[dict]            # {id, name} only; env API keys live in Runtime, not state
    experiments: list[ExperimentSummary]
    queue: list[int]
    current_id: int | None
    snapshots: dict[int, ExperimentSnapshot]
    errors: list[RunError]
    tools_ok: bool
    report_path: str | None
    out_path: str | None
