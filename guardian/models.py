"""The evidence snapshot: our types, normalised, with no Flagsmith field names in sight.

Built from Mini-Graph 1's `state.py` (`cc80666`) and widened to carry everything `stats.py` needs
to reach a verdict, so that `mapping.py` can be the only module that knows raw payload keys
(acceptance test X2).

Not to be confused with `shapes.py`, which describes the *shape of their payloads* for drift
checks (`D-I1-09`). This file is our side of the boundary.

Every field is optional and defaults to None: when Flagsmith does not report something, it is
recorded as absent with a note, never fabricated (plan rule 1).
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ExperimentSummary(BaseModel):
    experiment_id: int
    name: str | None = None
    status: str | None = None
    feature_id: int | None = None
    feature_name: str | None = None
    environment_id: int | None = None
    environment_name: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    raw: dict = Field(default_factory=dict)


class ArmResult(BaseModel):
    variation: str | None = None
    is_control: bool | None = None
    exposures: int | None = None
    n: int | None = None                  # identities with the metric evaluated
    total: float | None = None            # the metric's summed value ("sum")
    sum_squares: float | None = None
    metric_value: float | None = None     # total / n (a rate for 'occurrence'), derived
    # RAW relative change vs control: positive means the metric is HIGHER, not that the variant is
    # better. On a decrease metric this is the opposite convention to `win_probability` below (I4).
    lift: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    win_probability: float | None = None  # 'chance_to_win'; reported in the metric's GOOD direction (S3, I4)
    raw: dict = Field(default_factory=dict)

    @property
    def has_inference(self) -> bool:
        return self.lift is not None or self.win_probability is not None


class MetricResult(BaseModel):
    metric_id: str | int | None = None
    metric_name: str | None = None
    aggregation: str | None = None
    expected_direction: str | None = None
    is_primary: bool | None = None        # not in the payload (UNVERIFIED); set from policy
    collecting_data: bool | None = None   # not in the payload (UNVERIFIED)
    matched_in_details: bool = True       # False when results name a metric the details do not
    arms: list[ArmResult] = Field(default_factory=list)
    raw: dict = Field(default_factory=dict)

    def arm(self, variation: str) -> ArmResult | None:
        return next((a for a in self.arms if a.variation == variation), None)

    @property
    def control(self) -> ArmResult | None:
        return next((a for a in self.arms if a.is_control), None)

    @property
    def treatments(self) -> list[ArmResult]:
        return [a for a in self.arms if not a.is_control]


class ExperimentSnapshot(BaseModel):
    """One experiment as our code sees it: the normalised reading of three raw payloads."""

    experiment: ExperimentSummary
    fetched_at: str
    results_as_of: str | None = None
    results_computed: bool = False
    last_error_at: str | None = None
    srm_p_value: float | None = None
    srm_warning: bool | None = None       # no boolean flag exists in the payload (UNVERIFIED)
    excluded_identities: int | None = None
    total_identities: int | None = None
    metrics: list[MetricResult] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def metric(self, metric_id: str | int) -> MetricResult | None:
        return next((m for m in self.metrics if m.metric_id == metric_id), None)

    @property
    def status(self) -> str:
        return str(self.experiment.status or "").lower()

    @property
    def experiment_id(self) -> int:
        return self.experiment.experiment_id


class RunError(BaseModel):
    """A failure that must not stop the other experiments (plan I3: errors are never fatal)."""

    where: str
    message: str
    code: str | None = None
    experiment_id: int | None = None
