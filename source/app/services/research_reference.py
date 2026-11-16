"""Read two published heads and causal projections; never fetch or enqueue jobs."""

import asyncio
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.schemas.research import ResearchSeries
from app.schemas.research_price import ResearchPriceView, ResearchWorkbench
from app.schemas.research_reference import ResearchReferenceView
from app.services.research_divergence_reader import (
    ResearchDivergenceError,
    ResearchDivergenceService,
)
from app.services.research_horizons import read_weekly_context


class ResearchReferenceService:
    def __init__(self, workbench, *, clock=None):
        self.workbench = workbench
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def read(self, *, asset, product):
        errors = []

        async def price(timeframe):
            series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
            try:
                return await self.workbench.price(series, schedule_refresh=False)
            except (SQLAlchemyError, ValueError, TypeError, OSError):
                errors.append(f"research_reference_{timeframe}_unreadable")
                return ResearchPriceView(series=series, status="source_unavailable")

        day, four = await asyncio.gather(price("1d"), price("4h"))
        # Freeze after the two reads, then bind all subsequent reads to those
        # immutable IDs. A concurrent publication cannot mix a new price root in.
        as_of = self.clock()
        data = ResearchWorkbench(product=product, generated_at=as_of, prices=(day, four))
        divergences, weekly = None, None
        if four.snapshot:
            kwargs = dict(
                asset=asset,
                product=product,
                as_of=as_of,
                four_hour_snapshot_id=four.snapshot.snapshot_id,
                day_snapshot_id=day.snapshot.snapshot_id if day.snapshot else None,
            )

            async def divergence():
                try:
                    return await ResearchDivergenceService(
                        self.workbench.publications, clock=lambda: as_of
                    ).read(**kwargs)
                except (ResearchDivergenceError, SQLAlchemyError, ValueError, TypeError, OSError):
                    errors.append("research_reference_divergence_unreadable")
                    return None

            async def horizon():
                if day.snapshot is None:
                    return None
                try:
                    return await read_weekly_context(
                        self.workbench.publications,
                        four.snapshot,
                        day_snapshot_id=day.snapshot.snapshot_id,
                        as_of=as_of,
                    )
                except (SQLAlchemyError, ValueError, TypeError, OSError):
                    errors.append("research_reference_weekly_unreadable")
                    return None

            divergences, weekly = await asyncio.gather(divergence(), horizon())
            if divergences and divergences.daily_status not in {"projected", "not_requested"}:
                errors.append("research_reference_daily_" + divergences.daily_status)
        complete = divergences is not None and day.snapshot is not None and not errors
        return ResearchReferenceView(
            asset=asset,
            product=product,
            status="available" if complete else "partial" if divergences else "source_unavailable",
            data=data,
            divergences=divergences,
            weekly_context=weekly,
            errors=tuple(sorted(errors)),
        )
