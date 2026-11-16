"""Causal daily readings from the existing BTCUSDT public history endpoints."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext

from app.services.btc_derivatives.funding_contract import epoch_clock

HISTORY_VERSION = "btc-native-daily-history.v1"
FUNDING_Z_VERSION = "daily-settled-funding-z.v1"
BASELINE_DAYS = 30
DAY = timedelta(days=1)
MILLISECOND = timedelta(milliseconds=1)


def number(value, *, positive=False, signed=False):
    if isinstance(value, (float, bool)) or value is None:
        return None
    wire = str(value)
    if len(wire) > 128 or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", wire):
        return None
    try:
        result = Decimal(wire)
    except (InvalidOperation, ValueError, TypeError):
        return None
    if (
        not result.is_finite()
        or abs(result.adjusted()) > 100
        or not signed
        and result < 0
        or positive
        and result == 0
    ):
        return None
    return result


def unique(rows):
    """Identical repeats are idempotent; conflicting facts remain unavailable."""
    values, conflicts = {}, set()
    for identity, value in rows:
        if identity in values and values[identity] != value:
            conflicts.add(identity)
        values[identity] = value
    return {k: v for k, v in values.items() if k not in conflicts}, conflicts


def _funding_days(raw, as_of):
    inputs = []
    for row in raw if isinstance(raw, list) and len(raw) <= 2000 else []:
        if not isinstance(row, dict) or row.get("symbol") != "BTCUSDT":
            continue
        clock, rate = (
            epoch_clock(row.get("fundingTime")),
            number(row.get("fundingRate"), signed=True),
        )
        if (
            clock
            and clock <= as_of
            and rate is not None
            and row.get("rateType") in {None, "Regular"}
        ):
            inputs.append((clock, rate))
    values, conflicts = unique(inputs)
    clocks = sorted(values)
    # Binance fundingTime carries small posting jitter. Align only for schedule
    # validation, never rewrite the actual observation or its UTC calendar day.
    aligned = []
    for clock in clocks:
        minute = clock.replace(second=0, microsecond=0)
        slot = minute if clock - minute <= timedelta(seconds=30) else minute + timedelta(minutes=1)
        aligned.append(slot if abs(slot - clock) <= timedelta(seconds=1) else None)
    buckets = defaultdict(list)
    for index, clock in enumerate(clocks):
        buckets[clock.date()].append(index)
    days = {}
    for day, indices in buckets.items():
        start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
        end = start + DAY
        if end > as_of:
            continue
        observations = [
            {"at": clocks[i].isoformat(), "rate": str(values[clocks[i]])} for i in indices
        ]
        info = {"observations": observations, "state": "incomplete", "mean": None, "zscore": None}
        days[day] = info
        first, last = indices[0], indices[-1]
        if first == 0 or last + 1 >= len(clocks) or any(start <= c < end for c in conflicts):
            continue
        bracket = aligned[first - 1 : last + 2]
        if any(clock is None for clock in bracket):
            continue
        spacing = bracket[1] - bracket[0]
        if (
            spacing <= timedelta(0)
            or spacing > DAY
            or spacing % timedelta(minutes=1)
            or any(b - a != spacing for a, b in zip(bracket, bracket[1:], strict=False))
            or DAY % spacing
            or len(indices) != DAY // spacing
        ):
            continue
        # This describes the observed settlement schedule, not the current or
        # future contractual payment interval. A changed schedule is a new cohort.
        schedule = tuple(int((aligned[i] - start).total_seconds()) for i in indices)
        with localcontext() as context:
            context.prec = 50
            mean = sum((values[clocks[i]] for i in indices), Decimal(0)) / len(indices)
        info.update(
            state="complete",
            mean=mean,
            observed_spacing_minutes=int(spacing.total_seconds() // 60),
            alignment_tolerance_ms=1000,
            anchors={
                "previous_at": clocks[first - 1].isoformat(),
                "next_at": clocks[last + 1].isoformat(),
            },
            schedule=schedule,
        )
    for day, info in days.items():
        if info["state"] != "complete":
            continue
        baseline = [days.get(day - timedelta(days=n)) for n in range(BASELINE_DAYS, 0, -1)]
        if any(
            not item or item["state"] != "complete" or item["schedule"] != info["schedule"]
            for item in baseline
        ):
            continue
        with localcontext() as context:
            context.prec = 50
            means = [item["mean"] for item in baseline]
            average = sum(means, Decimal(0)) / BASELINE_DAYS
            variance = sum(((value - average) ** 2 for value in means), Decimal(0)) / BASELINE_DAYS
            deviation = variance.sqrt()
            info["baseline"] = {
                "days": BASELINE_DAYS,
                "start": (day - timedelta(days=BASELINE_DAYS)).isoformat(),
                "end": (day - DAY).isoformat(),
                "mean": str(average),
                "stdev": str(deviation),
                "formula_version": FUNDING_Z_VERSION,
                "inputs": [
                    {
                        "day": (day - timedelta(days=BASELINE_DAYS - index)).isoformat(),
                        "mean": str(item["mean"]),
                        "observations": item["observations"],
                        "anchors": item["anchors"],
                    }
                    for index, item in enumerate(baseline)
                ],
            }
            if deviation > 0:
                info["zscore"] = (info["mean"] - average) / deviation
    return days


def normalize_binance_history(payloads, *, as_of: datetime, received_at=None):
    """Daily buckets carry field clocks; they do not assert simultaneous ticks."""
    if as_of.tzinfo is None:
        raise ValueError("history_as_of_utc_required")
    as_of = as_of.astimezone(timezone.utc)

    def cutoff(endpoint):
        if received_at is None:
            return as_of
        clock = received_at.get(endpoint)
        if not isinstance(clock, datetime) or clock.tzinfo is None:
            return None
        return min(as_of, clock.astimezone(timezone.utc))

    mark_cutoff, oi_cutoff = cutoff("mark_history"), cutoff("oi_history")
    marks = []
    raw = payloads.get("mark_history")
    for row in raw if isinstance(raw, list) and len(raw) <= 2000 else []:
        if not isinstance(row, list) or len(row) < 7:
            continue
        opened, closed = epoch_clock(row[0]), epoch_clock(row[6])
        close = number(row[4], positive=True)
        if (
            opened
            and closed
            and close is not None
            and opened.time() == datetime.min.time()
            and closed - opened == DAY - MILLISECOND
            and mark_cutoff is not None
            and closed < mark_cutoff
        ):
            marks.append((opened.date(), (close, closed)))
    prices, _ = unique(marks)
    oi = []
    raw = payloads.get("oi_history")
    for row in raw if isinstance(raw, list) and len(raw) <= 2000 else []:
        if not isinstance(row, dict) or row.get("symbol") != "BTCUSDT":
            continue
        clock, value = epoch_clock(row.get("timestamp")), number(row.get("sumOpenInterestValue"))
        if clock and oi_cutoff is not None and clock <= oi_cutoff and value is not None:
            # The endpoint identifies the period end. At UTC midnight it closes
            # the previous daily period; the exact native clock remains attached.
            day = (clock - MILLISECOND).date()
            if datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + DAY <= oi_cutoff:
                oi.append((day, (value, clock)))
    interests, _ = unique(oi)
    funding_cutoff = cutoff("funding_history")
    funding = (
        _funding_days(payloads.get("funding_history"), funding_cutoff) if funding_cutoff else {}
    )
    available = set(prices) | set(interests) | set(funding)
    if not available:
        return []
    last = max(available)
    first = max(min(available), last - timedelta(days=89))
    output = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        price, interest, rates = prices.get(day), interests.get(day), funding.get(day, {})
        basis = {
            key: value for key, value in rates.items() if key not in {"mean", "zscore", "schedule"}
        }
        output.append(
            {
                "timestamp": day.isoformat(),
                "provider": "binance_futures",
                "instrument": "BTCUSDT",
                "product": "USDT_PERPETUAL",
                "history_contract_version": HISTORY_VERSION,
                "decision_use": "descriptive_history_only",
                "spot_price": str(price[0]) if price else None,
                "aggregate_oi_usd": str(interest[0]) if interest else None,
                "funding_rate": str(rates["mean"]) if rates.get("mean") is not None else None,
                "funding_zscore": str(rates["zscore"]) if rates.get("zscore") is not None else None,
                "field_timestamps": {
                    **({"spot_price": price[1].isoformat()} if price else {}),
                    **({"aggregate_oi_usd": interest[1].isoformat()} if interest else {}),
                },
                "funding_basis": basis,
            }
        )
    return output
