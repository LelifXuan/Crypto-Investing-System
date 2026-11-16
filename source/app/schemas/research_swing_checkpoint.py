"""Restart state and bounded immutable checkpoint chunks; no mutable read head."""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchCandle, ResearchModel, ResearchSeries
from app.schemas.research_swing import (
    AmbiguousSwingBar,
    ResearchSwingContext,
    SwingAnchor,
    SwingCandidate,
    SwingDegree,
    SwingTransition,
)

CheckpointDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
T = TypeVar("T")
CHUNK_RECORDS = 64


class SwingBufferedCandle(ResearchModel):
    candle: ResearchCandle
    atr: ExactResearchDecimal | None = Field(ge=0)


class SwingRestartBase(ResearchModel):
    schema_version: Literal["research-swing-checkpoint-v1"] = "research-swing-checkpoint-v1"
    context: ResearchSwingContext
    buffer: tuple[SwingBufferedCandle, ...] = Field(min_length=1, max_length=5)
    atr: ExactResearchDecimal | None = Field(ge=0)
    seed_true_ranges: tuple[ExactResearchDecimal, ...] = Field(max_length=14)

    @model_validator(mode="after")
    def buffer_shape(self):
        count, duration = self.context.closed_bars, self.context.series.duration_ms
        if (
            len(self.buffer) != min(5, count)
            or len(self.seed_true_ranges) != (min(14, count - 1) if count < 20 else 0)
            or any(value < 0 for value in self.seed_true_ranges)
            or self.atr != self.buffer[-1].atr
            or (self.atr is None) != (count < 15)
        ):
            raise ValueError("swing_checkpoint_atr_state_invalid")
        for offset, item in enumerate(self.buffer):
            index = count - len(self.buffer) + offset
            if (
                not item.candle.closed
                or item.candle.ts_open != self.context.origin_open_ms + index * duration
                or (item.atr is None) != (index < 14)
            ):
                raise ValueError("swing_checkpoint_buffer_invalid")
        return self


class SwingRestartLayerBase(ResearchModel):
    degree: SwingDegree
    atr_multiple: ExactResearchDecimal = Field(gt=0)
    minimum_reversal_ratio: ExactResearchDecimal = Field(gt=0, lt=1)
    state: Literal["atr_warming", "awaiting_turn", "confirmed_swings"]
    candidate: SwingCandidate | None


class SwingRestartLayer(SwingRestartLayerBase):
    anchors: tuple[SwingAnchor, ...]


class SwingRestartState(SwingRestartBase):
    layers: tuple[SwingRestartLayer, SwingRestartLayer, SwingRestartLayer]
    transitions: tuple[SwingTransition, ...]
    ambiguous_bars: tuple[AmbiguousSwingBar, ...]
    bar_hashes: tuple[CheckpointDigest, ...]

    @model_validator(mode="after")
    def record_bounds(self):
        count = self.context.closed_bars
        if (
            len(self.bar_hashes) != count
            or len(self.transitions) > 6 * count
            or len(self.ambiguous_bars) > count
            or any(len(layer.anchors) > count for layer in self.layers)
            or tuple(layer.degree for layer in self.layers) != ("local", "intermediate", "major")
        ):
            raise ValueError("swing_checkpoint_record_bounds_invalid")
        return self


class SwingCheckpointArray(ResearchModel):
    records: int = Field(ge=0, strict=True)
    documents: tuple[CheckpointDigest, ...]

    @model_validator(mode="after")
    def chunk_count(self):
        if len(self.documents) != (self.records + CHUNK_RECORDS - 1) // CHUNK_RECORDS or len(
            set(self.documents)
        ) != len(self.documents):
            raise ValueError("swing_checkpoint_chunk_count_invalid")
        return self


class SwingStoredLayer(SwingRestartLayerBase):
    anchors: SwingCheckpointArray


class SwingCheckpointRoot(SwingRestartBase):
    chunk_records: Literal[64] = 64
    layers: tuple[SwingStoredLayer, SwingStoredLayer, SwingStoredLayer]
    transitions: SwingCheckpointArray
    ambiguous_bars: SwingCheckpointArray
    bar_hashes: SwingCheckpointArray

    @model_validator(mode="after")
    def record_bounds(self):
        count = self.context.closed_bars
        if (
            self.bar_hashes.records != count
            or self.transitions.records > 6 * count
            or self.ambiguous_bars.records > count
            or any(layer.anchors.records > count for layer in self.layers)
            or tuple(layer.degree for layer in self.layers) != ("local", "intermediate", "major")
        ):
            raise ValueError("swing_checkpoint_root_bounds_invalid")
        return self


class SwingCheckpointChunk(ResearchModel, Generic[T]):
    schema_version: Literal["research-swing-chunk-v1"] = "research-swing-chunk-v1"
    rules_version: Literal["causal-swing-atr14-fractal2-v1"] = "causal-swing-atr14-fractal2-v1"
    series: ResearchSeries
    kind: Literal["anchors", "transitions", "ambiguous_bars", "bar_hashes"]
    degree: SwingDegree | None
    index: int = Field(ge=0, strict=True)
    records: tuple[T, ...] = Field(min_length=1, max_length=CHUNK_RECORDS)


class SwingAdvanceResult(ResearchModel):
    status: Literal["unchanged", "advanced"]
    previous_frame_id: str = Field(pattern=r"^swing-frame:[0-9a-f]{64}$")
    overlap_bars: int = Field(ge=1, strict=True)
    appended_bars: int = Field(ge=0, strict=True)
    checkpoint: SwingRestartState

    @model_validator(mode="after")
    def identity(self):
        if (self.status == "unchanged") != (self.appended_bars == 0) or (
            self.previous_frame_id == self.checkpoint.context.frame_id
        ) != (self.appended_bars == 0):
            raise ValueError("swing_advance_identity_invalid")
        return self
