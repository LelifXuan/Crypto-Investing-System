from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.router import api_router
from app.core.config import settings
from app.core.db import db_manager
from app.core.paths import app_paths, bootstrap_runtime_environment
from app.db.models.market import PageSnapshotCache
from app.middleware.local_only import LocalOnlyMiddleware
from app.repositories.auth_repository import AuthRepository
from app.repositories.bootstrap_repository import BootstrapRepository
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.bootstrap import seed_local_defaults, warm_local_market_data
from app.services.network.http_client_factory import init_network
from app.services.network.market_tls import market_tls_lifespan
from app.services.precompute import precompute_service
from app.services.trading_workspace.instrument_universe import (
    ACTIVE_REGISTRATIONS,
    RETIRED_CRYPTO_INSTRUMENT_IDS,
)
from app.services.us_stock_references import US_STOCK_IDS, ensure_us_stock_references
from app.web.router import web_router

logger = logging.getLogger(__name__)

STRATEGY_CRITICAL_WARMUP_PLAN = (
    ("strategy", ["strategy", "market_context"], ("30d", "1w", "1d", "4h", "1h", "15m")),
    ("analysis", ["analysis"], ("1w", "1d", "4h", "1h")),
    ("structure", ["structure"], ("1w", "1d", "4h", "1h")),
    ("monitoring", ["monitoring"], ("1d",)),
    ("macro", ["macro"], ("1d",)),
    ("events", ["events"], ("1d",)),
)


async def _enqueue_strategy_critical_warmup(
    instrument_ids: list[str],
    *,
    reason: str,
    priority: int,
    initial_delay_seconds: float = 0.0,
) -> None:
    if initial_delay_seconds > 0:
        await asyncio.sleep(initial_delay_seconds)
    for target_instrument_id in instrument_ids:
        for page, candidates, timeframes in STRATEGY_CRITICAL_WARMUP_PLAN:
            for timeframe in timeframes:
                await precompute_service.enqueue_hint(
                    PrecomputeHintRequest(
                        current_page=page,
                        instrument_id=target_instrument_id,
                        timeframe=timeframe,
                        reason=reason,
                        visible=False,
                        candidates=list(candidates),
                        priority=priority,
                    )
                )
    await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="btc-derivatives",
            reason=reason,
            visible=False,
            candidates=["btc_derivatives"],
            priority=priority,
        )
    )
    # Unified synthesis consumes the strategy timeframes and BTC derivatives
    # queued above. Keep it last so a cold start cannot publish an empty but
    # apparently fresh cross-validation matrix.
    for target_instrument_id in instrument_ids:
        await precompute_service.enqueue_hint(
            PrecomputeHintRequest(
                current_page="strategy",
                instrument_id=target_instrument_id,
                timeframe="1d",
                reason=reason,
                visible=False,
                candidates=["strategy_unified"],
                priority=priority,
            )
        )


async def _enqueue_research_startup_warmup() -> None:
    """Share the visible research queue; never prewarm legacy pages by default."""
    if not settings.research_external_reads_enabled:
        return
    # The landing page owns macro context, independently of any BTC strategy.
    await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="macro",
            candidates=["macro"],
            reason="startup_macro_home",
            visible=True,
            priority=2,
        )
    )
    from app.api.v1.endpoints.research import get_research_workbench
    from app.schemas.research import ResearchSeries
    from app.services.research_workbench import ASSETS, TIMEFRAMES

    workbench = get_research_workbench()
    for asset in ASSETS:
        for timeframe in TIMEFRAMES:
            workbench.refresh(ResearchSeries(asset=asset, product="SPOT", timeframe=timeframe))
    logger.info("research startup warmup: queued 8 canonical SPOT series with shared dedupe")


async def _warm_desktop_pages(refresh) -> None:
    from app.api.v1.endpoints.trading_workspace import warm_workspace_views
    from app.services.btc_derivatives.live_service import btc_derivatives_live_service
    from app.services.strategy_unified.opportunity_scanner import SCAN_INSTRUMENT_IDS

    # Include the periods linked from each workspace as well as the five
    # selectable reference-page periods. The foreground can promote these jobs.
    for timeframe, profile in (
        ("1d", "daily"),
        ("4h", "h4"),
        ("1h", None),
        ("1w", "weekly"),
        ("30d", None),
    ):
        for instrument in ACTIVE_REGISTRATIONS:
            if instrument.instrument_id not in SCAN_INSTRUMENT_IDS and (
                not profile or f"{instrument.market.value}_{profile}" not in instrument.profile_ids
            ):
                continue
            for page in ("analysis", "structure"):
                await precompute_service.enqueue_hint(
                    PrecomputeHintRequest(
                        current_page=page,
                        candidates=[page],
                        instrument_id=instrument.instrument_id,
                        timeframe=timeframe,
                        reason="startup_critical_snapshot",
                        visible=False,
                        priority=9,
                    )
                )
    if settings.btc_derivatives_live_enabled:
        try:
            published = await btc_derivatives_live_service.read_published_dashboard()
            if published is None or published.cache_state != "fresh":
                btc_derivatives_live_service.enqueue_refresh()
        except Exception:
            logger.exception("startup BTC derivatives refresh failed")
    await warm_workspace_views(refresh, db_manager)


def _should_start_worker(name: str) -> bool:
    if name == "research_coinglass" and (
        not settings.research_external_reads_enabled
        or not settings.research_coinglass_worker_enabled
        or not settings.coinglass_api_key.get_secret_value().strip()
    ):
        return False
    if name == "research_public" and (
        not settings.research_external_reads_enabled or not settings.research_public_worker_enabled
    ):
        return False
    profile = settings.worker_profile.lower()
    if profile in {"none", "off", "disabled"}:
        return False
    if profile == "desktop_light":
        enabled = {
            "precompute",
            "market_event_translation",
            "market_events_feed",
            "research_public",
            "research_coinglass",
            "trading_judgment_tracker",
        }
        return name in enabled
    if profile == "desktop_full":
        enabled = {
            "event_bus",
            "market_stream",
            "indicator_monitor",
            "market_events_feed",
            "market_event_translation",
            "precompute",
            "research_public",
            "research_coinglass",
            "trading_judgment_tracker",
        }
        return name in enabled
    return True


def _load_worker(name: str):
    if name == "research_coinglass":
        from app.workers.research_coinglass import research_coinglass_worker

        return research_coinglass_worker
    if name == "research_public":
        from app.workers.research_public import research_public_worker

        return research_public_worker
    if name == "event_bus":
        from app.events.bus import event_bus_worker

        return event_bus_worker
    if name == "market_stream":
        from app.workers.realtime_market import market_stream_worker

        return market_stream_worker
    if name == "indicator_monitor":
        from app.workers.indicator_monitor import indicator_monitor_worker

        return indicator_monitor_worker
    if name == "market_events_feed":
        from app.workers.market_events_feed import market_event_feed_worker

        return market_event_feed_worker
    if name == "market_event_translation":
        from app.workers.market_event_translation import market_event_translation_worker

        return market_event_translation_worker
    if name == "precompute":
        from app.workers.precompute_worker import precompute_worker

        return precompute_worker
    if name == "trading_judgment_tracker":
        from app.workers.trading_judgment_tracker import trading_judgment_tracker_worker

        return trading_judgment_tracker_worker
    raise KeyError(name)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Prepare local CA certificates alongside database setup. No external
    # requests are started by the TLS scope, even with workers disabled.
    async with market_tls_lifespan(), _application_lifespan(app):
        yield


@asynccontextmanager
async def _application_lifespan(app: FastAPI):
    warmup_task: asyncio.Task | None = None
    warmup_instrument_ids: list[str] | None = None
    cold_source_start = False
    research_first = settings.worker_profile.lower() == "desktop_light"
    bootstrap_runtime_environment()
    init_network()
    await db_manager.connect()
    if settings.auto_create_schema:
        await db_manager.create_schema()
        await db_manager.ensure_schema_compatibility()
    if settings.precompute_enabled:
        await db_manager.create_tables(PageSnapshotCache.__table__)
    if settings.local_auto_bootstrap_enabled:
        async with db_manager.writer_session() as session:
            market_repository = MarketRepository(session)
            instruments = await market_repository.list_instruments()
            if not instruments:
                await seed_local_defaults(
                    BootstrapRepository(session),
                    market_repository,
                    AuthRepository(session),
                )
                instruments = await market_repository.list_instruments()
            active_ids = [
                item.instrument_id
                for item in instruments
                if item.instrument_id not in RETIRED_CRYPTO_INSTRUMENT_IDS
                and item.instrument_id not in US_STOCK_IDS
            ]
            if active_ids:
                default_id = "btc-usdt-perp" if "btc-usdt-perp" in active_ids else active_ids[0]
                warmup_instrument_ids = (
                    active_ids if settings.local_bootstrap_warmup_all_instruments else [default_id]
                )
                cold_source_start = not bool(
                    await market_repository.list_candles(warmup_instrument_ids[0], "1d", limit=1)
                )
        # Existing local databases skip seed_defaults. Add only missing stock
        # identities after the catalog read session has been closed.
        await ensure_us_stock_references(db_manager)
    worker_names = [
        ("research_public", "research_public"),
        ("research_coinglass", "research_coinglass"),
        ("event_bus", "event_bus"),
        ("market_stream", "market_stream"),
        ("indicator_monitor", "indicator_monitor"),
        ("market_events_feed", "market_events_feed"),
        ("market_event_translation", "market_event_translation"),
        ("precompute", "precompute"),
        # J1（C67）：判断后台追踪。它只读已闭合 K 线 + 追加结果事实，不抓源、
        # 不发布、不改写历史；页面关掉也继续推进，重启由游标补偿恢复。
        ("trading_judgment_tracker", "trading_judgment_tracker"),
    ]

    from app.services.trading_workspace.publication import WorkspaceRefreshService

    # GETs can also launch targeted refreshes when automatic warmup is off.
    # Keep their handles in this application lifespan, including on shutdown.
    page_warmup = None
    workspace_refresh = WorkspaceRefreshService(database=db_manager)
    app.state.workspace_refresh = workspace_refresh
    warm_workspace = (
        _should_start_worker("precompute")
        and settings.precompute_enabled
        and settings.local_bootstrap_warmup_enabled
        and settings.research_external_reads_enabled
    )
    if warm_workspace:
        # Before accepting GETs, release dedupe keys left active by a killed process.
        await workspace_refresh.recover_interrupted()

    async def start_workers(names=worker_names) -> None:
        for profile_key, worker_name in names:
            if _should_start_worker(profile_key):
                try:
                    await _load_worker(profile_key).start()
                    logger.info("worker %s: started", worker_name)
                except Exception:
                    logger.exception("worker %s: failed to start", worker_name)
            else:
                logger.info(
                    "worker %s: skipped (profile=%s)",
                    worker_name,
                    settings.worker_profile,
                )

    if cold_source_start and settings.local_bootstrap_warmup_enabled and not research_first:
        # Public research does not depend on legacy Gate candles or strategy
        # warmup. Its network and small writer transactions can start now.
        await start_workers([entry for entry in worker_names if entry[0] == "research_public"])
        logger.info("cold source database detected; deferring workers until source warmup")
    else:
        await start_workers()
    logger.info(
        "startup complete: profile=%s workers=%d warmup=%s",
        settings.worker_profile,
        sum(1 for k, _ in worker_names if _should_start_worker(k)),
        bool(warmup_instrument_ids),
    )
    if research_first and settings.local_bootstrap_warmup_enabled:
        warmup_task = asyncio.create_task(
            _enqueue_research_startup_warmup(), name="startup-research-warmup"
        )
    elif (
        settings.worker_profile.lower() not in {"none", "off", "disabled"}
        and settings.local_auto_bootstrap_enabled
        and settings.local_bootstrap_warmup_enabled
        and warmup_instrument_ids
    ):

        async def run_startup_warmup(instrument_ids: list[str]) -> None:
            await _enqueue_strategy_critical_warmup(
                instrument_ids,
                reason="startup_critical_snapshot",
                priority=3,
                initial_delay_seconds=1.0,
            )
            if cold_source_start:
                for target_instrument_id in instrument_ids:
                    # A genuinely cold database has no candles for queued
                    # analysis/strategy work. Rebuild sources before allowing
                    # any derived writer worker to consume the queue.
                    async with db_manager.writer_session() as session:
                        await warm_local_market_data(
                            MarketRepository(session), target_instrument_id
                        )
                await start_workers(
                    [entry for entry in worker_names if entry[0] != "research_public"]
                )
            else:
                await asyncio.sleep(45)
            for target_instrument_id in instrument_ids:
                await precompute_service.enqueue_hint(
                    PrecomputeHintRequest(
                        current_page="strategy",
                        instrument_id=target_instrument_id,
                        timeframe="1d",
                        reason="startup_strategy_snapshot_finalize",
                        visible=False,
                        candidates=["strategy_unified"],
                        priority=2,
                    )
                )

        warmup_task = asyncio.create_task(
            run_startup_warmup(warmup_instrument_ids),
            name="startup-market-warmup",
        )
    if warm_workspace:
        page_warmup = asyncio.create_task(
            _warm_desktop_pages(workspace_refresh), name="startup-page-refresh"
        )
    from app.services.spot_quote import SpotQuoteService

    app.state.spot_quotes = SpotQuoteService()
    try:
        yield
    finally:
        try:
            await app.state.spot_quotes.shutdown()
        except Exception:
            logger.exception("spot quote shutdown failed")
        del app.state.spot_quotes
        if page_warmup is not None:
            page_warmup.cancel()
            try:
                await page_warmup
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("desktop startup refresh failed")
        await workspace_refresh.shutdown()
        del app.state.workspace_refresh
        if warmup_task is not None:
            warmup_task.cancel()
            with suppress(asyncio.CancelledError):
                await warmup_task
        for worker_name in (
            "research_coinglass",
            "research_public",
            "precompute",
            "market_event_translation",
            "market_events_feed",
            "indicator_monitor",
            "market_stream",
            "event_bus",
            "trading_judgment_tracker",
        ):
            with suppress(Exception):
                await _load_worker(worker_name).stop()
        from app.services.refresh_jobs import refresh_job_service

        await refresh_job_service.shutdown()
        await db_manager.disconnect()


def create_app(*, enable_lifespan: bool = True) -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.app_debug,
        lifespan=lifespan if enable_lifespan else None,
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url="/redoc" if settings.enable_docs else None,
        openapi_url="/openapi.json" if settings.enable_openapi else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(LocalOnlyMiddleware)

    app.include_router(api_router)
    app.include_router(web_router)

    from app.core.http_cache import revalidate_frontend

    app.middleware("http")(revalidate_frontend)

    app.mount("/static", StaticFiles(directory=str(app_paths.static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/monitoring-page")

    return app


app = create_app()
