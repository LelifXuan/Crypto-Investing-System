"""State stocks are distinct from queued requests, actual payouts and selling."""

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from app.schemas.research import EvidenceRecord, ResearchHistory, ResearchModel


class StakingDocument(ResearchModel):
    source_url: str
    parameters: dict[str, str] = Field(default_factory=dict)
    received_at: datetime
    status_code: int = Field(ge=100, le=599)
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    truncated: bool = False

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def request_scope(self):
        import re

        u = urlsplit(self.source_url)
        fixed = {"/eth/v1/beacon/genesis", "/eth/v1/beacon/headers/finalized"}
        dynamic = re.fullmatch(
            r"/eth/v1/beacon/states/0x[0-9a-f]{64}/(pending_partial_withdrawals|validators)", u.path
        )
        expected = (
            {"status": "withdrawal_possible"} if dynamic and dynamic[1] == "validators" else {}
        )
        if (
            u.scheme != "https"
            or u.netloc != "ethereum-beacon-api.publicnode.com"
            or u.query
            or u.fragment
            or (u.path not in fixed and not dynamic)
            or self.parameters != expected
        ):
            raise ValueError("eth_staking_document_scope_invalid")
        return self


class StakingAttempt(ResearchModel):
    schema_version: Literal["eth-staking-source-attempt-v1"] = "eth-staking-source-attempt-v1"
    parser_version: Literal["eth-finalized-state-v1"] = "eth-finalized-state-v1"
    checked_at: datetime
    observed_at: datetime | None = None
    status: Literal["ready", "source_unavailable"]
    error_code: str | None = None
    documents: tuple[StakingDocument, ...] = Field(default=(), max_length=12)
    archive_document_hashes: tuple[str, ...] = Field(default=(), max_length=2)
    fact_ids: tuple[str, ...] = Field(default=(), max_length=2)

    @field_validator("checked_at", "observed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def coherent(self):
        if any(d.received_at > self.checked_at for d in self.documents):
            raise ValueError("eth_staking_attempt_clock_invalid")
        if self.status == "ready" and (
            self.observed_at is None
            or self.observed_at > self.checked_at
            or any(d.received_at > self.observed_at for d in self.documents)
            or self.error_code is not None
            or len(set(self.fact_ids)) != 2
            or len(self.archive_document_hashes) != 2
            or len(self.documents) < 4
        ):
            raise ValueError("eth_staking_success_references_invalid")
        if self.status != "ready" and self.fact_ids:
            raise ValueError("eth_staking_failed_capture_has_no_published_facts")
        return self


class ETHStakingView(ResearchModel):
    schema_version: Literal["research-eth-staking-state-v1"] = "research-eth-staking-state-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"] = "ETH"
    source: Literal["publicnode"] = "publicnode"
    scope: Literal["asset_chain_background_independent_of_product"] = (
        "asset_chain_background_independent_of_product"
    )
    as_of: datetime
    status: Literal[
        "ready", "stale", "stale_revalidating", "building", "source_unavailable", "not_applicable"
    ]
    records: tuple[EvidenceRecord, ...] = Field(default=(), max_length=2)
    checked_at: datetime | None = None
    published_at: datetime | None = None
    publication_attempt_id: str | None = None
    refresh_job_id: str | None = None
    error_code: str | None = None
    decision_use: Literal["staking_stage_context_only_no_direction"] = (
        "staking_stage_context_only_no_direction"
    )
    actual_withdrawals: Literal["not_integrated"] = "not_integrated"
    subsequent_transfers: Literal["not_observed"] = "not_observed"

    @field_validator("as_of", "checked_at", "published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class StakingVerification(ResearchModel):
    attempt_id: str
    parser_version: Literal["eth-finalized-state-v1"] = "eth-finalized-state-v1"
    matched: bool
    parsed_facts: int
    referenced_documents: int
    network_used: Literal[False] = False
