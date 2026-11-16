"""Price references distinguish cash conversion from option valuation."""

from datetime import datetime, time, timezone

from app.services.btc_derivatives.option_money import midpoint, multiply, price

OPTION_PRICE_VERSION = "option-price-reference.v1"
LEGACY_OPTION_PRICE_REASON = "option_price_reference_unverified"


def inverse_expiry(expiry):
    """Published Deribit inverse BTC option schedule: expiry at 08:00 UTC."""
    try:
        day = datetime.strptime(expiry, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    return datetime.combine(day, time(8), timezone.utc)


def unexpired(quote):
    """Modern observations require an actual UTC expiry, including expiry day."""
    if quote.price_contract_version != OPTION_PRICE_VERSION:
        return True
    return bool(
        quote.expires_at is not None
        and quote.expires_at.tzinfo is not None
        and quote.observed_at is not None
        and quote.observed_at.tzinfo is not None
        and quote.observed_at < quote.expires_at
    )


def current_price(row):
    if row.price_contract_version != OPTION_PRICE_VERSION:
        return False
    if row.mid != midpoint(row.bid, row.ask, row.mark_price):
        return False
    if row.provider in {"deribit", "okx"}:
        if row.premium_currency != "BTC" or row.price_currency != "USD":
            return False
        if row.index_price is not None:
            expected = {
                "deribit": "btc_index[btc_usd].result.index_price",
                "okx": "index_usd[BTC-USD].idxPx",
            }[row.provider]
            if (
                row.price_reference_source != expected
                or row.price_reference_at is None
                or row.price_reference_at.tzinfo is None
                or row.native_quote_at is None
                or row.native_quote_at.tzinfo is None
                or abs((row.price_reference_at - row.native_quote_at).total_seconds()) > 60
            ):
                return False
        for name, native in (
            ("bid", "native_bid"),
            ("ask", "native_ask"),
            ("mark_price", "native_mark"),
        ):
            if getattr(row, name) != multiply(getattr(row, native), row.index_price):
                return False
        return True
    if row.provider == "bybit":
        if row.premium_currency is None and row.price_currency is None:
            return all(getattr(row, key) is None for key in ("bid", "ask", "mid", "mark_price"))
        return (
            row.premium_currency in {"USDT", "USDC"}
            and row.price_currency == row.premium_currency
            and all(
                getattr(row, key) == getattr(row, native)
                for key, native in (
                    ("bid", "native_bid"),
                    ("ask", "native_ask"),
                    ("mark_price", "native_mark"),
                )
            )
        )
    return False


def valuation_reference(row):
    if row.provider == "bybit" and row.price_currency not in {"USDT", "USDC"}:
        return None
    if row.provider == "deribit":
        name = row.underlying_index
        if name == "index_price":
            return price(row.underlying_price)
        try:
            expiry = datetime.strptime(name.removeprefix("BTC-"), "%d%b%y").date().isoformat()
        except (TypeError, AttributeError, ValueError):
            return None
        return (
            price(row.underlying_price)
            if name.startswith("BTC-") and expiry == row.expiry
            else None
        )
    if row.underlying_index in {"option_summary.fwdPx", "option_tickers.underlyingPrice"}:
        return price(row.underlying_price)
    return None


def price_coverage(rows):
    verified = [row for row in rows if current_price(row)]
    converted = sum(
        any(getattr(row, key) is not None for key in ("bid", "ask", "mark_price"))
        for row in verified
    )
    native = sum(
        any(getattr(row, key) is not None for key in ("native_bid", "native_ask", "native_mark"))
        for row in rows
    )
    return {
        "version": OPTION_PRICE_VERSION if len(verified) == len(rows) else None,
        "status": "verified"
        if rows and converted == len(rows)
        else "partial"
        if native
        else "missing",
        "verified_count": len(verified),
        "converted_count": converted,
        "native_count": native,
        "currencies": sorted({row.price_currency for row in verified if row.price_currency}),
    }


def quarantine_option_prices(envelope):
    affected = [
        row
        for row in envelope.options
        if not current_price(row)
        and any(
            getattr(row, key) is not None
            for key in ("bid", "ask", "mark_price", "mid", "underlying_price")
        )
    ]
    for row in affected:
        row.bid = row.ask = row.mark_price = row.mid = row.index_price = None
        row.price_reference_at = row.price_reference_source = row.price_currency = None
        row.price_contract_version = None
        if LEGACY_OPTION_PRICE_REASON not in row.quality_notes:
            row.quality_notes.append(LEGACY_OPTION_PRICE_REASON)
    if affected:
        envelope.snapshot_state = "stale"
        if LEGACY_OPTION_PRICE_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_OPTION_PRICE_REASON)
    return envelope


def verified_price_history(points):
    output = []
    for original in points:
        point = dict(original)
        if point.get("option_price_contract_version") != OPTION_PRICE_VERSION:
            for key in (
                "spot_price",
                "atm_iv",
                "call_protection_cost_pct",
                "put_protection_cost_pct",
                "debit_spread_cost_pct",
            ):
                if key in point:
                    point[key] = None
            if point.get("skew_25d_source") != "provider":
                if "skew_25d" in point:
                    point["skew_25d"] = None
        output.append(point)
    return output
