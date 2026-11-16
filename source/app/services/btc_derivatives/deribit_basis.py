"""Identity and clock proof for a Deribit inverse BTC/USD basis reading."""

from datetime import datetime, timedelta
from math import isfinite

from app.services.btc_derivatives.futures_oi import deribit_product, price
from app.services.btc_derivatives.perpetual_contract import get

DERIBIT_INPUT_VERSION = "deribit-btc-inverse.v1"
DERIBIT_INDEX_SOURCE = "btc_index[btc_usd].result.index_price"
DERIBIT_BASIS_SOURCE = (
    "(future_book.mark_price-btc_index[btc_usd].result.index_price)"
    "/btc_index[btc_usd].result.index_price"
)
PAIR_TOLERANCE = timedelta(seconds=60)


def _clock(value):
    try:
        value = (
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            if isinstance(value, str)
            else value
        )
        return value if isinstance(value, datetime) and value.tzinfo else None
    except (ValueError, TypeError):
        return None


def verified_deribit_index(row):
    spec = deribit_product(get(row, "instrument"), "BTC", get(row, "quote_currency"))
    clocks, sources = get(row, "field_timestamps", {}), get(row, "field_sources", {})
    return bool(
        spec
        and spec[0] == "USD"
        and get(row, "input_contract_version") == DERIBIT_INPUT_VERSION
        and get(row, "quote_currency") == "USD"
        and price(get(row, "index_price")) is not None
        and sources.get("index_price") == DERIBIT_INDEX_SOURCE
        and get(row, "field_clock_basis", {}).get("index_price") == "received"
        and _clock(clocks.get("index_price"))
    )


def verified_deribit_basis(row):
    clocks, sources = get(row, "field_timestamps", {}), get(row, "field_sources", {})
    # basis_pct's clock is the mark observation used for this tuple, even when
    # a newer standalone mark is displayed alongside a retained old basis.
    mark_at, index_at = _clock(clocks.get("basis_pct")), _clock(clocks.get("index_price"))
    value = get(row, "basis_pct")
    try:
        finite = value is not None and not isinstance(value, bool) and isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        finite = False
    return bool(
        verified_deribit_index(row)
        and finite
        and sources.get("basis_pct") == DERIBIT_BASIS_SOURCE
        and mark_at
        and index_at
        and abs(mark_at - index_at) <= PAIR_TOLERANCE
    )
