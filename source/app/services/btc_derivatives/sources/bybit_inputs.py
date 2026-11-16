"""BTCUSDT linear ticker: one packet, original clock, single-counted OI."""

from datetime import datetime, timedelta, timezone

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.funding_contract import epoch_clock, native_rate
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, product
from app.services.btc_derivatives.perpetual_contract import stamp_contract
from app.services.btc_derivatives.sources.funding_inputs import bybit_funding_fields
from app.services.btc_derivatives.sources.history_inputs import number


def bybit_perpetual(payload, *, collected_at=None, received_at=None):
    receipt = (
        received_at.get("linear_tickers")
        if received_at is not None
        else collected_at or datetime.now(timezone.utc)
    )
    result = payload.get("result") if isinstance(payload, dict) else None
    clock = epoch_clock(payload.get("time")) if isinstance(payload, dict) else None
    good = (
        isinstance(result, dict)
        and type(payload.get("retCode")) is int
        and payload["retCode"] == 0
        and result.get("category") == "linear"
        and clock
        and isinstance(receipt, datetime)
        and receipt.tzinfo
        and clock <= receipt + timedelta(seconds=30)
    )
    items = result.get("list") if good else None
    matches = (
        [r for r in items if isinstance(r, dict) and r.get("symbol") == "BTCUSDT"]
        if isinstance(items, list)
        else []
    )
    item = matches[0] if matches and all(r == matches[0] for r in matches) else {}
    if str(item.get("deliveryTime") or "0") != "0":
        item = {}
    clock = clock if item else None

    # Since 2026-06-11, the original fields explicitly count both sides. Prefer
    # the provider's single-counted fields; a missing field alone can fall back
    # to an exact half of its documented double-counted equivalent. Invalid
    # explicit values are not rescued by silently selecting another measure.
    def single(name, old):
        if name in item and item[name] is not None and item[name] != "":
            return number(item[name]), f"linear_tickers.{name}"
        return product(number(item.get(old)), "0.5"), f"linear_tickers.{old}/2"

    native, native_source = single("singleOpenInterest", "openInterest")
    notional, notional_source = single("singleOpenInterestValue", "openInterestValue")
    fields = {
        "mark_price": (number(item.get("markPrice"), positive=True), "linear_tickers.markPrice"),
        "index_price": (number(item.get("indexPrice"), positive=True), "linear_tickers.indexPrice"),
        "native_open_interest": (native, native_source),
        "open_interest_contracts": (native, native_source),
        "open_interest_quote": (notional, notional_source),
        "volume_24h_quote": (number(item.get("turnover24h")), "linear_tickers.turnover24h"),
        "funding_rate": (native_rate(item.get("fundingRate")), "linear_tickers.fundingRate"),
    }
    values = {name: value for name, (value, _) in fields.items()}
    row = NormalizedPerpSnapshot(
        provider="bybit",
        instrument="BTCUSDT",
        **values,
        native_oi_unit="BTC",
        normalization_version=FUTURES_OI_VERSION,
        provider_timestamp=clock,
        collected_at=receipt
        if isinstance(receipt, datetime)
        else collected_at or datetime.now(timezone.utc),
        conversion="Single-counted native BTC quantity and reported USDT value; no FX conversion",
        **bybit_funding_fields(item),
        field_timestamps={name: clock for name, (value, _) in fields.items() if value is not None},
        field_sources={
            name: source for name, (value, source) in fields.items() if value is not None
        },
    )
    row.field_sources["funding_period_minutes"] = "linear_tickers.fundingIntervalHour"
    return stamp_contract(row)
