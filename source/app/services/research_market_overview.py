"""Read four frozen daily inputs; never fetch, rebuild indicators or enqueue."""

import asyncio
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction

from sqlalchemy.exc import SQLAlchemyError

from app.schemas.research import ResearchSeries
from app.schemas.research_market_overview import ResearchMarketObservation, ResearchMarketOverview

ASSETS = ("BTC", "ETH", "HYPE", "OKB")


async def read_market_overview(publications, *, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market_overview_requires_utc_clock")
    now = now.astimezone(timezone.utc)
    limit = asyncio.Semaphore(3)

    async def read(asset):
        async with limit:
            series = ResearchSeries(asset=asset, product="SPOT", timeframe="1d")
            try:
                snapshot, meta = await publications.read(series)
                if snapshot is None:
                    return ResearchMarketObservation(
                        asset=asset, status="missing", error_code=meta.get("cache_error_code")
                    )
                analysis = snapshot.analysis
                if analysis.series != series or snapshot.published_at > now:
                    raise ValueError("market_overview_publication_scope_invalid")
                history = await publications.history(snapshot)
                # history() verifies the complete original input hash. Do not use
                # a current candle or an unrelated previous publication as a day.
                bars = [bar for bar in history.candles if bar.ts_open == analysis.last_open_ms]
                if len(bars) != 1 or not bars[0].closed or bars[0].close != analysis.close:
                    raise ValueError("market_overview_bar_mismatch")
                bar = bars[0]
                close_ms = bar.ts_open + series.duration_ms
                if close_ms > int(now.timestamp() * 1000):
                    raise ValueError("market_overview_future_bar")
                ratio = (Fraction(bar.close) / Fraction(bar.open) - 1) * 100
                with localcontext(Context(prec=64, rounding=ROUND_HALF_EVEN)):
                    change = Decimal(ratio.numerator) / Decimal(ratio.denominator)
                expires = meta.get("expires_at")
                expiry = datetime.fromisoformat(expires) if expires else None
                expected = (int(now.timestamp() * 1000) - 90_000) // series.duration_ms
                stale = (
                    close_ms < expected * series.duration_ms
                    or expiry is None
                    or expiry <= now
                    or bool(meta.get("cache_error_code"))
                )
                return ResearchMarketObservation(
                    asset=asset,
                    status="stale" if stale else "ready",
                    snapshot_id=snapshot.snapshot_id,
                    published_at=snapshot.published_at,
                    bar_open_ms=bar.ts_open,
                    bar_close_ms=close_ms,
                    open=bar.open,
                    close=bar.close,
                    change_percent=change,
                )
            except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError):
                return ResearchMarketObservation(
                    asset=asset,
                    status="unavailable",
                    error_code="published_daily_input_unavailable",
                )

    return ResearchMarketOverview(
        generated_at=now,
        observations=tuple(await asyncio.gather(*(read(asset) for asset in ASSETS))),
    )
