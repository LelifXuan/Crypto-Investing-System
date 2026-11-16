"""Read existing gold candles and an independently collected dollar-index quote.

The homepage's price observations are independent of the macro scoring snapshot.
In particular DTWEXBGS is a different basket and cannot fill a DXY price slot.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy.exc import SQLAlchemyError

from app.db.models.market import IndicatorDefinition, IndicatorObservation, MacroSourceHealth
from app.schemas.market import MacroMarketObservationRead
from app.services.network.http_client_factory import client_for_source
from app.services.xaut_market_state import XAUT_INSTRUMENT_ID

logger = logging.getLogger("uvicorn.error")
DXY_KEY = "market_dxy_sina"
CONTRACT = "macro-market-quote-v1"
JOB_KEY = "macro:market:dxy:sina:v1"
URL = "https://hq.sinajs.cn/list=DINIW"
MAX_SOURCE_CLOCK_SKEW = timedelta(seconds=30)


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def positive(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def parse_dxy(text: str, *, now: datetime):
    # Field mapping follows Sina's own getData_20241021.js, not a JS eval.
    # Its displayed local quote time is Beijing time; storage remains UTC.
    match = re.fullmatch(r'\s*var hq_str_DINIW="([^"\r\n]*)";\s*', text)
    if not match:
        raise ValueError("dxy_invalid_symbol_or_payload")
    fields = match[1].split(",")
    if len(fields) != 11 or fields[9] != "美元指数":
        raise ValueError("dxy_invalid_fields")
    value = positive(fields[8])
    observed = datetime.fromisoformat(f"{fields[10]}T{fields[0]}")
    if observed.tzinfo is not None:
        raise ValueError("dxy_invalid_local_time")
    observed = observed.replace(tzinfo=timezone(timedelta(hours=8))).astimezone(UTC)
    # Source and host clocks can differ by a few seconds. Retain the original
    # timestamp within a bounded tolerance; never rewrite it to fetch time.
    if (
        value is None
        or observed > now + MAX_SOURCE_CLOCK_SKEW
        or now - observed > timedelta(days=7)
    ):
        raise ValueError("dxy_invalid_price_or_time")
    return value, observed


async def fetch_dxy():
    async with client_for_source(
        "sina_quote",
        timeout=15,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
    ) as client:
        response = await client.get(URL)
        response.raise_for_status()
    return response.content.decode("gb18030")


class MacroMarketQuotes:
    def __init__(self, repository):
        self.repository = repository

    async def read(self, *, now=None):
        now = now or datetime.now(UTC)
        dollar = MacroMarketObservationRead(indicator_key="dxy")
        gold = MacroMarketObservationRead(indicator_key="gold")
        # Each source degrades independently, without a network call or enqueue.
        try:
            row = await self.repository.latest_observation(DXY_KEY)
            if (
                row
                and (row.value_json or {}).get("observation_contract") == CONTRACT
                and row.source_provider == "sina_forex"
                and row.source_ref == "sina_forex:DINIW"
                and positive(row.value_num) is not None
                and utc(row.observation_ts) <= now + MAX_SOURCE_CLOCK_SKEW
            ):
                observed = utc(row.observation_ts)
                dollar = MacroMarketObservationRead(
                    indicator_key="dxy",
                    value_num=row.value_num,
                    unit="index",
                    source_provider="sina_forex",
                    source_ref=row.source_ref,
                    source_product="DINIW",
                    observation_ts=observed,
                    status="ok" if now - observed <= timedelta(minutes=30) else "stale",
                )
        except SQLAlchemyError:
            raise
        except Exception:
            logger.exception("macro market DXY read failed; gold read continues")
        try:
            # Same instrument, timeframe, source and closing price as gold's
            # workbench. A bar start is not a real-time quote timestamp.
            candles = await self.repository.list_candles(XAUT_INSTRUMENT_ID, "1d", limit=1)
            row = candles[-1] if candles else None
            if row and positive(row.close) is not None and utc(row.ts_open) <= now:
                observed = utc(row.ts_open)
                gold = MacroMarketObservationRead(
                    indicator_key="gold",
                    value_num=row.close,
                    unit="USDT",
                    source_provider=row.source,
                    source_ref=f"{row.source}:XAUT_USDT:1d",
                    source_product=(
                        "XAUT/USDT 永续 · 日线"
                        if ":futures" in row.source
                        else "XAUT/USDT 现货 · 日线"
                        if ":spot" in row.source
                        else "XAUT/USDT · 日线"
                    ),
                    observation_ts=observed,
                    time_basis="日K起点",
                    status="ok" if now - observed < timedelta(days=2) else "stale",
                )
        except SQLAlchemyError:
            raise
        except Exception:
            logger.exception("macro market gold read failed; DXY observation retained")
        return [dollar, gold]


class DxyQuoteCollector:
    def __init__(self, database, *, clock=None, fetch=None):
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.fetch = fetch or fetch_dxy

    async def refresh_if_due(self, jobs):
        from app.repositories.market_repository import MarketRepository

        async with self.database.session() as session:
            health = await MarketRepository(session).list_macro_source_health(
                provider_key="sina_forex"
            )
        previous = next((row for row in health if row.source_key == JOB_KEY), None)
        now = self.clock()
        if previous:
            checked = (
                previous.last_failure_at if previous.status == "error" else previous.last_success_at
            )
            interval = timedelta(minutes=1 if previous.status == "error" else 5)
            if checked and utc(checked) <= now < utc(checked) + interval:
                return None
        return jobs.enqueue(scope="macro_market_dxy", dedupe_key=JOB_KEY, operation=self.sync)

    async def sync(self):
        from app.repositories.market_repository import MarketRepository

        error, text, value, observed = None, None, None, None
        try:
            text = await self.fetch()  # No writer is held across source I/O.
            value, observed = parse_dxy(text, now=self.clock())
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" or "dxy_source_unavailable"
        async with self.database.writer_session() as session:
            repo = MarketRepository(session)
            at = self.clock()
            latest = await repo.latest_observation(DXY_KEY)
            if error is None and latest and utc(latest.observation_ts) > observed:
                error = "dxy_source_time_regressed"
            if error is None:
                if await repo.get_indicator_definition(DXY_KEY) is None:
                    session.add(
                        IndicatorDefinition(
                            indicator_key=DXY_KEY,
                            display_name="美元指数 DINIW",
                            category="market_reference",
                            family="cross_asset",
                            source_provider="sina_forex",
                            source_kind="spot_ticker",
                            calc_engine="raw",
                            is_enabled=True,
                        )
                    )
                    await session.flush()
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                await repo.append_market_quote(
                    IndicatorObservation(
                        observation_id=f"dxy:{digest}",
                        dedupe_key=f"dxy:{digest}",
                        indicator_key=DXY_KEY,
                        category="market_reference",
                        timeframe="intraday",
                        observation_ts=observed,
                        value_num=value,
                        value_json={"observation_contract": CONTRACT, "raw": text},
                        source_provider="sina_forex",
                        source_ref="sina_forex:DINIW",
                        source_granularity="intraday",
                        inserted_at=at,
                    )
                )
            old = next(
                (
                    row
                    for row in await repo.list_macro_source_health(provider_key="sina_forex")
                    if row.source_key == JOB_KEY
                ),
                None,
            )
            await repo.upsert_macro_source_health(
                MacroSourceHealth(
                    provider_key="sina_forex",
                    source_key=JOB_KEY,
                    status="error" if error else "live",
                    message=error,
                    last_success_at=old.last_success_at if error and old else None if error else at,
                    last_failure_at=at if error else None,
                    payload_json={},
                )
            )
        if error:
            logger.warning("macro DXY quote collection failed: %s", error)
            raise ValueError(error)
        logger.info("macro DXY quote published source=sina_forex:DINIW observed=%s", observed)
        return {"source": "sina_forex:DINIW", "observation_ts": observed.isoformat()}
