"""Received-chain totals and peaks require complete metric-specific inputs."""

from decimal import Decimal, localcontext
from math import isfinite

from app.services.btc_derivatives.option_money import amount, price

AGGREGATE_VERSION = "received-option-aggregates.v1"
HISTORY_FIELDS = {
    "call_wall_strike": ("open_interest", "call"),
    "put_wall_strike": ("open_interest", "put"),
    "put_call_oi_ratio": ("open_interest", None),
    "put_call_volume_ratio": ("volume_24h", None),
}


def complete_total(values):
    values = list(values)
    if not values or any(value is None for value in values):
        return None
    with localcontext() as context:
        context.prec = 1024
        return sum(values, Decimal(0))


def ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    with localcontext() as context:
        context.prec = 1024
        value = float(numerator / denominator)
    # A genuine zero numerator is meaningful; underflow/overflow is not a ratio.
    return value if isfinite(value) and (value != 0 or numerator == 0) else None


def metric_complete(coverage, field, side=None):
    group = coverage.get(field) or {}
    return all(
        (group.get(name) or {}).get("status") == "complete"
        for name in ((side,) if side else ("call", "put"))
    )


def option_aggregates(rows, *, source_quotes=None):
    rows = list(rows)
    quotes = (
        list(source_quotes)
        if source_quotes is not None
        else [side for row in rows for side in (row.call, row.put) if side is not None]
    )
    coverage = {"scope": "received_option_chain", "received_option_count": len(quotes)}
    groups = {}
    scopes = set()
    identity_error = None
    for quote in quotes:
        strike = price(quote.strike)
        if strike is None or quote.option_type not in {"call", "put"} or not quote.expiry:
            identity_error = "invalid_identity"
            continue
        scope = ((quote.provider or "").strip().lower(), quote.expiry)
        scopes.add(scope)
        groups.setdefault((strike, quote.option_type), []).append(quote)
    if len(scopes) != 1:
        identity_error = "mixed_scope" if scopes else "empty_chain"
    if len(scopes) == 1:
        provider, expiry = next(iter(scopes))
        coverage.update(provider=provider or None, expiry=expiry)
        slots = {
            (price(row.strike), side)
            for row in rows
            for side, quote in (("call", row.call), ("put", row.put))
            if quote is not None and row.expiry == expiry
        }
        if slots != groups.keys():
            identity_error = "chain_scope_mismatch"
    sums, peaks = {}, {}
    for field in ("open_interest", "volume_24h"):
        coverage[field] = {}
        for side in ("call", "put"):
            values = []
            conflicts = 0
            count = 0
            for (strike, kind), observations in sorted(groups.items()):
                if kind != side:
                    continue
                count += 1
                distinct = {amount(getattr(quote, field)) for quote in observations}
                if len(distinct) > 1:
                    conflicts += 1
                else:
                    value = next(iter(distinct))
                    if value is not None:
                        values.append((strike, value))
            complete = bool(count) and len(values) == count and not identity_error
            reason = identity_error
            if not reason and conflicts:
                reason = "conflicting_duplicate"
            if not reason and not complete:
                reason = "missing_value" if count else "absent_side"
            coverage[field][side] = {
                "status": "complete" if complete else "partial" if values else "unavailable",
                "reason": reason,
                "option_count": count,
                "available_count": len(values),
                "conflicting_count": conflicts,
            }
            sums[(field, side)] = (
                complete_total([value for _, value in values]) if complete else None
            )
            if field == "open_interest":
                # Sorted strikes retain the original lowest-strike tie break.
                positive = [(strike, value) for strike, value in values if value > 0]
                peaks[side] = (
                    max(positive, key=lambda pair: pair[1]) if complete and positive else None
                )
    call_oi, put_oi = (sums[("open_interest", side)] for side in ("call", "put"))
    call_volume, put_volume = (sums[("volume_24h", side)] for side in ("call", "put"))
    ratios = {
        "contract_version": AGGREGATE_VERSION,
        "coverage": coverage,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "total_oi": complete_total([call_oi, put_oi]),
        "put_call_oi_ratio": ratio(put_oi, call_oi),
        "call_volume_24h": call_volume,
        "put_volume_24h": put_volume,
        "put_call_volume_ratio": ratio(put_volume, call_volume),
    }
    walls = {
        "contract_version": AGGREGATE_VERSION,
        "coverage": coverage,
        "status": "ok"
        if metric_complete(coverage, "open_interest") and any(peaks.values())
        else "partial"
        if any(peaks.values())
        else "data_insufficient",
        "warning": "期权墙仅反映持仓集中与潜在对冲敏感区，不是确定支撑或阻力。",
    }
    for side in ("call", "put"):
        peak = peaks[side]
        walls.update(
            {
                f"{side}_wall_strike": peak[0] if peak else None,
                f"{side}_wall_oi": peak[1] if peak else None,
                f"{side}_wall_concentration": ratio(peak[1], sums[("open_interest", side)])
                if peak
                else None,
            }
        )
    return {"ratios": ratios, "walls": walls}


def verified_aggregate_history(points):
    return [
        {
            **point,
            **{
                field: None
                for field, (metric, side) in HISTORY_FIELDS.items()
                if field in point
                and (
                    point.get("option_aggregate_contract_version") != AGGREGATE_VERSION
                    or not metric_complete(
                        point.get("option_aggregate_coverage") or {}, metric, side
                    )
                )
            },
        }
        for point in points
    ]


def aggregate_movement(points, field, *, current, provider, expiry):
    if current is None or len(points) < 2:
        return "data_insufficient"
    previous, latest = points[-2:]
    if any(
        point.get("source_provider") != provider or point.get("source_expiry") != expiry
        for point in (previous, latest)
    ):
        return "data_insufficient"
    left, right = price(previous.get(field)), price(latest.get(field))
    if left is None or right is None:
        return "data_insufficient"
    return "rising" if right > left else "falling" if right < left else "stable"
