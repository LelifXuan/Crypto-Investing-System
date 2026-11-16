"""Exact public book/trade parsing and descriptive arithmetic, never a signal."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

from app.integrations.okx_research import BASE_URL, ResearchSourceError
from app.schemas.research import EvidenceFact
from app.schemas.research_liquidity import (
    LiquidityInput,
    LiquidityInstrument,
    LiquidityLevel,
    LiquidityMarket,
    LiquidityTrade,
)

SPEC_PATH = "/api/v5/public/instruments"
PATHS = {"book": "/api/v5/market/books", "trades": "/api/v5/market/trades"}
SOURCE = "okx_liquidity"
FORMULA = "okx-liquidity-v1"
MAX_CLOCK_AHEAD_MS = 5000


def epoch_milliseconds(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("liquidity_utc_clock_required")
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def uint(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("liquidity_integer_invalid")
    text = str(value)
    if not text.isascii() or not text.isdigit() or len(text) > 20:
        raise ValueError("liquidity_integer_invalid")
    return int(text)


def parse_instrument(market: LiquidityMarket, rows):
    if len(rows) != 1:
        raise ResearchSourceError("okx_liquidity_instrument_unavailable")
    row = rows[0]
    if row.get("instId") != market.instrument or row.get("instType") != market.product:
        raise ResearchSourceError("okx_liquidity_market_mismatch")
    if row.get("state") != "live":
        raise ResearchSourceError("okx_liquidity_instrument_not_live")
    spot = market.product == "SPOT"
    if spot and (row.get("baseCcy"), row.get("quoteCcy")) != (market.asset, "USDT"):
        raise ResearchSourceError("okx_liquidity_currency_mismatch")
    if not spot and (row.get("ctType"), row.get("settleCcy"), row.get("ctValCcy")) != (
        "linear",
        "USDT",
        market.asset,
    ):
        raise ResearchSourceError("okx_liquidity_contract_units_unsupported")
    return LiquidityInstrument(
        market=market,
        native_unit="base_currency" if spot else "contracts",
        tick_size=row["tickSz"],
        contract_value="1" if spot else row["ctVal"],
        contract_multiplier="1" if spot else row["ctMult"],
    )


def parse_liquidity(spec, kind, rows, *, received_at, available_at=None):
    if kind not in PATHS or not isinstance(rows, list) or not rows:
        raise ValueError("liquidity_response_missing_or_kind_invalid")
    if kind == "book":
        if len(rows) != 1:
            raise ValueError("liquidity_book_response_missing")
        row = rows[0]
        if row.get("instId", spec.market.instrument) != spec.market.instrument:
            raise ValueError("liquidity_book_market_mismatch")

        def levels(side):
            output = []
            for raw in row[side]:
                if not isinstance(raw, list) or len(raw) != 4 or raw[2] != "0":
                    raise ValueError("liquidity_book_entry_shape_changed")
                output.append(
                    LiquidityLevel(price=raw[0], native_quantity=raw[1], order_count=uint(raw[3]))
                )
            return output

        result = LiquidityInput(
            kind=kind,
            instrument=spec,
            book_ts_ms=uint(row["ts"]),
            sequence_id=uint(row["seqId"]) if "seqId" in row else None,
            bids=levels("bids"),
            asks=levels("asks"),
        )
        latest = result.book_ts_ms
        if epoch_milliseconds(received_at) - latest > 120000:
            raise ResearchSourceError("okx_liquidity_book_stale")
    else:
        trades = {}
        for raw in rows:
            if raw["instId"] != spec.market.instrument:
                raise ValueError("liquidity_trade_market_mismatch")
            trade = LiquidityTrade(
                trade_id=raw["tradeId"],
                ts_ms=uint(raw["ts"]),
                price=raw["px"],
                native_quantity=raw["sz"],
                side=raw["side"],
                source_flag=str(raw.get("source", "")),
            )
            if trade.trade_id in trades and trades[trade.trade_id] != trade:
                raise ValueError("liquidity_conflicting_trade_id")
            trades[trade.trade_id] = trade
        result = LiquidityInput(
            kind=kind,
            instrument=spec,
            trades=sorted(trades.values(), key=lambda item: (item.ts_ms, int(item.trade_id))),
        )
        latest = result.trades[-1].ts_ms
    if latest - epoch_milliseconds(received_at) > MAX_CLOCK_AHEAD_MS:
        raise ResearchSourceError("okx_liquidity_clock_ahead_excessive")
    accepted = available_at or received_at
    if accepted < received_at or latest > epoch_milliseconds(accepted):
        raise ResearchSourceError("okx_liquidity_clock_ahead")
    return result


def input_bytes(data):
    # No receipt clock or changing unrelated catalog fields in a fact's input identity.
    return data.model_dump_json().encode()


def liquidity_fact(data: LiquidityInput, *, received_at):
    digest = hashlib.sha256(input_bytes(data)).hexdigest()
    market = data.instrument.market
    metadata = {
        "market": market.model_dump(),
        "instrument_id": market.instrument,
        "input_document": digest,
        "native_unit": data.instrument.native_unit,
        "contract_value": str(data.instrument.contract_value),
        "contract_multiplier": str(data.instrument.contract_multiplier),
        "market_direction": "not_inferred",
        "availability_policy": "raw_receipt_preserved_bounded_5s_clock_wait_v1",
    }
    # Bounded 40-digit input coefficients; products and bounded sums stay exact
    # in this 192-digit context. Only the explicitly quantized ratio is rounded.
    with localcontext() as context:
        context.prec = 192
        multiplier = data.instrument.contract_value * data.instrument.contract_multiplier
        if data.kind == "book":
            bid, ask = data.bids[0].price, data.asks[0].price
            mid = (bid + ask) / 2
            values = {
                "best_bid": bid,
                "best_ask": ask,
                "mid": mid,
                "spread_bps": ((ask - bid) / mid * 10000).quantize(Decimal("0.000001")),
                "bid_depth_usdt": sum(
                    (level.price * level.native_quantity * multiplier for level in data.bids),
                    Decimal(0),
                ),
                "ask_depth_usdt": sum(
                    (level.price * level.native_quantity * multiplier for level in data.asks),
                    Decimal(0),
                ),
                "bid_capture_edge": data.bids[-1].price,
                "ask_capture_edge": data.asks[-1].price,
            }
            for side, levels in (("bid", data.bids), ("ask", data.asks)):
                largest = max(levels, key=lambda level: level.price * level.native_quantity)
                values.update(
                    {
                        f"large_{side}_price": largest.price,
                        f"large_{side}_quote_usdt": largest.price
                        * largest.native_quantity
                        * multiplier,
                    }
                )
            metadata.update(
                depth_per_side_requested=400,
                bid_levels=len(data.bids),
                ask_levels=len(data.asks),
                coverage="captured_levels_only_not_whole_market_depth",
                sequence_id=data.sequence_id,
            )
            event_ms = data.book_ts_ms
            source_id = f"{market.instrument}:book:{event_ms}:{data.sequence_id}"
        else:
            values = {
                name: Decimal(0)
                for name in (
                    "buy_base_quantity",
                    "sell_base_quantity",
                    "buy_quote_usdt",
                    "sell_quote_usdt",
                )
            }
            for trade in data.trades:
                quantity = trade.native_quantity * multiplier
                values[f"{trade.side}_base_quantity"] += quantity
                values[f"{trade.side}_quote_usdt"] += quantity * trade.price
            values["signed_quote_usdt"] = values["buy_quote_usdt"] - values["sell_quote_usdt"]
            metadata.update(
                message_count=len(data.trades),
                oldest_event_ms=data.trades[0].ts_ms,
                latest_event_ms=data.trades[-1].ts_ms,
                first_trade_id=data.trades[0].trade_id,
                last_trade_id=data.trades[-1].trade_id,
                side_basis="okx_reported_public_trade_side",
                coverage="last_up_to_500_messages_not_complete_time_window_not_cumulative_cvd",
            )
            event_ms = data.trades[-1].ts_ms
            source_id = (
                f"{market.instrument}:trades:{data.trades[0].trade_id}:{data.trades[-1].trade_id}"
            )
    return EvidenceFact(
        family="orderbook",
        asset=market.asset,
        metric=market.metric(data.kind),
        source=SOURCE,
        source_url=BASE_URL + PATHS[data.kind],
        source_event_id=source_id,
        revision=digest,
        event_time=datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=event_ms),
        available_at=received_at,
        availability_basis="first_observed",
        values=values,
        unit="USDT_and_base_currency",
        quality="reported",
        formula_version=FORMULA,
        metadata=metadata,
    )
