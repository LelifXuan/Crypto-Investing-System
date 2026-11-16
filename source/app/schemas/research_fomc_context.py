"""Bounded known FOMC decisions and independent same-market price brackets."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_fomc import FomcHistoryIssue, RegisteredFomcRelease
from app.schemas.research_macro_release_context import MacroPriceReaction


class FomcDecisionObservation(ResearchModel):
    decision: RegisteredFomcRelease
    reactions: tuple[MacroPriceReaction, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def periods(self):
        if [r.series.timeframe for r in self.reactions] != ["4h", "1d"] or any(
            r.event_time != self.decision.published_at for r in self.reactions
        ):
            raise ValueError("fomc_reaction_period_or_event_invalid")
        return self


class FomcMarketFrame(ResearchModel):
    as_of: datetime
    events: tuple[FomcDecisionObservation, ...] = Field(max_length=8)
    issues: tuple[FomcHistoryIssue, ...] = Field(max_length=64)
    source_errors: tuple[str, ...] = Field(max_length=2)
    scan_limited: bool
    history_scope: Literal["latest_8_known_decisions"] = "latest_8_known_decisions"

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known(self):
        if any(e.decision.recorded_at > self.as_of for e in self.events) or len(
            {e.decision.fact_id for e in self.events}
        ) != len(self.events):
            raise ValueError("fomc_frame_knowledge_or_identity_invalid")
        return self


class FomcMarketContext(ResearchModel):
    schema_version: Literal["research-fomc-market-context-v1"] = "research-fomc-market-context-v1"
    decision_verification_version: Literal["registered-fomc-document-v1"] = (
        "registered-fomc-document-v1"
    )
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    current: FomcMarketFrame
    previous: FomcMarketFrame | None = None
    attribution: Literal["independent_closed_price_observation_not_policy_causation"] = (
        "independent_closed_price_observation_not_policy_causation"
    )

    @model_validator(mode="after")
    def scopes(self):
        if self.previous and self.previous.as_of > self.current.as_of:
            raise ValueError("fomc_context_previous_clock_invalid")
        for frame in (self.current, self.previous):
            if frame and any(
                (r.series.asset, r.series.product) != (self.asset, self.product)
                for e in frame.events
                for r in e.reactions
            ):
                raise ValueError("fomc_context_market_invalid")
        return self
