"""Read-only BTC target cutoff sensitivity.

Run from source with python -m scripts.compare_workspace_target_cutoffs.

Only triggered projections are compared. The retrospective prefix is NOT a
publication or proof that these bytes were known at the original close.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.models.instrument import Instrument
from app.schemas.trading_workspace import Direction, OpportunityState, SetupType
from app.services.trading_workspace import setups
from app.services.trading_workspace.history_assembly import (
    HistoryAssemblyError,
    HistorySeriesIdentity,
    assemble_archive_history,
    build_workspace_from_history,
)
from app.services.trading_workspace.profiles import get_profile, map_catalog_instrument
from scripts.find_real_plan_sample_20261122 import _known_window, load_closed_rows

BTC = "btc-usdt-perp"
RULES = setups.SETUP_RULES


def screen(ev, levels, index):
    """Hold entry, stop, fees and nearest-target policy fixed. Never shop for RR."""
    g = ev.geometry
    direction = ev.direction
    level = setups._select_target(
        levels,
        setups._TARGET_KIND[direction],
        setups._worst_entry(g.entry_zone_low, g.entry_zone_high, direction),
        direction,
        confirmed_upto=index,
    )
    price = level.price if level else None
    _, _, rr, result = setups._screen_geometry(
        direction=direction,
        zone_low=g.entry_zone_low,
        zone_high=g.entry_zone_high,
        protective=g.protective_stop,
        target=price,
        fee_rate=RULES.fee_rate_per_side,
        min_rr=RULES.min_net_reward_risk,
    )
    reached = price is not None and (
        ev.confirmation_close >= price
        if direction is Direction.LONG
        else ev.confirmation_close <= price
    )
    return {
        "cutoff": index,
        "confirmed": level.confirmed_at_index if level else None,
        "target": str(price) if price is not None else None,
        "net_rr": str(rr) if rr is not None else None,
        "screen": result.value,
        "reached_at_trigger": reached if level else None,
        "geometry_pass": result is setups.RRScreen.PASS and not reached,
    }


def compare(ev, levels):
    anchor = ev.anchor.confirmed_at_index
    # Breakout retests freeze eligible levels BEFORE the breakout bar.
    frozen = ev.atr_bar_index if ev.setup is SetupType.BREAKOUT_RETEST else anchor
    baseline = screen(ev, levels, frozen)
    g = ev.geometry.as_dict()
    if (baseline["target"], baseline["net_rr"], baseline["screen"]) != (
        g["target"],
        g["net_reward_risk"],
        g["rr_screen"],
    ):
        raise ValueError("frozen geometry does not reproduce the application")
    return {
        "anchor": screen(ev, levels, anchor),
        "production": baseline,
        "trigger": screen(ev, levels, ev.trigger_bar_index),
    }


def inspect_trigger(ev, window, raw, build, cursor, duration):
    """Recompute using no bars beyond the trigger. Never backdate a late import."""
    close = ev.triggered_at
    prefix = [row for row in window if row["ts_open"] + duration <= close]
    trigger = next(row for row in prefix if row["ts_open"] + duration == close)
    first = min(
        t
        for t in (trigger["created_at"], trigger["closed_confirmed_at"])
        if t is not None and t >= close
    )
    record = {
        "trigger_close": close.isoformat(),
        "trigger_first_evidence": first.isoformat(),
        "setup": ev.setup.value,
        "direction": ev.direction.value,
        "anchor_price": str(ev.anchor.price),
        "geometry": ev.geometry.as_dict(),
        "gaps": ev.gaps,
        "production_review_at_cursor": ev.trigger_review,
        "trigger_close_comparison": None,
    }
    try:
        replay = build(prefix, cursor)
    except HistoryAssemblyError as exc:
        return {**record, "unknown": exc.code}
    matched = next(
        (
            e
            for e in replay.workspace.evaluations
            if e.setup == ev.setup
            and e.direction == ev.direction
            and e.triggered_at == close
            and e.anchor == ev.anchor
            and e.geometry == ev.geometry
            and e.trigger_bar_index == ev.trigger_bar_index
        ),
        None,
    )
    if not matched or matched.trigger_bar_index != len(replay.history.candles) - 1:
        return {**record, "unknown": "prefix_did_not_reproduce_trigger"}
    record["retrospective"] = compare(matched, replay.bridge.levels)
    if first > close:
        return {**record, "unknown": "trigger_candle_known_later"}
    # Even a timely trigger bar cannot certify the earlier window. Require
    # identical input history from the independent as-of-close database view.
    try:
        at_close = build(_known_window(raw, close), close)
    except HistoryAssemblyError as exc:
        return {**record, "unknown": exc.code}
    if at_close.history.candles != replay.history.candles or not any(
        e.setup == matched.setup
        and e.direction == matched.direction
        and e.triggered_at == close
        and e.geometry == matched.geometry
        and e.anchor == matched.anchor
        for e in at_close.workspace.evaluations
    ):
        return {**record, "unknown": "different_window_at_trigger"}
    record["trigger_close_comparison"] = compare(matched, at_close.bridge.levels)
    return record


def scan(raw, instrument, interval, horizon, start, end):
    profile = get_profile(f"crypto_{horizon}")
    identity = HistorySeriesIdentity(
        instrument_id=BTC,
        bar_interval=interval,
        asset=instrument.asset,
        product=instrument.product,
        quote_currency=instrument.quote_currency,
        venue=instrument.venue,
    )
    stamps = sorted(
        {
            stamp
            for row in raw
            for key in ("created_at", "closed_confirmed_at")
            if (stamp := row.get(key)) and start <= stamp < end
        }
    )

    def build(rows, now):
        archive = assemble_archive_history(rows, identity=identity, now=now)
        return build_workspace_from_history(
            archive.history,
            instrument=instrument,
            profile=profile,
            assembly=archive,
            source_refs=[f"{BTC}:{interval}"],
            input_bar_count=len(rows),
        )

    observations = []
    states, skipped = Counter(), Counter()
    for cursor in stamps:
        if cursor < instrument.valid_from or (
            instrument.valid_to and cursor >= instrument.valid_to
        ):
            skipped["outside_catalog_validity"] += 1
            continue
        window = _known_window(raw, cursor)
        try:
            result = build(window, cursor)
        except HistoryAssemblyError as exc:
            skipped[exc.code] += 1
            continue
        for ev in result.workspace.evaluations:
            if ev.state is None:
                continue
            states[ev.state.value] += 1
            if ev.state is not OpportunityState.TRIGGERED:
                continue

            observation = inspect_trigger(
                ev, window, raw, build, cursor, timedelta(milliseconds=result.duration_ms)
            )
            observations.append({"cursor": cursor.isoformat(), **observation})

    return {
        "cutoffs": len(stamps),
        "skipped": skipped,
        "states": states,
        "distinct_triggers": len(
            {(r["trigger_close"], r["setup"], r["direction"]) for r in observations}
        ),
        "unknown": Counter(r["unknown"] for r in observations if "unknown" in r),
        "observations": observations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--start", type=datetime.fromisoformat, required=True)
    parser.add_argument("--end", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if any(t.tzinfo is None for t in (args.start, args.end)) or args.start >= args.end:
        parser.error("provide ordered timezone-aware timestamps for [start, end)")
    start, end = args.start.astimezone(UTC), args.end.astimezone(UTC)
    uri = args.source.resolve().as_uri() + "?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with Session(engine) as session:
            instrument = map_catalog_instrument(session.get(Instrument, BTC)).instrument
    finally:
        engine.dispose()
    if instrument is None:
        parser.error("BTC instrument metadata unavailable")
    report = {
        "instrument": BTC,
        "start": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "rules": RULES.as_metadata(),
    }
    for interval, horizon in (("1d", "daily"), ("4h", "h4")):
        raw = load_closed_rows(args.source, BTC, interval)
        report[horizon] = scan(raw, instrument, interval, horizon, start, end)
        report[horizon]["archive_sha256"] = hashlib.sha256(
            json.dumps(raw, sort_keys=True, default=str).encode()
        ).hexdigest()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
