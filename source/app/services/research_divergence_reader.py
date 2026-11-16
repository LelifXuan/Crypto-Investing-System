"""Bounded readonly access to two immutable price histories at an explicit cutoff."""

import asyncio
from datetime import datetime, timezone

from app.schemas.research import ResearchHistory
from app.schemas.research_divergence import ResearchDivergenceContext
from app.services.research_divergence import divergence_frame


class ResearchDivergenceError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class ResearchDivergenceService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def read(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id,
        day_snapshot_id=None,
        limit=12,
        expiry_bars=12,
    ):
        try:
            as_of = ResearchHistory.aware_utc(as_of)
            if as_of > self.clock():
                raise ResearchDivergenceError("research_divergence_cutoff_not_known")
        except (TypeError, AttributeError, ValueError) as exc:
            raise ResearchDivergenceError("research_divergence_cutoff_not_known") from exc

        async def snapshot(identity, timeframe):
            value = await self.publications.snapshot(identity, as_of=as_of)
            if value is not None and (
                value.analysis.series.asset,
                value.analysis.series.product,
                value.analysis.series.timeframe,
            ) != (asset, product, timeframe):
                raise ResearchDivergenceError("research_divergence_price_scope_mismatch")
            return value

        four = await snapshot(four_hour_snapshot_id, "4h")
        if four is None:
            raise ResearchDivergenceError("research_divergence_price_not_known", 404)
        try:
            four_history = await self.publications.history(four)
        except (ValueError, OSError, TypeError) as exc:
            raise ResearchDivergenceError("research_divergence_price_unreadable", 503) from exc
        daily, daily_reference = None, None
        daily_status = "not_requested"
        if day_snapshot_id:
            daily_status = "not_known"
            day = await snapshot(day_snapshot_id, "1d")
            if day is not None:
                daily_status = "after_four_hour_close"
                if day.analysis.event_time_ms <= four.analysis.event_time_ms:
                    try:
                        day_history = await self.publications.history(day)
                        daily_reference = (day, day_history)
                        daily = await asyncio.to_thread(
                            divergence_frame,
                            day,
                            day_history,
                            limit=limit,
                            expiry_bars=expiry_bars,
                        )
                        daily_status = "projected"
                    except (ValueError, OSError, TypeError):
                        daily_status = "unreadable"
                        daily_reference = None
        try:
            current = await asyncio.to_thread(
                divergence_frame,
                four,
                four_history,
                limit=limit,
                expiry_bars=expiry_bars,
                daily_reference=daily_reference,
            )
        except (ValueError, TypeError, OSError) as exc:
            raise ResearchDivergenceError("research_divergence_projection_invalid", 503) from exc
        return ResearchDivergenceContext(
            as_of=as_of,
            asset=asset,
            product=product,
            four_hour=current,
            day_snapshot_id=day_snapshot_id,
            daily_status=daily_status,
            daily=daily,
        )
