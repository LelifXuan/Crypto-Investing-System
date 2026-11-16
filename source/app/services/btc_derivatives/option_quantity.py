"""OKX inverse BTC options: contracts and BTC are not interchangeable units."""

from datetime import datetime, timezone

from app.schemas.btc_option_quantity import OptionQuantity
from app.services.btc_derivatives.funding_contract import epoch_clock
from app.services.btc_derivatives.option_money import amount, multiply, price

QUANTITY_VERSION = "okx-btc-option-quantity.v1"
LEGACY_QUANTITY_REASON = "okx_option_quantity_unverified"


def _clock(value):
    return value if isinstance(value, datetime) and value.tzinfo is not None else None


def _timed(native, receipt):
    at, received = epoch_clock(native), _clock(receipt)
    return at if at and received and -30 <= (received - at).total_seconds() <= 120 else None


def _coin(native, contracts, size):
    """A present invalid or conflicting native quantity cannot fall back to a guess."""
    converted = multiply(contracts, size)
    if native is None or native == "":
        return converted, "contracts"
    value = amount(native)
    if value is None or converted is not None and value != converted:
        return None, None
    return value, "coin"


def _metadata(row, item, receipt, metadata_at):
    at, metadata_at = _clock(receipt), _clock(metadata_at)
    if not at or not metadata_at or not -30 <= (at - metadata_at).total_seconds() <= 21600:
        return False
    return (
        item.get("instId") == row.instrument
        and item.get("instType") == "OPTION"
        and item.get("instFamily") == "BTC-USD"
        and item.get("ctType") == "inverse"
        and item.get("ctValCcy") == item.get("settleCcy") == "BTC"
        and item.get("state") == "live"
        and price(item.get("stk")) == row.strike
        and item.get("optType") == ("C" if row.option_type == "call" else "P")
        and epoch_clock(item.get("expTime")) == row.expires_at
        and row.expires_at is not None
        and row.expires_at.date().isoformat() == row.expiry
    )


def _unique(rows):
    result, conflicts = {}, set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("instId")
        if not isinstance(key, str):
            continue
        if key in result and result[key] != row:
            conflicts.add(key)
        result[key] = row
    return {key: row for key, row in result.items() if key not in conflicts}


def catalogue_gap(payloads, received_at, *, as_of):
    """A new live inverse BTC symbol invalidates stale catalogue coverage.

    One bounded catalogue read, no per-symbol fanout. A just-fetched catalogue
    waits at least 60s before another attempt, including propagation gaps.
    """
    fetched = _clock((received_at or {}).get("option_instruments"))
    if not fetched or not 60 <= (as_of - fetched).total_seconds() <= 21600:
        return False
    catalog, tickers = payloads.get("option_instruments"), payloads.get("option_tickers")
    if not all(
        isinstance(value, dict) and value.get("code") == "0" and isinstance(value.get("data"), list)
        for value in (catalog, tickers)
    ):
        return False
    known = _unique(catalog["data"])
    for item in tickers["data"]:
        if not isinstance(item, dict) or item.get("instType") != "OPTION":
            continue
        symbol = item.get("instId")
        if not isinstance(symbol, str):
            continue
        parts = symbol.split("-")
        if len(parts) != 5 or parts[:2] != ["BTC", "USD"] or parts[-1] not in {"C", "P"}:
            continue
        try:
            expires = datetime.strptime(parts[2], "%y%m%d").replace(hour=8, tzinfo=timezone.utc)
        except ValueError:
            continue
        if expires > as_of and symbol not in known:
            return True
    return False


def bind_okx_quantities(quotes, payloads, received_at):
    """Single fixed-family OI input; no extra calls, cross-market joins or writes."""
    received_at = received_at or {}

    def records(name):
        payload = payloads.get(name)
        rows = (
            payload.get("data")
            if isinstance(payload, dict) and payload.get("code") == "0"
            else None
        )
        return _unique(rows) if isinstance(rows, list) and len(rows) <= 10000 else {}

    instruments = records("option_instruments")
    tickers = records("option_tickers")
    interest = records("option_open_interest")
    for row in quotes:
        row.open_interest = row.volume_24h = None
        evidence = OptionQuantity(contract_version=QUANTITY_VERSION)
        item, ticker, oi = (
            instruments.get(row.instrument, {}),
            tickers.get(row.instrument, {}),
            interest.get(row.instrument, {}),
        )
        ticker_receipt = received_at.get("option_tickers")
        oi_receipt = received_at.get("option_open_interest")
        # Catalogue identity establishes the unit, not an observation time.
        metadata_at = received_at.get("option_instruments")
        oi_metadata = _metadata(row, item, oi_receipt, metadata_at)
        volume_metadata = _metadata(row, item, ticker_receipt, metadata_at)
        if oi_metadata or volume_metadata:
            value, multiplier = price(item.get("ctVal")), price(item.get("ctMult"))
            size = multiply(value, multiplier)
            if size:
                evidence.contract_value, evidence.contract_multiplier = value, multiplier
                evidence.contract_value_currency = "BTC"
                evidence.metadata_at = received_at["option_instruments"]
                oi_at = _timed(oi.get("ts"), oi_receipt)
                if (
                    oi.get("instType") == "OPTION"
                    and oi_metadata
                    and oi_at
                    and row.expires_at
                    and oi_at < row.expires_at
                ):
                    contracts = amount(oi.get("oi"))
                    coin, basis = _coin(oi.get("oiCcy"), contracts, size)
                    evidence.open_interest_contracts = contracts
                    evidence.open_interest_coin = row.open_interest = coin
                    if coin is not None:
                        evidence.open_interest_at = oi_at
                        evidence.open_interest_received_at = oi_receipt
                        evidence.open_interest_source = (
                            "option_open_interest.oiCcy"
                            if basis == "coin"
                            else "option_open_interest.oi*ctVal*ctMult"
                        )
                volume_at = _timed(ticker.get("ts"), ticker_receipt)
                if (
                    ticker.get("instType") == "OPTION"
                    and volume_metadata
                    and volume_at
                    and row.expires_at
                    and volume_at < row.expires_at
                ):
                    contracts = amount(ticker.get("vol24h"))
                    coin, basis = _coin(ticker.get("volCcy24h"), contracts, size)
                    evidence.volume_contracts = contracts
                    evidence.volume_coin = row.volume_24h = coin
                    if coin is not None:
                        evidence.volume_at = volume_at
                        evidence.volume_received_at = ticker_receipt
                        evidence.volume_source = (
                            "option_tickers.volCcy24h"
                            if basis == "coin"
                            else "option_tickers.vol24h*ctVal*ctMult"
                        )
        row.quantity = evidence
        row.raw_units.update(open_interest="BTC", volume_24h="BTC")
        for field in ("open_interest", "volume_24h"):
            if getattr(row, field) is None and field not in row.missing_fields:
                row.missing_fields.append(field)
            elif getattr(row, field) is not None:
                row.missing_fields = [key for key in row.missing_fields if key != field]


def current_quantity(row):
    evidence = row.quantity
    if (
        evidence is None
        or evidence.contract_version != QUANTITY_VERSION
        or evidence.currency != "BTC"
    ):
        return False
    if row.open_interest != evidence.open_interest_coin or row.volume_24h != evidence.volume_coin:
        return False
    for value, contracts, at, receipt, source in (
        (
            evidence.open_interest_coin,
            evidence.open_interest_contracts,
            evidence.open_interest_at,
            evidence.open_interest_received_at,
            evidence.open_interest_source,
        ),
        (
            evidence.volume_coin,
            evidence.volume_contracts,
            evidence.volume_at,
            evidence.volume_received_at,
            evidence.volume_source,
        ),
    ):
        if value is None:
            continue
        if (
            amount(value) is None
            or not _clock(at)
            or not _clock(receipt)
            or not -30 <= (receipt - at).total_seconds() <= 120
            or not _clock(evidence.metadata_at)
            or not -30 <= (receipt - evidence.metadata_at).total_seconds() <= 21600
            or evidence.contract_value_currency != "BTC"
            or source
            not in {
                "option_open_interest.oiCcy",
                "option_open_interest.oi*ctVal*ctMult",
                "option_tickers.volCcy24h",
                "option_tickers.vol24h*ctVal*ctMult",
            }
        ):
            return False
        size = multiply(evidence.contract_value, evidence.contract_multiplier)
        if not size or contracts is not None and multiply(contracts, size) != value:
            return False
        if not _clock(row.expires_at) or at >= row.expires_at:
            return False
    return True


def quantity_coverage(rows):
    rows = [row for row in rows if row.provider == "okx"]
    verified = [row for row in rows if current_quantity(row)]
    return {
        "version": QUANTITY_VERSION if rows and len(verified) == len(rows) else None,
        "status": "not_applicable"
        if not rows
        else "verified"
        if all(row.open_interest is not None for row in verified) and len(verified) == len(rows)
        else "partial",
        "currency": "BTC" if rows else None,
        "available_count": sum(row.open_interest is not None for row in verified),
        "volume_available_count": sum(row.volume_24h is not None for row in verified),
        "total_option_count": len(rows),
    }


def quarantine_okx_quantity(envelope):
    affected = [
        row for row in envelope.options if row.provider == "okx" and not current_quantity(row)
    ]
    for row in affected:
        row.open_interest = row.volume_24h = None
        if LEGACY_QUANTITY_REASON not in row.quality_notes:
            row.quality_notes.append(LEGACY_QUANTITY_REASON)
    if affected:
        envelope.snapshot_state = "stale"
        if LEGACY_QUANTITY_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_QUANTITY_REASON)
    return envelope


def verified_quantity_history(points, *, provider=None):
    fields = (
        "call_wall_strike",
        "put_wall_strike",
        "max_pain_strike",
        "put_call_oi_ratio",
        "put_call_volume_ratio",
    )
    return [
        {**point, **{field: None for field in fields if field in point}}
        if (point.get("source_provider") or provider) == "okx"
        and point.get("option_quantity_contract_version") != QUANTITY_VERSION
        else dict(point)
        for point in points
    ]
