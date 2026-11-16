"""Tracked current-scope structure availability, separate from market conclusions."""

from datetime import datetime
from typing import Literal

from pydantic import model_validator

from app.schemas.refresh import RefreshReceipt
from app.schemas.research import ResearchModel, ResearchSeries
from app.schemas.research_swing_publication import SwingPublication


class ResearchStructureView(ResearchModel):
    series: ResearchSeries
    status: Literal["ready", "building", "stale_revalidating", "stale", "source_unavailable"]
    snapshot: SwingPublication | None
    refresh: RefreshReceipt | None = None
    source_price_snapshot_id: str | None = None
    checked_at: datetime | None = None
    source_error_code: str | None = None

    @model_validator(mode="after")
    def scope(self):
        if self.snapshot is not None and (
            self.snapshot.series != self.series or self.snapshot.structure is None
        ):
            raise ValueError("structure_view_snapshot_scope_invalid")
        if self.status == "ready" and (
            self.snapshot is None
            or self.snapshot.price_snapshot_id != self.source_price_snapshot_id
        ):
            raise ValueError("structure_view_ready_source_mismatch")
        return self
