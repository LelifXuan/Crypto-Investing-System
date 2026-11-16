"""Verified archived venue catalog plus an explicitly hypothetical validity window."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_strategy_contract import StrategyInstrument


class StrategyInstrumentRequest(ResearchModel):
    series: ResearchSeries
    source_attempt_id: str = Field(pattern=r"^research-attempt:[0-9a-f]{32}$")
    catalog_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    as_of: datetime
    maximum_age_seconds: int = Field(ge=1, le=86400, strict=True)
    research_validity_seconds: int = Field(ge=1, le=2592000, strict=True)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class StrategyInstrumentProjection(ResearchModel):
    version: Literal["strategy-instrument-projection-v1"] = "strategy-instrument-projection-v1"
    request: StrategyInstrumentRequest
    status: Literal["available", "unavailable"]
    error_code: str | None = Field(default=None, max_length=120)
    instrument: StrategyInstrument | None = None
    known_at: datetime | None = None
    catalog_received_at: datetime | None = None
    minimum_notional_basis: Literal["only_native_minSz_is_published_by_catalog"] = (
        "only_native_minSz_is_published_by_catalog"
    )
    execution_authority: Literal["none"] = "none"

    @field_validator("known_at", "catalog_received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def complete(self):
        if self.status == "available":
            if (
                self.error_code
                or self.instrument is None
                or self.known_at is None
                or self.catalog_received_at is None
            ):
                raise ValueError("strategy_instrument_projection_incomplete")
        elif not self.error_code or self.instrument is not None:
            raise ValueError("strategy_instrument_projection_reason_missing")
        return self
