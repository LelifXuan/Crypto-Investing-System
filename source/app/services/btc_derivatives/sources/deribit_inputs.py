"""The existing inverse BTC book plus one named BTC/USD index, independently."""

from datetime import datetime, timedelta, timezone
from decimal import localcontext

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.deribit_basis import (
    DERIBIT_BASIS_SOURCE,
    DERIBIT_INDEX_SOURCE,
    DERIBIT_INPUT_VERSION,
    PAIR_TOLERANCE,
)
from app.services.btc_derivatives.funding_contract import epoch_clock
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, deribit_product
from app.services.btc_derivatives.sources.history_inputs import number
from app.services.btc_derivatives.sources.normalizer import normalize_deribit_future


def _receipt(received_at, name):
    clock = (received_at or {}).get(name)
    return (
        clock.astimezone(timezone.utc)
        if isinstance(clock, datetime) and clock.tzinfo is not None
        else None
    )


def _success(payload):
    return (
        isinstance(payload, dict)
        and payload.get("error") is None
        and payload.get("testnet", False) is False
        and payload.get("jsonrpc", "2.0") == "2.0"
    )


def _response_clock_ok(payload, receipt):
    # usOut is a server RESPONSE timestamp, not an index tick timestamp. It can
    # reject replayed/invalid responses but never becomes the index field clock.
    value = payload.get("usOut")
    if value is None:
        return True
    micros = number(value, positive=True)
    if micros is None or micros != micros.to_integral_value():
        return False
    try:
        clock = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(micros))
    except (OverflowError, ValueError):
        return False
    return -30 <= (receipt - clock).total_seconds() <= 120


def deribit_futures(payloads, *, received_at=None):
    book = payloads.get("future_book")
    receipt = _receipt(received_at, "future_book")
    if (
        not receipt
        or not _success(book)
        or not isinstance(book.get("result"), list)
        or len(book["result"]) > 10000
    ):
        return []
    index_payload = payloads.get("btc_index")
    index_at = _receipt(received_at, "btc_index")
    index = None
    if index_at and _success(index_payload) and isinstance(index_payload.get("result"), dict):
        result = index_payload["result"]
        if result.get("index_name", "btc_usd") == "btc_usd" and _response_clock_ok(
            index_payload, index_at
        ):
            index = number(result.get("index_price"), positive=True)
    groups = {}
    for item in book["result"]:
        if not isinstance(item, dict):
            continue
        spec = deribit_product(
            item.get("instrument_name"), item.get("base_currency"), item.get("quote_currency")
        )
        # currency=BTC requests inverse products only. Do not silently broaden
        # it to a linear BTC_USDC market or an option with another amount unit.
        if (
            not spec
            or spec[0] != "USD"
            or item.get("base_currency") != "BTC"
            or item.get("quote_currency") != "USD"
        ):
            continue
        groups.setdefault(item["instrument_name"], []).append(item)
    rows = []
    for instrument, items in groups.items():
        item = items[0]
        expiry = deribit_product(instrument, "BTC", "USD")[2]
        if expiry and expiry < receipt.date().isoformat():
            continue
        clock = epoch_clock(number(item.get("creation_timestamp")))
        if (
            any(other != item for other in items)
            or clock is None
            or not -30 <= (receipt - clock).total_seconds() <= 120
            or not _response_clock_ok(book, receipt)
        ):
            rows.append(
                NormalizedPerpSnapshot(
                    provider="deribit",
                    instrument=instrument,
                    instrument_type="future" if expiry else "perpetual",
                    expiry=expiry,
                    collected_at=receipt,
                    normalization_version=FUTURES_OI_VERSION,
                    quote_currency="USD",
                    oi_currency="USD",
                    input_contract_version=DERIBIT_INPUT_VERSION,
                    quality_notes=["book_identity_or_clock_unverified"],
                )
            )
            continue
        sanitized = dict(item)
        for key in ("mark_price", "open_interest", "volume_usd", "volume_notional"):
            sanitized[key] = number(item.get(key), positive=key == "mark_price")
        sanitized["funding_8h"] = number(item.get("funding_8h"), signed=True)
        row = normalize_deribit_future(sanitized, collected_at=receipt)
        if index is not None and index_at and abs(clock - index_at) <= PAIR_TOLERANCE:
            row.index_price = index
            row.field_sources["index_price"] = DERIBIT_INDEX_SOURCE
            row.field_timestamps["index_price"] = index_at
            row.field_clock_basis["index_price"] = "received"
            if row.mark_price is not None:
                with localcontext() as ctx:
                    ctx.prec = 100
                    row.basis_pct = float((row.mark_price - index) / index)
                row.field_sources["basis_pct"] = DERIBIT_BASIS_SOURCE
                row.field_timestamps["basis_pct"] = clock
                row.field_clock_basis["basis_pct"] = "source"
        rows.append(row)
    return rows


def deribit_dated_gaps(rows):
    return [
        f"{row.instrument}.{field}"
        for row in rows
        if row.expiry
        for field in ("mark_price", "native_open_interest", "open_interest_usd", "index_price")
        if getattr(row, field) is None
    ]
