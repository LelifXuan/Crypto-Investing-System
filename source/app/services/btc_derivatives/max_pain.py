"""Exact payout over the received expiry chain; missing OI is never a zero."""

from decimal import Decimal, localcontext

from app.services.btc_derivatives.option_money import amount, price

MAX_PAIN_VERSION = "observed-option-oi-payout.v1"


def max_pain(rows, *, source_quotes=None):
    rows = list(rows)
    quotes = (
        list(source_quotes)
        if source_quotes is not None
        else [side for row in rows for side in (row.call, row.put) if side is not None]
    )
    coverage = {
        "scope": "received_option_chain",
        "option_count": len(quotes),
        "missing_oi_count": sum(amount(quote.open_interest) is None for quote in quotes),
    }
    result = {
        "contract_version": MAX_PAIN_VERSION,
        "coverage": coverage,
        "strike": None,
        "total_payout": None,
        "payout_curve": [],
        "status": "data_insufficient",
        "reason": "empty_chain",
        "warning": "最大痛点缺少可计算的期权持仓数据，不是价格预测。",
    }
    if not quotes:
        return result
    # Do not combine venues/expiries or let last-row-wins chain assembly hide
    # conflicting OI. Identical observations count once, including true zero.
    identities = {}
    scopes = set()
    for quote in quotes:
        strike = price(quote.strike)
        if strike is None or quote.option_type not in {"call", "put"} or not quote.expiry:
            return {**result, "reason": "invalid_identity"}
        scope = ((quote.provider or "").strip().lower(), quote.expiry)
        scopes.add(scope)
        key = (*scope, strike, quote.option_type)
        value = amount(quote.open_interest)
        if key in identities and identities[key] != value:
            return {**result, "reason": "conflicting_oi"}
        identities[key] = value
    if len(scopes) != 1:
        return {**result, "reason": "mixed_scope"}
    provider, expiry = next(iter(scopes))
    coverage.update(provider=provider or None, expiry=expiry, unique_option_count=len(identities))
    if coverage["missing_oi_count"]:
        return {**result, "reason": "missing_oi"}
    if not any(value > 0 for value in identities.values()):
        return {**result, "reason": "zero_oi"}
    observed_rows = {
        (price(row.strike), side)
        for row in rows
        for side, quote in (("call", row.call), ("put", row.put))
        if quote is not None and row.expiry == expiry
    }
    if observed_rows != {(key[2], key[3]) for key in identities}:
        return {**result, "reason": "chain_scope_mismatch"}
    strikes = sorted({key[2] for key in identities})
    # The derivative of payout between adjacent strikes is cumulative call OI
    # minus remaining put OI. Sweep once after sorting instead of O(strikes²).
    curve = []
    with localcontext() as context:
        # Accepted inputs have at most 100 coefficient digits and |exponent|≤100.
        # Retain tiny contributions when sweeping across the full accepted range;
        # 256 digits can lose them through cancellation even though OI is valid.
        context.prec = 1024
        calls = {strike: Decimal(0) for strike in strikes}
        puts = dict(calls)
        for (_, _, strike, side), value in identities.items():
            (calls if side == "call" else puts)[strike] += value
        remaining_puts = sum(puts.values(), Decimal(0))
        cumulative_calls = Decimal(0)
        previous = strikes[0]
        payout = sum((puts[strike] * (strike - previous) for strike in strikes), Decimal(0))
        for strike in strikes:
            payout += (strike - previous) * (cumulative_calls - remaining_puts)
            curve.append({"strike": strike, "total_payout": payout})
            cumulative_calls += calls[strike]
            remaining_puts -= puts[strike]
            previous = strike
    best = min(curve, key=lambda item: (item["total_payout"], item["strike"]))
    return {
        **result,
        **best,
        "payout_curve": curve,
        "status": "ok",
        "reason": None,
        "warning": "最大痛点仅作为期权持仓分布参考，不是价格预测。",
    }


def verified_max_pain_history(points):
    """Old records cannot establish whether null OI was replaced by zero."""
    return [
        {
            **point,
            "max_pain_strike": (
                point.get("max_pain_strike")
                if point.get("max_pain_contract_version") == MAX_PAIN_VERSION
                and point.get("max_pain_status") == "ok"
                else None
            ),
        }
        if "max_pain_strike" in point
        else dict(point)
        for point in points
    ]


def max_pain_movement(points):
    # A missing sample is a break, not permission to join two older levels.
    if len(points) < 2:
        return "data_insufficient"
    left, right = points[-2:]
    if any(
        not left.get(field) or left.get(field) != right.get(field)
        for field in ("source_provider", "source_expiry")
    ):
        return "data_insufficient"
    previous, current = (price(point.get("max_pain_strike")) for point in points[-2:])
    if previous is None or current is None:
        return "data_insufficient"
    return "rising" if current > previous else "falling" if current < previous else "stable"
