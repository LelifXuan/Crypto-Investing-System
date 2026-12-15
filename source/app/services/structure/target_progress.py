"""Read target milestones from the same closed candles as the published geometry."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from operator import ge, le

from app.schemas.market import CandleRead
from app.schemas.structure import (
    StructureRetiredPatternRead,
    StructureTabBundleRead,
    StructureTabSnapshotRead,
    StructureTargetProgressRead,
)
from app.services.closed_candles import candle_close_at, utc
from app.services.structure.classic import _contract_levels, _contract_point, _project_line_points
from app.services.structure.pivots import adaptive_pivot_parameters

DISPLAY_LEVELS = (
    "breakout_confirm",
    "breakdown_confirm",
    "invalidation",
    "stop_loss",
    "take_profit_1",
    "take_profit_2",
)


def retired_pattern(snapshot, progress):
    if not progress or not (progress.second_target_closed_at or progress.invalidated_closed_at):
        return None
    primary = ((snapshot.classic_patterns or {}).get("primary") if snapshot else None) or {}
    if primary.get("id") != progress.pattern_id:
        return None
    return StructureRetiredPatternRead(
        display_name=primary.get("display_name") or "经典形态",
        pattern_type=primary.get("pattern_type") or "unknown",
        progress=progress,
    )


def retire_cached_primary(bundle: StructureTabBundleRead) -> None:
    """Strip the old classic projection while a new detector publication is queued."""
    retired = retired_pattern(bundle.snapshot, bundle.target_progress)
    if not retired:
        return
    snapshot = bundle.snapshot
    bundle.retired_pattern = retired
    bundle.target_progress = None
    # A retired channel or triangle cannot retire a separately tracked M/W.
    classic = snapshot.classic_patterns or {}
    if "reversals" in classic or "recent_reversals" in classic:
        snapshot.classic_patterns = {**classic, "primary": None, "candidates": []}
    else:
        snapshot.classic_patterns = None
    classic_ids = {item.structure_id for item in snapshot.active_items if item.system == "classic"}
    snapshot.geometry = [item for item in snapshot.geometry if item.system != "classic"]
    snapshot.active_items = [item for item in snapshot.active_items if item.system != "classic"]
    snapshot.systems = [item for item in snapshot.systems if item.system != "classic"]
    snapshot.overall.text_decision = None
    bundle.events = [item for item in bundle.events if item.system != "classic"]
    bundle.alerts = [
        item
        for item in bundle.alerts
        if item.event_payload_json.get("structure_id") not in classic_ids
    ]


def _triangle_edges(primary, candles, snapshot):
    window = primary["display_range"]
    bounds = {line["role"]: line["points"] for line in primary.get("lines", [])}
    edges = []
    # Re-project the original fitted points. The displayed endpoints already
    # contain a rounded projection and a second interpolation changes the last
    # Decimal digit. Match both visible endpoints so another candidate's line
    # cannot supply this primary pattern's targets.
    for role in ("upper_boundary", "lower_boundary"):
        visible = bounds[role]
        if len(visible) != 2:
            return None
        for geometry in snapshot.geometry:
            if (
                geometry.system != "classic"
                or geometry.kind != role
                or geometry.meta_json.get("pattern_type") != primary["pattern_type"]
            ):
                continue
            original = [_contract_point(point) for point in geometry.points_json]
            if len(original) != 2:
                continue
            projected = _project_line_points(
                original, candles, window, start_index=window["start_index"]
            )
            if projected == visible:
                edges.append(original)
                break
        else:
            return None
    for points in edges:
        if not 0 <= points[0]["index"] < points[1]["index"] <= window["end_index"]:
            return None
        if any(utc(p["time"]) != utc(candles[p["index"]].ts_open) for p in points):
            return None
    return edges


def _closed_path(candles, start, snapshot, as_of):
    expected = utc(candles[start].ts_open)
    for i in range(start, len(candles)):
        bar = candles[i]
        opened = utc(bar.ts_open)
        closed = candle_close_at(opened, snapshot.timeframe)
        if (
            opened != expected
            or closed is None
            or closed > as_of
            or bar.instrument_id != snapshot.instrument_id
            or bar.timeframe != snapshot.timeframe
            or bar.source != candles[start].source
        ):
            break
        yield i, bar, closed
        expected = closed


def _triangle_confirmation(primary, candles, snapshot, as_of):
    """Read the first closed breakout of these same fitted boundaries after their last pivot."""
    window = primary["display_range"]
    end = window["end_index"]
    if (
        type(end) is not int
        or not 0 <= end < len(candles)
        or utc(window["end_time"]) != utc(candles[end].ts_open)
    ):
        return None
    edges = _triangle_edges(primary, candles, snapshot)
    if not edges:
        return None
    bullish = primary["pattern_type"] == "ascending_triangle"
    lag, _ = adaptive_pivot_parameters(snapshot.timeframe, len(candles))
    for i, bar, _ in _closed_path(candles, end, snapshot, as_of):
        if i < end + lag:
            continue
        upper, lower = (
            Decimal(
                _project_line_points(points, candles, {"projection_end_index": i}, start_index=i)[
                    -1
                ]["price"]
            )
            for points in edges
        )
        if not upper > lower > 0:
            return None
        if (bullish and bar.close > upper) or (not bullish and bar.close < lower):
            levels = _contract_levels(
                {
                    "bias": "bullish" if bullish else "bearish",
                    "levels": {"resistance": upper, "support": lower},
                }
            )
            return bullish, i, utc(bar.ts_open), levels
    return None


def target_progress(
    snapshot: StructureTabSnapshotRead | None, candles: list[CandleRead], *, as_of: datetime
) -> StructureTargetProgressRead | None:
    primary = ((snapshot.classic_patterns or {}).get("primary") if snapshot else None) or {}
    status = primary.get("status")
    if not primary.get("id"):
        return None
    try:
        if primary.get("pattern_type") in {
            "ascending_triangle",
            "descending_triangle",
        } and status in {"forming", "near_breakout", "breakout_confirmed", "breakdown_confirmed"}:
            confirmation = _triangle_confirmation(primary, candles, snapshot, as_of)
            if confirmation is None:
                return None
            bullish, start, anchor, levels = confirmation
        elif status in {"breakout_confirmed", "breakdown_confirmed"}:
            bullish = status == "breakout_confirmed"
            levels = primary["levels"]
            window = primary["display_range"]
            start = window["projection_end_index"]
            if type(start) is not int or not 0 <= start < len(candles):
                return None
            anchor = utc(window["projection_end_time"])
        else:
            return None
        reached, stopped = (ge, le) if bullish else (le, ge)
        trigger, first, second, stop = (
            Decimal(str(levels[key]))
            for key in (
                "breakout_confirm" if bullish else "breakdown_confirm",
                "take_profit_1",
                "take_profit_2",
                "invalidation",
            )
        )
        if not (stop < trigger < first < second if bullish else stop > trigger > first > second):
            return None
    except (InvalidOperation, ValueError, KeyError, TypeError):
        return None
    confirmation = candles[start]
    if utc(confirmation.ts_open) != anchor or stopped(confirmation.close, trigger):
        return None

    result = StructureTargetProgressRead(
        pattern_id=primary["id"],
        confirmed_levels={key: str(levels[key]) for key in DISPLAY_LEVELS if key in levels},
    )
    for _, bar, closed in _closed_path(candles, start, snapshot, as_of):
        if result.confirmation_closed_at is None:
            result.confirmation_closed_at = closed
        # The confirmation and the milestones both use closes. A wick on
        # the breakout bar may precede confirmation and cannot establish a hit.
        if stopped(bar.close, stop):
            result.invalidated_closed_at = closed
            break
        if result.first_target_closed_at is None and reached(bar.close, first):
            result.first_target_closed_at = closed
        if reached(bar.close, second):
            result.second_target_closed_at = closed
            break
    return result if result.confirmation_closed_at is not None else None
