"""Derived normalized results and original source bindings, never uploaded profits."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_experiment_common import Family
from app.schemas.research_experiment_opportunity import OPPORTUNITY_ID, REGISTRATION_ID
from app.schemas.research_opportunity_experiment import OpportunityExperimentOutcome
from app.schemas.research_strategy import meaningful_text, strategy_identity, strategy_payload_hash

EVALUATION_ID = r"^research-experiment-evaluation:[0-9a-f]{64}$"


class ExperimentEvaluationWrite(ResearchModel):
    request_id: UUID
    opportunity_id: str = Field(pattern=OPPORTUNITY_ID)
    evaluation_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    expected_evaluation_id: str | None = Field(default=None, pattern=EVALUATION_ID)
    reason: str = Field(min_length=1, max_length=500)

    _reason = field_validator("reason")(meaningful_text)


class ExperimentResultDiagnostic(ResearchModel):
    arm: Family
    revision_id: str = Field(pattern=r"^research-strategy-revision:[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=2000)


class ExperimentEvaluationRecord(ResearchModel):
    version: Literal["research-experiment-evaluation-v1"] = "research-experiment-evaluation-v1"
    evaluation_id: str = Field(pattern=EVALUATION_ID)
    previous_evaluation_id: str | None = Field(pattern=EVALUATION_ID)
    evaluation_number: int = Field(ge=1, strict=True)
    registration_id: str = Field(pattern=REGISTRATION_ID)
    opportunity_id: str = Field(pattern=OPPORTUNITY_ID)
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    evaluated_as_of: datetime
    evaluation_published_at: datetime
    request: ExperimentEvaluationWrite
    rows: tuple[OpportunityExperimentOutcome, ...] = Field(min_length=3, max_length=3)
    diagnostics: tuple[ExperimentResultDiagnostic, ...] = Field(min_length=3, max_length=3)
    execution_authority: Literal["none"] = "none"
    actual_pnl_evaluation: Literal["not_evaluated"] = "not_evaluated"

    @field_validator("recorded_at", "evaluated_as_of", "evaluation_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if (
            self.evaluation_id
            != "research-experiment-evaluation:"
            + strategy_identity(self.tenant_id, self.request.request_id)
            or self.opportunity_id != self.request.opportunity_id
            or self.previous_evaluation_id != self.request.expected_evaluation_id
            or (self.evaluation_number == 1) != (self.previous_evaluation_id is None)
            or self.request_hash != strategy_payload_hash(self.request)
            or not self.evaluation_published_at <= self.evaluated_as_of <= self.recorded_at
            or any(r.outcome_known_at != self.evaluated_as_of for r in self.rows)
        ):
            raise ValueError("experiment_evaluation_identity_or_clock_invalid")
        families = {"price_breakout", "compression_breakout", "left_trial"}
        if (
            {r.arm for r in self.rows} != families
            or {d.arm for d in self.diagnostics} != families
            or len({r.episode_id for r in self.rows}) != 1
            or len(
                {
                    (r.series.key, r.price_snapshot_id, r.decision_at, r.inputs_known_at)
                    for r in self.rows
                }
            )
            != 1
            or len({d.revision_id for d in self.diagnostics}) != 3
        ):
            raise ValueError("experiment_evaluation_three_paired_arms_required")
        expected = strategy_payload_hash(
            dict(
                rows=[r.model_dump(mode="json") for r in self.rows],
                diagnostics=[d.model_dump(mode="json") for d in self.diagnostics],
            )
        )
        if self.result_hash != expected:
            raise ValueError("experiment_evaluation_result_hash_invalid")
        return self


class ExperimentEvaluationPage(ResearchModel):
    items: tuple[ExperimentEvaluationRecord, ...] = Field(max_length=50)
    as_of: datetime
    total_evaluations: int = Field(ge=0, strict=True)
    snapshot_evaluation_id: str | None = Field(pattern=EVALUATION_ID)
    next_cursor: str | None = Field(pattern=EVALUATION_ID)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
