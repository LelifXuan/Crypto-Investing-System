"""Focused research REST surface. No execution or legacy strategy mutation."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.api.v1.endpoints.research_classic_models import make_classic_model_router
from app.api.v1.endpoints.research_compression import make_compression_router
from app.api.v1.endpoints.research_compression_episodes import make_compression_episode_router
from app.api.v1.endpoints.research_diagnostic_executions import make_diagnostic_execution_router
from app.api.v1.endpoints.research_diagnostic_inputs import make_diagnostic_input_router
from app.api.v1.endpoints.research_diagnostics import make_diagnostic_router
from app.api.v1.endpoints.research_divergence import make_divergence_router
from app.api.v1.endpoints.research_divergence_evolution import make_divergence_evolution_router
from app.api.v1.endpoints.research_eth_staking import make_eth_staking_router
from app.api.v1.endpoints.research_eth_withdrawals import make_eth_withdrawal_router
from app.api.v1.endpoints.research_experiment_catalog import make_experiment_catalog_router
from app.api.v1.endpoints.research_experiment_opportunities import (
    make_experiment_opportunity_router,
)
from app.api.v1.endpoints.research_experiment_results import make_experiment_result_router
from app.api.v1.endpoints.research_experiments import make_experiment_router
from app.api.v1.endpoints.research_liquidity import make_liquidity_router
from app.api.v1.endpoints.research_macro import make_macro_router
from app.api.v1.endpoints.research_onchain import make_onchain_router
from app.api.v1.endpoints.research_participation import make_participation_router
from app.api.v1.endpoints.research_plans import make_plan_router
from app.api.v1.endpoints.research_readings import make_reading_router
from app.api.v1.endpoints.research_reference import make_reference_router
from app.api.v1.endpoints.research_strategies import make_strategy_router
from app.api.v1.endpoints.research_structure import make_structure_router
from app.core.config import settings
from app.core.db import db_manager
from app.core.paths import app_paths
from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.refresh import RefreshReceipt
from app.schemas.research import (
    CoinGlassEvidenceView,
    ResearchCandle,
    ResearchEvidenceView,
    ResearchSeries,
)
from app.schemas.research_calendar import ResearchCalendarView
from app.schemas.research_changes import ResearchPriceChanges
from app.schemas.research_history import HistoryAsset, HistoryFamily, ResearchEvidencePage
from app.schemas.research_market_overview import ResearchMarketOverview
from app.schemas.research_observations import ResearchSnapshotObservations
from app.schemas.research_price import (
    ResearchChart,
    ResearchPriceSnapshot,
    ResearchRefreshRequest,
    ResearchRefreshResponse,
    ResearchWorkbench,
)
from app.schemas.research_public import (
    PublicDocumentPreview,
    PublicEvidenceVerification,
    PublicSourceAttempt,
)
from app.services.coinglass_research import CoinGlassResearchService, shared_coinglass_research
from app.services.refresh_jobs import refresh_job_service
from app.services.research_calendar import research_calendar
from app.services.research_changes import ResearchChangesError, published_changes
from app.services.research_chart import build_research_chart
from app.services.research_evidence import ResearchEvidenceService
from app.services.research_history import ResearchEvidenceHistoryService, ResearchHistoryError
from app.services.research_market_overview import read_market_overview
from app.services.research_observations import ResearchObservationError, ResearchObservationService
from app.services.research_publication import ResearchPublicationService
from app.services.research_workbench import ASSETS, TIMEFRAMES, ResearchWorkbenchService

router = APIRouter(prefix="/research", tags=["research"])
_publications = ResearchPublicationService(
    db_manager, ResearchDocumentStore(app_paths.data_dir / "research" / "documents")
)
_workbench = ResearchWorkbenchService(
    _publications,
    refresh_job_service,
    allow_external_reads=settings.research_external_reads_enabled,
)
_chart_limit = asyncio.Semaphore(3)
_coinglass = shared_coinglass_research()


def get_research_workbench() -> ResearchWorkbenchService:
    return _workbench


@router.get("/market-overview", response_model=ResearchMarketOverview)
async def get_market_overview(
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Read published OKX SPOT UTC days; no source calls, jobs or indicator builds."""
    return await read_market_overview(workbench.publications)


def get_coinglass_research() -> CoinGlassResearchService:
    return _coinglass


def get_public_research(
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
) -> ResearchEvidenceService:
    return ResearchEvidenceService(
        workbench.publications.database, workbench.publications.documents
    )


router.include_router(make_plan_router(get_research_workbench))
router.include_router(make_strategy_router(get_research_workbench))
router.include_router(make_experiment_router(get_research_workbench))
router.include_router(make_diagnostic_router(get_research_workbench))
router.include_router(make_diagnostic_execution_router(get_research_workbench))
router.include_router(make_diagnostic_input_router(get_research_workbench))
router.include_router(make_experiment_catalog_router(get_research_workbench))
router.include_router(make_experiment_opportunity_router(get_research_workbench))
router.include_router(make_experiment_result_router(get_research_workbench))
router.include_router(make_reading_router(get_research_workbench))
router.include_router(make_liquidity_router(get_research_workbench))
router.include_router(make_onchain_router(get_research_workbench))
router.include_router(make_eth_staking_router(get_research_workbench))
router.include_router(make_eth_withdrawal_router(get_research_workbench))
router.include_router(make_macro_router(get_research_workbench))
router.include_router(make_classic_model_router(get_research_workbench))
router.include_router(make_divergence_router(get_research_workbench))
router.include_router(make_divergence_evolution_router(get_research_workbench))
router.include_router(make_compression_router(get_research_workbench))
router.include_router(make_compression_episode_router(get_research_workbench))
router.include_router(make_participation_router(get_research_workbench))
router.include_router(make_reference_router(get_research_workbench))
router.include_router(make_structure_router(get_research_workbench))


_changes_limit = asyncio.Semaphore(3)
_observations_limit = asyncio.Semaphore(3)


@router.get(
    "/calendar",
    response_model=ResearchCalendarView,
    summary="Read known official schedules; no releases, expectations, refresh or DB writes",
)
async def get_research_calendar(
    as_of: datetime | None = None,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchCalendarView:
    try:
        return research_calendar(as_of=as_of)
    except ValueError as exc:
        if str(exc) == "research_calendar_cutoff_not_known":
            raise HTTPException(422, detail=str(exc)) from exc
        raise HTTPException(503, detail="research_calendar_source_unavailable") from exc
    except (OSError, KeyError, TypeError) as exc:
        raise HTTPException(503, detail="research_calendar_source_unavailable") from exc


@router.get(
    "/observations/{asset}",
    response_model=ResearchSnapshotObservations,
    summary="Read exact closed 4H comparisons and structural retests at a fixed known cutoff",
)
async def get_research_observations(
    asset: Literal["BTC", "ETH", "HYPE", "OKB"],
    product: Literal["SPOT", "SWAP"],
    snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
    as_of: datetime = Query(),
    include_context: bool = Query(False),
    include_historical: bool = Query(False),
    include_momentum: bool = Query(False),
    include_classic: bool = Query(False),
    include_indicator_context: bool = Query(False),
    include_horizons: bool = Query(False),
    day_snapshot_id: str | None = Query(default=None, pattern=r"^research-price:[0-9a-f]{64}$"),
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchSnapshotObservations:
    async with _observations_limit:
        try:
            return await ResearchObservationService(workbench.publications).read(
                asset=asset,
                product=product,
                snapshot_id=snapshot_id,
                as_of=as_of,
                include_context=include_context,
                include_historical=include_historical,
                include_momentum=include_momentum,
                include_classic=include_classic,
                include_indicator_context=include_indicator_context,
                include_horizons=include_horizons,
                day_snapshot_id=day_snapshot_id,
            )
        except ResearchObservationError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, detail="research_observation_store_unavailable") from exc


@router.get(
    "/evidence-history/{asset}",
    response_model=ResearchEvidencePage,
    summary="Page immutable evidence at a fixed known-time cutoff without refreshing sources",
)
async def get_evidence_history(
    asset: HistoryAsset,
    family: HistoryFamily,
    as_of: datetime | None = None,
    cursor: str | None = Query(None, min_length=1, max_length=1024),
    limit: int = Query(100, ge=1, le=200),
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchEvidencePage:
    try:
        return await ResearchEvidenceHistoryService(workbench.publications.database).page(
            asset=asset, family=family, as_of=as_of, cursor=cursor, limit=limit
        )
    except ResearchHistoryError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc


@router.get("/price-changes/{attempt_id}", response_model=ResearchPriceChanges)
async def get_price_changes(
    attempt_id: str,
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchPriceChanges:
    try:
        async with _changes_limit:
            return await published_changes(workbench.publications, attempt_id)
    except ResearchChangesError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc


@router.get(
    "/coinglass/{asset}",
    response_model=CoinGlassEvidenceView,
    summary="Read independently published CoinGlass evidence and endpoint permissions",
)
async def get_coinglass_evidence(
    asset: Literal["BTC", "ETH", "HYPE", "OKB"],
    as_of: datetime | None = Query(None),
    service: CoinGlassResearchService = Depends(get_coinglass_research),
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> CoinGlassEvidenceView:
    try:
        return await service.view(asset, workbench.jobs, as_of=as_of)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/coinglass/{asset}/refresh", response_model=RefreshReceipt, status_code=202)
async def refresh_coinglass_evidence(
    asset: Literal["BTC", "ETH", "HYPE", "OKB"],
    service: CoinGlassResearchService = Depends(get_coinglass_research),
    workbench: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> RefreshReceipt:
    return service.refresh(asset, workbench.jobs, force=True)


@router.get(
    "/evidence/{asset}",
    response_model=ResearchEvidenceView,
    summary="Read latest asset-scoped public facts and track background source refresh",
)
async def get_research_evidence(
    asset: Literal["BTC", "ETH", "HYPE", "OKB"],
    as_of: datetime | None = Query(None),
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    evidence: ResearchEvidenceService = Depends(get_public_research),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchEvidenceView:
    try:
        return await evidence.view(
            asset,
            service.jobs,
            as_of=as_of,
            allow_refresh=settings.research_external_reads_enabled,
        )
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.get(
    "/workbench",
    response_model=ResearchWorkbench,
    summary="Read eight published daily/4H slots; track refresh jobs for missing or stale inputs",
)
async def get_research_workbench_view(
    product: Literal["SPOT", "SWAP"] = "SPOT",
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchWorkbench:
    return await service.workbench(product)


@router.post("/evidence/{asset}/refresh", response_model=RefreshReceipt, status_code=202)
async def refresh_research_evidence(
    asset: Literal["ETH", "HYPE"],
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    evidence: ResearchEvidenceService = Depends(get_public_research),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> RefreshReceipt:
    if not settings.research_external_reads_enabled:
        raise HTTPException(503, detail="research_external_reads_disabled")
    return evidence.refresh(service.jobs, asset=asset)


@router.get("/source-attempts/{attempt_id}", response_model=PublicSourceAttempt)
async def get_public_source_attempt(
    attempt_id: str,
    service: ResearchEvidenceService = Depends(get_public_research),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> PublicSourceAttempt:
    try:
        attempt = await service.source_attempt(attempt_id)
    except ValueError as exc:
        raise HTTPException(503, detail="research_public_attempt_invalid") from exc
    if attempt is None:
        raise HTTPException(404, detail="research_public_attempt_not_found")
    return attempt


_public_verify_limit = asyncio.Semaphore(2)


@router.get(
    "/source-attempts/{attempt_id}/documents/{digest}", response_model=PublicDocumentPreview
)
async def preview_public_source_document(
    attempt_id: str,
    digest: str,
    offset: int | None = Query(None, ge=0, le=16 * 1024 * 1024),
    service: ResearchEvidenceService = Depends(get_public_research),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> PublicDocumentPreview:
    attempt = await get_public_source_attempt(attempt_id, service, _)
    document = next((d for d in attempt.documents if d.body_sha256 == digest), None)
    if document is None:
        raise HTTPException(404, detail="research_public_document_not_referenced")
    try:
        async with _public_verify_limit:
            body = await asyncio.to_thread(service.documents.get, digest)
        text = body.decode(document.encoding, errors="replace")
        start = (
            offset
            if offset is not None
            else (
                max(0, text.find("const historical_data"))
                if attempt.source == "validatorqueue"
                else 0
            )
        )
        end = min(len(text), start + 12000)
        return PublicDocumentPreview(
            attempt_id=attempt_id,
            body_sha256=digest,
            content_type=document.content_type,
            byte_length=len(body),
            character_offset=start,
            text=text[start:end],
            next_offset=end if end < len(text) else None,
        )
    except (OSError, ValueError, LookupError, AttributeError) as exc:
        raise HTTPException(503, detail="research_public_archive_unreadable") from exc


@router.post("/source-attempts/{attempt_id}/verify", response_model=PublicEvidenceVerification)
async def verify_public_source_attempt(
    attempt_id: str,
    service: ResearchEvidenceService = Depends(get_public_research),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> PublicEvidenceVerification:
    attempt = await get_public_source_attempt(attempt_id, service, _)
    try:
        async with _public_verify_limit:
            return await service.verify_attempt(attempt)
    except (OSError, ValueError, KeyError, LookupError) as exc:
        code = (
            str(exc)
            if str(exc) == "research_public_archive_not_available"
            else ("research_public_archive_unreadable")
        )
        raise HTTPException(409 if code.endswith("not_available") else 503, detail=code) from exc


@router.post(
    "/refresh",
    response_model=ResearchRefreshResponse,
    status_code=202,
    summary="Schedule a targeted asset refresh or refresh all four research assets",
)
async def refresh_research(
    request: ResearchRefreshRequest,
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> ResearchRefreshResponse:
    assets = (request.asset,) if request.asset else ASSETS
    return ResearchRefreshResponse(
        jobs=tuple(
            service.refresh(
                ResearchSeries(asset=asset, product=request.product, timeframe=timeframe)
            )
            for asset in assets
            for timeframe in TIMEFRAMES
        )
    )


@router.get(
    "/snapshots/{snapshot_id}",
    response_model=ResearchPriceSnapshot,
    summary="Read an immutable research publication by ID",
)
async def get_research_snapshot(
    snapshot_id: str,
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchPriceSnapshot:
    try:
        snapshot = await service.publications.snapshot(snapshot_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, detail="research_publication_invalid") from exc
    if snapshot is None:
        raise HTTPException(404, detail="research_snapshot_not_found")
    return snapshot


@router.get(
    "/snapshots/{snapshot_id}/candles",
    response_model=tuple[ResearchCandle, ...],
    summary="Read a display window of archived closed bars without recomputing indicators",
)
async def get_research_candles(
    snapshot_id: str,
    limit: int = Query(120, ge=20, le=1000),
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> tuple[ResearchCandle, ...]:
    snapshot = await get_research_snapshot(snapshot_id, service, _)
    try:
        history = await service.publications.history(snapshot)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, detail="research_input_archive_unavailable") from exc
    return history.candles[-limit:]


@router.get(
    "/snapshots/{snapshot_id}/chart",
    response_model=ResearchChart,
    summary="Read full-input EMA trajectories through a bounded drawing window",
)
async def get_research_chart(
    snapshot_id: str,
    limit: int = Query(120, ge=20, le=1000),
    fib_a: str | None = Query(None, pattern=r"^(support|resistance):[0-9]{1,16}$"),
    fib_b: str | None = Query(None, pattern=r"^(support|resistance):[0-9]{1,16}$"),
    fib_c: str | None = Query(None, pattern=r"^(support|resistance):[0-9]{1,16}$"),
    service: ResearchWorkbenchService = Depends(get_research_workbench),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> ResearchChart:
    if (fib_a or fib_b or fib_c) and not (fib_a and fib_b):
        raise HTTPException(422, detail="fibonacci_requires_a_and_b")
    snapshot = await get_research_snapshot(snapshot_id, service, _)
    async with _chart_limit:
        try:
            history = await service.publications.history(snapshot)
            selection = tuple(v for v in (fib_a, fib_b, fib_c) if v) or None
            return await asyncio.to_thread(
                build_research_chart, snapshot, history, limit, selection
            )
        except (OSError, ValueError) as exc:
            if isinstance(exc, ValueError) and str(exc).startswith("fibonacci_"):
                raise HTTPException(422, detail=str(exc)) from exc
            raise HTTPException(503, detail="research_chart_input_unavailable") from exc
