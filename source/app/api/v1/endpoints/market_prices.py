from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import CurrentUser, get_db_session, require_roles
from app.cache.market_cache import market_cache
from app.core.config import settings
from app.core.db import db_manager
from app.core.timeframes import (
    bucket_limit,
    normalize_timeframe_for_cache,
    normalize_timeframe_for_provider,
)
from app.db.models.market import MarketCandle, MarkPrice
from app.repositories.event_repository import EventRepository
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    CacheBookTickerResponse,
    CacheCandleResponse,
    CacheMarkResponse,
    CandleCreate,
    CandleQueryResponse,
    CandleRead,
    MarkPriceCreate,
    MarkPriceRead,
)
from app.services.market import LIVE_MARK_MAX_AGE_SECONDS, MarketService

logger = logging.getLogger(__name__)

UTC = timezone.utc
router = APIRouter(prefix="/market-prices", tags=["market-prices"])
marketdata_router = APIRouter(prefix="/marketdata", tags=["marketdata"])

# 解耦批 3（2026-10-11）：prefer_live 的后台刷新任务登记（进程内单飞 + 冷却）。
_live_mark_refresh_tasks: dict[str, asyncio.Task] = {}
_live_mark_refresh_next_allowed: dict[str, float] = {}
_LIVE_MARK_REFRESH_COOLDOWN_SECONDS = 10.0


def _schedule_live_mark_refresh(instrument_id: str, *, persist_live: bool) -> None:
    """过期报价的去重后台刷新：绝不阻塞请求，失败只记日志。"""
    existing = _live_mark_refresh_tasks.get(instrument_id)
    if existing is not None and not existing.done():
        return
    now = time.monotonic()
    if now < _live_mark_refresh_next_allowed.get(instrument_id, 0.0):
        return
    _live_mark_refresh_next_allowed[instrument_id] = now + _LIVE_MARK_REFRESH_COOLDOWN_SECONDS

    async def _refresh() -> None:
        try:
            if persist_live:
                async with db_manager.writer_session() as session:
                    service = MarketService(MarketRepository(session), EventRepository(session))
                    await service.fetch_and_persist_live_mark(instrument_id)
            else:
                # 只读口径：报价仅进 WS 缓存，不落库（与 persist_live=false 的
                # 请求语义一致）。
                service = MarketService(MarketRepository(None))
                model = await service.fetch_live_mark(instrument_id)
                await market_cache.set_mark(
                    instrument_id,
                    {
                        "mark_price": str(model.mark_price),
                        "source": model.source,
                        "ts_event": model.ts_event.isoformat(),
                    },
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "live_mark_background_refresh_failed instrument=%s error=%s",
                instrument_id,
                type(exc).__name__,
            )

    task = asyncio.create_task(_refresh(), name=f"live-mark-refresh:{instrument_id}")
    _live_mark_refresh_tasks[instrument_id] = task
    task.add_done_callback(lambda _task: _live_mark_refresh_tasks.pop(instrument_id, None))


@router.post("/marks", response_model=MarkPriceRead)
async def create_mark_price(
    payload: MarkPriceCreate,
    session: AsyncSession = Depends(get_db_session),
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
    if prefer_live:
        mark = await service.get_lkg_mark(instrument_id)
        if mark is None:
            _schedule_live_mark_refresh(instrument_id, persist_live=persist_live)
        else:
            ts = mark.ts_event if mark.ts_event.tzinfo else mark.ts_event.replace(tzinfo=UTC)
            age = (datetime.now(timezone.utc) - ts).total_seconds()
            if age > LIVE_MARK_MAX_AGE_SECONDS:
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


@router.post("/candles", response_model=CandleRead)
async def create_candle(
    payload: CandleCreate,
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> MarketCandle:
    service = MarketService(MarketRepository(session))
    return await service.add_candle(MarketCandle(**payload.model_dump()))


@router.get("/candles", response_model=list[CandleRead])
async def list_candles(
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
    if prefer_live and settings.market_data_provider.lower() == "gateio":
        service = MarketService(repo)
        return await service.sync_candles_from_provider(
            instrument_id=instrument_id,
            timeframe=provider_timeframe,
            limit=normalized_limit,
            price_kind=price_kind,
        )
    return await repo.list_candles(
        instrument_id=instrument_id,
        timeframe=cache_timeframe,
        limit=normalized_limit,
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


@marketdata_router.get("/candles", response_model=CandleQueryResponse)
async def query_marketdata_candles(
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
    if prefer_live and settings.market_data_provider.lower() == "gateio":
        candles = await MarketService(repo).sync_candles_from_provider(
            instrument_id=instrument_id,
            timeframe=provider_timeframe,
            limit=normalized_limit,
            price_kind=price_kind,
            from_ts=from_ts,
            to_ts=to_ts,
        )
    else:
        candles = await repo.list_candles_filtered(
            instrument_id=instrument_id,
            timeframe=cache_timeframe,
            limit=normalized_limit,
            from_ts=datetime.fromtimestamp(from_ts, tz=timezone.utc) if from_ts else None,
            to_ts=datetime.fromtimestamp(to_ts, tz=timezone.utc) if to_ts else None,
        )
    return CandleQueryResponse(
        instrument_id=instrument_id,
        timeframe=cache_timeframe,
        candles=candles,
    )
