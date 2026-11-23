"""Acquire workspace candles outside the writer; preserve publications on failure."""

import logging

from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.services.market_candle_refresh import apply_candle_refresh, prepare_candle_refresh
from app.services.trading_workspace.history_assembly import HistoryAssemblyError

logger = logging.getLogger("uvicorn.error")


async def refresh_workspace_candles(database, instrument, *, interval, limit):
    # Reuse the provider's catalog mapping and optimistic identity checks. Never
    # relabel Gate candles as OKX, or hold SQLite's writer during a network call.
    if not settings.research_external_reads_enabled:
        raise HistoryAssemblyError("external_reads_disabled", "行情外部读取已关闭")
    if instrument.venue.lower() not in {"gateio", "gate", "gateiofutures", "okx"}:
        raise HistoryAssemblyError("provider_refresh_unavailable", "当前来源尚无工作区刷新适配")
    try:
        async with database.session() as session:
            prepared = await prepare_candle_refresh(
                MarketRepository(session), instrument.instrument_id, interval, limit
            )
        async with database.writer_session() as session:
            await apply_candle_refresh(MarketRepository(session), prepared)
    except Exception:
        logger.exception(
            "workspace candle refresh failed instrument=%s interval=%s",
            instrument.instrument_id,
            interval,
        )
        raise
    logger.info(
        "workspace candles refreshed instrument=%s interval=%s rows=%s",
        instrument.instrument_id,
        interval,
        len(prepared.candles),
    )
