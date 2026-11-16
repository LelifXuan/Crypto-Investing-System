"""Read-only explicit-root orchestration; source failure cannot erase another frame."""

import asyncio
from datetime import datetime, timezone

from app.schemas.research import ResearchHistory
from app.schemas.research_compression import ResearchCompressionContext
from app.services.research_compression import compression_frame, compression_frames


class ResearchCompressionError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class ResearchCompressionService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def read(
        self, *, asset, product, as_of, four_hour_snapshot_id, day_snapshot_id=None, window_days=14
    ):
        try:
            as_of = ResearchHistory.aware_utc(as_of)
            if as_of > self.clock():
                raise ValueError("future cutoff")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchCompressionError("research_compression_cutoff_not_known") from exc
        if type(window_days) is not int or window_days not in (7, 14, 28):
            raise ResearchCompressionError("research_compression_window_invalid")

        async def snapshot(identity, timeframe):
            value = await self.publications.snapshot(identity, as_of=as_of)
            if value is not None and (
                value.analysis.series.asset,
                value.analysis.series.product,
                value.analysis.series.timeframe,
            ) != (asset, product, timeframe):
                raise ResearchCompressionError("research_compression_price_scope_mismatch")
            return value

        four = await snapshot(four_hour_snapshot_id, "4h")
        if four is None:
            raise ResearchCompressionError("research_compression_price_not_known", 404)
        try:
            four_history = await self.publications.history(four)
        except (ValueError, OSError, TypeError) as exc:
            raise ResearchCompressionError("research_compression_price_unreadable", 503) from exc
        daily, aligned, status = None, None, "not_requested"
        day_close = None
        if day_snapshot_id:
            status = "not_known"
            day = await snapshot(day_snapshot_id, "1d")
            if day is not None:
                status = "after_four_hour_close"
                if day.analysis.event_time_ms <= four.analysis.event_time_ms:
                    try:
                        history = await self.publications.history(day)
                        daily = await asyncio.to_thread(
                            compression_frame, day, history, as_of=as_of, window_days=window_days
                        )
                        day_close = daily.end_close_ms
                        status = "alignment_unavailable"
                    except (ValueError, OSError, TypeError):
                        status = "unreadable"
        ends = (four.analysis.event_time_ms,)
        if day_close is not None and four.analysis.first_open_ms < day_close:
            ends += (day_close,)
        try:
            result = await asyncio.to_thread(
                compression_frames,
                four,
                four_history,
                as_of=as_of,
                window_days=window_days,
                end_close_ms=ends,
            )
        except (ValueError, OSError, TypeError) as exc:
            raise ResearchCompressionError("research_compression_projection_invalid", 503) from exc
        if len(result) == 2:
            aligned, status = result[1], "projected"
        return ResearchCompressionContext(
            asset=asset,
            product=product,
            as_of=as_of,
            four_hour=result[0],
            day_snapshot_id=day_snapshot_id,
            daily_status=status,
            daily=daily,
            aligned_four_hour=aligned,
        )
