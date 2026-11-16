"""Append-only experiment discovery index; indexing never changes registration clocks."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_experiment_opportunity import REGISTRATION_ID
from app.schemas.research_strategy import meaningful_text, strategy_identity, strategy_payload_hash

CATALOG_ID = r"^research-experiment-catalog:[0-9a-f]{64}$"
SYNC_ID = r"^research-experiment-catalog-sync:[0-9a-f]{64}$"


def catalog_identity(tenant_id, registration_id):
    return "research-experiment-catalog:" + strategy_payload_hash(
        dict(tenant_id=tenant_id, registration_id=registration_id)
    )


class ExperimentCatalogEntry(ResearchModel):
    version: Literal["research-experiment-catalog-v1"] = "research-experiment-catalog-v1"
    catalog_id: str = Field(pattern=CATALOG_ID)
    previous_catalog_id: str | None = Field(pattern=CATALOG_ID)
    catalog_number: int = Field(ge=1, strict=True)
    tenant_id: str = Field(min_length=1, max_length=100)
    registration_id: str = Field(pattern=REGISTRATION_ID)
    campaign_id: UUID
    attempt_number: int = Field(ge=1, strict=True)
    protocol_version: Literal[
        "research-experiment-protocol-v1", "opportunity-experiment-protocol-v1"
    ]
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    universe: tuple[ResearchSeries, ...] = Field(min_length=1, max_length=16)
    direction: Literal["long", "short"]
    registration_recorded_at: datetime
    indexed_at: datetime

    @field_validator("registration_recorded_at", "indexed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if (
            self.catalog_id != catalog_identity(self.tenant_id, self.registration_id)
            or (self.catalog_number == 1) != (self.previous_catalog_id is None)
            or self.registration_recorded_at > self.indexed_at
        ):
            raise ValueError("experiment_catalog_identity_or_clock_invalid")
        return self


class ExperimentCatalogPage(ResearchModel):
    items: tuple[ExperimentCatalogEntry, ...] = Field(max_length=50)
    as_of: datetime
    total_indexed_registrations: int = Field(ge=0, strict=True)
    unindexed_registrations_at_cutoff: int = Field(ge=0, strict=True)
    snapshot_catalog_id: str | None = Field(pattern=CATALOG_ID)
    next_cursor: str | None = Field(pattern=CATALOG_ID)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ExperimentCatalogSyncWrite(ResearchModel):
    request_id: UUID
    limit: int = Field(default=50, ge=1, le=100, strict=True)
    reason: str = Field(min_length=1, max_length=500)

    _reason = field_validator("reason")(meaningful_text)


class ExperimentCatalogSyncReceipt(ResearchModel):
    version: Literal["research-experiment-catalog-sync-v1"] = "research-experiment-catalog-sync-v1"
    sync_id: str = Field(pattern=SYNC_ID)
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    request: ExperimentCatalogSyncWrite
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog_ids: tuple[str, ...] = Field(max_length=100)
    registration_ids: tuple[str, ...] = Field(max_length=100)
    remaining_unindexed: int = Field(ge=0, strict=True)

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if (
            self.sync_id
            != "research-experiment-catalog-sync:"
            + strategy_identity(self.tenant_id, self.request.request_id)
            or self.request_hash != strategy_payload_hash(self.request)
            or len(self.catalog_ids) != len(self.registration_ids)
            or len(self.catalog_ids) > self.request.limit
            or len(set(self.registration_ids)) != len(self.registration_ids)
            or any(
                not re.fullmatch(REGISTRATION_ID, identity) for identity in self.registration_ids
            )
            or any(
                identity != catalog_identity(self.tenant_id, registration)
                for identity, registration in zip(
                    self.catalog_ids, self.registration_ids, strict=True
                )
            )
        ):
            raise ValueError("experiment_catalog_sync_identity_invalid")
        return self
