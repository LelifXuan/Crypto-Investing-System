"""Immutable prospective opportunity inventory, registered before entry is possible."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_opportunity_experiment import OpportunityExperimentEpisode
from app.schemas.research_strategy import meaningful_text, strategy_identity, strategy_payload_hash

OPPORTUNITY_ID = r"^research-experiment-opportunity:[0-9a-f]{64}$"
REGISTRATION_ID = r"^research-experiment:[0-9a-f]{64}$"


class ExperimentOpportunityWrite(ResearchModel):
    request_id: UUID
    registration_id: str = Field(pattern=REGISTRATION_ID)
    revision_ids: tuple[str, ...] = Field(min_length=3, max_length=3)
    reason: str = Field(min_length=1, max_length=500)

    _reason = field_validator("reason")(meaningful_text)

    @field_validator("revision_ids")
    @classmethod
    def identities(cls, values):
        if len(set(values)) != 3 or any(
            not re.fullmatch(r"research-strategy-revision:[0-9a-f]{64}", value) for value in values
        ):
            raise ValueError("experiment_opportunity_three_distinct_revisions_required")
        return values


def opportunity_source_key(registration_id, episode):
    # One root contributes once per parameter attempt. Changing a request UUID,
    # source cutoff text, or arm order cannot duplicate a favorable observation.
    return strategy_payload_hash(
        dict(
            registration_id=registration_id,
            series=episode.series.key,
            price_snapshot_id=episode.price_snapshot_id,
        )
    )


class ExperimentOpportunityRecord(ResearchModel):
    version: Literal["research-experiment-opportunity-v1"] = "research-experiment-opportunity-v1"
    opportunity_id: str = Field(pattern=OPPORTUNITY_ID)
    previous_opportunity_id: str | None = Field(pattern=OPPORTUNITY_ID)
    opportunity_number: int = Field(ge=1, strict=True)
    registration_id: str = Field(pattern=REGISTRATION_ID)
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    contracts_known_at: datetime
    activation_open_ms: int = Field(ge=0, strict=True)
    request: ExperimentOpportunityWrite
    episode: OpportunityExperimentEpisode
    coverage_scope: Literal["registered_opportunities_only"] = "registered_opportunities_only"
    market_universe_completeness: Literal["not_established"] = "not_established"

    @field_validator("recorded_at", "contracts_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if (
            self.opportunity_id
            != "research-experiment-opportunity:"
            + strategy_identity(self.tenant_id, self.request.request_id)
            or self.registration_id != self.request.registration_id
            or self.request_hash != strategy_payload_hash(self.request)
            or self.source_key != opportunity_source_key(self.registration_id, self.episode)
            or self.episode.decision_at != self.recorded_at
            or self.episode.inputs_known_at != self.recorded_at
            or not self.contracts_known_at <= self.recorded_at
            or not _epoch_ms(self.recorded_at) < self.activation_open_ms
            or (self.opportunity_number == 1) != (self.previous_opportunity_id is None)
        ):
            raise ValueError("experiment_opportunity_identity_or_clock_invalid")
        return self


class ExperimentOpportunityPage(ResearchModel):
    items: tuple[ExperimentOpportunityRecord, ...] = Field(max_length=50)
    as_of: datetime
    total_registered_opportunities: int = Field(ge=0, strict=True)
    snapshot_opportunity_id: str | None = Field(pattern=OPPORTUNITY_ID)
    next_cursor: str | None = Field(pattern=OPPORTUNITY_ID)
    market_universe_completeness: Literal["not_established"] = "not_established"

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
