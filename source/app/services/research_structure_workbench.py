"""One tracked job per market: published source -> complete structural publication.

The HTTP read uses compact records only. Sources/archives/CPU are handled by the
tracked operation outside writer transactions. Existing source jobs are awaited
through their stable dedupe key; consumers never receive a fake empty decision.
"""

import asyncio
from datetime import datetime, timedelta, timezone

from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.schemas.research_structure_view import ResearchStructureView
from app.services.research_swing_publication import SwingPublicationService

STRUCTURE_REFRESH_TIMEOUT_SECONDS = 180
SOURCE_REFRESH_TIMEOUT_SECONDS = 90


class ResearchStructureError(ValueError):
    def __init__(self, code, status=503):
        self.code, self.status = code, status
        super().__init__(code)


class ResearchStructureWorkbench:
    def __init__(self, market):
        self.market = market
        self.publications = SwingPublicationService(
            market.publications.database,
            market.publications,
            SwingCheckpointStore(market.publications.documents),
            include_structure=True,
        )
        self._read_limit = asyncio.Semaphore(3)
        self._latest_jobs = {}

    def refresh(self, series):
        receipt = None

        def report(phase, progress):
            if receipt is not None:
                self.market.jobs.report(receipt.job_id, phase=phase, progress=progress)

        async def run():
            source = await self.market.price(series, schedule_refresh=False)
            current = await self.publications.read(series)
            result = None
            if source.snapshot is not None and (
                current.publication is None
                or current.publication.structure is None
                or current.publication.price_snapshot_id != source.snapshot.snapshot_id
            ):
                # Publish a complete LKG scope before a possibly slow live
                # retrieval. The view continues to report its source as stale.
                report("building_structure", 20)
                result = await self.publications.refresh(
                    series, progress=lambda phase, value: report(phase, 20 + value * 15 // 100)
                )
            source_recent = bool(
                source.checked_at
                and datetime.now(timezone.utc) - source.checked_at < timedelta(seconds=60)
            )
            if source.status != "ready" and self.market.allow_external_reads and not source_recent:
                report("waiting_source", 40)
                source_job = self.market.refresh(series)
                finished = await self.market.jobs.wait(
                    source_job.job_id, timeout_seconds=SOURCE_REFRESH_TIMEOUT_SECONDS
                )
                if finished.status in {"queued", "running"}:
                    raise ResearchStructureError("structure_source_deadline")
                if finished.status != "success":
                    raise ResearchStructureError("structure_source_unavailable")
                result = None
            if result is None:
                report("building_structure", 70)
                result = await self.publications.refresh(
                    series, progress=lambda phase, value: report(phase, 60 + value * 35 // 100)
                )
            report("published", 95)
            return {"snapshot_id": result.publication.snapshot_id}

        async def operation():
            try:
                async with asyncio.timeout(STRUCTURE_REFRESH_TIMEOUT_SECONDS):
                    return await run()
            except TimeoutError as error:
                raise ResearchStructureError("structure_refresh_deadline") from error

        receipt = self.market.jobs.enqueue(
            scope="research_structure",
            dedupe_key=f"research-structure-v1:{series.key}",
            operation=operation,
        )
        self._latest_jobs[series.key] = receipt.job_id
        return receipt

    async def read(
        self, series, *, expected_price_snapshot_id=None, schedule_refresh=True, now=None
    ):
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("structure_view_requires_aware_time")
        now = now.astimezone(timezone.utc)
        async with self._read_limit:
            source = await self.market.price(series, now=now, schedule_refresh=False)
            published = await self.publications.read(series)
        source_id = source.snapshot.snapshot_id if source.snapshot else None
        if expected_price_snapshot_id is not None and expected_price_snapshot_id != source_id:
            raise ResearchStructureError("structure_price_snapshot_changed", 409)
        item = published.publication
        if item is not None and item.structure is None:
            item = None
        if (
            expected_price_snapshot_id is not None
            and item is not None
            and item.price_snapshot_id != expected_price_snapshot_id
        ):
            # A pinned price window cannot receive a different window's chart
            # evidence. Unpinned readers may retain same-market LKG explicitly.
            item = None
        matching = bool(
            item
            and item.price_snapshot_id == source_id
            and published.head
            and (published.head.source_attempt_id == source.change_attempt_id)
        )
        compute_missing = not matching or published.status == "last_known_good"
        source_stale = source.status != "ready"
        source_recent = bool(source.checked_at and now - source.checked_at < timedelta(seconds=60))
        effective = published.availability_attempt or published.attempt
        failed_source_matches = bool(effective and effective.price_snapshot_id == source_id)
        backoff = bool(
            effective
            and failed_source_matches
            and effective.status == "unavailable"
            and (now - effective.checked_at < timedelta(seconds=60))
        )
        last_job = (
            self.market.jobs.status(self._latest_jobs[series.key])
            if series.key in self._latest_jobs
            else None
        )
        failed_job = bool(
            last_job
            and (compute_missing or source_stale)
            and last_job.status == "failed"
            and last_job.completed_at
            and (source.checked_at is None or last_job.completed_at >= source.checked_at)
            and (published.attempt is None or last_job.completed_at >= published.attempt.checked_at)
        )
        backoff = backoff or bool(
            failed_job and now - last_job.completed_at < timedelta(seconds=60)
        )
        receipt = (
            self.refresh(series)
            if schedule_refresh
            and not backoff
            and (
                compute_missing
                or source_stale
                and self.market.allow_external_reads
                and not source_recent
            )
            else None
        )
        status = (
            "ready"
            if matching and not source_stale and published.status == "ready"
            else (
                "building"
                if item is None and receipt
                else "source_unavailable"
                if item is None
                else "stale_revalidating"
                if receipt
                else "stale"
            )
        )
        return ResearchStructureView(
            series=series,
            status=status,
            snapshot=item,
            refresh=receipt,
            source_price_snapshot_id=source_id,
            checked_at=effective.checked_at if effective else None,
            source_error_code=(
                published.error_code
                if failed_source_matches or published.error_code == "swing_stored_record_invalid"
                else None
            )
            or source.source_error_code
            or ("structure_refresh_failed" if failed_job else None),
        )
