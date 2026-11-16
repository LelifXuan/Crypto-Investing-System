from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.schemas.btc_derivatives_sources import (
    NormalizedOptionQuote,
    NormalizedPerpSnapshot,
)
from app.services.btc_derivatives.funding_contract import epoch_clock, native_rate, verified_funding
from app.services.btc_derivatives.futures_oi import (
    FUTURES_OI_VERSION,
    amount,
    deribit_product,
    price,
    product,
)
from app.services.btc_derivatives.option_iv import iv_record
from app.services.btc_derivatives.option_money import (
    amount as option_amount,
)
from app.services.btc_derivatives.option_money import (
    midpoint,
    multiply,
)
from app.services.btc_derivatives.option_money import (
    price as option_price,
)
from app.services.btc_derivatives.option_price_contract import OPTION_PRICE_VERSION, inverse_expiry


def _float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: Any) -> datetime | None:
    numeric = _float(value)
    if numeric is None:
        return None
    if numeric > 10_000_000_000:
        numeric /= 1000
    return datetime.fromtimestamp(numeric, tz=timezone.utc)


def _mid(bid, ask, mark):
    return midpoint(bid, ask, mark)


def _missing(mapping: dict[str, Any], fields: tuple[str, ...]) -> list[str]:
    return [field for field in fields if mapping.get(field) is None]


def _future_expiry_from_instrument(instrument: str) -> str | None:
    parts = instrument.split("-")
    candidates = [
        ("%d%b%y", parts[1])
        for _ in [None]
        if len(parts) >= 2 and parts[1].upper() not in {"PERPETUAL", "SWAP"}
    ]
    if len(parts) >= 3 and parts[2].isdigit() and len(parts[2]) == 6:
        candidates.append(("%y%m%d", parts[2]))
    for fmt, value in candidates:
        try:
            return datetime.strptime(value.upper(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_deribit_option(
    item: dict[str, Any],
    *,
    collected_at: datetime | None = None,
    index_price: Decimal | None = None,
    index_at: datetime | None = None,
) -> NormalizedOptionQuote:
    instrument = str(item.get("instrument_name") or "")
    parts = instrument.split("-")
    if (
        len(parts) != 4
        or parts[0] != "BTC"
        or parts[3].upper() not in {"C", "P"}
        or item.get("quote_currency", "BTC") != "BTC"
        or item.get("base_currency", "BTC") != "BTC"
    ):
        raise ValueError(f"invalid Deribit option instrument: {instrument}")
    expiry = datetime.strptime(parts[1], "%d%b%y").date().isoformat()
    strike = option_price(parts[2])
    if strike is None:
        raise ValueError("invalid option strike")
    option_type = "call" if parts[3].upper() == "C" else "put"
    underlying = option_price(item.get("underlying_price"))
    native_bid = option_amount(item.get("bid_price"))
    native_ask = option_amount(item.get("ask_price"))
    native_mark = option_amount(item.get("mark_price"))
    quoted_at = epoch_clock(item.get("creation_timestamp")) or collected_at
    paired = (
        isinstance(index_at, datetime)
        and index_at.tzinfo is not None
        and isinstance(quoted_at, datetime)
        and quoted_at.tzinfo is not None
        and abs(index_at - quoted_at) <= timedelta(seconds=60)
    )
    reference = option_price(index_price) if paired else None

    iv = iv_record("deribit", item.get("mark_iv"))
    greeks = item.get("greeks") or {}
    values = {
        "bid": multiply(native_bid, reference),
        "ask": multiply(native_ask, reference),
        "mark_price": multiply(native_mark, reference),
        "underlying_price": underlying,
        "iv": iv.pop("iv"),
        "delta": _float(greeks.get("delta")),
        "open_interest": option_amount(item.get("open_interest")),
    }
    return NormalizedOptionQuote(
        provider="deribit",
        instrument=instrument,
        expiry=expiry,
        strike=strike,
        option_type=option_type,
        **values,
        mid=_mid(values["bid"], values["ask"], values["mark_price"]),
        native_bid=native_bid,
        native_ask=native_ask,
        native_mark=native_mark,
        premium_currency="BTC",
        price_currency="USD",
        price_contract_version=OPTION_PRICE_VERSION,
        index_price=reference,
        price_reference_at=index_at if reference is not None else None,
        price_reference_source="btc_index[btc_usd].result.index_price"
        if reference is not None
        else None,
        underlying_index=str(item.get("underlying_index") or "") or None,
        expires_at=inverse_expiry(expiry),
        valuation_at=quoted_at,
        native_quote_at=quoted_at,
        **iv,
        gamma=_float(greeks.get("gamma")),
        theta=_float(greeks.get("theta")),
        vega=_float(greeks.get("vega")),
        volume_24h=option_amount(item.get("volume")),
        provider_timestamp=epoch_clock(item.get("creation_timestamp")),
        collected_at=collected_at or _utc_now(),
        conversion="BTC premium × BTC/USD index"
        if reference is not None
        else "native BTC; index conversion unavailable",
        missing_fields=_missing(
            values, ("bid", "ask", "mark_price", "underlying_price", "iv", "delta", "open_interest")
        ),
        raw_units={"premium": "BTC", "open_interest": "BTC contracts"},
    )


def normalize_okx_options(
    instruments: list[dict[str, Any]],
    tickers: list[dict[str, Any]],
    summaries: list[dict[str, Any]],
    *,
    collected_at: datetime | None = None,
    index_price: Decimal | None = None,
    index_at: datetime | None = None,
) -> list[NormalizedOptionQuote]:
    instrument_map = {str(item.get("instId")): item for item in instruments}
    summary_map = {str(item.get("instId")): item for item in summaries}
    output: list[NormalizedOptionQuote] = []
    for ticker in tickers:
        instrument_id = str(ticker.get("instId") or "")
        instrument = instrument_map.get(instrument_id, {})
        summary = summary_map.get(instrument_id, {})
        parts = instrument_id.split("-")
        if len(parts) != 5 or parts[:2] != ["BTC", "USD"] or parts[-1] not in {"C", "P"}:
            continue
        expiry = datetime.strptime(parts[-3], "%y%m%d").date().isoformat()
        strike = option_price(parts[-2])
        if strike is None:
            continue
        option_type = "call" if parts[-1] == "C" else "put"
        underlying = option_price(summary.get("fwdPx"))
        native_bid = option_amount(ticker.get("bidPx"))
        native_ask = option_amount(ticker.get("askPx"))
        native_mark = option_amount(ticker.get("markPx"))
        premium_currency = "BTC"
        quote_at = epoch_clock(ticker.get("ts")) or collected_at
        paired = (
            isinstance(index_at, datetime)
            and index_at.tzinfo is not None
            and isinstance(quote_at, datetime)
            and quote_at.tzinfo is not None
            and abs(index_at - quote_at) <= timedelta(seconds=60)
        )
        reference = option_price(index_price) if paired else None

        delta_bs = _float(summary.get("deltaBS"))
        delta_pa = _float(summary.get("deltaPA"))
        quality_notes = ["greeks_pa_fallback"] if delta_bs is None and delta_pa is not None else []
        bid = multiply(native_bid, reference)
        ask = multiply(native_ask, reference)
        mark = multiply(native_mark, reference)
        iv = iv_record("okx", summary.get("markVol"))
        values = {
            "bid": bid,
            "ask": ask,
            "mark_price": mark,
            "underlying_price": underlying,
            "iv": iv.pop("iv"),
            "delta": delta_bs if delta_bs is not None else delta_pa,
            "open_interest": None,
        }
        output.append(
            NormalizedOptionQuote(
                provider="okx",
                instrument=instrument_id,
                expiry=expiry,
                strike=strike,
                option_type=option_type,
                **values,
                mid=_mid(bid, ask, mark),
                native_bid=native_bid,
                native_ask=native_ask,
                native_mark=native_mark,
                premium_currency=premium_currency,
                price_currency="USD",
                price_contract_version=OPTION_PRICE_VERSION,
                index_price=reference,
                price_reference_at=index_at if reference is not None else None,
                price_reference_source="index_usd[BTC-USD].idxPx"
                if reference is not None
                else None,
                underlying_index="option_summary.fwdPx" if underlying is not None else None,
                expires_at=epoch_clock(instrument.get("expTime")),
                valuation_at=epoch_clock(summary.get("ts")) or collected_at,
                native_quote_at=epoch_clock(ticker.get("ts")) or collected_at,
                **iv,
                gamma=_float(summary.get("gammaBS") or summary.get("gammaPA")),
                theta=_float(summary.get("thetaBS") or summary.get("thetaPA")),
                vega=_float(summary.get("vegaBS") or summary.get("vegaPA")),
                volume_24h=None,
                provider_timestamp=_timestamp(ticker.get("ts")),
                collected_at=collected_at or _utc_now(),
                conversion="BTC premium × BTC/USD index"
                if reference is not None
                else "native BTC; index conversion unavailable",
                quality_notes=quality_notes,
                missing_fields=_missing(
                    values,
                    (
                        "bid",
                        "ask",
                        "mark_price",
                        "underlying_price",
                        "iv",
                        "delta",
                        "open_interest",
                    ),
                ),
            )
        )
    return output


def normalize_binance_perp(
    premium: dict[str, Any],
    *,
    open_interest: dict[str, Any],
    ticker: dict[str, Any],
    collected_at: datetime | None = None,
    received_at: dict[str, datetime] | None = None,
) -> NormalizedPerpSnapshot:
    from app.services.btc_derivatives.sources.binance_inputs import binance_perpetual

    return binance_perpetual(
        premium,
        open_interest=open_interest,
        ticker=ticker,
        collected_at=collected_at,
        received_at=received_at,
    )


def normalize_simple_perp(
    provider: str,
    instrument: str,
    *,
    mark_price: Any = None,
    index_price: Any = None,
    funding_rate: Any = None,
    open_interest_contracts: Any = None,
    open_interest_usd: Any = None,
    volume_24h_usd: Any = None,
    timestamp: Any = None,
    contract_multiplier: Any = 1,
    native_oi_unit: str | None = None,
    collected_at: datetime | None = None,
    funding_period_minutes: int | None = None,
    funding_rate_kind: str = "unknown",
    funding_settlement_at: datetime | None = None,
    funding_contract_version: str | None = None,
) -> NormalizedPerpSnapshot:
    mark = price(mark_price)
    contracts = amount(open_interest_contracts)
    oi_usd = amount(open_interest_usd)
    expiry = _future_expiry_from_instrument(instrument)
    instrument_type = "future" if expiry else "perpetual"
    conversion = "provider USD field" if oi_usd is not None else "OI unit or amount unavailable"
    if oi_usd is None and contracts is not None and mark is not None and native_oi_unit == "BTC":
        oi_usd = product(contracts, mark, contract_multiplier)
        conversion = "base-asset OI × multiplier × mark USD"
    values = {
        "mark_price": mark,
        "index_price": price(index_price),
        "funding_rate": native_rate(funding_rate),
        "open_interest_contracts": contracts,
        "open_interest_usd": oi_usd,
        "volume_24h_usd": amount(volume_24h_usd),
    }
    return NormalizedPerpSnapshot(
        provider=provider,
        instrument=instrument,
        instrument_type=instrument_type,
        expiry=expiry,
        normalization_version=FUTURES_OI_VERSION,
        native_open_interest=contracts,
        native_oi_unit=native_oi_unit,
        **values,
        funding_period_minutes=funding_period_minutes if not expiry else None,
        funding_rate_kind=funding_rate_kind if not expiry else "unknown",
        funding_settlement_at=funding_settlement_at if not expiry else None,
        funding_contract_version=funding_contract_version if not expiry else None,
        provider_timestamp=_timestamp(timestamp),
        collected_at=collected_at or _utc_now(),
        conversion=conversion,
        raw_units={"native_open_interest": native_oi_unit or "unknown", "open_interest_usd": "USD"},
        missing_fields=_missing(
            values,
            (
                "mark_price",
                *(() if instrument_type == "future" else ("funding_rate",)),
                "open_interest_contracts",
                "open_interest_usd",
            ),
        ),
    )


def normalize_deribit_future(
    item: dict[str, Any],
    *,
    collected_at: datetime | None = None,
) -> NormalizedPerpSnapshot:
    instrument = str(item.get("instrument_name") or "")
    spec = deribit_product(instrument, item.get("base_currency"), item.get("quote_currency"))
    currency, unit, expiry = spec if spec else (None, None, None)
    native = amount(item.get("open_interest")) if spec else None
    mark = price(item.get("mark_price")) if spec else None
    # Inverse OI is already a USD face amount. Linear BTC quantity × its quote
    # price is USDC/USDT, never an implicit USD conversion.
    oi_usd = native if unit == "USD" else None
    clock = epoch_clock(item.get("creation_timestamp"))
    row = NormalizedPerpSnapshot(
        provider="deribit",
        instrument=instrument,
        instrument_type="future" if expiry else "perpetual",
        expiry=expiry,
        input_contract_version="deribit-btc-inverse.v1" if unit == "USD" else None,
        quote_currency=currency,
        oi_currency=currency,
        mark_price=mark,
        funding_rate=native_rate(item.get("funding_8h")) if spec and not expiry else None,
        **(verified_funding(480, "accumulated") if spec and not expiry else {}),
        open_interest_usd=oi_usd,
        open_interest_quote=product(native, mark) if unit == "BTC" else None,
        native_open_interest=native,
        native_oi_unit=unit,
        open_interest_contracts=None,
        volume_24h_usd=amount(item.get("volume_usd")) if spec else None,
        volume_24h_quote=amount(item.get("volume_notional")) if spec else None,
        provider_timestamp=clock,
        collected_at=collected_at or _utc_now(),
        normalization_version=FUTURES_OI_VERSION,
        conversion="provider USD amount"
        if unit == "USD"
        else f"base-asset OI × mark {currency}"
        if unit == "BTC"
        else "OI unit unavailable",
        raw_units={"native_open_interest": unit or "unknown"},
        quality_notes=[] if unit else ["oi_unit_unverified"],
        missing_fields=_missing(
            {"mark_price": mark, "open_interest_usd": oi_usd}, ("mark_price", "open_interest_usd")
        ),
    )
    for field, native_field in {
        "mark_price": "mark_price",
        "native_open_interest": "open_interest",
        "open_interest_usd": "open_interest",
        "open_interest_quote": "open_interest*mark_price",
        "volume_24h_usd": "volume_usd",
        "volume_24h_quote": "volume_notional",
        "funding_rate": "funding_8h",
    }.items():
        if getattr(row, field) is None:
            continue
        row.field_sources[field] = f"future_book.{native_field}"
        if clock:
            row.field_timestamps[field] = clock
            row.field_clock_basis[field] = "source"
    if row.funding_rate is not None:
        row.field_sources["funding_period_minutes"] = "Deribit funding_8h specification"
    if currency:
        row.raw_units.update(mark_price=currency, open_interest_quote=currency)
    if oi_usd is not None:
        row.raw_units["open_interest_usd"] = "USD"
    return row


def normalize_bybit_options(
    instruments: list[dict[str, Any]],
    tickers: list[dict[str, Any]],
    *,
    collected_at: datetime | None = None,
    metadata_at: datetime | None = None,
) -> list[NormalizedOptionQuote]:
    instrument_map = {str(item.get("symbol")): item for item in instruments}
    output: list[NormalizedOptionQuote] = []
    for ticker in tickers:
        symbol = str(ticker.get("symbol") or "")
        parts = symbol.split("-")
        if len(parts) < 4 or parts[0] != "BTC":
            continue
        try:
            expiry = datetime.strptime(parts[1], "%d%b%y").date().isoformat()
            strike = option_price(parts[2])
            if strike is None:
                continue
        except (ValueError, IndexError):
            continue
        instrument = instrument_map.get(symbol, {})
        quote_coin = instrument.get("quoteCoin")
        currency = (
            quote_coin
            if instrument.get("baseCoin") == "BTC"
            and isinstance(quote_coin, str)
            and quote_coin in {"USDT", "USDC"}
            else None
        )
        if parts[-1] in {"USDT", "USDC"} and parts[-1] != currency:
            currency = None
        settlement = instrument.get("settleCoin")
        settlement = (
            settlement if isinstance(settlement, str) and settlement in {"USDT", "USDC"} else None
        )
        bid = option_amount(ticker.get("bid1Price"))
        ask = option_amount(ticker.get("ask1Price"))
        mark = option_amount(ticker.get("markPrice"))
        underlying = option_price(ticker.get("underlyingPrice"))
        iv = iv_record("bybit", ticker.get("markIv"))
        values = {
            "bid": bid if currency else None,
            "ask": ask if currency else None,
            "mark_price": mark if currency else None,
            "underlying_price": underlying,
            "iv": iv.pop("iv"),
            "delta": _float(ticker.get("delta")),
            "open_interest": option_amount(ticker.get("openInterest")),
        }
        output.append(
            NormalizedOptionQuote(
                provider="bybit",
                instrument=symbol,
                expiry=expiry,
                strike=strike,
                option_type="call" if parts[3].upper() == "C" else "put",
                **values,
                mid=_mid(values["bid"], values["ask"], values["mark_price"]),
                native_bid=bid,
                native_ask=ask,
                native_mark=mark,
                premium_currency=currency,
                settlement_currency=settlement,
                premium_currency_source="option_instruments.quoteCoin" if currency else None,
                premium_metadata_at=metadata_at if currency else None,
                price_currency=currency,
                price_contract_version=OPTION_PRICE_VERSION,
                index_price=option_price(ticker.get("indexPrice")) if currency else None,
                price_reference_at=(epoch_clock(ticker.get("timestamp")) or collected_at)
                if currency
                else None,
                price_reference_source="option_tickers.indexPrice" if currency else None,
                underlying_index="option_tickers.underlyingPrice"
                if underlying is not None
                else None,
                expires_at=epoch_clock(instrument.get("deliveryTime")),
                valuation_at=epoch_clock(ticker.get("timestamp")) or collected_at,
                native_quote_at=epoch_clock(ticker.get("timestamp")) or collected_at,
                **iv,
                gamma=_float(ticker.get("gamma")),
                theta=_float(ticker.get("theta")),
                vega=_float(ticker.get("vega")),
                volume_24h=option_amount(ticker.get("volume24h")),
                provider_timestamp=_timestamp(ticker.get("timestamp")),
                collected_at=collected_at or _utc_now(),
                conversion=f"native {currency}" if currency else "native quote currency unverified",
                quality_notes=[] if currency else ["option_premium_currency_unverified"],
                raw_units={"premium": currency or "unknown"},
                missing_fields=_missing(
                    values,
                    (
                        "bid",
                        "ask",
                        "mark_price",
                        "underlying_price",
                        "iv",
                        "delta",
                        "open_interest",
                    ),
                ),
            )
        )
    return output
