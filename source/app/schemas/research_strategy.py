"""Append-only research strategy contracts; no actual order/fill authority."""

import hashlib
import json
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_opportunity import ResearchOpportunityProposal, ResearchOpportunityTerms
from app.schemas.research_strategy_aggregate import (
    StrategyAggregateCost,
    StrategyAggregateSimulation,
)
from app.schemas.research_strategy_contract import (
    StrategyCostScenario,
    StrategyLevels,
    StrategyParameters,
    StrategyRiskBudget,
    StrategySizing,
)
from app.schemas.research_strategy_instrument import (
    StrategyInstrumentProjection,
    StrategyInstrumentRequest,
)
from app.schemas.research_strategy_liquid import LiquidStrategySimulation
from app.schemas.research_strategy_simulation import StrategySimulation
from app.schemas.research_strategy_sources import (
    StrategyPriceFilters,
    StrategyPriceQualification,
    StrategySourceSelection,
)

REVISION_PATTERN = r"^research-strategy-revision:[0-9a-f]{64}$"
STRATEGY_PATTERN = r"^research-strategy:[0-9a-f]{64}$"


def strategy_payload_hash(value):
    body = value.model_dump(mode="json") if isinstance(value, ResearchModel) else value
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def strategy_identity(tenant_id, request_id):
    return hashlib.sha256(f"{tenant_id}:{request_id}".encode()).hexdigest()


def strategy_request_hash(request, strategy_id):
    return strategy_payload_hash(
        dict(strategy_id=strategy_id, request=request.model_dump(mode="json"))
    )


def meaningful_text(value):
    if not value.strip():
        raise ValueError("strategy_meaningful_text_required")
    return value


class ResearchStrategyTerms(ResearchModel):
    version: Literal["research-strategy-terms-v1"] = "research-strategy-terms-v1"
    sources: StrategySourceSelection
    instrument: StrategyInstrumentRequest
    filters: StrategyPriceFilters
    parameters: StrategyParameters
    direction: Literal["long", "short"]
    costs: StrategyCostScenario | StrategyAggregateCost | None
    risk_budget: StrategyRiskBudget | None
    thesis: str = Field(min_length=1, max_length=2000)

    _text = field_validator("thesis")(meaningful_text)

    @model_validator(mode="after")
    def common_scope(self):
        if (
            self.sources.series != self.instrument.series
            or self.sources.as_of != self.instrument.as_of
        ):
            raise ValueError("strategy_price_and_instrument_scope_or_cutoff_mismatch")
        return self


class ResearchStrategyProposal(ResearchModel):
    version: Literal["research-strategy-proposal-v1"] = "research-strategy-proposal-v1"
    terms: ResearchStrategyTerms
    generated_at: datetime
    status: Literal["ready_for_market_scenario", "blocked", "source_unavailable"]
    system_availability: Literal["ready", "stale", "unavailable"]
    blockers: tuple[str, ...] = Field(max_length=40)
    price_qualification: StrategyPriceQualification
    instrument_projection: StrategyInstrumentProjection
    levels: StrategyLevels | None
    sizing: StrategySizing
    auxiliary_qualification: Literal["not_evaluated"] = "not_evaluated"
    execution_authority: Literal["none"] = "none"

    @field_validator("generated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def ready(self):
        if (
            self.price_qualification.selection != self.terms.sources
            or self.price_qualification.filters != self.terms.filters
            or self.instrument_projection.request != self.terms.instrument
        ):
            raise ValueError("strategy_proposal_input_binding_invalid")
        if self.status == "ready_for_market_scenario":
            if (
                self.blockers
                or self.levels is None
                or self.sizing.status != "sized"
                or self.price_qualification.status != "price_qualified"
                or self.instrument_projection.status != "available"
                or self.terms.costs is None
                or self.terms.risk_budget is None
                or self.system_availability != "ready"
            ):
                raise ValueError("strategy_ready_proposal_incomplete")
        elif not self.blockers or self.sizing.status == "sized":
            raise ValueError("strategy_blocked_proposal_requires_unknown_quantity")
        return self


class ResearchStrategyWrite(ResearchModel):
    operation: Literal["write"] = "write"
    request_id: UUID
    expected_revision_id: str | None = Field(default=None, pattern=REVISION_PATTERN)
    reason: str = Field(min_length=1, max_length=500)
    terms: ResearchStrategyTerms | ResearchOpportunityTerms

    _text = field_validator("reason")(meaningful_text)


class ResearchStrategyClose(ResearchModel):
    operation: Literal["close"] = "close"
    request_id: UUID
    expected_revision_id: str = Field(pattern=REVISION_PATTERN)
    reason: str = Field(min_length=1, max_length=500)

    _text = field_validator("reason")(meaningful_text)


class ResearchStrategyRevision(ResearchModel):
    schema_version: Literal["research-strategy-revision-v1"] = "research-strategy-revision-v1"
    strategy_id: str = Field(pattern=STRATEGY_PATTERN)
    revision_id: str = Field(pattern=REVISION_PATTERN)
    revision_number: int = Field(ge=1, strict=True)
    previous_revision_id: str | None = Field(default=None, pattern=REVISION_PATTERN)
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    status: Literal["active", "closed"]
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    proposal_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request: Annotated[
        ResearchStrategyWrite | ResearchStrategyClose, Field(discriminator="operation")
    ]
    proposal: Annotated[
        ResearchStrategyProposal | ResearchOpportunityProposal, Field(discriminator="version")
    ]

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clocks_and_revision(self):
        if (self.revision_number == 1) != (self.previous_revision_id is None):
            raise ValueError("strategy_revision_sequence_invalid")
        if self.request.expected_revision_id != self.previous_revision_id:
            raise ValueError("strategy_revision_parent_binding_invalid")
        identity = strategy_identity(self.tenant_id, self.request.request_id)
        if self.revision_id != "research-strategy-revision:" + identity:
            raise ValueError("strategy_revision_identity_invalid")
        if self.revision_number == 1 and self.strategy_id != "research-strategy:" + identity:
            raise ValueError("strategy_initial_identity_invalid")
        if self.status == "active":
            if not isinstance(self.request, ResearchStrategyWrite) or (
                self.request.terms != self.proposal.terms
                or self.proposal.generated_at != self.recorded_at
            ):
                raise ValueError("strategy_active_revision_binding_invalid")
        elif not isinstance(self.request, ResearchStrategyClose) or self.revision_number == 1:
            raise ValueError("strategy_close_revision_binding_invalid")
        if self.proposal.generated_at > self.recorded_at:
            raise ValueError("strategy_proposal_not_known_at_recording")
        target = None if self.revision_number == 1 else self.strategy_id
        if self.request_hash != strategy_request_hash(self.request, target):
            raise ValueError("strategy_revision_request_hash_invalid")
        if self.proposal_hash != strategy_payload_hash(self.proposal):
            raise ValueError("strategy_revision_proposal_hash_invalid")
        return self


class ResearchStrategyPage(ResearchModel):
    items: tuple[ResearchStrategyRevision, ...] = Field(max_length=20)
    next_cursor: str | None = Field(default=None, pattern=REVISION_PATTERN)
    as_of: datetime

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchStrategyReplayRequest(ResearchModel):
    evaluation_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    as_of: datetime

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchStrategyReplay(ResearchModel):
    revision_id: str = Field(pattern=REVISION_PATTERN)
    evaluation_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    entry_end_at: datetime | None
    simulation: Annotated[
        StrategySimulation | StrategyAggregateSimulation | LiquidStrategySimulation,
        Field(discriminator="version"),
    ]

    @field_validator("entry_end_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None
