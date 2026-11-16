"""Complete execution-credit windows, distinct from staking stocks and selling."""

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from app.schemas.refresh import RefreshReceipt
from app.schemas.research import EvidenceRecord, ResearchHistory, ResearchModel

SHA = r"^[0-9a-f]{64}$"


class WithdrawalRPCRequest(ResearchModel):
    jsonrpc: Literal["2.0"]
    id: StrictInt
    method: Literal["eth_chainId", "eth_getHeaderByNumber", "eth_getBlockByNumber"]
    params: list[StrictStr | StrictBool] = Field(max_length=2)

    @model_validator(mode="after")
    def scope(self):
        if self.method == "eth_chainId":
            valid = self.params == [] and self.id == 1
        else:
            size = 1 if self.method == "eth_getHeaderByNumber" else 2
            valid = (
                len(self.params) == size
                and isinstance(self.params[0], str)
                and re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]{0,15})", self.params[0]) is not None
                and self.id == int(self.params[0], 16)
                and (size == 1 or self.params[1] is False)
            )
        if not valid:
            raise ValueError("eth_withdrawal_rpc_scope_invalid")
        return self


class WithdrawalPacket(ResearchModel):
    method: Literal["GET", "POST"]
    url: str = Field(max_length=256)
    parameters: dict[str, StrictInt] = Field(default_factory=dict)
    request: tuple[WithdrawalRPCRequest, ...] | None = Field(default=None, max_length=20)
    received_at: datetime
    status_code: StrictInt = Field(ge=100, le=599)
    truncated: StrictBool = False

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def endpoint(self):
        if self.url == "https://ethereum-rpc.publicnode.com":
            valid = (
                self.method == "POST"
                and not self.parameters
                and self.request
                and len({r.id for r in self.request}) == len(self.request)
            )
        elif self.url == "https://eth.blockscout.com/api/v2/withdrawals":
            valid = (
                self.method == "GET"
                and self.request is None
                and set(self.parameters) == {"index", "items_count"}
                and 0 < self.parameters["index"] <= 2**64
                and self.parameters["items_count"] == 50
            )
        else:
            base = "https://ethereum-beacon-api.publicnode.com"
            valid = (
                self.method == "GET"
                and not self.parameters
                and self.request is None
                and (
                    self.url
                    in {base + "/eth/v1/beacon/genesis", base + "/eth/v1/beacon/headers/finalized"}
                    or re.fullmatch(
                        re.escape(base) + r"/eth/v2/beacon/blocks/0x[0-9a-f]{64}", self.url
                    )
                )
            )
        if not valid:
            raise ValueError("eth_withdrawal_packet_scope_invalid")
        return self


class WithdrawalAttempt(ResearchModel):
    schema_version: Literal["eth-withdrawal-source-attempt-v1"] = "eth-withdrawal-source-attempt-v1"
    parser_version: Literal["eth-withdrawal-commitments-v1"] = "eth-withdrawal-commitments-v1"
    checked_at: datetime
    observed_at: datetime | None = None
    status: Literal["ready", "source_unavailable"]
    error_code: str | None = None
    archive_document_hashes: tuple[str, ...] = Field(default=(), max_length=32)
    input_document: str | None = Field(default=None, pattern=SHA)
    fact_ids: tuple[str, ...] = Field(default=(), max_length=1)
    packet_count: StrictInt = Field(default=0, ge=0, le=600)
    archived_packet_count: StrictInt = Field(default=0, ge=0, le=600)
    received_bytes: StrictInt = Field(default=0, ge=0, le=36 * 1024**2)

    @field_validator("checked_at", "observed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def references(self):
        if (
            any(re.fullmatch(SHA, h) is None for h in self.archive_document_hashes)
            or len(set(self.archive_document_hashes)) != len(self.archive_document_hashes)
            or self.archived_packet_count > self.packet_count
        ):
            raise ValueError("eth_withdrawal_attempt_counts_or_hashes_invalid")
        if self.status == "ready" and (
            self.observed_at is None
            or self.observed_at > self.checked_at
            or self.error_code is not None
            or self.input_document is None
            or len(self.fact_ids) != 1
            or self.archived_packet_count != self.packet_count
            or self.packet_count < 5
            or not self.archive_document_hashes
            or self.received_bytes > 32 * 1024**2
        ):
            raise ValueError("eth_withdrawal_success_references_invalid")
        if self.status != "ready" and (self.fact_ids or not self.error_code):
            raise ValueError("eth_withdrawal_failure_cannot_publish_fact")
        return self


class ETHWithdrawalView(ResearchModel):
    schema_version: Literal["research-eth-withdrawals-v1"] = "research-eth-withdrawals-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"] = "ETH"
    source: Literal["publicnode_blockscout"] = "publicnode_blockscout"
    scope: Literal["asset_chain_background_independent_of_product"] = (
        "asset_chain_background_independent_of_product"
    )
    as_of: datetime
    target_window_end: datetime
    status: Literal[
        "ready", "stale", "stale_revalidating", "building", "source_unavailable", "not_applicable"
    ]
    records: tuple[EvidenceRecord, ...] = Field(default=(), max_length=1)
    checked_at: datetime | None = None
    published_at: datetime | None = None
    publication_attempt_id: str | None = None
    refresh_job_id: str | None = None
    error_code: str | None = None
    decision_use: Literal["execution_credit_context_only_no_direction"] = (
        "execution_credit_context_only_no_direction"
    )
    subsequent_transfers: Literal["not_observed"] = "not_observed"

    @field_validator("as_of", "target_window_end", "checked_at", "published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class WithdrawalRefreshResponse(ResearchModel):
    status: Literal["queued", "current", "backoff"]
    target_window_end: datetime
    job: RefreshReceipt | None = None


class WithdrawalVerification(ResearchModel):
    attempt_id: str
    parser_version: Literal["eth-withdrawal-commitments-v1"] = "eth-withdrawal-commitments-v1"
    matched: bool
    parsed_facts: int
    referenced_documents: int
    original_responses: int
    network_used: Literal[False] = False
