from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

from fastapi import HTTPException, status

from app.cache.market_cache import LIVE_MARK_MAX_AGE_SECONDS, market_cache
from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle, MarketEvent, MarketEventInstrument, MarkPrice
from app.integrations.gateio import GateIOPublicClient, GateMarketRef
from app.integrations.okx_research import BASE_URL as OKX_BASE_URL
from app.repositories.event_repository import EventRepository
from app.repositories.market_repository import MarketRepository
from app.services.eventing import EventPublisher
from app.services.okx_market_candles import fetch_okx_spot_candles, okx_spot_reference

UTC = timezone.utc
logger = logging.getLogger(__name__)
# Quote freshness cutoff is owned by market_cache and shared by both read paths.
# Anything older than this from the WS cache is treated as a stale residue
# (the websocket disconnected and no replacement has arrived yet). It must
# NOT participate in the last-known-good merge — otherwise a 6-day-old
# residue can out-vote a 6-hour-old DB row simply because it is "less old"
# than the next refresh would have been. We evict it and fall through to
# the database / REST fallback instead.
LIVE_MARK_FALLBACK_MAX_AGE_SECONDS = 600


class CandleReference(NamedTuple):
    product_type: str
    symbol: str
    settle: str | None
    source: str


class MarketService:
    def __init__(
        self,
        repository: MarketRepository,
        event_repository: EventRepository | None = None,
        gate_client: GateIOPublicClient | None = None,
    ) -> None:
        self.repository = repository
        self.event_repository = event_repository
        self.gate_client = gate_client or GateIOPublicClient()

    async def add_mark_price(self, mark: MarkPrice) -> MarkPrice:
        persisted = await self.repository.add_mark_price(mark)
        if self.event_repository is not None:
            publisher = EventPublisher(self.event_repository)
            await publisher.publish(
                event_type="market.mark_price.updated",
                source="market-prices",
                partition_key=mark.instrument_id,
                payload={
                    "instrument_id": mark.instrument_id,
                    "mark_price": str(mark.mark_price),
                    "source": mark.source,
                    "ts_event": mark.ts_event.isoformat(),
                },
                idempotency_key=f"mark:{mark.instrument_id}:{mark.source}:{mark.ts_event.isoformat()}",
            )
        return persisted

    async def get_best_mark(
        self,
        instrument_id: str,
        prefer_live: bool = True,
        *,
        persist_live: bool = True,
    ) -> MarkPrice | None:
        cached_mark = None
        if prefer_live and settings.market_stream_prefer_ws_cache:
            cached = await market_cache.get_mark(instrument_id)
            if cached is not None:
                try:
                    ts = datetime.fromisoformat(cached["ts_event"])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=UTC)
                    candidate = MarkPrice(
                        mark_id=0,
                        instrument_id=instrument_id,
                        mark_price=Decimal(str(cached["mark_price"])),
                        source=cached["source"],
                        ts_event=ts,
                    )
                    age = (datetime.now(UTC) - ts).total_seconds()
                    if not candidate.mark_price.is_finite() or candidate.mark_price <= 0 or age < 0:
                        cached_mark = None
                    elif age <= LIVE_MARK_MAX_AGE_SECONDS:
                        return candidate
                    elif age <= LIVE_MARK_FALLBACK_MAX_AGE_SECONDS:
                        # Acceptable as a last-known-good candidate. Will be
                        # compared against the DB row below; not returned
                        # directly because it has exceeded the fast path.
                        cached_mark = candidate
                    else:
                        # WS residue that has been sitting in cache since
                        # the last successful push (often many days when
                        # the stream silently died). Evict it so subsequent
                        # calls do not re-evaluate the same stale value,
                        # and refuse to merge it as LKG.
                        await market_cache.clear_mark(instrument_id)
                        logger.warning(
                            "ws_mark_residue_evicted instrument=%s age=%.0fs",
                            instrument_id,
                            age,
                        )
                        cached_mark = None
                except (KeyError, TypeError, ValueError, InvalidOperation):
                    cached_mark = None
        if prefer_live and settings.market_data_provider.lower() == "gateio":
            try:
                if persist_live:
                    return await self.fetch_and_persist_live_mark(instrument_id)
                return await self.fetch_live_mark(instrument_id)
            except Exception as exc:
                logger.warning(
                    "live_mark_unavailable instrument=%s error=%s",
                    instrument_id,
                    type(exc).__name__,
                )
        stored = await self.repository.latest_mark(instrument_id)
        # Preserve the newest last-known-good quote with its ORIGINAL time.
        # A disconnected WS feed must not permanently suppress REST recovery.
        candidates = [mark for mark in (cached_mark, stored) if mark is not None]
        return (
            max(candidates, key=lambda mark: mark.ts_event.replace(tzinfo=UTC))
            if candidates
            else None
        )

    async def get_lkg_mark(self, instrument_id: str) -> MarkPrice | None:
        """Zero-network best mark: WS cache (fresh or acceptable LKG) + DB row.

        解耦批 3（2026-10-11）：``GET /market-prices/marks/latest`` 以前在
        prefer_live 时于请求路径内同步外呼 Gate.io（启动窗口实测 1.9s，带代理
        更慢），把页面初始渲染链整个拖住。现在端点改用本方法——只读内存 WS
        缓存与数据库 LKG，永远不阻塞在外呼上；过期时由端点安排去重后台刷新。

        与 ``get_best_mark`` 的语义差异：后者保留同步外呼（策略价格 guard 等
        调用方依赖"拿到当下最强报价"的强新鲜语义），本方法只承诺"立即可得"。
        """
        cached_mark = None
        if settings.market_stream_prefer_ws_cache:
            cached = await market_cache.get_mark(instrument_id)
            if cached is not None:
                try:
                    ts = datetime.fromisoformat(cached["ts_event"])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=UTC)
                    candidate = MarkPrice(
                        mark_id=0,
                        instrument_id=instrument_id,
                        mark_price=Decimal(str(cached["mark_price"])),
                        source=cached["source"],
                        ts_event=ts,
                    )
                    age = (datetime.now(UTC) - ts).total_seconds()
                    if not candidate.mark_price.is_finite() or candidate.mark_price <= 0 or age < 0:
                        cached_mark = None
                    elif age <= LIVE_MARK_MAX_AGE_SECONDS:
                        return candidate
                    elif age <= LIVE_MARK_FALLBACK_MAX_AGE_SECONDS:
                        cached_mark = candidate
                    # 超过 fallback 窗口的 WS 残值不参与 LKG 合并（与
                    # get_best_mark 同一口径），也不在只读路径里清缓存——
                    # 驱逐交给持有写语义的调用方。
                except (KeyError, TypeError, ValueError, InvalidOperation):
                    cached_mark = None
        stored = await self.repository.latest_mark(instrument_id)
        candidates = [mark for mark in (cached_mark, stored) if mark is not None]
        return (
            max(candidates, key=lambda mark: mark.ts_event.replace(tzinfo=UTC))
            if candidates
            else None
        )

    async def fetch_live_mark(self, instrument_id: str) -> MarkPrice:
        """Read a live quote without opening a SQLite write transaction."""
        instrument = await self._require_instrument(instrument_id)
        ref = self.resolve_gate_reference(instrument)
        ts_event = datetime.now(timezone.utc)
        if ref.product_type == "spot":
            ticker = await self.gate_client.get_spot_ticker(ref.symbol)
            model = MarkPrice(
                instrument_id=instrument.instrument_id,
                mark_price=ticker["last"],
                source="gateio:spot.tickers",
                ts_event=ts_event,
            )
        else:
            contract = await self.gate_client.get_futures_contract(
                ref.settle or settings.gateio_default_settle, ref.symbol
            )
            model = MarkPrice(
                instrument_id=instrument.instrument_id,
                mark_price=contract.get("mark_price") or contract.get("last_price"),
                source="gateio:futures.contracts",
                ts_event=ts_event,
            )
        return model

    async def fetch_and_persist_live_mark(self, instrument_id: str) -> MarkPrice:
        model = await self.fetch_live_mark(instrument_id)
        return await self.add_mark_price(model)

    async def add_candle(self, candle: MarketCandle) -> MarketCandle:
        return await self.repository.add_candle(candle)

    async def sync_candles_from_provider(
        self,
        instrument_id: str,
        timeframe: str,
        limit: int = 200,
        price_kind: str = "last",
        from_ts: int | None = None,
        to_ts: int | None = None,
        persist: bool = True,
        use_shared_cache: bool = True,
    ) -> list[MarketCandle]:
        # Resolve while the caller's session is still owned by the caller;
        # a coalesced network task must not borrow that session after the
        # creating request is cancelled.
        instrument = await self._require_instrument(instrument_id)
        reference = self.resolve_candle_reference(instrument, price_kind)
        resolved_instrument_id = instrument.instrument_id
        endpoint = str(getattr(self.gate_client, "base_url", ""))
        if reference.product_type == "okx:spot":
            endpoint = OKX_BASE_URL
            # A shared fetch can outlive its caller's transaction. Snapshot
            # the validated catalog fields before giving them to the producer.
            okx_instrument = Instrument(
                instrument_id=resolved_instrument_id,
                venue=instrument.venue,
                symbol=reference.symbol,
                base_ccy=instrument.base_ccy,
                quote_ccy=instrument.quote_ccy,
                settle_ccy=reference.settle,
                metadata_json={"okx": {"instId": reference.symbol, "product_type": "spot"}},
            )
        endpoint_hash = hashlib.sha256(endpoint.encode()).hexdigest()
        cache_key = "candles:" + json.dumps(
            [
                resolved_instrument_id,
                timeframe,
                price_kind,
                limit,
                from_ts,
                to_ts,
                reference.product_type,
                reference.symbol,
                reference.settle,
                endpoint_hash,
            ],
            separators=(",", ":"),
        )

        async def producer() -> list[dict]:
            if reference.product_type == "okx:spot":
                bounds = {
                    k: v for k, v in (("from_ts", from_ts), ("to_ts", to_ts)) if v is not None
                }
                remote = await fetch_okx_spot_candles(okx_instrument, timeframe, limit, **bounds)
            elif reference.product_type == "spot":
                remote = await self.gate_client.get_spot_candles(
                    currency_pair=reference.symbol,
                    interval=timeframe,
                    limit=limit,
                    from_ts=from_ts,
                    to_ts=to_ts,
                )
            else:
                contract = reference.symbol
                if price_kind == "mark":
                    contract = f"mark_{contract}"
                elif price_kind == "index":
                    contract = f"index_{contract}"
                remote = await self.gate_client.get_futures_candles(
                    settle=reference.settle or settings.gateio_default_settle,
                    contract=contract,
                    interval=timeframe,
                    limit=limit,
                    from_ts=from_ts,
                    to_ts=to_ts,
                )
            return [
                {
                    "instrument_id": resolved_instrument_id,
                    "timeframe": timeframe,
                    "ts_open": item.ts_open,
                    "open": item.open,
                    "high": item.high,
                    "low": item.low,
                    "close": item.close,
                    "volume": item.volume,
                    "source": item.source
                    if price_kind == "last"
                    else f"{item.source}:{price_kind}",
                }
                for item in remote
            ]

        if use_shared_cache:
            candle_rows = await shared_query_cache.get_or_set(
                cache_key,
                settings.shared_query_cache_seconds,
                producer,
            )
        else:
            # A caller doing an optimistic publication must not retry with
            # a cached response fetched before a concurrent candle update.
            candle_rows = await producer()
        candles = [MarketCandle(**row) for row in candle_rows]
        if not persist:
            return candles
        return await self.repository.upsert_candles(candles)

    async def add_market_event(self, event: MarketEvent, instrument_ids: list[str]) -> MarketEvent:
        event.ts_ingest = datetime.now(timezone.utc)
        persisted = await self.repository.add_market_event(event)
        if instrument_ids:
            await self.repository.add_market_event_links(
                [
                    MarketEventInstrument(event_id=persisted.event_id, instrument_id=inst)
                    for inst in instrument_ids
                ]
            )
        return persisted

    async def get_gate_server_time(self) -> dict:
        return await self.gate_client.get_server_time()

    async def _require_instrument(self, instrument_id: str) -> Instrument:
        instrument = await self.repository.get_instrument(instrument_id)
        if instrument is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"instrument not found: {instrument_id}",
            )
        return instrument

    @staticmethod
    def resolve_candle_reference(instrument: Instrument, price_kind: str) -> CandleReference:
        if (instrument.venue or "").lower() == "okx":
            if price_kind != "last":
                raise HTTPException(status_code=400, detail="okx_spot_requires_last_price")
            try:
                product_type, symbol, settle = okx_spot_reference(instrument)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return CandleReference(product_type, symbol, settle, "okx:history-candles")
        gate = MarketService.resolve_gate_reference(instrument)
        source = f"gateio:{gate.product_type}.candlesticks"
        if price_kind != "last":
            source += f":{price_kind}"
        return CandleReference(gate.product_type, gate.symbol, gate.settle, source)

    @staticmethod
    def resolve_gate_reference(instrument: Instrument) -> GateMarketRef:
        metadata = instrument.metadata_json or {}
        gate_meta = metadata.get("gateio", {}) if isinstance(metadata, dict) else {}
        venue = (instrument.venue or "").lower().replace(".", "")
        if gate_meta == {} and venue not in {"gateio", "gate", "gateiofutures"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"instrument {instrument.instrument_id} is not mapped to gateio",
            )

        product_type = str(
            gate_meta.get("product_type")
            or MarketService._infer_product_type(instrument.asset_class)
        ).lower()
        symbol = str(
            gate_meta.get("currency_pair")
            or gate_meta.get("contract")
            or gate_meta.get("symbol")
            or instrument.symbol
        )
        symbol = MarketService.normalize_gate_symbol(symbol)
        settle = str(
            gate_meta.get("settle") or instrument.settle_ccy or settings.gateio_default_settle
        ).lower()
        if product_type == "spot":
            return GateMarketRef(product_type="spot", symbol=symbol, settle=None)
        return GateMarketRef(product_type="futures", symbol=symbol, settle=settle)

    @staticmethod
    def normalize_gate_symbol(symbol: str) -> str:
        return symbol.replace("/", "_").replace("-", "_").upper()

    @staticmethod
    def _infer_product_type(asset_class: str) -> str:
        asset = asset_class.lower()
        if asset in {"spot", "crypto_spot", "token", "cash"}:
            return "spot"
        return "futures"
