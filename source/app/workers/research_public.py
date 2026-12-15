"""Low-frequency public collection through the same source-deduped jobs as REST."""

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.db import db_manager
from app.core.paths import app_paths
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.services.refresh_jobs import refresh_job_service
from app.services.research_eth_staking import ETHStakingService
from app.services.research_eth_withdrawals import ETHWithdrawalService
from app.services.research_evidence import PUBLIC_SOURCES, PUBLIC_TTLS, ResearchEvidenceService
from app.services.research_macro import ResearchMacroService

logger = logging.getLogger("uvicorn.error")


def next_public_refresh(asset, attempt, now):
    if not attempt:
        return now
    try:
        checked = datetime.fromisoformat(attempt["checked_at"])
        if checked.tzinfo is None or checked > now:
            return now
    except (ValueError, KeyError, TypeError):
        return now
    interval = PUBLIC_TTLS[asset]
    if attempt.get("status") == "source_unavailable":
        # Slower unattended retry; an expired verified address needs renewed
        # evidence, not repeated network traffic. No market direction follows.
        interval = (
            timedelta(days=1)
            if attempt.get("error_code") == ("assistance_address_verification_expired")
            else timedelta(minutes=5)
        )
    return checked + interval


class PublicResearchWorker:
    def __init__(
        self,
        service=None,
        jobs=None,
        *,
        clock=None,
        poll_seconds=60,
        macro_service=None,
        collect_macro=True,
        staking_service=None,
        collect_staking=True,
        withdrawal_service=None,
        collect_withdrawals=True,
        cpi_service=None,
        collect_cpi=False,
        market_quote_service=None,
        collect_market_quotes=False,
        native_oi_service=None,
        collect_native_oi=False,
        equity_service=None,
        collect_equity=False,
    ):
        self.service = service
        self.jobs = jobs or refresh_job_service
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.poll_seconds = max(1, poll_seconds)
        self.macro_service = macro_service
        self.collect_macro = collect_macro
        self.staking_service, self.collect_staking = staking_service, collect_staking
        self.withdrawal_service, self.collect_withdrawals = withdrawal_service, collect_withdrawals
        self.cpi_service, self.collect_cpi = cpi_service, collect_cpi
        self.market_quote_service = market_quote_service
        self.collect_market_quotes = collect_market_quotes
        self.native_oi_service = native_oi_service
        self.collect_native_oi = collect_native_oi
        self.equity_service = equity_service
        self.collect_equity = collect_equity
        self._task = None
        self._last_error = None

    def _service(self):
        if self.service is None:
            self.service = ResearchEvidenceService(
                db_manager, ResearchDocumentStore(app_paths.data_dir / "research" / "documents")
            )
        return self.service

    async def start(self):
        if (
            not settings.research_public_worker_enabled
            or not settings.research_external_reads_enabled
            or self._task is not None
            and not self._task.done()
        ):
            return
        self._last_error = None
        self._task = asyncio.create_task(self._run(), name="research-public-collector")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.collect_equity and self.equity_service is not None:
            await self.equity_service.stop(self.jobs)

    @property
    def status(self):
        return {
            "running": bool(self._task and not self._task.done()),
            "last_error": self._last_error,
            "equity_flow": self.equity_service.status
            if self.equity_service is not None
            else {
                "enabled": bool(
                    self.collect_equity
                    and settings.research_public_worker_enabled
                    and settings.research_external_reads_enabled
                )
            },
            "native_oi": self.native_oi_service.status
            if self.native_oi_service is not None
            else {
                "enabled": bool(
                    self.collect_native_oi
                    and settings.btc_derivatives_live_enabled
                    and settings.research_external_reads_enabled
                    and settings.research_public_worker_enabled
                )
            },
            "scope": "public_eth_hype_macro_staking_and_withdrawals"
            if self.collect_withdrawals
            else "public_eth_hype_macro_and_staking_state"
            if self.collect_staking
            else "public_eth_hype_and_macro"
            if self.collect_macro
            else "public_eth_hype_only",
        }

    async def run_once(self):
        if (
            not settings.research_external_reads_enabled
            or not settings.research_public_worker_enabled
        ):
            return []
        jobs = []
        try:
            await self._run_sources(jobs)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._schedule_samples(jobs)
            raise
        await self._schedule_samples(jobs)
        return jobs

    async def _schedule_samples(self, jobs):
        await self._schedule_native_oi(jobs)
        if not self.collect_equity:
            return
        try:
            if self.equity_service is None:
                from app.services.equity_flow_collection import EquityFlowCollector

                self.equity_service = EquityFlowCollector(clock=self.clock)
            receipt = await self.equity_service.refresh_if_due(self.jobs)
            if receipt is not None:
                jobs.append(receipt)
        except Exception:
            logger.exception("Equity flow scheduling failed; other sources continue")

    async def _schedule_native_oi(self, jobs):
        if not self.collect_native_oi:
            return
        try:
            if self.native_oi_service is None:
                from app.services.btc_derivatives.native_oi_sampling import NativeOiSampler

                self.native_oi_service = NativeOiSampler(clock=self.clock)
            receipt = await self.native_oi_service.refresh_if_due(self.jobs)
            if receipt is not None:
                jobs.append(receipt)
        except Exception:
            logger.exception("BTC native OI scheduling failed; other sources continue")

    async def _run_sources(self, jobs):
        service, now = self._service(), self.clock()
        for asset, source in PUBLIC_SOURCES.items():
            async with service.database.session_factory() as session:
                attempt = await ResearchRepository(session).source_attempt_as_of(source, as_of=now)
            if next_public_refresh(asset, attempt, now) <= now:
                receipt = service.refresh(self.jobs, asset=asset)
                jobs.append(receipt)
                logger.info("research collector scheduled source=%s job=%s", source, receipt.job_id)
        if self.collect_macro and self.collect_market_quotes:
            if self.market_quote_service is None:
                from app.services.macro.market_quotes import DxyQuoteCollector

                self.market_quote_service = DxyQuoteCollector(service.database, clock=self.clock)
            try:
                receipt = await self.market_quote_service.refresh_if_due(self.jobs)
                if receipt is not None:
                    jobs.append(receipt)
            except Exception:
                logger.exception("DXY quote scheduling failed; other sources continue")
        if self.collect_macro and self.collect_cpi:
            if self.cpi_service is None:
                from app.services.macro.cpi_collector import CpiOverviewCollector

                self.cpi_service = CpiOverviewCollector(service.database, clock=self.clock)
            try:
                receipt = await self.cpi_service.refresh_if_due(self.jobs)
                if receipt is not None:
                    jobs.append(receipt)
            except Exception:
                logger.exception("CPI overview scheduling failed; other sources continue")
        if self.collect_macro:
            if self.macro_service is None:
                self.macro_service = ResearchMacroService(
                    service.database, service.documents, clock=self.clock
                )
            view = await self.macro_service.view(self.jobs, allow_refresh=True)
            for source in view.sources:
                if source.refresh_job_id:
                    receipt = self.jobs.status(source.refresh_job_id)
                    if receipt.status != "missing":
                        jobs.append(receipt)
                    logger.info(
                        "research collector scheduled source=%s job=%s",
                        source.source,
                        source.refresh_job_id,
                    )
        if self.collect_staking:
            if self.staking_service is None:
                self.staking_service = ETHStakingService(
                    service.database, service.documents, clock=self.clock
                )
            view = await self.staking_service.view("ETH", self.jobs, allow_refresh=True)
            if view.refresh_job_id:
                receipt = self.jobs.status(view.refresh_job_id)
                if receipt.status != "missing":
                    jobs.append(receipt)
                logger.info(
                    "research collector scheduled source=eth_staking job=%s", view.refresh_job_id
                )
        if self.collect_withdrawals:
            if self.withdrawal_service is None:
                self.withdrawal_service = ETHWithdrawalService(
                    service.database, service.documents, clock=self.clock
                )
            view = await self.withdrawal_service.view("ETH", self.jobs, allow_refresh=True)
            if view.refresh_job_id:
                receipt = self.jobs.status(view.refresh_job_id)
                if receipt.status != "missing":
                    jobs.append(receipt)
                logger.info(
                    "research collector scheduled source=eth_withdrawals job=%s",
                    view.refresh_job_id,
                )
        return jobs

    async def _run(self):
        while True:
            try:
                await self.run_once()
                self._last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = type(exc).__name__
                logger.exception("research collector pass failed; retry after bounded wait")
            await asyncio.sleep(self.poll_seconds)


research_public_worker = PublicResearchWorker(
    collect_cpi=True, collect_market_quotes=True, collect_native_oi=True, collect_equity=True
)
