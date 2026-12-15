"""A captured browser reading with verified immutable inputs, never permission."""

import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel


def bounded_json(value):
    """Money stays text; bound traversal before archival/replay in a worker."""
    remaining = 20000

    def check(item, depth=0):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 30:
            raise ValueError("reading_json_too_complex")
        if item is None or isinstance(item, bool):
            return
        if isinstance(item, str):
            if len(item) > 64000:
                raise ValueError("reading_text_too_long")
            return
        if type(item) is int and abs(item) <= 9007199254740991:
            return
        if isinstance(item, (dict, list)):
            if len(item) > 1500:
                raise ValueError("reading_collection_too_large")
            if isinstance(item, dict):
                for key, child in item.items():
                    if (
                        not isinstance(key, str)
                        or len(key) > 120
                        or key in {"__proto__", "constructor", "prototype"}
                    ):
                        raise ValueError("reading_json_key_invalid")
                    check(child, depth + 1)
            else:
                for child in item:
                    check(child, depth + 1)
            return
        raise ValueError("reading_measurements_require_decimal_strings")

    check(value)
    if len(json.dumps(value, ensure_ascii=False).encode()) > 450000:
        raise ValueError("reading_payload_too_large")
    return value


class ReadingCaptureRequest(ResearchModel):
    request_id: UUID
    rule_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs: dict[str, Any]
    output: dict[str, Any]

    @field_validator("inputs", "output")
    @classmethod
    def bounded(cls, value):
        return bounded_json(value)


class ReadingRules(ResearchModel):
    reader_version: str = Field(pattern=r"^research-reading-v[0-9]+$")
    rule_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: dict[str, str]


class ReadingReceipt(ResearchModel):
    schema_version: Literal["research-reading-capture-v1"] = "research-reading-capture-v1"
    reading_id: str = Field(pattern=r"^research-reading:[0-9a-f]{64}$")
    tenant_id: str
    actor_id: str
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    recorded_at: datetime
    as_of: datetime
    reader_version: str
    rule_digest: str
    reading_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_snapshot_ids: tuple[str, ...] = Field(min_length=0, max_length=2)
    participation_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=6)
    participation_witness_fact_ids: tuple[
        Annotated[str, Field(pattern=r"^research:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=3)
    compression_snapshot_ids: tuple[
        Annotated[str, Field(pattern=r"^research-price:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=4)
    compression_episode_ids: tuple[
        Annotated[str, Field(pattern=r"^research-compression-episode:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=2)
    divergence_snapshot_ids: tuple[
        Annotated[str, Field(pattern=r"^research-price:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=6)
    divergence_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=4)
    context_snapshot_ids: tuple[
        Annotated[str, Field(pattern=r"^research-price:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=2)
    context_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=128)
    context_fact_ids: tuple[Annotated[str, Field(pattern=r"^research:[0-9a-f]{64}$")], ...] = Field(
        default=(), max_length=128
    )
    context_forecast_ids: tuple[
        Annotated[str, Field(pattern=r"^research-forecast:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=40)
    context_calendar_ids: tuple[
        Annotated[str, Field(pattern=r"^research-calendar:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=1)
    fact_ids: tuple[str, ...] = Field(max_length=64)
    macro_price_snapshot_ids: tuple[
        Annotated[str, Field(pattern=r"^research-price:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=8)
    macro_fact_ids: tuple[Annotated[str, Field(pattern=r"^research:[0-9a-f]{64}$")], ...] = Field(
        default=(), max_length=16
    )
    macro_forecast_ids: tuple[
        Annotated[str, Field(pattern=r"^research-forecast:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=384)
    macro_release_import_ids: tuple[
        Annotated[str, Field(pattern=r"^research-macro-import:[0-9a-f]{64}$")], ...
    ] = Field(default=(), max_length=16)
    macro_source_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=256)
    title: str = Field(max_length=1000)
    availability: Literal["missing", "last_known", "unverified", "published"]
    verification: Literal["immutable_inputs_verified_browser_output_captured"] = (
        "immutable_inputs_verified_browser_output_captured"
    )
    execution_authority: Literal["none"] = "none"

    @field_validator("recorded_at", "as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def versioned_source_bounds(self):
        if self.reader_version not in {"research-reading-v27", "research-reading-v28"} and (
            len(self.fact_ids) > 48 or len(self.macro_price_snapshot_ids) > 4
        ):
            raise ValueError("legacy_reading_reference_budget_exceeded")
        return self


class ReadingArtifact(ResearchModel):
    schema_version: Literal["research-reading-artifact-v1"] = "research-reading-artifact-v1"
    rules: ReadingRules
    request: ReadingCaptureRequest


class ReadingDetail(ResearchModel):
    receipt: ReadingReceipt
    artifact: ReadingArtifact


class ReadingPage(ResearchModel):
    items: tuple[ReadingReceipt, ...]
    next_cursor: str | None = None
