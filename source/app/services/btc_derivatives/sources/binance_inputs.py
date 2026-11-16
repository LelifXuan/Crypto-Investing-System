"""BTCUSDT public inputs: exact identity, native clocks and quote currency."""

from datetime import datetime, timedelta, timezone

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.funding_contract import epoch_clock, native_rate
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, product
from app.services.btc_derivatives.perpetual_contract import CONTRACTS, get, verified_perpetual
from app.services.btc_derivatives.sources.history_inputs import number

BINANCE_INPUT_VERSION = CONTRACTS[("binance_futures", "BTCUSDT")][0]
QUOTE_FIELDS = ("open_interest_quote", "volume_24h_quote")


def verified_binance(row):
    return (
        get(row, "provider") or get(row, "exchange")
    ) == "binance_futures" and verified_perpetual(row)


def binance_perpetual(premium, *, open_interest, ticker, collected_at=None, received_at=None):
    fallback = collected_at or datetime.now(timezone.utc)

    def packet(value, clock_key, endpoint):
        if not isinstance(value, dict) or value.get("symbol") != "BTCUSDT" or "code" in value:
            return {}, None
        clock = epoch_clock(value.get(clock_key))
        receipt = received_at.get(endpoint) if received_at is not None else fallback
        if not isinstance(receipt, datetime) or receipt.tzinfo is None or clock is None:
            return {}, None
        if clock > receipt + timedelta(seconds=30):
            return {}, None
        return value, clock

    premium, mark_at = packet(premium, "time", "premium_index")
    oi, oi_at = packet(open_interest, "time", "open_interest")
    ticker, volume_at = packet(ticker, "closeTime", "ticker_24h")
    mark = number(premium.get("markPrice"), positive=True)
    index = number(premium.get("indexPrice"), positive=True)
    quantity = number(oi.get("openInterest"))
    paired = (
        mark is not None and quantity is not None and abs(mark_at - oi_at) <= timedelta(seconds=60)
    )
    quote_oi = product(quantity, mark) if paired else None
    turnover = number(ticker.get("quoteVolume"))
    fields = {
        "mark_price": (mark, mark_at, "premium_index.markPrice"),
        "index_price": (index, mark_at, "premium_index.indexPrice"),
        "funding_rate": (
            native_rate(premium.get("lastFundingRate")),
            mark_at,
            "premium_index.lastFundingRate",
        ),
        "open_interest_contracts": (quantity, oi_at, "open_interest.openInterest"),
        "native_open_interest": (quantity, oi_at, "open_interest.openInterest"),
        "open_interest_quote": (
            quote_oi,
            min(mark_at, oi_at) if paired else None,
            "open_interest.openInterest × premium_index.markPrice (USDT)",
        ),
        "volume_24h_quote": (turnover, volume_at, "ticker_24h.quoteVolume"),
    }
    values = {name: value for name, (value, _, _) in fields.items()}
    clocks = {name: clock for name, (value, clock, _) in fields.items() if value is not None}
    sources = {name: source for name, (value, _, source) in fields.items() if value is not None}
    receipts = [
        value
        for value in (received_at or {}).values()
        if isinstance(value, datetime) and value.tzinfo
    ]
    return NormalizedPerpSnapshot(
        provider="binance_futures",
        instrument="BTCUSDT",
        **values,
        input_contract_version=BINANCE_INPUT_VERSION,
        quote_currency="USDT",
        oi_currency="USDT",
        normalization_version=FUTURES_OI_VERSION,
        native_oi_unit="BTC",
        provider_timestamp=mark_at or oi_at or volume_at,
        collected_at=collected_at or max(receipts, default=fallback),
        conversion="BTC quantity × time-paired USDT mark; no USD conversion",
        raw_units={
            "mark_price": "USDT",
            "index_price": "USDT",
            "native_open_interest": "BTC",
            "open_interest_contracts": "BTC",
            "open_interest_quote": "USDT",
            "volume_24h_quote": "USDT",
        },
        field_timestamps=clocks,
        field_sources=sources,
        quality_notes=["oi_mark_clock_unpaired"]
        if mark is not None and quantity is not None and not paired
        else [],
        missing_fields=[
            name
            for name in (
                "mark_price",
                "index_price",
                "funding_rate",
                "native_open_interest",
                "open_interest_contracts",
                "open_interest_quote",
            )
            if values[name] is None
        ],
    )
