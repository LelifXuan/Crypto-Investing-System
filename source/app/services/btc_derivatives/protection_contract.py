"""Listed, bounded Delta legs; quoted costs are observations, not trade fills."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext

from app.services.btc_derivatives.futures_oi import price
from app.services.btc_derivatives.option_iv import IV_VERSION
from app.services.btc_derivatives.option_money import amount as option_amount
from app.services.btc_derivatives.option_money import price as option_price
from app.services.btc_derivatives.option_price_contract import OPTION_PRICE_VERSION, unexpired
from app.services.btc_derivatives.skew_contract import number

PROTECTION_VERSION = "bounded-option-protection.v1"
COST_FIELDS = ("call_protection_cost_pct", "put_protection_cost_pct", "debit_spread_cost_pct")


def missing_protection(reason="scope_unverified"):
    return {
        **dict.fromkeys(COST_FIELDS),
        "contract_version": PROTECTION_VERSION,
        "selection_method": "constant_delta",
        "delta_source": "unavailable",
        "liquidity_status": "unavailable",
        "put_liquidity_status": "unavailable",
        "selection": {},
        "reason": reason,
    }


def verified_protection_history(points):
    """Never overwrite an archived point or hide its independent series."""
    return [
        dict(point)
        if point.get("protection_cost_contract_version") == PROTECTION_VERSION
        else {**point, **{field: None for field in COST_FIELDS if field in point}}
        for point in points
    ]


def comparable_maturity(cost):
    sources = cost.get("sources") or []
    target = cost.get("target_dte")
    if cost.get("interpolation_status") == "interpolated":
        return (
            len(sources) == 2
            and target is not None
            and min(item["dte"] for item in sources) < target < max(item["dte"] for item in sources)
        )
    return len(sources) == 1 and target is not None and sources[0].get("dte") == target


def protection_history_stats(points, current, *, as_of, provider, bucket):
    """Compare exact prior UTC dates, not the just-appended current observation."""
    empty = {
        "change_1d": None,
        "change_7d": None,
        "history_percentile": None,
        "history_sample_days": None,
    }
    value = number(current)
    if (
        value is None
        or value < 0
        or not provider
        or not isinstance(as_of, datetime)
        or as_of.tzinfo is None
    ):
        return empty
    today = as_of.astimezone(timezone.utc).date()
    days = {}
    for point in points:
        if (
            point.get("source_provider") != provider
            or point.get("maturity_bucket") != bucket
            or (
                point.get("constant_maturity_interpolated") is not True
                and point.get("constant_maturity_comparable") is not True
            )
            or point.get("protection_cost_contract_version") != PROTECTION_VERSION
            or point.get("option_iv_contract_version") != IV_VERSION
            or point.get("option_price_contract_version") != OPTION_PRICE_VERSION
        ):
            continue
        observed = point.get("timestamp")
        try:
            at = (
                observed
                if isinstance(observed, datetime)
                else datetime.fromisoformat(observed.replace("Z", "+00:00"))
            )
        except (AttributeError, TypeError, ValueError):
            continue
        cost = number(point.get("put_protection_cost_pct"))
        if at.tzinfo is None or cost is None or cost < 0:
            continue
        at = at.astimezone(timezone.utc)
        day = at.date()
        if day < today:
            days.setdefault(day, []).append((at, cost))
    daily = {}
    for day, entries in days.items():
        latest = max(at for at, _ in entries)
        values = {cost for at, cost in entries if at == latest}
        if len(values) == 1:
            daily[day] = values.pop()
    empty["history_sample_days"] = len(daily)
    for distance in (1, 7):
        previous = daily.get(today - timedelta(days=distance))
        if previous not in {None, 0}:
            empty[f"change_{distance}d"] = number((value - previous) / abs(previous))
    if daily:
        empty["history_percentile"] = sum(cost <= value for cost in daily.values()) / len(daily)
    return empty


def _premium(quote):
    inverse = (
        quote.provider in {"deribit", "okx"}
        and quote.premium_currency == "BTC"
        and quote.price_contract_version == OPTION_PRICE_VERSION
    )
    values = (
        (quote.native_bid, quote.native_ask, quote.native_mark)
        if inverse
        else (quote.bid, quote.ask, quote.mark)
    )
    bid, ask, mark = (option_amount(value) for value in values)
    if bid is not None and ask is not None and 0 <= bid <= ask and ask > 0:
        # Monetary arithmetic is decimal; a mark is an independent fallback,
        # never a substitute for an executable bid/ask or a liquidity claim.
        with localcontext() as context:
            context.prec = max(50, len(bid.as_tuple().digits) + 2, len(ask.as_tuple().digits) + 2)
            return (bid + ask) / 2, "mid"
    if mark is not None and mark >= 0:
        return mark, "mark"
    return None, "unavailable"


def compute_protection_costs(quotes, spot_price, *, as_of, model, liquidity):
    result = missing_protection()
    denominator = price(spot_price)
    spot = number(denominator)
    scopes = {(quote.expiry, quote.provider) for quote in quotes}
    modern = bool(quotes) and all(
        quote.price_contract_version == OPTION_PRICE_VERSION for quote in quotes
    )
    if (
        len(scopes) != 1
        or (not modern and (spot is None or spot <= 0))
        or not isinstance(as_of, date)
    ):
        return result
    expiry, provider = next(iter(scopes))
    try:
        expiry_date = date.fromisoformat(expiry)
    except (TypeError, ValueError):
        return result
    if not provider or expiry_date < as_of:
        return result
    result.update(expiry=expiry, provider=provider, reason="delta_or_premium_missing")
    candidates = {}
    conflicts = set()
    for quote in quotes:
        if not unexpired(quote):
            continue
        if quote.option_type not in {"call", "put"}:
            continue
        strike, iv = option_price(quote.strike), number(quote.iv)
        if strike is None or strike <= 0 or iv is None or iv <= 0:
            continue
        if quote.delta is None:
            try:
                delta = number(model(quote, spot_price=spot, as_of=as_of))
            except (ValueError, OverflowError, ZeroDivisionError):
                delta = None
            source = "model_estimate"
        else:
            delta, source = number(quote.delta), "provider"
        premium, price_source = _premium(quote)
        identity = (quote.option_type, strike)
        point = (delta, source, premium, price_source)
        previous = candidates.get(identity)
        if previous is not None and previous[0] != point:
            conflicts.add(identity)
        candidates[identity] = (point, quote)

    def choose(side, target, tolerance):
        usable = []
        for (option_type, strike), (
            (delta, source, premium, price_source),
            quote,
        ) in candidates.items():
            signed = delta is not None and (0 <= delta <= 1 if side == "call" else -1 <= delta <= 0)
            if option_type != side or (option_type, strike) in conflicts or not signed:
                continue
            if premium is None or abs(delta - target) > tolerance + 1e-12:
                continue
            usable.append(
                (abs(delta - target), strike, delta, source, premium, price_source, quote)
            )
        if not usable:
            return None
        _, strike, delta, source, premium, price_source, quote = min(usable, key=lambda p: p[:2])
        inverse = (
            quote.provider in {"deribit", "okx"}
            and quote.premium_currency == "BTC"
            and quote.price_contract_version == OPTION_PRICE_VERSION
        )
        reference = (
            Decimal(1)
            if inverse
            else option_price(quote.index_price)
            if quote.price_contract_version == OPTION_PRICE_VERSION
            else denominator
        )
        currency = "BTC" if inverse else quote.price_currency or "USD"
        usable_liquidity = liquidity(quote) != "poor"
        if inverse and price_source == "mid":
            spread = (quote.native_ask - quote.native_bid) / (
                (quote.native_ask + quote.native_bid) / 2
            )
            usable_liquidity = (
                spread <= Decimal("0.05")
                and ((quote.open_interest or 0) > 0 or (quote.volume_24h or 0) > 0)
            ) or (spread <= Decimal("0.10") and (quote.open_interest or 0) > 0)
        return {
            "target_delta": target,
            "delta": delta,
            "delta_source": source,
            "strike": str(Decimal(str(strike))),
            "premium": str(premium),
            "price_source": price_source,
            "premium_currency": currency,
            "reference_price": str(reference) if reference is not None else None,
            "observed_at": (quote.quote_at or quote.observed_at).isoformat()
            if quote.quote_at or quote.observed_at
            else None,
            "liquidity_status": "usable"
            if price_source == "mid" and usable_liquidity
            else "degraded",
        }

    # Keep the existing 25D observation band; 10D must remain near 10D,
    # rather than silently reusing a 25D call as the short leg.
    call = choose("call", 0.25, 0.15)
    put = choose("put", -0.25, 0.15)
    short = choose("call", 0.10, 0.05)
    selection = {
        key: value for key, value in (("call", call), ("put", put), ("short_call", short)) if value
    }
    result["selection"] = selection
    for leg, field in ((call, COST_FIELDS[0]), (put, COST_FIELDS[1])):
        if leg:
            reference = option_price(leg["reference_price"])
            result[field] = number(Decimal(leg["premium"]) / reference) if reference else None
    consumed = [
        leg
        for leg, field in ((call, COST_FIELDS[0]), (put, COST_FIELDS[1]))
        if leg and result[field] is not None
    ]
    if (
        call
        and short
        and call["premium_currency"] == short["premium_currency"]
        and Decimal(short["strike"]) > Decimal(call["strike"])
    ):
        debit = Decimal(call["premium"]) - Decimal(short["premium"])
        if debit >= 0:
            reference = option_price(call["reference_price"])
            result[COST_FIELDS[2]] = number(debit / reference) if reference else None
            if result[COST_FIELDS[2]] is not None:
                consumed.append(short)
        else:
            # An inverted quote is not a free debit spread.
            result["spread_reason"] = "inverted_vertical_premium"
    sources = {leg["delta_source"] for leg in consumed}
    if consumed:
        result.update(
            delta_source=next(iter(sources)) if len(sources) == 1 else "mixed",
            liquidity_status="usable"
            if all(leg["liquidity_status"] == "usable" for leg in consumed)
            else "degraded",
            put_liquidity_status=put["liquidity_status"] if put else "unavailable",
            reason=None,
        )
    result["price_contract_version"] = OPTION_PRICE_VERSION if modern else None
    return result
