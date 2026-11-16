"""Provider wire contracts for the two BTC perpetual markets already collected.

Ticker last trades are never substituted for mark prices. Independent endpoints
retain their own observation clocks; BTC quantity/price conversion needs a pair
within 60 seconds. HTTP/cache success alone cannot establish field coverage.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.futures_oi import amount, price, product
from app.services.btc_derivatives.perpetual_contract import (
    EXPECTED_PERPETUALS,
    contract,
    stamp_contract,
)
from app.services.btc_derivatives.sources.funding_inputs import (
    attach_bitget_funding,
    attach_okx_funding,
)
from app.services.btc_derivatives.sources.history_inputs import number
from app.services.btc_derivatives.sources.normalizer import normalize_simple_perp

OKX_PERPETUALS = ("BTC-USDT-SWAP", "BTC-USD-SWAP")
PAIR_TOLERANCE = timedelta(seconds=60)


def _rows(payload: Any) -> list[dict]:
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("code"), str)
        or payload["code"] not in {"0", "00000"}
    ):
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def _one(rows: list[dict], key: str, identity: str) -> dict:
    matches = [row for row in rows if row.get(key) == identity]
    # Conflicting duplicate identities cannot be resolved by response ordering.
    return matches[0] if matches and all(row == matches[0] for row in matches) else {}


def _clock(value: Any) -> datetime | None:
    millis = amount(value)
    if millis is None or millis <= 0 or millis != millis.to_integral_value():
        return None
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(millis))
    except (ValueError, OverflowError):
        return None


def _rate(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _paired(left: datetime | None, right: datetime | None) -> bool:
    return left is not None and right is not None and abs(left - right) <= PAIR_TOLERANCE


def _metadata(row: NormalizedPerpSnapshot, field: str, clock, source: str) -> None:
    if getattr(row, field) is not None:
        row.field_sources[field] = source
        if clock is not None:
            row.field_timestamps[field] = clock


def _source_clock(value, endpoint, received_at, fallback):
    clock = _clock(value)
    receipt = received_at.get(endpoint) if received_at is not None else fallback
    return (
        clock
        if clock
        and isinstance(receipt, datetime)
        and receipt.tzinfo
        and clock <= receipt + timedelta(seconds=30)
        else None
    )


def _receipt(received_at, collected_at):
    clocks = [at for at in (received_at or {}).values() if isinstance(at, datetime) and at.tzinfo]
    return collected_at or max(clocks, default=datetime.now(timezone.utc))


def bitget_perpetual(
    payloads: dict[str, Any], *, received_at=None, collected_at=None
) -> NormalizedPerpSnapshot:
    receipt = _receipt(received_at, collected_at)
    symbol = "BTCUSDT"
    ticker = _one(_rows(payloads.get("ticker")), "symbol", symbol)
    funding = _one(_rows(payloads.get("funding")), "symbol", symbol)
    oi_payload = payloads.get("open_interest")
    oi_data = oi_payload.get("data") if isinstance(oi_payload, dict) else None
    oi_data = oi_data if isinstance(oi_data, dict) and oi_payload.get("code") == "00000" else {}
    oi_rows = oi_data.get("openInterestList")
    oi = (
        _one([r for r in oi_rows if isinstance(r, dict)], "symbol", symbol)
        if isinstance(oi_rows, list)
        else {}
    )
    ticker_clock = _source_clock(ticker.get("ts"), "ticker", received_at, receipt)
    oi_clock = _source_clock(oi_data.get("ts"), "open_interest", received_at, receipt)
    funding_clock = _source_clock(
        (payloads.get("funding") or {}).get("requestTime"), "funding", received_at, receipt
    )
    native = number(ticker.get("holdingAmount")) if ticker_clock else None
    native_source = "ticker.holdingAmount"
    native_clock = ticker_clock
    if native is None:
        native = number(oi.get("size")) if oi_clock else None
        native_source, native_clock = "open_interest.data.openInterestList.size", oi_clock
    # Prefer the coherent ticker tuple: holdingAmount is documented in base coin.
    # Separate OI is a fallback, not an older value allowed to replace that tuple.
    funding_rate = _rate(ticker.get("fundingRate")) if ticker_clock else None
    funding_source = "ticker.fundingRate"
    if funding_rate is None:
        funding_rate, funding_source = (
            _rate(funding.get("fundingRate")) if funding_clock else None,
            "funding.fundingRate",
        )
    row = normalize_simple_perp(
        "bitget",
        symbol,
        mark_price=number(ticker.get("markPrice"), positive=True) if ticker_clock else None,
        index_price=number(ticker.get("indexPrice"), positive=True) if ticker_clock else None,
        funding_rate=funding_rate,
        native_oi_unit="BTC",
        collected_at=receipt,
    )
    row.native_open_interest = row.open_interest_contracts = native
    row.open_interest_quote = (
        product(native, row.mark_price) if _paired(ticker_clock, native_clock) else None
    )
    row.volume_24h_quote = number(ticker.get("usdtVolume")) if ticker_clock else None
    row.provider_timestamp = ticker_clock or native_clock
    if (
        native is not None
        and row.mark_price is not None
        and not _paired(ticker_clock, native_clock)
    ):
        row.conversion = "OI and mark observation clocks are not paired"
        row.quality_notes.append("oi_mark_clock_unpaired")
    for field, clock, source in (
        ("mark_price", ticker_clock, "ticker.markPrice"),
        ("index_price", ticker_clock, "ticker.indexPrice"),
        ("volume_24h_quote", ticker_clock, "ticker.usdtVolume"),
        ("open_interest_contracts", native_clock, native_source),
        ("native_open_interest", native_clock, native_source),
        (
            "open_interest_quote",
            min(native_clock, ticker_clock) if _paired(native_clock, ticker_clock) else None,
            f"{native_source} × ticker.markPrice (USDT)",
        ),
        (
            "funding_rate",
            ticker_clock if funding_source.startswith("ticker.") else funding_clock,
            funding_source,
        ),
    ):
        _metadata(row, field, clock, source)
    attach_bitget_funding(
        row, ticker if ticker_clock else {}, funding if funding_clock else {}, funding_clock
    )
    row.conversion = "BTC quantity × time-paired USDT mark; no USD conversion"
    row.raw_units = {
        "mark_price": "USDT",
        "index_price": "USDT",
        "native_open_interest": "BTC",
        "open_interest_quote": "USDT",
        "volume_24h_quote": "USDT",
    }
    row.missing_fields = [
        field
        for field in (
            "mark_price",
            "index_price",
            "funding_rate",
            "native_open_interest",
            "open_interest_quote",
        )
        if getattr(row, field) is None
    ]
    return stamp_contract(row)


def okx_perpetuals(
    payloads: dict[str, Any], *, received_at=None, collected_at=None
) -> list[NormalizedPerpSnapshot]:
    receipt = _receipt(received_at, collected_at)
    output = []
    for instrument in OKX_PERPETUALS:
        suffix = "usdt" if instrument == "BTC-USDT-SWAP" else "usd"
        oi_key = "open_interest" if suffix == "usdt" else "open_interest_usd"
        mark = _one(_rows(payloads.get(f"mark_{suffix}")), "instId", instrument)
        index = _one(
            _rows(payloads.get(f"index_{suffix}")), "instId", instrument.removesuffix("-SWAP")
        )
        funding = _one(_rows(payloads.get(f"funding_{suffix}")), "instId", instrument)
        oi = _one(_rows(payloads.get(oi_key)), "instId", instrument)
        mark_clock = _source_clock(mark.get("ts"), f"mark_{suffix}", received_at, receipt)
        index_clock = _source_clock(index.get("ts"), f"index_{suffix}", received_at, receipt)
        funding_clock = _source_clock(funding.get("ts"), f"funding_{suffix}", received_at, receipt)
        oi_clock = _source_clock(oi.get("ts"), oi_key, received_at, receipt)
        row = normalize_simple_perp(
            "okx",
            instrument,
            mark_price=number(mark.get("markPx"), positive=True) if mark_clock else None,
            index_price=number(index.get("idxPx"), positive=True)
            if _paired(mark_clock, index_clock)
            else None,
            funding_rate=_rate(funding.get("fundingRate")) if funding_clock else None,
            open_interest_contracts=number(oi.get("oi")) if oi_clock else None,
            open_interest_usd=number(oi.get("oiUsd")) if oi_clock else None,
            native_oi_unit="contracts",
            collected_at=receipt,
            # OKX volCcy24h is base currency for derivatives, not USD volume.
        )
        row.provider_timestamp = mark_clock or oi_clock or funding_clock
        if price(index.get("idxPx")) is not None and not _paired(mark_clock, index_clock):
            row.quality_notes.append("mark_index_clock_unpaired")
        for field, clock, source in (
            ("mark_price", mark_clock, f"mark_{suffix}.markPx"),
            ("index_price", index_clock, f"index_{suffix}.idxPx"),
            ("funding_rate", funding_clock, f"funding_{suffix}.fundingRate"),
            ("open_interest_contracts", oi_clock, f"{oi_key}.oi"),
            ("native_open_interest", oi_clock, f"{oi_key}.oi"),
            ("open_interest_usd", oi_clock, f"{oi_key}.oiUsd"),
        ):
            _metadata(row, field, clock, source)
        attach_okx_funding(
            row,
            funding if funding_clock else {},
            f"funding_{suffix}.fundingTime/nextFundingTime/method",
        )
        stamp_contract(row)
        row.raw_units.update(mark_price=row.quote_currency, index_price=row.quote_currency)
        output.append(row)
    return output


def perpetual_gaps(provider: str, rows: list[NormalizedPerpSnapshot]) -> list[str]:
    expected = EXPECTED_PERPETUALS.get(provider, ())
    by_identity = {row.instrument: row for row in rows}
    gaps = []
    for instrument in expected:
        row = by_identity.get(instrument)
        spec = contract({"provider": provider, "instrument": instrument})
        amount_fields = (
            "native_open_interest",
            "open_interest_quote" if spec and spec[2] != "USD" else "open_interest_usd",
        )
        for field in (
            "mark_price",
            *(("index_price",) if provider != "hyperliquid" else ()),
            "funding_rate",
            *amount_fields,
        ):
            if row is None or getattr(row, field) is None:
                gaps.append(f"{instrument}.{field}")
        if row and row.funding_rate is not None and row.funding_period_minutes is None:
            gaps.append(f"{instrument}.funding_period_minutes")
        if row and row.funding_rate is not None and row.funding_rate_kind == "unknown":
            gaps.append(f"{instrument}.funding_rate_kind")
    return gaps
