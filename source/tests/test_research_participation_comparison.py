"""Independent interval oracles, common geometry and causal price/knowledge clocks."""

from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_research_divergence import history_case, reanalyze
from test_research_momentum import projection
from test_research_participation import inputs

from app.services.research_divergence import divergence_frame
from app.services.research_participation import cvd_trace, obv_trace
from app.services.research_participation_comparison import comparison_frame


def short_case(*, mirror=False, timeframe="4h", product="SPOT", equal_price=False):
    values = [100, 99, 98, 97, 96, 95, 96, 98, 100, 102, 101, 99, 97, 95, 93, 94, 96, 98, 100, 102]
    if equal_price:
        values[13:16] = [96, 95, 96]
    if mirror:
        values = [200 - v for v in values]
    snap, history = projection(values, timeframe=timeframe, product=product)
    rows = tuple(
        bar.model_copy(update={"volume": Decimal(2 if 6 <= i <= 9 else 1)})
        for i, bar in enumerate(history.candles)
    )
    history = history.model_copy(update={"candles": rows})
    snap = reanalyze(snap, history)
    _, _, data, as_of, _ = inputs(count=len(rows), deltas=[1] * len(rows))
    return snap, history, data, max(as_of, snap.published_at)


def build(case, **kwargs):
    snap, history, data, as_of = case
    return comparison_frame(
        snap, history, data["spot"], data["swap"], data["oi"], as_of=as_of, **kwargs
    )


def pair(frame, first=5, second=14):
    found = [p for p in frame.pairs if p.first.index == first and p.second.index == second]
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("mirror,expected", [(False, "regular_bullish"), (True, "regular_bearish")])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
def test_price_pairs_exist_without_macd_warmup_and_exact_interval_oracles(
    mirror, expected, product
):
    case = short_case(mirror=mirror, product=product)
    assert not divergence_frame(case[0], case[1]).events
    result = pair(build(case))
    assert result.metrics[0].kind == expected
    native = Fraction(0)
    rows = case[1].candles[5:15]
    for previous, bar in zip(rows, rows[1:], strict=False):
        native += Fraction(bar.volume) * (
            (bar.close > previous.close) - (bar.close < previous.close)
        )
    assert Fraction(result.metrics[0].raw_change) == native
    assert result.metrics[1].raw_change == 9 and result.metrics[2].raw_change == -18
    assert result.metrics[0].unit == ("BTC" if product == "SPOT" else "contracts")
    assert result.metrics[1].relation_to_price == (
        "same_market" if product == "SPOT" else "cross_market_context"
    )
    assert result.metrics[2].relation_to_price == (
        "same_market" if product == "SWAP" else "cross_market_context"
    )
    assert result.quantity_oi.change == 9
    assert result.quantity_oi.decision_use == "no_long_short_inference_from_oi_change"


def test_equal_price_is_kept_as_a_non_divergence_comparison():
    result = pair(build(short_case(equal_price=True)))
    assert result.first.price == result.second.price
    assert all(m.kind == "none" for m in result.metrics)
    assert all(m.status == "observed" for m in result.metrics)


@pytest.mark.parametrize("mirror,expected", [(False, "hidden_bullish"), (True, "hidden_bearish")])
def test_hidden_divergences_use_the_same_price_pair_with_opposite_raw_flow(mirror, expected):
    values = [
        100,
        99,
        98,
        97,
        96,
        95,
        96,
        98,
        100,
        102,
        101,
        100,
        99,
        98,
        97,
        98,
        99,
        100,
        101,
        102,
    ]
    if mirror:
        values = [200 - value for value in values]
    snap, history = projection(values)
    _, _, data, as_of, _ = inputs(count=20, deltas=[1 if mirror else -1] * 20)
    result = pair(build((snap, history, data, as_of)))
    assert result.metrics[1].kind == expected


def test_ambiguous_price_bar_does_not_create_an_indicator_selected_pair():
    snap, history, data, as_of = short_case()
    rows = list(history.candles)
    rows[9] = rows[9].model_copy(update={"high": Decimal(200), "low": Decimal(1)})
    history = history.model_copy(update={"candles": tuple(rows)})
    result = build((reanalyze(snap, history), history, data, as_of))
    assert result.ambiguous_anchor_count >= 1
    assert not any(p.first.index == 5 and p.second.index == 14 for p in result.pairs)


def test_future_price_only_advances_lifecycle_not_the_formed_pair_measurements():
    frames = []
    for count in (93, 104, 110):
        snap, history = history_case(n=count)
        _, _, data, as_of, _ = inputs(count=count, deltas=[1] * count)
        frames.append(pair(build((snap, history, data, as_of)), first=60, second=90))
    assert frames[0].pair_id == frames[1].pair_id == frames[2].pair_id
    assert frames[0].formed_close_ms == frames[1].formed_close_ms == frames[2].formed_close_ms
    for index in range(3):
        assert (
            len({(p.metrics[index].raw_change, p.metrics[index].range_hash) for p in frames}) == 1
        )
    assert frames[1].lifecycle == "price_confirmed"
    assert frames[2].lifecycle == "expired"


def test_cumulative_display_rounding_cannot_hide_a_raw_interval_change():
    snap, history, data, as_of = short_case()
    rows = list(history.candles)
    rows[1] = rows[1].model_copy(update={"volume": Decimal("1e64")})
    history = history.model_copy(update={"candles": tuple(rows)})
    snap = reanalyze(snap, history)
    deltas = [0] * len(rows)
    deltas[0], deltas[6] = "1e64", 1
    _, _, data, as_of, _ = inputs(count=len(rows), deltas=deltas)
    cvd = cvd_trace(snap, data["spot"], as_of=as_of)
    assert cvd.points[5].value == cvd.points[14].value
    obv = obv_trace(snap, history)
    assert obv.points[5].value == obv.points[14].value
    result = pair(build((snap, history, data, as_of)))
    assert result.metrics[1].raw_change == 1
    assert result.metrics[1].kind == result.metrics[0].kind == "regular_bullish"


@pytest.mark.parametrize("missing", [5, 10, 14])
def test_missing_anchor_or_intervening_bucket_is_not_bridged(missing):
    snap, history, data, as_of = short_case()
    data["spot"] = data["spot"].model_copy(
        update={"buckets": tuple(b for i, b in enumerate(data["spot"].buckets) if i != missing)}
    )
    result = pair(build((snap, history, data, as_of)))
    assert result.metrics[1].status == "coverage_missing"
    assert result.metrics[1].actual_buckets == 9 and result.metrics[1].required_buckets == 10
    assert result.metrics[1].raw_change is None and result.metrics[1].kind == "none"
    assert result.metrics[0].status == result.metrics[2].status == "observed"
    assert result.quantity_oi.status == "endpoints_observed"


def test_oi_endpoint_difference_does_not_claim_continuous_middle_coverage():
    snap, history, data, as_of = short_case()
    data["oi"] = data["oi"].model_copy(
        update={"buckets": tuple(b for i, b in enumerate(data["oi"].buckets) if i != 10)}
    )
    result = pair(build((snap, history, data, as_of)))
    assert result.quantity_oi.status == "endpoints_observed"
    assert result.quantity_oi.actual_buckets == 9 < result.quantity_oi.required_buckets
    assert result.quantity_oi.change == 9
    assert all(m.status == "observed" for m in result.metrics)
    data["oi"] = data["oi"].model_copy(update={"buckets": data["oi"].buckets[6:]})
    assert pair(build((snap, history, data, as_of))).quantity_oi.status == "coverage_missing"


def test_zero_oi_base_preserves_absolute_change_without_percentage():
    snap, history, data, as_of = short_case()
    rows = list(data["oi"].buckets)
    rows[5] = rows[5].model_copy(
        update={"open": Decimal(0), "high": Decimal(0), "low": Decimal(0), "close": Decimal(0)}
    )
    data["oi"] = data["oi"].model_copy(update={"buckets": tuple(rows)})
    observed = pair(build((snap, history, data, as_of))).quantity_oi
    assert observed.change == 114 and observed.percent_change is None


@pytest.mark.parametrize("measure", ["obv", "spot_cvd"])
def test_precision_failure_is_independent_of_other_measures(measure):
    snap, history, data, as_of = short_case()
    if measure == "obv":
        rows = list(history.candles)
        rows[6] = rows[6].model_copy(update={"volume": Decimal("1e200")})
        history = history.model_copy(update={"candles": tuple(rows)})
        snap = reanalyze(snap, history)
    else:
        rows = list(data["spot"].buckets)
        rows[6] = rows[6].model_copy(update={"buy_usd": Decimal("1e200")})
        data["spot"] = data["spot"].model_copy(update={"buckets": tuple(rows)})
    result = pair(build((snap, history, data, as_of)))
    statuses = {m.name: m.status for m in result.metrics}
    assert statuses[measure] == "unsupported_precision"
    assert all(status == "observed" for name, status in statuses.items() if name != measure)
    assert result.quantity_oi.status == "endpoints_observed"


@pytest.mark.parametrize("n,pending", [(91, 2), (92, 1), (93, 0)])
def test_two_right_bar_confirmation_does_not_arrive_early(n, pending):
    snap, history = history_case(n=n)
    _, _, data, as_of, _ = inputs(count=n)
    result = pair(build((snap, history, data, as_of)), first=60, second=90)
    assert result.pending_right_bars == pending
    assert (result.formed_close_ms is None) == bool(pending)
    assert (result.lifecycle == "candidate") == bool(pending)
    if not pending:
        assert result.formed_close_ms == history.candles[92].ts_open + history.series.duration_ms


def test_daily_only_uses_native_obv_without_splicing_four_hour_cvd():
    result = pair(build(short_case(timeframe="1d")))
    assert result.metrics[0].status == "observed"
    assert all(
        m.status == "not_native_timeframe" and m.raw_change is None and m.required_buckets is None
        for m in result.metrics[1:]
    )
    assert result.quantity_oi.status == "not_native_timeframe"


def test_tail_limit_and_ambient_context_do_not_change_pair_values():
    case = short_case()
    expected = build(case)
    assert build(case, limit=1).pairs == expected.pairs[-1:]
    with localcontext() as context:
        context.prec, context.rounding = 8, ROUND_DOWN
        assert build(case) == expected


@pytest.mark.parametrize(
    "field,value", [("limit", True), ("limit", 65), ("expiry_bars", 0), ("expiry_bars", 121)]
)
def test_pair_budgets_are_strict(field, value):
    with pytest.raises(ValueError, match="invalid"):
        build(short_case(), **{field: value})


def test_scope_and_as_of_cannot_be_relabelled():
    snap, history, data, as_of = short_case()
    with pytest.raises(ValueError, match="scope_or_clock"):
        build((snap, history, data, snap.published_at - timedelta(microseconds=1)))
    data["spot"] = data["spot"].model_copy(update={"asset": "ETH"})
    with pytest.raises(ValueError, match="scope_or_clock"):
        build((snap, history, data, as_of))


@pytest.mark.parametrize(
    "change", ["delta", "kind", "missing", "candidate", "clock", "unit", "market", "oi_delta"]
)
def test_dto_rejects_changed_relations_coverage_and_price_clocks(change):
    frame = build(short_case())
    body = frame.model_dump(mode="json")
    target = next(
        p for p in body["pairs"] if p["first"]["index"] == 5 and p["second"]["index"] == 14
    )
    if change == "delta":
        target["metrics"][1]["raw_change"] = "-9"
    elif change == "kind":
        target["metrics"][1]["kind"] = "hidden_bearish"
    elif change == "missing":
        target["metrics"][1]["actual_buckets"] -= 1
    elif change == "candidate":
        target["lifecycle"] = "candidate"
    elif change == "clock":
        target["second"]["confirmed_at_ms"] += 1
    elif change == "unit":
        target["metrics"][0]["unit"] = "ETH"
    elif change == "market":
        target["metrics"][1]["relation_to_price"] = "cross_market_context"
    else:
        target["quantity_oi"]["change"] = "999"
    with pytest.raises(ValidationError):
        type(frame).model_validate(body)
