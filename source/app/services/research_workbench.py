"""A bounded, read-only projection plus tracked targeted refresh scheduling."""

import asyncio
from datetime import datetime, timedelta, timezone

from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchSeries
from app.schemas.research_price import ResearchPriceView, ResearchWorkbench
from app.services.refresh_jobs import RefreshJobService
from app.services.research_price import FORMULA_VERSION
from app.services.research_publication import ResearchPublicationService
from app.services.research_technical import trend_systems

ASSETS = ("BTC", "ETH", "HYPE", "OKB")
TIMEFRAMES = ("1d", "4h")


class ResearchWorkbenchService:
    def __init__(
        self,
        publications: ResearchPublicationService,
        jobs: RefreshJobService,
        *,
        allow_external_reads: bool = True,
    ):
        self.publications = publications
        self.jobs = jobs
        self.allow_external_reads = allow_external_reads
        self._read_limit = asyncio.Semaphore(3)
        self._structures = None

    @property
    def structures(self):
        # No off-page construction or collection. The explicit structure read
        # shares this market's source publisher and existing targeted job queue.
        if self._structures is None:
            from app.services.research_structure_workbench import ResearchStructureWorkbench

            self._structures = ResearchStructureWorkbench(self)
        return self._structures

    def refresh(self, series: ResearchSeries):
        receipt = None

        def report(phase, progress):
            if receipt:
                self.jobs.report(receipt.job_id, phase=phase, progress=progress)

        async def operation():
            if not self.allow_external_reads:
                at = datetime.now(timezone.utc)
                async with self.publications.database.writer_session() as session:
                    await ResearchRepository(session).append_source_attempt(
                        series.key,
                        {
                            "status": "source_unavailable",
                            "checked_at": at.isoformat(),
                            "error_code": "research_external_reads_disabled",
                            "fact_count": None,
                        },
                        at=at,
                    )
                raise ResearchSourceError("research_external_reads_disabled")
            return await self.publications.refresh(series, progress=report)

        receipt = self.jobs.enqueue(
            scope="research_price",
            dedupe_key=f"research-refresh:{series.key}",
            operation=operation,
        )
        return receipt

    async def price(
        self,
        series: ResearchSeries,
        *,
        now: datetime | None = None,
        schedule_refresh: bool = True,
    ) -> ResearchPriceView:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("research_view_requires_aware_time")
        now = now.astimezone(timezone.utc)
        async with self._read_limit:
            snapshot, meta = await self.publications.read(series)
            async with self.publications.database.session_factory() as session:
                attempt = await ResearchRepository(session).source_attempt_as_of(
                    series.key, as_of=now
                )
        failure = attempt if attempt and attempt.get("status") == "source_unavailable" else None
        checked = datetime.fromisoformat(attempt["checked_at"]) if attempt else None
        backoff = bool(failure and checked and now - checked < timedelta(seconds=60))
        expires = datetime.fromisoformat(meta["expires_at"]) if meta.get("expires_at") else None
        # Allow the provider 90 seconds to publish a just-closed bar; never call
        # a successfully retrieved but old series current merely due to TTL.
        expected_close_ms = (
            (int(now.timestamp() * 1000) - 90_000) // series.duration_ms
        ) * series.duration_ms
        stale = bool(
            snapshot
            and (
                expires is None
                or expires <= now
                or snapshot.analysis.event_time_ms < expected_close_ms
                or snapshot.analysis.formula_version != FORMULA_VERSION
                or failure
            )
        )
        receipt = (
            self.refresh(series)
            if schedule_refresh and (snapshot is None or stale) and not backoff
            else None
        )
        status = "ready"
        if snapshot is None:
            status = "building" if receipt else "source_unavailable"
        elif stale:
            status = "stale_revalidating" if receipt else "stale"
        return ResearchPriceView(
            series=series,
            status=status,
            snapshot=snapshot,
            refresh=receipt,
            source_error_code=failure.get("error_code")
            if failure
            else meta.get("cache_error_code"),
            checked_at=checked,
            change_attempt_id=meta.get("change_attempt_id") if snapshot else None,
            trend_systems=trend_systems(snapshot.analysis) if snapshot else None,
        )

    async def workbench(self, product: str = "SPOT") -> ResearchWorkbench:
        series = [
            ResearchSeries(asset=asset, product=product, timeframe=timeframe)
            for asset in ASSETS
            for timeframe in TIMEFRAMES
        ]
        prices = await asyncio.gather(*(self.price(item) for item in series))
        return ResearchWorkbench(
            product=product, generated_at=datetime.now(timezone.utc), prices=prices
        )
