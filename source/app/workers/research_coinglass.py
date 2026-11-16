"""Four-asset unattended capture, independent of selected browser market."""

import asyncio
import contextlib
import logging

from app.core.config import settings
from app.services.coinglass_research import shared_coinglass_research
from app.services.refresh_jobs import refresh_job_service

ASSETS = ("BTC", "ETH", "HYPE", "OKB")
logger = logging.getLogger("uvicorn.error")


class CoinGlassResearchWorker:
    def __init__(self, service=None, jobs=None, *, initial_delay=120, poll_seconds=60):
        self.service = service
        self.jobs = jobs or refresh_job_service
        self.initial_delay = max(0, initial_delay)
        self.poll_seconds = max(1, poll_seconds)
        self._task, self._last_error = None, None

    def _service(self):
        if self.service is None:
            self.service = shared_coinglass_research()
        return self.service

    async def run_once(self):
        if (
            not settings.research_external_reads_enabled
            or not settings.research_coinglass_worker_enabled
        ):
            return []
        service, receipts = self._service(), []
        for asset in ASSETS:
            if await service.due_metrics(asset):
                receipt = service.refresh(asset, self.jobs, only_due=True)
                receipts.append(receipt)
                logger.info(
                    "research CoinGlass collector scheduled asset=%s job=%s", asset, receipt.job_id
                )
        return receipts

    async def start(self):
        if (
            not settings.research_external_reads_enabled
            or not settings.research_coinglass_worker_enabled
            or not self._service().client.configured
            or self._task is not None
            and not self._task.done()
        ):
            return
        self._last_error = None
        self._task = asyncio.create_task(self._run(), name="research-coinglass-collector")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    @property
    def status(self):
        return {
            "running": bool(self._task and not self._task.done()),
            "last_error": self._last_error,
            "scope": "coinglass_four_assets",
        }

    async def _run(self):
        # Keep the first price warmup ahead of paid-source work. Sleep does not
        # hold a database session, rate reservation or application startup.
        await asyncio.sleep(self.initial_delay)
        while True:
            try:
                await self.run_once()
                self._last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._last_error = type(error).__name__
                logger.exception("research CoinGlass collector pass failed; retry after wait")
            await asyncio.sleep(self.poll_seconds)


research_coinglass_worker = CoinGlassResearchWorker()
