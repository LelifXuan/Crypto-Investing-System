"""Same published inputs as participation traces, projected into compact price-pair evidence."""

import asyncio

from app.schemas.research_participation_comparison import (
    ParticipationComparisonContext,
    ParticipationInputReference,
)
from app.services.research_participation import digest
from app.services.research_participation_comparison import comparison_frame, comparison_limits
from app.services.research_participation_reader import (
    ResearchParticipationError,
    ResearchParticipationService,
)


class ResearchParticipationComparisonService:
    def __init__(self, publications, *, clock=None):
        self.reader = ResearchParticipationService(publications, clock=clock)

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
        spot_attempt_id=None,
        swap_attempt_id=None,
        oi_attempt_id=None,
    ):
        try:
            comparison_limits(limit, expiry_bars)
        except ValueError as exc:
            raise ResearchParticipationError(str(exc)) from exc
        loaded = await self.reader.load(
            asset=asset,
            product=product,
            as_of=as_of,
            four_hour_snapshot_id=four_hour_snapshot_id,
            day_snapshot_id=day_snapshot_id,
            spot_attempt_id=spot_attempt_id,
            swap_attempt_id=swap_attempt_id,
            oi_attempt_id=oi_attempt_id,
        )

        async def project(snapshot, history):
            return await asyncio.to_thread(
                comparison_frame,
                snapshot,
                history,
                loaded.spot,
                loaded.swap,
                loaded.oi,
                as_of=loaded.as_of,
                limit=limit,
                expiry_bars=expiry_bars,
            )

        try:
            four = await project(loaded.four, loaded.history)
        except (ValueError, TypeError, OSError) as exc:
            raise ResearchParticipationError(
                "research_participation_comparison_unreadable", 503
            ) from exc
        daily, status = None, loaded.daily_status
        if loaded.day_history is not None:
            try:
                daily = await project(loaded.day, loaded.day_history)
            except (ValueError, TypeError, OSError):
                status = "unreadable"
        references = {
            kind: ParticipationInputReference(
                source=getattr(loaded, kind).source,
                input_hash=digest(getattr(loaded, kind).model_dump(mode="json")),
            )
            for kind in ("spot", "swap", "oi")
        }
        return ParticipationComparisonContext(
            as_of=loaded.as_of,
            asset=asset,
            product=product,
            four_hour=four,
            daily=daily,
            daily_status=status,
            **references,
        )
