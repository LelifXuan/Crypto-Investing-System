"""Evidence contract for hypothetical legacy signal-price observations.

This is not an execution ledger: a triggered signal still does not prove a
fill, its price, costs or point-in-time provider revisions.
"""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from app.core.decimal_utils import D
from app.schemas.market import CandleRead
from app.services.closed_candles import (
    REFERENCE_INPUT_CONTRACT,
    candle_close_at,
    input_hash,
    select_closed_window,
    utc,
)
from app.services.data_freshness import expected_closed_bar_ts

OBSERVATION_VERSION = "signal-price-observation-v2"
OBSERVATION_BASIS = "hypothetical_declared_entry_after_trigger"
WINDOW = 24


def is_observable_signal(signal) -> bool:
    trigger = {"long": "LONG_TRIGGERED", "short": "SHORT_TRIGGERED"}
    try:
        if signal.direction not in trigger or signal.signal_state != trigger[signal.direction]:
            return False
        entry, stop, target = (
            D(value)
            for value in (signal.entry_price, signal.stop_loss_price, signal.take_profit_price)
        )
        target_2 = D((signal.metadata_json or {}).get("take_profit_2"))
        if not all(value.is_finite() and value > 0 for value in (entry, stop, target)):
            return False
        if not target_2.is_finite() or target_2 < 0:
            return False
        if signal.direction == "long":
            return stop < entry < target and (not target_2 or target_2 >= target)
        return target < entry < stop and (not target_2 or target_2 <= target)
    except (AttributeError, InvalidOperation, TypeError, ValueError):
        return False


def expected_first_open(signal) -> datetime | None:
    if not isinstance(signal.signal_ts, datetime):
        return None
    floor = expected_closed_bar_ts(signal.timeframe, now=utc(signal.signal_ts), grace_seconds=0)
    return candle_close_at(floor, signal.timeframe) if floor is not None else None


def validated_candles(signal, rows, *, as_of):
    """Accept exactly one complete, same-source sequence following the signal."""
    first = expected_first_open(signal)
    if first is None:
        return []
    groups = {}
    for row in rows:
        try:
            source = row.source
            opened = utc(row.ts_open)
            if (
                isinstance(source, str)
                and source.strip()
                and row.instrument_id == signal.instrument_id
                and row.timeframe == signal.timeframe
                and opened >= first
            ):
                groups.setdefault(source, []).append(row)
        except (AttributeError, TypeError, ValueError):
            return []
    eligible = []
    for source, candidates in groups.items():
        candidates.sort(key=lambda item: utc(item.ts_open))
        window = select_closed_window(candidates[:WINDOW], signal.timeframe, as_of=as_of)
        if (
            window.quality == "continuous"
            and len(window.candles) == WINDOW
            and utc(window.candles[0].ts_open) == first
            and all(item.source == source for item in window.candles)
        ):
            eligible.append(window.candles)
    # Without a recorded source identity, choosing between two complete
    # histories would silently mix assumptions. Leave the outcome pending.
    return eligible[0] if len(eligible) == 1 else []


def make_evidence(signal, candles, *, as_of):
    context = signal.context_snapshot_json
    return {
        "version": OBSERVATION_VERSION,
        "basis": OBSERVATION_BASIS,
        "instrument_id": signal.instrument_id,
        "timeframe": signal.timeframe,
        "signal_ts": utc(signal.signal_ts).isoformat(),
        "signal_price_source": context.get("price_source") if isinstance(context, dict) else None,
        "source": candles[0].source,
        "captured_at": utc(as_of).isoformat(),
        "input_contract": REFERENCE_INPUT_CONTRACT,
        "input_hash": input_hash(signal.instrument_id, signal.timeframe, candles),
        "point_in_time_status": "not_established",
        "actual_fill_proven": False,
        "fees_and_slippage": "not_included",
        "candles": [
            {
                "candle_id": item.candle_id,
                "instrument_id": item.instrument_id,
                "timeframe": item.timeframe,
                "ts_open": utc(item.ts_open).isoformat(),
                "source": item.source,
                **{
                    field: str(getattr(item, field))
                    for field in ("open", "high", "low", "close", "volume")
                },
            }
            for item in candles
        ],
    }


def has_valid_evidence(signal, outcome) -> bool:
    if not isinstance(outcome.payload_json, dict):
        return False
    evidence = outcome.payload_json.get("observation_evidence")
    if not isinstance(evidence, dict):
        return False
    try:
        captured_at = utc(evidence.get("captured_at"))
        context = signal.context_snapshot_json
        signal_price_source = context.get("price_source") if isinstance(context, dict) else None
        if (
            not is_observable_signal(signal)
            or outcome.signal_key != signal.signal_key
            or outcome.instrument_id != signal.instrument_id
            or outcome.timeframe != signal.timeframe
            or outcome.signal_type != signal.signal_type
            or outcome.direction != signal.direction
            or utc(outcome.signal_ts) != utc(signal.signal_ts)
            or evidence.get("version") != OBSERVATION_VERSION
            or evidence.get("basis") != OBSERVATION_BASIS
            or evidence.get("instrument_id") != signal.instrument_id
            or evidence.get("timeframe") != signal.timeframe
            or utc(evidence.get("signal_ts")) != utc(signal.signal_ts)
            or evidence.get("signal_price_source") != signal_price_source
            or evidence.get("input_contract") != REFERENCE_INPUT_CONTRACT
            or evidence.get("point_in_time_status") != "not_established"
            or evidence.get("actual_fill_proven") is not False
            or evidence.get("fees_and_slippage") != "not_included"
            or captured_at > datetime.now(UTC)
            or not isinstance(evidence.get("candles"), list)
            or len(evidence["candles"]) != WINDOW
        ):
            return False
        rows = [CandleRead.model_validate(item) for item in evidence["candles"]]
        candles = validated_candles(signal, rows, as_of=captured_at)
        return bool(
            len(candles) == WINDOW
            and evidence.get("source") == candles[0].source
            and evidence.get("input_hash")
            == input_hash(signal.instrument_id, signal.timeframe, candles)
            and isinstance(signal.entry_price, Decimal)
            and signal.entry_price.is_finite()
            and signal.entry_price > 0
        )
    except (AttributeError, TypeError, ValueError, KeyError):
        return False
