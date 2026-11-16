"""Public-source acquisition receipts, separate from immutable market facts."""

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import EvidenceFact, ResearchHistory, ResearchModel

PublicSource = Literal["validatorqueue", "hyperliquid"]


class PublicSourceDocument(ResearchModel):
    source: PublicSource
    method: Literal["GET", "POST"]
    source_url: str
    request_body: dict[str, Any] = Field(default_factory=dict)
    received_at: datetime
    status_code: int = Field(ge=100, le=599)
    content_type: str = Field(max_length=200)
    encoding: str = Field(max_length=100)
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("source_url")
    @classmethod
    def public_url(cls, value):
        return EvidenceFact.document_url(value)

    @field_validator("request_body")
    @classmethod
    def exact_json(cls, value):
        return EvidenceFact.json_without_floats(value)

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class PublicSourceAttempt(ResearchModel):
    attempt_id: str
    source: PublicSource
    recorded_at: datetime
    checked_at: datetime
    status: Literal["ready", "source_unavailable"]
    error_code: str | None = None
    documents: tuple[PublicSourceDocument, ...] = Field(default=(), max_length=3)
    parser_version: Literal["public-research-v1"] | None = None
    parameters: dict[str, int] = Field(default_factory=dict)
    input_document: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    fact_ids: tuple[str, ...] = Field(default=(), max_length=2001)

    @field_validator("recorded_at", "checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def knowledge_clocks(self):
        if self.checked_at > self.recorded_at or any(
            document.received_at > self.checked_at for document in self.documents
        ):
            raise ValueError("research_public_attempt_clock_invalid")
        return self


class PublicEvidenceVerification(ResearchModel):
    attempt_id: str
    parser_version: Literal["public-research-v1"]
    matched: bool
    expected_sha256: str
    calculated_sha256: str
    parsed_facts: int
    referenced_documents: int
    network_used: Literal[False] = False
    market_direction: Literal["not_inferred"] = "not_inferred"


class PublicDocumentPreview(ResearchModel):
    attempt_id: str
    body_sha256: str
    content_type: str
    byte_length: int
    character_offset: int
    text: str
    next_offset: int | None
