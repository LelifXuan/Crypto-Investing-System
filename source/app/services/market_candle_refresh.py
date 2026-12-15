"""Prepare provider candles without a writer and publish only unchanged inputs."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_provider,
)
from app.db.models.market import MarketCandle
from app.repositories.market_repository import CandleCloseBoundaryCrossed, MarketRepository
from app.services.closed_candles import candle_close_at, utc
from app.services.market import MarketService
from app.services.network.gate_history import gate_history_reader
from app.services.okx_market_candles import fetch_okx_spot_candles, okx_spot_reference

logger = logging.getLogger("uvicorn.error")


class CandleRefreshUnavailable(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PreparedCandleRefresh:
    instrument_id: str
    timeframe: str
    limit: int
    candles: tuple[MarketCandle, ...]
    prior: dict[tuple, tuple]
    market_reference: tuple[str, str, str | None]
    fetched_after: datetime
    # A chart can request an exact provider window inside a larger cache bucket.
    provider_limit: int | None = None


def _identity(row: MarketCandle) -> tuple:
    return row.instrument_id, row.timeframe, utc(row.ts_open), row.source


def _values(row: MarketCandle) -> tuple:
    return row.open, row.high, row.low, row.close, row.volume


async def prepare_candle_refresh(
    repository: MarketRepository,
    instrument_id: str,
    timeframe: str,
    limit: int,
    *,
    utc_daily: bool = False,
    provider_limit: int | None = None,
) -> PreparedCandleRefresh:
    """Read identities and fetch outside the SQLite writer transaction."""
    instrument_id = normalize_instrument_id(instrument_id)
    timeframe = normalize_timeframe_for_provider(timeframe)
    limit = bucket_limit(limit)
    if provider_limit is not None and not 0 < provider_limit <= limit:
        raise CandleRefreshUnavailable("provider_limit_mismatch")
    fetched_after = datetime.now(UTC)
    try:
        instrument = await repository.get_instrument(instrument_id)
        if instrument is None:
            raise ValueError("instrument_not_found")
        if instrument.venue.lower() == "okx":
            identity = okx_spot_reference(instrument)
            # The archive can hold native and UTC daily bars under the same source.
            # Pin the provider calendar before taking the optimistic write baseline.
            previous = await repository.list_candles_filtered(
                instrument_id,
                timeframe,
                # Legacy archives may already contain the still-open bar, which
                # is absent from the provider's confirmed-only response.
                limit + 1,
                source="okx:history-candles",
                open_hour_utc=(0 if utc_daily else 16) if timeframe == "1d" else None,
            )
            candles = await fetch_okx_spot_candles(
                instrument, timeframe, provider_limit or limit, utc_daily=utc_daily
            )
        else:
            if provider_limit is not None:
                raise CandleRefreshUnavailable("provider_scope_mismatch")
            previous = await repository.list_candles(instrument_id, timeframe, limit)
            reference = MarketService.resolve_gate_reference(instrument)
            identity = (reference.product_type, reference.symbol, reference.settle)
            # A shared response can predate the identity snapshot above.
            async with gate_history_reader() as client:
                market = MarketService(repository, gate_client=client)
                candles = await market.sync_candles_from_provider(
                    instrument_id, timeframe, limit=limit, persist=False, use_shared_cache=False
                )
    except SQLAlchemyError:
        raise
    except Exception as error:
        logger.warning(
            "candle provider acquisition failed instrument=%s timeframe=%s",
            instrument_id,
            timeframe,
            exc_info=True,
        )
        raise CandleRefreshUnavailable("provider_refresh_unavailable") from error
    if not candles:
        raise CandleRefreshUnavailable("provider_refresh_unavailable")
    if any(row.instrument_id != instrument_id or row.timeframe != timeframe for row in candles):
        raise CandleRefreshUnavailable("provider_scope_mismatch")
    if not candles[0].source or any(row.source != candles[0].source for row in candles):
        raise CandleRefreshUnavailable("provider_source_mismatch")
    prior = {_identity(row): _values(row) for row in previous}
    return PreparedCandleRefresh(
        instrument_id,
        timeframe,
        limit,
        tuple(candles),
        prior,
        identity,
        fetched_after,
        provider_limit,
    )


async def apply_candle_refresh(
    repository: MarketRepository, prepared: PreparedCandleRefresh
) -> list[MarketCandle]:
    """Reject a mapping or candle change before publishing inside the writer."""
    instrument = await repository.get_instrument(prepared.instrument_id)
    try:
        if instrument and instrument.venue.lower() == "okx":
            identity = okx_spot_reference(instrument)
        else:
            reference = MarketService.resolve_gate_reference(instrument) if instrument else None
            identity = (
                (reference.product_type, reference.symbol, reference.settle) if reference else None
            )
    except (HTTPException, ValueError) as error:
        raise CandleRefreshUnavailable("instrument_mapping_changed") from error
    if identity is None or identity != prepared.market_reference:
        raise CandleRefreshUnavailable("instrument_mapping_changed")
    keys = list(dict.fromkeys(_identity(row) for row in prepared.candles))
    current = {}
    for offset in range(0, len(keys), 200):
        for row in await repository._fetch_candles_by_keys(keys[offset : offset + 200]):
            current[_identity(row)] = _values(row)
    # A cold workspace and its chart can acquire the same closed window
    # concurrently. An identical first insert is already the desired fact.
    # Keep the optimistic veto for revisions, deletions and any OHLCV mismatch.
    # The repository preserves the first writer's version and confirmation time.
    for row in prepared.candles:
        key = _identity(row)
        end = candle_close_at(key[2], row.timeframe)
        if prepared.prior.get(key) == current.get(key):
            continue
        if (
            key not in prepared.prior
            and current.get(key) == _values(row)
            and (
                (identity[0] == "okx:spot" and row.source == "okx:history-candles")
                or (
                    identity[0] == "futures"
                    and row.source == "gateio:futures.candlesticks"
                    and end is not None
                    and end <= prepared.fetched_after
                )
            )
        ):
            continue
        raise CandleRefreshUnavailable("candles_changed_during_refresh")
    try:
        return await repository.upsert_candles(
            list(prepared.candles),
            fetched_after=prepared.fetched_after if identity[0] == "futures" else None,
        )
    except CandleCloseBoundaryCrossed as exc:
        raise CandleRefreshUnavailable("candles_changed_during_refresh") from exc
