"""Read-only contact observations; no trade permission or intrabar path inference."""

from app.schemas.research_technical import ResearchVegasObservation, VegasContact


def vegas_observation(analysis, systems, points):
    base = dict(
        formula_version="vegas-contact-observation-v2"
        if systems.formula_version in {"ema-vegas-arrangement-v3", "ema-vegas-arrangement-v4"}
        else "vegas-contact-observation-v1",
        timeframe=analysis.series.timeframe,
        event_time_ms=analysis.event_time_ms,
        maturity=systems.vegas_maturity,
        excluded_direction="unavailable",
    )
    if analysis.formula_version == "crypto-price-v1":
        return ResearchVegasObservation(**base, status="legacy_profile")
    available = systems.vegas_direction != "unavailable"
    if available:
        base["excluded_direction"] = {
            "bullish_alignment": "short",
            "bearish_alignment": "long",
        }.get(systems.vegas_direction, "none")
    current, previous = points[-1], points[-2] if len(points) > 1 else None
    contacts = []
    for channel, periods in (("fast", (144, 169)), ("slow", (576, 676))):
        values = [current["ema"].get(str(p)) for p in periods]
        if any(value is None for value in values):
            continue
        low, high = sorted(values)
        old = [previous["ema"].get(str(p)) for p in periods] if previous else []
        old_bounds = sorted(old) if old and all(v is not None for v in old) else None
        for subject in ("price_range", "ema12"):
            prior = (
                previous["candle"].close
                if previous and subject == "price_range"
                else previous["ema"].get("12")
                if previous
                else None
            )
            approach = (
                "unknown"
                if prior is None or old_bounds is None
                else "above"
                if prior > old_bounds[1]
                else "below"
                if prior < old_bounds[0]
                else "inside"
            )
            relation = None
            if subject == "price_range":
                # This is OHLC overlap with the CLOSE-TIME tunnel, not proof of
                # a moving intrabar tunnel touch or the order of high/low.
                if current["candle"].low <= high and current["candle"].high >= low:
                    relation = "range_overlap"
            else:
                value = current["ema"]["12"]
                if value is None:
                    continue
                if low <= value <= high:
                    relation = "inside"
                elif (approach == "above" and value < low) or (
                    approach == "below" and value > high
                ):
                    # A crossing between endpoints is not an executable fill.
                    relation = "crossed_between_closes"
            if relation:
                contacts.append(
                    VegasContact(
                        channel=channel,
                        subject=subject,
                        relation=relation,
                        approach=approach,
                        lower=low,
                        upper=high,
                    )
                )
    return ResearchVegasObservation(
        **base, status="available" if available else "history_insufficient", contacts=contacts
    )
