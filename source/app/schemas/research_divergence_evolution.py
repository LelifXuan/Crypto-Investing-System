"""Current/prior immutable roots and weekly projections at explicit knowledge cutoffs."""

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel
from app.schemas.research_divergence import ResearchDivergenceContext
from app.schemas.research_divergence_changes import ResearchDivergenceChange
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_weekly_contacts import ResearchWeeklyContacts


class DivergencePreviousSelection(ResearchModel):
    timeframe: Literal["4h", "1d"]
    as_of: datetime
    closed_at_ms: int = Field(ge=0, strict=True)
    status: Literal[
        "ready",
        "publication_only",
        "source_unavailable",
        "missing_publication",
        "invalid_publication",
        "archive_unavailable",
        "profile_unsupported",
    ]
    snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    source_attempt_id: str | None = Field(default=None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    daily_reference_snapshot_id: str | None = Field(
        default=None, pattern=r"^research-price:[0-9a-f]{64}$"
    )
    daily_reference_attempt_id: str | None = Field(
        default=None, pattern=r"^research-attempt:[0-9a-f]{32}$"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class DivergenceEvolutionSupplement(ResearchModel):
    as_of: datetime
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    weekly_four_hour: ResearchWeeklyContacts
    weekly_daily: ResearchWeeklyContacts | None = None
    four_hour: ResearchDivergenceChange
    daily: ResearchDivergenceChange | None = None
    previous: tuple[DivergencePreviousSelection, ...] = Field(min_length=1, max_length=2)
    dependency_snapshot_ids: tuple[str, ...] = Field(min_length=1, max_length=6)
    dependency_attempt_ids: tuple[str, ...] = Field(default=(), max_length=4)
    errors: tuple[str, ...] = Field(default=(), max_length=12)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchDivergenceEvolutionAttachment(DivergenceEvolutionSupplement):
    """Capture supplement; the separately verified v1 current input is not copied."""

    schema_version: Literal["research-divergence-evolution-attachment-v1"] = (
        "research-divergence-evolution-attachment-v1"
    )


class ResearchDivergenceEvolution(DivergenceEvolutionSupplement):
    schema_version: Literal["research-divergence-evolution-v1"] = "research-divergence-evolution-v1"
    current: ResearchDivergenceContext

    @model_validator(mode="after")
    def roots(self):
        c = self.current
        if (c.as_of, c.asset, c.product) != (self.as_of, self.asset, self.product):
            raise ValueError("divergence_evolution_current_scope_invalid")
        if len({s.timeframe for s in self.previous}) != len(self.previous):
            raise ValueError("divergence_evolution_duplicate_previous_period")
        if len(set(self.dependency_snapshot_ids)) != len(self.dependency_snapshot_ids):
            raise ValueError("divergence_evolution_duplicate_dependencies")
        if any(
            re.fullmatch(r"research-price:[0-9a-f]{64}", i) is None
            for i in self.dependency_snapshot_ids
        ) or any(
            re.fullmatch(r"research-attempt:[0-9a-f]{32}", i) is None
            for i in self.dependency_attempt_ids
        ):
            raise ValueError("divergence_evolution_invalid_dependency")
        for frame, weekly, change in (
            (c.four_hour, self.weekly_four_hour, self.four_hour),
            (c.daily, self.weekly_daily, self.daily),
        ):
            if frame is None:
                if weekly is not None or change is not None:
                    raise ValueError("divergence_evolution_missing_daily")
                continue
            if frame.status != "ready" and weekly is None and change is None:
                continue
            if (
                weekly is None
                or change is None
                or (
                    weekly.as_of != self.as_of
                    or weekly.snapshot_id != frame.snapshot_id
                    or weekly.input_hash != frame.input_hash
                    or weekly.series != frame.series
                    or change.current_snapshot_id != frame.snapshot_id
                    or change.current_close_ms != frame.event_time_ms
                    or change.series != frame.series
                )
            ):
                raise ValueError("divergence_evolution_projection_scope_invalid")
            if frame.snapshot_id not in self.dependency_snapshot_ids:
                raise ValueError("divergence_evolution_unprotected_current_root")
            if (
                weekly.source_snapshot_id is not None
                and weekly.source_snapshot_id not in self.dependency_snapshot_ids
            ):
                raise ValueError("divergence_evolution_unprotected_weekly_root")
            selection = next(
                (p for p in self.previous if p.timeframe == frame.series.timeframe), None
            )
            if (
                selection is None
                or selection.closed_at_ms != frame.event_time_ms - frame.series.duration_ms
                or _epoch_ms(selection.as_of) != frame.event_time_ms - 1
                or change.previous_snapshot_id is not None
                and (
                    change.previous_snapshot_id != selection.snapshot_id
                    or change.previous_as_of != selection.as_of
                )
            ):
                raise ValueError("divergence_evolution_previous_scope_invalid")
        for selection in self.previous:
            if any(
                identity not in self.dependency_snapshot_ids
                for identity in (
                    selection.snapshot_id,
                    selection.daily_reference_snapshot_id,
                )
                if identity is not None
            ) or any(
                identity not in self.dependency_attempt_ids
                for identity in (
                    selection.source_attempt_id,
                    selection.daily_reference_attempt_id,
                )
                if identity is not None
            ):
                raise ValueError("divergence_evolution_unprotected_prior_root")
        return self
