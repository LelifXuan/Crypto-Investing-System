"""Resolve catalog citations from explicit existing receipts, without fake hashes."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_strategy_instrument import StrategyInstrumentProjection


class StrategyInstrumentLookup(ResearchModel):
    series: ResearchSeries
    source_attempt_ids: tuple[str, ...] = Field(max_length=2)
    as_of: datetime
    maximum_age_seconds: int = Field(ge=1, le=86400, strict=True)
    research_validity_seconds: int = Field(ge=1, le=2592000, strict=True)

    @field_validator("source_attempt_ids")
    @classmethod
    def bounded_identities(cls, values):
        import re

        if len(set(values)) != len(values) or any(
            re.fullmatch(r"research-attempt:[0-9a-f]{32}", value) is None for value in values
        ):
            raise ValueError("strategy_catalog_attempt_ids_invalid")
        return values

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class StrategyInstrumentDiscovery(ResearchModel):
    version: Literal["strategy-catalog-discovery-v1"] = "strategy-catalog-discovery-v1"
    lookup: StrategyInstrumentLookup
    status: Literal["available", "unavailable"]
    projection: StrategyInstrumentProjection | None = None
    error_code: str | None = Field(default=None, max_length=120)
    candidate_errors: tuple[str, ...] = Field(default=(), max_length=2)
    execution_authority: Literal["none"] = "none"

    @model_validator(mode="after")
    def binding(self):
        if self.status == "available":
            if self.error_code or self.projection is None or self.projection.status != "available":
                raise ValueError("strategy_catalog_discovery_incomplete")
            if self.projection.request.source_attempt_id not in self.lookup.source_attempt_ids:
                raise ValueError("strategy_catalog_discovery_attempt_mismatch")
            actual = self.projection.request
            if (
                actual.series != self.lookup.series
                or actual.as_of != self.lookup.as_of
                or actual.maximum_age_seconds != self.lookup.maximum_age_seconds
                or actual.research_validity_seconds != self.lookup.research_validity_seconds
            ):
                raise ValueError("strategy_catalog_discovery_scope_mismatch")
        elif not self.error_code or self.projection is not None:
            raise ValueError("strategy_catalog_discovery_missing_reason")
        return self
