"""Native product identity, field clocks and causal homogeneous funding baselines."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest

from app.services.btc_derivatives.sources.history_inputs import (
    HISTORY_VERSION,
    normalize_binance_history,
)

START = datetime(2026, 8, 1, tzinfo=timezone.utc)
AS_OF = START + timedelta(days=42)


def stamp(clock):
    return int(clock.timestamp() * 1000)


def inputs(*, constant=False):
    result = {"mark_history": [], "oi_history": [], "funding_history": []}
    for day in range(-1, 44):
        start = START + timedelta(days=day)
        end = start + timedelta(days=1)
        result["mark_history"].append(
            [
                stamp(start),
                "80000",
                "82000",
                "79000",
                "81000.123456789123456789",
                "0",
                stamp(end) - 1,
                "0",
                0,
                "0",
                "0",
                "0",
            ]
        )
        result["oi_history"].append(
            {
                "symbol": "BTCUSDT",
                "timestamp": stamp(end),
                "sumOpenInterestValue": "1234567890.123456789123456789",
            }
        )
        for hour, intraday in [(0, "-0.002"), (8, "0"), (16, "0.002")]:
            rate = Decimal(0) if constant else Decimal(day) / 10000 + Decimal(intraday)
            result["funding_history"].append(
                {
                    "symbol": "BTCUSDT",
                    "fundingTime": stamp(start + timedelta(hours=hour)),
                    "fundingRate": str(rate),
                }
            )
    return result


def days(raw, *, as_of=AS_OF):
    return {row["timestamp"]: row for row in normalize_binance_history(raw, as_of=as_of)}


def test_native_decimal_price_product_and_distinct_observation_clocks():
    raw = inputs()
    before = deepcopy(raw)
    result = days(raw)
    row = result["2026-09-05"]
    assert row["history_contract_version"] == HISTORY_VERSION
    assert (row["provider"], row["instrument"], row["product"]) == (
        "binance_futures",
        "BTCUSDT",
        "USDT_PERPETUAL",
    )
    assert row["spot_price"] == "81000.123456789123456789"
    assert row["aggregate_oi_usd"] == "1234567890.123456789123456789"
    assert row["field_timestamps"] == {
        "spot_price": "2026-09-05T23:59:59.999000+00:00",
        "aggregate_oi_usd": "2026-09-06T00:00:00+00:00",
    }
    assert max(result) == "2026-09-11"  # September 12 is still open at as_of.
    assert raw == before


def test_daily_z_uses_only_previous_30_complete_daily_means():
    row = days(inputs())["2026-09-05"]
    with localcontext() as context:
        context.prec = 50
        baseline = [Decimal(day) / 10000 for day in range(5, 35)]
        mean = sum(baseline) / 30
        stdev = (sum((x - mean) ** 2 for x in baseline) / 30).sqrt()
        expected = (Decimal(35) / 10000 - mean) / stdev
    assert Decimal(row["funding_zscore"]) == expected
    assert Decimal(row["funding_rate"]) == Decimal("0.0035")
    assert row["funding_basis"]["baseline"]["start"] == "2026-08-06"
    assert row["funding_basis"]["baseline"]["end"] == "2026-09-04"
    assert row["funding_basis"]["observed_spacing_minutes"] == 480


def test_newer_settlements_cannot_rewrite_an_older_zscore():
    early = days(inputs(), as_of=START + timedelta(days=37))
    later = inputs()
    for row in later["funding_history"]:
        if row["fundingTime"] >= stamp(START + timedelta(days=37)):
            row["fundingRate"] = "0.9"
    assert days(later)["2026-09-05"] == early["2026-09-05"]


@pytest.mark.parametrize("fault", ["missing", "conflict", "wrong_instrument", "invalid", "float"])
def test_unverified_day_cannot_enter_the_baseline_but_keeps_price_and_oi(fault):
    raw = inputs()
    point = next(
        r
        for r in raw["funding_history"]
        if r["fundingTime"] == stamp(START + timedelta(days=30, hours=8))
    )
    if fault == "missing":
        raw["funding_history"].remove(point)
    elif fault == "conflict":
        raw["funding_history"].append({**point, "fundingRate": "0.1"})
    else:
        point["symbol" if fault == "wrong_instrument" else "fundingRate"] = {
            "wrong_instrument": "ETHUSDT",
            "invalid": "NaN",
            "float": 0.1,
        }[fault]
    row = days(raw)["2026-09-05"]
    assert row["funding_zscore"] is None
    assert row["spot_price"] and row["aggregate_oi_usd"]


def test_zero_variance_is_unavailable_and_true_zero_funding_is_preserved():
    row = days(inputs(constant=True))["2026-09-05"]
    assert Decimal(row["funding_rate"]) == 0
    assert row["funding_zscore"] is None
    assert Decimal(row["funding_basis"]["baseline"]["stdev"]) == 0


def test_schedule_change_does_not_mix_old_and_new_daily_means():
    raw = inputs()
    raw["funding_history"] = [
        r for r in raw["funding_history"] if r["fundingTime"] < stamp(START + timedelta(days=34))
    ]
    for hour in range(34 * 24, 44 * 24, 4):
        raw["funding_history"].append(
            {
                "symbol": "BTCUSDT",
                "fundingTime": stamp(START + timedelta(hours=hour)),
                "fundingRate": "0.001",
            }
        )
    row = days(raw)["2026-09-05"]
    assert row["funding_basis"]["observed_spacing_minutes"] == 240
    assert row["funding_zscore"] is None


def test_oi_and_funding_survive_missing_price_endpoint():
    raw = inputs()
    raw["mark_history"] = []
    row = days(raw)["2026-09-05"]
    assert row["spot_price"] is None and row["aggregate_oi_usd"] and row["funding_zscore"]


def test_bad_price_or_interest_does_not_replace_other_fields_with_zero():
    raw = inputs()
    raw["mark_history"][36][4] = "NaN"
    raw["oi_history"][36]["symbol"] = "ETHUSDT"
    row = days(raw)["2026-09-05"]
    assert row["spot_price"] is None and row["aggregate_oi_usd"] is None
    assert row["funding_zscore"] is not None


def test_duplicate_identical_rows_are_idempotent():
    raw = inputs()
    doubled = {key: values + deepcopy(values) for key, values in raw.items()}
    assert days(doubled) == days(raw)


def test_naive_as_of_is_not_silently_localized():
    with pytest.raises(ValueError, match="utc_required"):
        normalize_binance_history(inputs(), as_of=AS_OF.replace(tzinfo=None))


def test_small_posting_jitter_keeps_original_clocks_and_the_same_statistic():
    raw = inputs()
    for index, row in enumerate(raw["funding_history"]):
        row["fundingTime"] += index % 17
    row = days(raw)["2026-09-05"]
    assert row["funding_zscore"] == days(inputs())["2026-09-05"]["funding_zscore"]
    assert row["funding_basis"]["observations"][0]["at"] == "2026-09-05T00:00:00.006000+00:00"
    assert row["funding_basis"]["alignment_tolerance_ms"] == 1000


def test_old_partial_candle_cannot_be_promoted_after_midnight_by_cache_reread():
    received = {
        "mark_history": START + timedelta(days=35, hours=12),
        "oi_history": AS_OF,
        "funding_history": AS_OF,
    }
    result = normalize_binance_history(inputs(), as_of=AS_OF, received_at=received)
    row = next(r for r in result if r["timestamp"] == "2026-09-05")
    assert row["spot_price"] is None
    assert row["aggregate_oi_usd"] and row["funding_zscore"]
    assert "spot_price" not in row["field_timestamps"]


def test_missing_endpoint_receipts_do_not_invent_receiving_times():
    assert normalize_binance_history(inputs(), as_of=AS_OF, received_at={}) == []


@pytest.mark.parametrize("bad", ["1e999999", "1e-999999", "1_000", "9" * 200])
def test_numeric_budget_or_malformed_rate_only_blocks_its_baseline(bad):
    raw = inputs()
    next(
        r
        for r in raw["funding_history"]
        if r["fundingTime"] == stamp(START + timedelta(days=30, hours=8))
    )["fundingRate"] = bad
    row = days(raw)["2026-09-05"]
    assert row["funding_zscore"] is None
    assert row["spot_price"] and row["aggregate_oi_usd"]
