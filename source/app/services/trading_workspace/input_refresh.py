"""Acquire workspace candles outside the writer; preserve publications on failure."""

import logging
from dataclasses import replace

from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.services.closed_candles import candle_close_at, utc
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    apply_candle_refresh,
    prepare_candle_refresh,
)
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
            calendar = (
                {"utc_daily": True}
                if instrument.venue.lower() == "okx" and interval == "1d"
                else {}
            )
            prepared = await prepare_candle_refresh(
                MarketRepository(session),
                instrument.instrument_id,
                interval,
                limit,
                **calendar,
            )
        # A workspace publishes closed observations only. Leave the changing
        # Gate tail to the live reader so it cannot race the chart's first write.
        if prepared.market_reference[0] == "futures":
            closed = tuple(
                row
                for row in prepared.candles
                if (end := candle_close_at(utc(row.ts_open), interval)) is not None
                and end <= prepared.fetched_after
            )
            if not closed:
                raise CandleRefreshUnavailable("no_closed_candles")
            prepared = replace(prepared, candles=closed)
        async with database.writer_session() as session:
            await apply_candle_refresh(MarketRepository(session), prepared)
    except Exception as exc:
        if (
            isinstance(exc, CandleRefreshUnavailable)
            and exc.code == "candles_changed_during_refresh"
        ):
            # Concurrent chart acquisition may have won. The job must still
            # re-read and validate the committed window before it can publish.
            logger.info(
                "workspace archive changed, rechecking instrument=%s interval=%s",
                instrument.instrument_id,
                interval,
            )
        else:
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
