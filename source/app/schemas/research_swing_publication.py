"""Current-time publication of reconstructed evidence, separate from logical closes."""

import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_structure_publication import PublishedStructureEvidence
from app.schemas.research_swing import SwingAnchor, SwingCandidate, SwingDegree, SwingRules


def swing_publication_id(series, frame_id, price_snapshot_id, structure=None):
    identity = [series.key, frame_id, price_snapshot_id]
    if structure is not None:
        identity = [
            "published-structure-evidence-v1",
            *identity,
            structure.lifecycle_frame_id,
            structure.envelope_frame_id,
        ]
    body = json.dumps(identity, separators=(",", ":")).encode()
    return "research-swing:" + hashlib.sha256(body).hexdigest()


class PublishedSwingLayer(ResearchModel):
    degree: SwingDegree
    state: Literal["atr_warming", "awaiting_turn", "confirmed_swings"]
    confirmed_anchors: int = Field(ge=0, strict=True)
    latest_anchors: tuple[SwingAnchor, ...] = Field(max_length=6)
    candidate: SwingCandidate | None

    @model_validator(mode="after")
    def compact(self):
        if (
            len(self.latest_anchors) != min(self.confirmed_anchors, 6)
            or (self.state == "confirmed_swings") != (self.confirmed_anchors > 0)
            or any(anchor.degree != self.degree for anchor in self.latest_anchors)
        ):
            raise ValueError("swing_publication_layer_invalid")
        return self


class SwingPublication(ResearchModel):
    schema_version: Literal["research-swing-publication-v1"] = "research-swing-publication-v1"
    snapshot_id: str = Field(pattern=r"^research-swing:[0-9a-f]{64}$")
    series: ResearchSeries
    rules: SwingRules
    frame_id: str = Field(pattern=r"^swing-frame:[0-9a-f]{64}$")
    input_chain_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    lineage_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    previous_snapshot_id: str | None = Field(default=None, pattern=r"^research-swing:[0-9a-f]{64}$")
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    checkpoint_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_url: str = Field(min_length=1, max_length=2000)
    source_available_at: datetime
    price_published_at: datetime
    as_of: datetime
    reconstructed_at: datetime
    published_at: datetime
    origin_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, strict=True)
    mode: Literal[
        "initial",
        "continuation",
        "source_revision",
        "extended_history",
        "source_reversion",
        "protocol_upgrade",
    ]
    layers: tuple[PublishedSwingLayer, PublishedSwingLayer, PublishedSwingLayer]
    structure: PublishedStructureEvidence | None = None
    knowledge_basis: Literal["historical_reconstruction_first_published_now"] = (
        "historical_reconstruction_first_published_now"
    )
    interpretation: Literal[
        "swing_evidence_not_patterns_or_trade_permission",
        "structural_observations_not_trade_permission",
    ] = "swing_evidence_not_patterns_or_trade_permission"

    @field_validator(
        "source_available_at", "price_published_at", "as_of", "reconstructed_at", "published_at"
    )
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        duration = self.series.duration_ms
        epoch = datetime(1970, 1, 1, tzinfo=self.source_available_at.tzinfo)
        elapsed = self.source_available_at - epoch
        available_ms = (
            elapsed.days * 86400 + elapsed.seconds
        ) * 1000 + elapsed.microseconds // 1000
        if (
            self.snapshot_id
            != swing_publication_id(
                self.series, self.frame_id, self.price_snapshot_id, self.structure
            )
            or self.frame_id != "swing-frame:" + self.input_chain_hash
            or (self.mode == "initial") != (self.previous_snapshot_id is None)
            or self.origin_open_ms % duration
            or self.last_open_ms != self.origin_open_ms + (self.closed_bars - 1) * duration
            or self.event_time_ms != self.last_open_ms + duration
            or self.event_time_ms > available_ms
            or not self.source_available_at
            <= self.price_published_at
            <= self.as_of
            <= self.reconstructed_at
            <= self.published_at
            or tuple(layer.degree for layer in self.layers) != ("local", "intermediate", "major")
        ):
            raise ValueError("swing_publication_identity_or_clock_invalid")
        if (self.structure is not None) != (
            self.interpretation == "structural_observations_not_trade_permission"
        ) or (self.mode == "protocol_upgrade" and self.structure is None):
            raise ValueError("swing_publication_structure_contract_invalid")
        return self


class SwingHeadTransition(ResearchModel):
    schema_version: Literal["research-swing-head-v1"] = "research-swing-head-v1"
    head_id: str = Field(pattern=r"^research-swing-head:[0-9]{16}:[0-9a-f]{32}$")
    sequence: int = Field(ge=1, le=9_999_999_999_999_999, strict=True)
    series: ResearchSeries
    snapshot_id: str = Field(pattern=r"^research-swing:[0-9a-f]{64}$")
    previous_head_id: str | None = Field(
        default=None, pattern=r"^research-swing-head:[0-9]{16}:[0-9a-f]{32}$"
    )
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_attempt_id: str | None = Field(default=None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    observed_at: datetime

    @field_validator("observed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if self.head_id.split(":")[1] != f"{self.sequence:016d}" or (
            self.previous_head_id is None
        ) != (self.sequence == 1):
            raise ValueError("swing_head_sequence_invalid")
        return self


class SwingPublicationAttempt(ResearchModel):
    schema_version: Literal["research-swing-attempt-v1"] = "research-swing-attempt-v1"
    attempt_id: str = Field(pattern=r"^research-swing-attempt:[0-9]{16}:[0-9a-f]{32}$")
    sequence: int = Field(ge=1, le=9_999_999_999_999_999, strict=True)
    series: ResearchSeries
    checked_at: datetime
    status: Literal["ready", "unchanged", "unavailable", "superseded"]
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,100}$")
    price_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    snapshot_id: str | None = Field(default=None, pattern=r"^research-swing:[0-9a-f]{64}$")

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def availability(self):
        if (
            self.attempt_id.split(":")[1] != f"{self.sequence:016d}"
            or (self.status in {"unavailable", "superseded"}) != (self.error_code is not None)
            or self.status in {"ready", "unchanged"}
            and (self.price_snapshot_id is None or self.snapshot_id is None)
        ):
            raise ValueError("swing_attempt_availability_invalid")
        return self


class SwingPublishedRead(ResearchModel):
    as_of: datetime
    status: Literal["missing", "ready", "last_known_good"]
    publication: SwingPublication | None
    head: SwingHeadTransition | None
    attempt: SwingPublicationAttempt | None
    availability_attempt: SwingPublicationAttempt | None = None
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,100}$")

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if (self.publication is None) != (self.head is None) or (self.status == "missing") != (
            self.publication is None
        ):
            raise ValueError("swing_read_availability_invalid")
        if self.publication and (
            self.publication.snapshot_id != self.head.snapshot_id
            or self.publication.series != self.head.series
            or self.publication.price_snapshot_id != self.head.price_snapshot_id
            or not self.publication.published_at <= self.head.observed_at <= self.as_of
        ):
            raise ValueError("swing_read_known_time_invalid")
        if any(
            item and item.checked_at > self.as_of
            for item in (self.attempt, self.availability_attempt)
        ):
            raise ValueError("swing_attempt_not_known")
        return self


def validate_swing_checkpoint(publication, checkpoint):
    """Bind a loaded checkpoint to its immutable compact publication envelope."""
    context = checkpoint.context
    if any(
        getattr(publication, key) != getattr(context, key)
        for key in (
            "series",
            "rules",
            "frame_id",
            "input_chain_hash",
            "source_url",
            "source_available_at",
            "as_of",
            "reconstructed_at",
            "origin_open_ms",
            "last_open_ms",
            "event_time_ms",
            "closed_bars",
        )
    ):
        raise ValueError("swing_checkpoint_publication_mismatch")
    compact = tuple(
        PublishedSwingLayer(
            degree=layer.degree,
            state=layer.state,
            confirmed_anchors=len(layer.anchors),
            latest_anchors=layer.anchors[-6:],
            candidate=layer.candidate,
        )
        for layer in checkpoint.layers
    )
    if compact != publication.layers:
        raise ValueError("swing_checkpoint_compact_mismatch")
