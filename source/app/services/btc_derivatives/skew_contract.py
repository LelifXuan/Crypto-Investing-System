"""25D observations belong to one expiry and venue, never a stitched chain."""

from datetime import date
from math import isfinite

from app.services.btc_derivatives.option_money import price
from app.services.btc_derivatives.option_price_contract import OPTION_PRICE_VERSION, unexpired

SKEW_VERSION = "same-expiry-25d.v1"


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if isfinite(result) else None


def compute_skew(quotes, spot_price, *, as_of, delta_tolerance, model):
    scopes = {(quote.expiry, quote.provider) for quote in quotes}
    unavailable = {
        "contract_version": SKEW_VERSION,
        "put_call_skew": None,
        "risk_reversal": None,
        "status": "data_insufficient",
        "delta_source": "unavailable",
        "delta_band": "outside_band",
        "fallback_sides": [],
    }
    tolerance = number(delta_tolerance)
    if len(scopes) != 1 or tolerance is None or not 0 <= tolerance < 0.25:
        return {**unavailable, "reason": "scope_or_tolerance_unverified"}
    expiry, provider = next(iter(scopes))
    context = {"expiry": expiry, "provider": provider}
    try:
        expiry_date = date.fromisoformat(expiry)
    except (ValueError, TypeError):
        return {**unavailable, **context, "reason": "expiry_unverified"}
    if as_of is not None and expiry_date < as_of:
        return {**unavailable, **context, "reason": "expired_scope"}
    candidates = {"call": {}, "put": {}}
    references = {}
    conflicts = set()
    for quote in quotes:
        if not unexpired(quote):
            continue
        iv, strike = number(quote.iv), price(quote.strike)
        if iv is None or iv <= 0 or strike is None or strike <= 0:
            continue
        if quote.delta is None:
            spot = number(spot_price)
            own_reference = (
                quote.price_contract_version == OPTION_PRICE_VERSION
                and price(quote.model_reference_price) is not None
            )
            if not own_reference and (spot is None or spot <= 0):
                continue
            try:
                delta = number(model(quote, spot_price=spot, as_of=as_of))
            except (ValueError, OverflowError, ZeroDivisionError):
                delta = None
            source = "model_estimate"
        else:
            delta, source = number(quote.delta), "provider"
        if delta is None or not (
            0 <= delta <= 1 if quote.option_type == "call" else -1 <= delta <= 0
        ):
            continue
        # Native zero is real, not permission to substitute a model delta.
        identity = (quote.option_type, strike)
        point = (delta, iv, source)
        reference = (
            {
                "forward_price": str(quote.model_reference_price),
                "expires_at": quote.expires_at.isoformat() if quote.expires_at else None,
                "valuation_at": quote.observed_at.isoformat() if quote.observed_at else None,
            }
            if source == "model_estimate" and quote.price_contract_version == OPTION_PRICE_VERSION
            else {}
        )
        previous = candidates[quote.option_type].get(strike)
        if previous is not None and (previous != point or references.get(identity) != reference):
            conflicts.add(identity)
        candidates[quote.option_type][strike] = point
        references[identity] = reference

    def side(option_type, target):
        points = sorted(
            (delta, strike, iv, source)
            for strike, (delta, iv, source) in candidates[option_type].items()
            if (option_type, strike) not in conflicts
            and abs(abs(delta) - 0.25) <= tolerance + 1e-12
        )
        if not points:
            return None
        # Conflicting IVs at an identical rounded delta cannot define one curve.
        by_delta = {}
        for delta, _, iv, _ in points:
            by_delta.setdefault(delta, set()).add(iv)
        ambiguous = {delta for delta, values in by_delta.items() if len(values) > 1}
        points = [point for point in points if point[0] not in ambiguous]
        if not points:
            return None
        lower = max((p for p in points if p[0] <= target), default=None)
        upper = min((p for p in points if p[0] >= target), default=None)
        chosen = [min(points, key=lambda p: (abs(p[0] - target), p[1]))]
        interpolated = bool(lower and upper and lower[0] != upper[0])
        if interpolated:
            chosen = [lower, upper]
            weight = (target - lower[0]) / (upper[0] - lower[0])
            iv = lower[2] + weight * (upper[2] - lower[2])
            delta = target
        else:
            delta, _, iv, _ = chosen[0]
        representative = min(chosen, key=lambda p: (abs(p[0] - target), p[1]))
        return {
            "iv": iv,
            "delta": delta,
            "strike": representative[1],
            "interpolated": interpolated,
            "anchors": [
                {
                    "strike": str(p[1]),
                    "delta": p[0],
                    "iv": p[2],
                    "delta_source": p[3],
                    **references.get((option_type, p[1]), {}),
                }
                for p in chosen
            ],
        }

    call, put = side("call", 0.25), side("put", -0.25)
    if call is None or put is None:
        return {**unavailable, **context, "reason": "same_scope_25d_pair_missing"}
    anchors = call["anchors"] + put["anchors"]
    sources = {anchor["delta_source"] for anchor in anchors}
    delta_source = next(iter(sources)) if len(sources) == 1 else "mixed"
    skew = round(put["iv"] - call["iv"], 10)
    return {
        **unavailable,
        **context,
        "status": "ok",
        "put_call_skew": skew,
        "risk_reversal": -skew,
        "call_strike": call["strike"],
        "put_strike": put["strike"],
        "call_iv": call["iv"],
        "put_iv": put["iv"],
        "call_delta": call["delta"],
        "put_delta": put["delta"],
        "interpolated": call["interpolated"] or put["interpolated"],
        "delta_source": delta_source,
        "delta_band": "exact_25d"
        if all(abs(abs(side["delta"]) - 0.25) < 1e-9 for side in (call, put))
        else "near_25d",
        "provider_delta_coverage": sum(p["delta_source"] == "provider" for p in anchors)
        / len(anchors),
        "evidence": {"call": call["anchors"], "put": put["anchors"]},
        "model_input_contract_version": OPTION_PRICE_VERSION
        if any(quote.price_contract_version == OPTION_PRICE_VERSION for quote in quotes)
        else None,
    }


def verified_skew_history(points):
    """A read projection; original historical facts and independent metrics stay."""
    return [
        {
            **point,
            "skew_25d": point.get("skew_25d")
            if point.get("skew_25d_contract_version") == SKEW_VERSION
            and point.get("skew_25d_source") in {"provider", "model_estimate", "mixed"}
            else None,
        }
        for point in points
    ]
