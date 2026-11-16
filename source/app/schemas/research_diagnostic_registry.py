"""Immutable retrospective registrations; never prospective execution contracts."""

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_diagnostic import DiagnosticInputReceipt, DiagnosticRequest
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash

REGISTRATION_PATTERN = r"^research-diagnostic:[0-9a-f]{64}$"


class DiagnosticRegistrationWrite(DiagnosticRequest):
    expected_registration_id: str | None = Field(default=None, pattern=REGISTRATION_PATTERN)


class DiagnosticRegisteredInputs(ResearchModel):
    receipts: tuple[DiagnosticInputReceipt, ...] = Field(max_length=16)
    source_hashes: dict[str, str]

    @model_validator(mode="after")
    def complete_receipts(self):
        keys = [value.selection.series.key for value in self.receipts]
        verified = {v.selection.series.key for v in self.receipts if v.status == "verified"}
        if len(keys) != len(set(keys)) or set(self.source_hashes) != verified:
            raise ValueError("diagnostic_registered_input_inventory_invalid")
        if any(not re.fullmatch(r"[0-9a-f]{64}", v) for v in self.source_hashes.values()):
            raise ValueError("diagnostic_registered_source_hash_invalid")
        return self


class DiagnosticRegistration(ResearchModel):
    version: Literal["historical-diagnostic-registration-v1"] = (
        "historical-diagnostic-registration-v1"
    )
    registration_id: str = Field(pattern=REGISTRATION_PATTERN)
    previous_registration_id: str | None = Field(default=None, pattern=REGISTRATION_PATTERN)
    attempt_number: int = Field(ge=1, strict=True)
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    source_cutoff: datetime
    recorded_at: datetime
    request: DiagnosticRegistrationWrite
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs: DiagnosticRegisteredInputs
    input_manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    point_in_time_claim: Literal[False] = False
    authority: Literal["none"] = "none"

    @field_validator("source_cutoff", "recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def binding(self):
        if (
            self.registration_id
            != "research-diagnostic:" + strategy_identity(self.tenant_id, self.request.request_id)
            or self.request_hash != strategy_payload_hash(self.request)
            or self.protocol_hash != strategy_payload_hash(self.request.protocol)
            or self.input_manifest_hash != strategy_payload_hash(self.inputs)
            or self.request.expected_registration_id != self.previous_registration_id
            or (self.attempt_number == 1) != (self.previous_registration_id is None)
            or self.request.protocol.declared_previous_attempts < self.attempt_number - 1
            or self.recorded_at < self.source_cutoff
            or self.request.protocol.test.end > self.source_cutoff
        ):
            raise ValueError("diagnostic_registration_binding_invalid")
        if tuple(v.selection for v in self.inputs.receipts) != self.request.sources:
            raise ValueError("diagnostic_registered_source_selection_changed")
        if any(
            value.source_known_at is not None and value.source_known_at > self.source_cutoff
            for value in self.inputs.receipts
        ):
            raise ValueError("diagnostic_registered_source_not_known")
        return self


class DiagnosticRegistrationPage(ResearchModel):
    items: tuple[DiagnosticRegistration, ...] = Field(max_length=50)
    as_of: datetime
    total_registered_attempts: int = Field(ge=0, strict=True)
    snapshot_registration_id: str | None = Field(default=None, pattern=REGISTRATION_PATTERN)
    next_cursor: str | None = Field(default=None, pattern=REGISTRATION_PATTERN)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
