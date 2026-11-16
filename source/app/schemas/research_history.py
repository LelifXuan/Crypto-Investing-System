"""Bounded point-in-time evidence history; cursors carry scope and cutoff."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.research import EvidenceRecord, ResearchHistory, ResearchModel

HistoryAsset = Literal["BTC", "ETH", "HYPE", "OKB", "GLOBAL"]
HistoryFamily = Literal[
    "price", "etf", "leverage", "onchain", "staking", "supply", "macro", "orderbook"
]


class ResearchEvidenceCursor(ResearchModel):
    version: Literal["research-evidence-page-v1"] = "research-evidence-page-v1"
    asset: HistoryAsset
    family: HistoryFamily
    as_of: datetime
    after_id: str = Field(pattern=r"^research:[0-9a-f]{64}$")

    @field_validator("as_of")
    @classmethod
    def aware(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchEvidencePage(ResearchModel):
    schema_version: Literal["research-evidence-page-v1"] = "research-evidence-page-v1"
    asset: HistoryAsset
    family: HistoryFamily
    as_of: datetime
    records: tuple[EvidenceRecord, ...]
    next_cursor: str | None = None
    order: Literal["recorded_at_desc_fact_id_asc"] = "recorded_at_desc_fact_id_asc"
    decision_use: Literal["immutable_observations_not_execution_signals"] = (
        "immutable_observations_not_execution_signals"
    )

    @field_validator("as_of")
    @classmethod
    def aware(cls, value):
        return ResearchHistory.aware_utc(value)
