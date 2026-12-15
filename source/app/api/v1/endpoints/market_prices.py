from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import CurrentUser, get_db_session, get_db_writer_session, require_roles
from app.cache.market_cache import is_mark_fresh, market_cache
from app.core.config import settings
from app.core.db import db_manager
from app.core.timeframes import (
    bucket_limit,
    normalize_timeframe_for_cache,
    normalize_timeframe_for_provider,
)
from app.db.models.market import MarketCandle, MarkPrice
from app.integrations.gateio import GateIOPublicClient
from app.integrations.okx_research import ResearchSourceError
from app.repositories.event_repository import EventRepository
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    CacheBookTickerResponse,
    CacheCandleResponse,
    CacheMarkResponse,
    CandleCreate,
    CandleQueryResponse,
    CandleRead,
    MarketQuoteRead,
    MarkPriceCreate,
    MarkPriceRead,
)
from app.services.market import MarketService
from app.services.spot_quote import SpotQuoteService

logger = logging.getLogger(__name__)

UTC = timezone.utc
router = APIRouter(prefix="/market-prices", tags=["market-prices"])
marketdata_router = APIRouter(prefix="/marketdata", tags=["marketdata"])

# 解耦批 3（2026-10-11）：prefer_live 的后台刷新任务登记（进程内单飞 + 冷却）。
_live_mark_refresh_tasks: dict[str, asyncio.Task] = {}
_live_mark_refresh_next_allowed: dict[str, float] = {}
_live_mark_refresh_persistence: dict[str, dict[str, bool]] = {}
_LIVE_MARK_REFRESH_COOLDOWN_SECONDS = 10.0

_LIVE_CANDLE_RESPONSES = {
    200: {
        "headers": {
            "X-Market-Data-Status": {
                "description": "fresh after provider publication; stale when using retained data",
                "schema": {"type": "string", "enum": ["fresh", "stale"]},
            },
            "X-Market-Data-Reason": {
                "description": "Reason retained data was returned, when status is stale",
                "schema": {"type": "string"},
            },
        }
    },
    400: {"description": "Invalid venue mapping or unsupported price kind for this instrument"},
    503: {"description": "Live data unavailable and no valid retained candles exist"},
}


def _candle_identity(candle: MarketCandle) -> tuple:
    opened = candle.ts_open
    opened = opened.replace(tzinfo=UTC) if opened.tzinfo is None else opened.astimezone(UTC)
    return candle.instrument_id, candle.timeframe, opened, candle.source


def _candle_values(candle: MarketCandle) -> tuple:
    return candle.open, candle.high, candle.low, candle.close, candle.volume


async def _archived_candles(repository, instrument_id, timeframe, limit, price_kind, **bounds):
    instrument = await repository.get_instrument(instrument_id)
    if instrument and instrument.venue.lower() == "okx":
        reference = MarketService.resolve_candle_reference(instrument, price_kind)
        bounds.update(source=reference.source, verified_only=True)
        if timeframe == "1d":
            bounds["open_hour_utc"] = 16
    return await repository.list_candles_filtered(instrument_id, timeframe, limit=limit, **bounds)


async def _live_candles(
    *,
    response: Response,
    session: AsyncSession,
    instrument_id: str,
    timeframe: str,
    limit: int,
    price_kind: str,
    from_ts: int | None = None,
    to_ts: int | None = None,
) -> list[MarketCandle]:
    """Fetch outside the writer, then publish only if the inputs are unchanged."""
    repository = MarketRepository(session)
    service = MarketService(repository)
    instrument = await service._require_instrument(instrument_id)
    reference = service.resolve_candle_reference(instrument, price_kind)
    source = reference.source
    bounds = {
        "from_ts": datetime.fromtimestamp(from_ts, tz=UTC) if from_ts is not None else None,
        "to_ts": datetime.fromtimestamp(to_ts, tz=UTC) if to_ts is not None else None,
    }
    is_okx = reference.product_type == "okx:spot"
    if is_okx and timeframe == "1d":
        bounds["open_hour_utc"] = 16
    # A legacy OKX forming row must not displace the oldest closed
    # identity from the pre-fetch concurrency check.
    baseline_limit = limit + 1 if is_okx else limit
    previous = await repository.list_candles_filtered(
        instrument_id, timeframe, limit=baseline_limit, source=source, **bounds
    )
    prior = {_candle_identity(candle): _candle_values(candle) for candle in previous}
    try:
        fetched = await service.sync_candles_from_provider(
            instrument_id,
            timeframe,
            limit=limit,
            price_kind=price_kind,
            from_ts=from_ts,
            to_ts=to_ts,
            persist=False,
            use_shared_cache=False,
        )
        if not fetched:
            raise ValueError("provider returned no candles")
        if any(
            candle.instrument_id != instrument_id
            or candle.timeframe != timeframe
            or candle.source != source
            for candle in fetched
        ):
            raise ValueError("provider returned candles outside the requested source")
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, ResearchSourceError) as error:
        logger.warning(
            "live_candles_provider_failed instrument=%s timeframe=%s reason=%s",
            instrument_id,
            timeframe,
            type(error).__name__,
            exc_info=True,
        )
        if is_okx:
            previous = await repository.list_candles_filtered(
                instrument_id, timeframe, limit=limit, source=source, verified_only=True, **bounds
            )
        if not previous:
            raise HTTPException(
                status_code=503, detail="live_candles_provider_unavailable"
            ) from error
        response.headers["X-Market-Data-Status"] = "stale"
        response.headers["X-Market-Data-Reason"] = "provider_unavailable"
        return previous
    finally:
        await service.gate_client.aclose()

    # Release the original read transaction before waiting for the writer.
    await session.rollback()
    async with db_manager.writer_session() as writer:
        write_repository = MarketRepository(writer)
        current_instrument = await MarketService(write_repository)._require_instrument(
            instrument_id
        )
        try:
            current_reference = MarketService.resolve_candle_reference(
                current_instrument, price_kind
            )
        except HTTPException as error:
            raise HTTPException(
                status_code=503, detail="live_candles_instrument_mapping_changed"
            ) from error
        if current_reference != reference:
            raise HTTPException(status_code=503, detail="live_candles_instrument_mapping_changed")
        keys = list(dict.fromkeys(_candle_identity(candle) for candle in fetched))
        current = {}
        for offset in range(0, len(keys), 200):
            for candle in await write_repository._fetch_candles_by_keys(
                keys[offset : offset + 200]
            ):
                current[_candle_identity(candle)] = _candle_values(candle)
        if any(prior.get(key) != current.get(key) for key in keys):
            retained = await write_repository.list_candles_filtered(
                instrument_id, timeframe, limit=limit, source=source, verified_only=is_okx, **bounds
            )
            logger.info(
                "live_candles_concurrent_update instrument=%s timeframe=%s",
                instrument_id,
                timeframe,
            )
            if not retained:
                raise HTTPException(status_code=503, detail="live_candles_changed_during_refresh")
            response.headers["X-Market-Data-Status"] = "stale"
            response.headers["X-Market-Data-Reason"] = "concurrent_update"
            return retained
        published = await write_repository.upsert_candles(fetched)
    response.headers["X-Market-Data-Status"] = "fresh"
    logger.info(
        "live_candles_published instrument=%s timeframe=%s count=%s",
        instrument_id,
        timeframe,
        len(published),
    )
    return published


def _schedule_live_mark_refresh(instrument_id: str, *, persist_live: bool) -> None:
    """过期报价的去重后台刷新：绝不阻塞请求，失败只记日志。"""
    existing = _live_mark_refresh_tasks.get(instrument_id)
    if existing is not None and not existing.done():
        if persist_live:
            _live_mark_refresh_persistence[instrument_id]["requested"] = True
        return
    now = time.monotonic()
    if now < _live_mark_refresh_next_allowed.get(instrument_id, 0.0):
        return
    _live_mark_refresh_next_allowed[instrument_id] = now + _LIVE_MARK_REFRESH_COOLDOWN_SECONDS
    persistence = {"requested": persist_live}
    _live_mark_refresh_persistence[instrument_id] = persistence
    task_registry = _live_mark_refresh_tasks
    persistence_registry = _live_mark_refresh_persistence

    async def _refresh() -> None:
        try:
            cache_version = await market_cache.mark_version(instrument_id)
            # Even an ephemeral quote needs the instrument's venue mapping.
            # Own a real read session; never reuse the completed HTTP session
            # or put the provider request inside the SQLite writer gate.
            async with GateIOPublicClient() as gate_client:
                async with db_manager.session() as session:
                    model = await MarketService(
                        MarketRepository(session), gate_client=gate_client
                    ).fetch_live_mark(instrument_id)

            async def persist_quote() -> None:
                async with db_manager.writer_session() as session:
                    service = MarketService(MarketRepository(session), EventRepository(session))
                    await service.add_mark_price(model)

            persisted = False
            if persistence["requested"]:
                await persist_quote()
                persisted = True
            # A delayed REST response must not erase a WS update (or revive a
            # cache explicitly evicted while the provider was still running).
            published = await market_cache.set_mark_if_version(
                instrument_id,
                {
                    "mark_price": str(model.mark_price),
                    "source": model.source,
                    "ts_event": model.ts_event.isoformat(),
                },
                cache_version,
            )
            # Another caller can request persistence while the conditional
            # in-memory publication waits for the cache lock.
            if persistence["requested"] and not persisted:
                await persist_quote()
                persisted = True
            logger.info(
                "live_mark_background_refreshed instrument=%s ts_event=%s "
                "persisted=%s published=%s",
                instrument_id,
                model.ts_event.isoformat(),
                persisted,
                published,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "live_mark_background_refresh_failed instrument=%s error=%s",
                instrument_id,
                type(exc).__name__,
                exc_info=True,
            )

    task = asyncio.create_task(_refresh(), name=f"live-mark-refresh:{instrument_id}")
    _live_mark_refresh_tasks[instrument_id] = task

    def cleanup(completed: asyncio.Task) -> None:
        # A later task may already have replaced a completed one; its entry
        # must not be removed by the earlier task's delayed done callback.
        if task_registry.get(instrument_id) is completed:
            task_registry.pop(instrument_id, None)
            if persistence_registry.get(instrument_id) is persistence:
                persistence_registry.pop(instrument_id, None)

    task.add_done_callback(cleanup)


@router.post("/marks", response_model=MarkPriceRead)
async def create_mark_price(
    payload: MarkPriceCreate,
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> MarkPrice:
    service = MarketService(MarketRepository(session), EventRepository(session))
    return await service.add_mark_price(MarkPrice(**payload.model_dump()))


@router.get("/marks/latest", response_model=MarkPriceRead | None)
async def get_latest_mark(
    instrument_id: str = Query(...),
    prefer_live: bool = Query(default=settings.market_data_prefer_live),
    persist_live: bool = Query(default=True),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> MarkPrice | None:
    # 2026-10-11（解耦批 3）：prefer_live 不再在请求路径内同步外呼 Gate.io——
    # 启动窗口实测该外呼 1.9s，是 analysis 页初始渲染链最慢的一环。现在只读
    # WS 缓存 + DB LKG 立即返回；报价过期时安排去重后台刷新（写语义按
    # persist_live：true 落库，false 只进 WS 缓存），下次读取/自动刷新拿到新价。
    repo = MarketRepository(session)
    service = MarketService(repo, EventRepository(session))
    instrument = await repo.get_instrument(instrument_id)
    if instrument is not None and instrument.venue.lower() == "okx":
        return None
    if prefer_live:
        mark = await service.get_lkg_mark(instrument_id)
        if mark is None or not is_mark_fresh({"ts_event": mark.ts_event}):
            _schedule_live_mark_refresh(instrument_id, persist_live=persist_live)
    else:
        mark = await service.get_best_mark(
            instrument_id=instrument_id,
            prefer_live=False,
            persist_live=persist_live,
        )
    # Read-only live quotes have no database identity. Match the existing WS
    # cache transport convention (mark_id=0), without inserting a fake fact
    # or changing MarkPriceRead. Never assign this sentinel on a write path.
    if mark is not None and mark.mark_id is None and not persist_live:
        mark.mark_id = 0
    return mark


async def get_spot_quotes(request: Request) -> SpotQuoteService:
    return request.app.state.spot_quotes


@router.get("/quotes/latest", response_model=MarketQuoteRead)
async def get_latest_quote(
    instrument_id: str = Query(...),
    prefer_live: bool = Query(default=True),
    session: AsyncSession = Depends(get_db_session),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    *,
    quotes: Annotated[SpotQuoteService, Depends(get_spot_quotes)],
    wait_ms: Annotated[
        int, Query(ge=0, le=3000, description="Wait only for an already running OKX spot refresh.")
    ] = 0,
) -> MarketQuoteRead:
    """Read a display quote. Set prefer_live=false on follow-ups to avoid starting new work."""
    # Wait before looking up the instrument so the catalog read does not
    # hold a database connection while waiting for a public price.
    if wait_ms:
        await quotes.wait_for_spot_quote(instrument_id, wait_ms)
    instrument = await MarketRepository(session).get_instrument(instrument_id)
    if instrument is None:
        raise HTTPException(404, "instrument_not_found")
    if instrument.venue.lower() == "okx":
        return quotes.read_spot_quote(instrument, refresh=prefer_live)
    mark = await get_latest_mark(instrument_id, prefer_live, False, session, user)
    return MarketQuoteRead(
        instrument_id=instrument_id,
        price_kind="mark",
        state=("fresh" if is_mark_fresh({"ts_event": mark.ts_event}) else "stale")
        if mark
        else "updating"
        if prefer_live
        else "unavailable",
        price=mark.mark_price if mark else None,
        source=mark.source if mark else None,
        ts_event=mark.ts_event if mark else None,
    )


@router.post("/candles", response_model=CandleRead)
async def create_candle(
    payload: CandleCreate,
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> MarketCandle:
    service = MarketService(MarketRepository(session))
    return await service.add_candle(MarketCandle(**payload.model_dump()))


@router.get("/candles", response_model=list[CandleRead], responses=_LIVE_CANDLE_RESPONSES)
async def list_candles(
    response: Response,
    instrument_id: str = Query(...),
    timeframe: str = Query(...),
    limit: int = Query(default=200, le=1000),
    prefer_live: bool = Query(default=False),
    price_kind: str = Query(default="last"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> list[MarketCandle]:
    repo = MarketRepository(session)
    provider_timeframe = normalize_timeframe_for_provider(timeframe)
    cache_timeframe = normalize_timeframe_for_cache(timeframe)
    normalized_limit = bucket_limit(limit)
    if prefer_live and settings.market_data_provider.lower() in {"gateio", "okx"}:
        return await _live_candles(
            response=response,
            session=session,
            instrument_id=instrument_id,
            timeframe=provider_timeframe,
            limit=normalized_limit,
            price_kind=price_kind,
        )
    return await _archived_candles(
        repo, instrument_id, cache_timeframe, normalized_limit, price_kind
    )


@router.get("/providers/gateio/time")
async def get_gateio_server_time(
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict:
    service = MarketService(MarketRepository(session))
    return await service.get_gate_server_time()


@router.get("/cache/marks/latest", response_model=CacheMarkResponse | None)
async def get_cached_mark(
    instrument_id: str = Query(...),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> CacheMarkResponse | None:
    payload = await market_cache.get_mark(instrument_id)
    if payload is None:
        return None
    return CacheMarkResponse(
        instrument_id=payload["instrument_id"],
        mark_price=payload["mark_price"],
        last_price=payload.get("last_price"),
        source=payload["source"],
        ts_event=datetime.fromisoformat(payload["ts_event"]),
        payload=payload.get("payload", {}),
    )


@router.get("/cache/book-ticker/latest", response_model=CacheBookTickerResponse | None)
async def get_cached_book_ticker(
    instrument_id: str = Query(...),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> CacheBookTickerResponse | None:
    payload = await market_cache.get_book_ticker(instrument_id)
    if payload is None:
        return None
    return CacheBookTickerResponse(
        instrument_id=payload["instrument_id"],
        bid_price=payload.get("bid_price"),
        bid_size=payload.get("bid_size"),
        ask_price=payload.get("ask_price"),
        ask_size=payload.get("ask_size"),
        source=payload["source"],
        ts_event=datetime.fromisoformat(payload["ts_event"]),
    )


@router.get("/cache/candles/latest", response_model=CacheCandleResponse | None)
async def get_cached_candle(
    instrument_id: str = Query(...),
    timeframe: str = Query(...),
    source: str | None = Query(default=None),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> CacheCandleResponse | None:
    payload = await market_cache.get_candle(instrument_id, timeframe, source=source)
    if payload is None:
        return None
    return CacheCandleResponse(
        instrument_id=payload["instrument_id"],
        timeframe=payload["timeframe"],
        ts_open=datetime.fromisoformat(payload["ts_open"]),
        open=payload["open"],
        high=payload["high"],
        low=payload["low"],
        close=payload["close"],
        volume=payload["volume"],
        source=payload["source"],
        is_closed=payload.get("is_closed", False),
        payload=payload.get("payload", {}),
    )


@marketdata_router.get(
    "/candles", response_model=CandleQueryResponse, responses=_LIVE_CANDLE_RESPONSES
)
async def query_marketdata_candles(
    response: Response,
    instrument_id: str = Query(...),
    timeframe: str = Query(...),
    from_ts: int | None = Query(default=None, alias="from"),
    to_ts: int | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, le=1000),
    prefer_live: bool = Query(default=False),
    price_kind: str = Query(default="last"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> CandleQueryResponse:
    repo = MarketRepository(session)
    provider_timeframe = normalize_timeframe_for_provider(timeframe)
    cache_timeframe = normalize_timeframe_for_cache(timeframe)
    normalized_limit = bucket_limit(limit)
    if prefer_live and settings.market_data_provider.lower() in {"gateio", "okx"}:
        candles = await _live_candles(
            response=response,
            session=session,
            instrument_id=instrument_id,
            timeframe=provider_timeframe,
            limit=normalized_limit,
            price_kind=price_kind,
            from_ts=from_ts,
            to_ts=to_ts,
        )
    else:
        candles = await _archived_candles(
            repo,
            instrument_id=instrument_id,
            timeframe=cache_timeframe,
            limit=normalized_limit,
            price_kind=price_kind,
            from_ts=datetime.fromtimestamp(from_ts, tz=UTC) if from_ts is not None else None,
            to_ts=datetime.fromtimestamp(to_ts, tz=UTC) if to_ts is not None else None,
        )
    return CandleQueryResponse(
        instrument_id=instrument_id,
        timeframe=cache_timeframe,
        candles=candles,
    )
