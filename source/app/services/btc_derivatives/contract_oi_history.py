"""Pair native quantities, never mark-valued USD changes or contract rolls."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.schemas.btc_contract_oi import ContractOiComparison
from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, deribit_oi_unit
from app.services.btc_derivatives.perpetual_contract import native_oi_retained, verified_perpetual

WINDOW = timedelta(hours=24)
TOLERANCE = timedelta(minutes=15)


@dataclass(frozen=True)
class OiPoint:
    identity: tuple[str, str, str, str | None]
    value: Decimal
    unit: str
    measure: str
    source: str
    clock: datetime
    clock_basis: str


def native_point(row: NormalizedPerpSnapshot) -> OiPoint | None:
    value = row.native_open_interest
    if (
        row.normalization_version != FUTURES_OI_VERSION
        or value is None
        or not value.is_finite()
        or value < 0
        or len(value.as_tuple().digits) > 64
        or abs(value.as_tuple().exponent) > 64
        or native_oi_retained(row)
    ):
        return None
    provider, instrument = row.provider.casefold(), row.instrument.upper()
    unit = row.native_oi_unit
    # This is the native field contract, not the USD conversion. A changed
    # definition/source cannot silently become another observation of the pair.
    known = {
        "bybit": ("BTC", "linear_tickers.openInterest"),
        "binance_futures": ("BTC", "open_interest.openInterest"),
        "hyperliquid": ("BTC", "meta_and_contexts.assetCtxs.openInterest"),
        "bitget": ("BTC", "base_open_interest"),
        "okx": ("contracts", "open_interest.oi"),
    }
    if provider == "deribit":
        quote = instrument.split("-", 1)[0].removeprefix("BTC_")
        if unit is None or unit != deribit_oi_unit(
            instrument, "BTC", quote if "_" in instrument else "USD"
        ):
            return None
        source = "future_book.open_interest"
    elif provider in known:
        expected_unit, source = known[provider]
        if unit != expected_unit:
            return None
        expected = {
            "okx": {"BTC-USDT-SWAP", "BTC-USD-SWAP"},
            "hyperliquid": {"BTC-PERP"},
        }.get(provider, {"BTCUSDT"})
        if instrument not in expected or row.expiry or row.instrument_type != "perpetual":
            return None
    else:
        return None
    if provider in {"bitget", "okx"}:
        source = row.field_sources.get("native_open_interest")
        allowed = {
            "bitget": {"ticker.holdingAmount", "open_interest.data.openInterestList.size"},
            "okx": {"open_interest.oi", "open_interest_usd.oi"},
        }[provider]
        if source not in allowed:
            return None
    if provider == "bybit" and row.input_contract_version == "bybit-btcusdt-perpetual.v1":
        source = row.field_sources.get("native_open_interest")
        if source not in {"linear_tickers.singleOpenInterest", "linear_tickers.openInterest/2"}:
            return None
    if provider == "hyperliquid" and row.input_contract_version == "hyperliquid-btc-perpetual.v1":
        if (
            not verified_perpetual(row)
            or row.field_sources.get("native_open_interest") != source
            or row.field_clock_basis.get("native_open_interest") != "received"
        ):
            return None
    clock = row.field_timestamps.get("native_open_interest")
    if clock is None:
        # Deribit book creation_timestamp and Bybit outer response time describe
        # the whole payload. Binance's premium-index time is not the OI clock.
        clock = row.provider_timestamp if provider in {"deribit", "bybit"} else None
    basis = row.field_clock_basis.get("native_open_interest", "source")
    if clock is None and provider == "hyperliquid":
        # Set from the raw fetch receipt, not from repeated normalization of
        # a cached response. Old snapshots without that receipt stay unknown.
        clock, basis = row.field_timestamps.get("native_oi_received_at"), "received"
    if clock is None or clock.tzinfo is None or row.collected_at.tzinfo is None:
        return None
    clock = clock.astimezone(timezone.utc)
    if not -30 <= (row.collected_at - clock).total_seconds() <= 120:
        return None
    return OiPoint(
        (provider, instrument, row.instrument_type, row.expiry),
        value,
        unit,
        {"BTC": "base_quantity", "USD": "inverse_face_value", "contracts": "contract_count"}[unit],
        source,
        clock,
        basis,
    )


def pair_contract_oi(
    current: list[NormalizedPerpSnapshot],
    history: list[dict],
    *,
    as_of: datetime,
) -> list[NormalizedPerpSnapshot]:
    points = {}
    for record in history:
        if not isinstance(record, dict) or not isinstance(record.get("archive_content_hash"), str):
            continue
        if len(record["archive_content_hash"]) != 64 or any(
            c not in "0123456789abcdef" for c in record["archive_content_hash"]
        ):
            continue
        if isinstance(record.get("native_open_interest"), (bool, float)):
            continue
        try:
            prior = native_point(NormalizedPerpSnapshot.model_validate(record))
        except (ValueError, TypeError):
            continue
        if prior is not None:
            points.setdefault(prior.identity, []).append((prior, record["archive_content_hash"]))
    output = []
    for row in current:
        copy = row.model_copy(deep=True)
        copy.oi_comparison = None
        now = native_point(row)
        if now is None or not -30 <= (as_of - now.clock).total_seconds() <= 7200:
            output.append(copy)
            continue
        target = now.clock - WINDOW
        candidates = [
            (point, digest)
            for point, digest in points.get(now.identity, [])
            if abs(point.clock - target) <= TOLERANCE
            and (point.unit, point.measure, point.source, point.clock_basis)
            == (now.unit, now.measure, now.source, now.clock_basis)
        ]
        if candidates:
            distance = min(abs(point.clock - target) for point, _ in candidates)
            best = [(p, h) for p, h in candidates if abs(p.clock - target) == distance]
            # Equal-distance conflicting samples cannot be resolved by list order.
            if all(point == best[0][0] for point, _ in best) and best[0][0].value > 0:
                first, digest = min(best, key=lambda item: item[1])
                copy.oi_comparison = ContractOiComparison(
                    provider=now.identity[0],
                    instrument=now.identity[1],
                    unit=now.unit,
                    measure=now.measure,
                    source_field=now.source,
                    clock_basis=now.clock_basis,
                    start_at=first.clock,
                    end_at=now.clock,
                    start_value=first.value,
                    end_value=now.value,
                    start_archive_hash=digest,
                )
        output.append(copy)
    return output
