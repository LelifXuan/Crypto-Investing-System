"""Sample visibility is distinct from continuity of any underlying resting order."""

from app.schemas.research_liquidity import (
    LiquidityInput,
    LiquidityLevelObservation,
    LiquidityPersistence,
)
from app.services.research_liquidity_parser import input_bytes


def persistence(documents, market, current, records, *, as_of):
    observations = tuple(record for record in records if record.fact.event_time <= as_of)
    levels = []
    loaded = []
    failed = False
    for record in observations:
        try:
            raw = documents.get(record.fact.metadata["input_document"])
            data = LiquidityInput.model_validate_json(raw)
            if data.kind != "book" or data.instrument.market != market or input_bytes(data) != raw:
                raise ValueError("liquidity_input_scope_invalid")
            loaded.append(data)
        except (OSError, ValueError, KeyError):
            failed = True
    if current:
        for side in ("bid", "ask"):
            price = current.fact.values[f"large_{side}_price"]
            comparable = visible = 0
            for data in loaded:
                snapshot_levels = data.bids if side == "bid" else data.asks
                low, high = (
                    min(level.price for level in snapshot_levels),
                    max(level.price for level in snapshot_levels),
                )
                if low <= price <= high:
                    comparable += 1
                    visible += any(level.price == price for level in snapshot_levels)
            levels.append(
                LiquidityLevelObservation(
                    side=side,
                    price=price,
                    quote_amount_usdt=current.fact.values[f"large_{side}_quote_usdt"],
                    comparable_samples=None if failed else comparable,
                    visible_samples=None if failed else visible,
                )
            )
    stamps = sorted(record.fact.event_time for record in observations)
    gapped = any((b - a).total_seconds() > 120 for a, b in zip(stamps, stamps[1:], strict=False))
    status = (
        "history_unavailable"
        if failed
        else "insufficient_samples"
        if len(stamps) < 3
        else "gapped"
        if gapped
        else "observed_samples"
    )
    return LiquidityPersistence(
        status=status,
        calculated_at=as_of,
        observations=observations,
        sample_fact_ids=[record.fact_id for record in observations],
        sample_count=len(observations),
        first_event_at=stamps[0] if stamps else None,
        last_event_at=stamps[-1] if stamps else None,
        levels=levels,
    )
