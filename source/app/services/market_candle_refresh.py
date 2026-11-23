"""Prepare provider candles without a writer and publish only unchanged inputs."""

import logging
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_provider,
)
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository
from app.services.closed_candles import utc
from app.services.market import MarketService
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


def _identity(row: MarketCandle) -> tuple:
    return row.instrument_id, row.timeframe, utc(row.ts_open), row.source


def _values(row: MarketCandle) -> tuple:
    return row.open, row.high, row.low, row.close, row.volume


async def prepare_candle_refresh(
    repository: MarketRepository, instrument_id: str, timeframe: str, limit: int
) -> PreparedCandleRefresh:
    """Read identities and fetch outside the SQLite writer transaction."""
    instrument_id = normalize_instrument_id(instrument_id)
    timeframe = normalize_timeframe_for_provider(timeframe)
    limit = bucket_limit(limit)
    previous = await repository.list_candles(instrument_id, timeframe, limit)
    prior = {_identity(row): _values(row) for row in previous}
    market = MarketService(repository)
    try:
        instrument = await market._require_instrument(instrument_id)
        if instrument.venue.lower() == "okx":
            identity = okx_spot_reference(instrument)
            candles = await fetch_okx_spot_candles(instrument, timeframe, limit)
        else:
            reference = market.resolve_gate_reference(instrument)
            identity = (reference.product_type, reference.symbol, reference.settle)
            # A shared response can predate the identity snapshot above.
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
    finally:
        await market.gate_client.aclose()
    if not candles:
        raise CandleRefreshUnavailable("provider_refresh_unavailable")
    if any(row.instrument_id != instrument_id or row.timeframe != timeframe for row in candles):
        raise CandleRefreshUnavailable("provider_scope_mismatch")
    if not candles[0].source or any(row.source != candles[0].source for row in candles):
        raise CandleRefreshUnavailable("provider_source_mismatch")
    return PreparedCandleRefresh(instrument_id, timeframe, limit, tuple(candles), prior, identity)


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
    if any(prepared.prior.get(key) != current.get(key) for key in keys):
        raise CandleRefreshUnavailable("candles_changed_during_refresh")
    return await repository.upsert_candles(list(prepared.candles))
