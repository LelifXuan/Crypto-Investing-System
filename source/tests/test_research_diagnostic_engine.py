"""Full UTC inventory, prefix causality, gaps and strict diagnostic/live isolation."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_opportunity_experiment_metrics import opportunity_registration

from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_diagnostic import DiagnosticProtocol, DiagnosticSource
from app.schemas.research_price import ResearchPriceAnalysis
from app.schemas.research_strategy_contract import StrategyLevels
from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_features import _ema_points, _original_atr, prefix_features
from app.services.research_price import FORMULA_VERSION, analyze_history
from app.services.research_strategy_levels import _digest
from app.services.research_strategy_simulation import simulate_strategy
from app.services.research_technical import trend_systems

END = datetime(2026, 10, 20, tzinfo=timezone.utc)
AT = END + timedelta(minutes=3)


def protocol(**changes):
    raw = opportunity_registration().protocol.model_dump(mode="json")
    raw.update(
        version="historical-price-diagnostic-protocol-v1",
        embargo_bars=0,
        maximum_outcome_bars=8,
        universe=[dict(asset="BTC", product="SWAP", timeframe="4h")],
    )
    for name, start, end in (("development", 36, 24), ("validation", 24, 12), ("test", 12, 0)):
        raw[name] = dict(start=END - timedelta(days=start), end=END - timedelta(days=end))
    for arm in raw["arms"]:
        arm["parameters"].update(wait_bars=3, holding_bars=2, cooldown_bars=0, max_attempts=1)
    raw.update(changes)
    return DiagnosticProtocol.model_validate(raw)


def source(timeframe="4h", *, count=None, missing=(), tail_change_at=None, product="SWAP"):
    series = ResearchSeries(asset="BTC", product=product, timeframe=timeframe)
    count = count or (2500 if timeframe == "4h" else 800)
    end_ms = int(END.timestamp()) * 1000
    rows = []
    for i in range(count):
        stamp = end_ms - (count - i) * series.duration_ms
        if stamp in missing:
            continue
        value = Decimal(100) + Decimal(i) / 50
        if tail_change_at is not None and stamp >= tail_change_at:
            value += 50
        rows.append(
            dict(
                ts_open=stamp,
                open=str(value),
                high=str(value + 1),
                low=str(value - 1),
                close=str(value),
                volume="10",
                quote_volume="1000",
                closed=True,
            )
        )
    history = ResearchHistory(
        series=series,
        candles=rows,
        received_at=END,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    digest = _digest(history)
    return DiagnosticSource(
        snapshot_id="research-price:" + digest,
        history_document=digest,
        price_formula_version=FORMULA_VERSION,
        published_at=END + timedelta(minutes=1),
        ingested_at=END + timedelta(minutes=2),
        history=history,
    )


@pytest.fixture(scope="module")
def sources():
    values = (source(), source("1d"))
    return {value.history.series.key: value for value in values}


def all_candidates(engine, limit=64):
    result, offset = [], 0
    while True:
        batch = engine.batch(offset=offset, limit=limit)
        result.extend(batch.candidates)
        if batch.next_offset is None:
            return result
        offset = batch.next_offset


def test_all_registered_closes_exist_with_three_cells_even_without_any_source():
    engine = DiagnosticEngine(protocol(), {}, evaluated_at=AT)
    values = all_candidates(engine, 17)
    assert engine.total == 216 and len(values) == 216
    assert [row.offset for row in values] == list(range(216))
    assert len({row.candidate_id for row in values}) == 216
    assert all(len(row.arms) == 3 for row in values)
    assert sum(row.primary_selection == "purged" for row in values) == 21
    assert sum(row.primary_selection == "selected" for row in values) == 27
    assert all(cell.net_return_percent is None for row in values for cell in row.arms)
    assert all(
        cell.status == "source_unavailable"
        for row in values
        if row.primary_selection != "purged"
        for cell in row.arms
    )
    assert engine.batch(offset=216).next_offset is None


def test_complete_and_batched_reads_are_identical_and_preserve_known_no_trade(sources):
    engine = DiagnosticEngine(protocol(), sources, evaluated_at=AT)
    a, b = all_candidates(engine, 128), all_candidates(engine, 13)
    assert a == b and len(a) == 216
    assert a[0].formation is not None
    assert a[0].source_known_at > a[0].decision_at
    assert a[0].cohort == "retrospective_archive_prefix_not_pit"
    assert any(
        cell.status == "no_trade" and cell.net_return_percent == 0 for row in a for cell in row.arms
    )
    assert all(row.formation is not None for row in a if row.primary_selection != "purged")


def test_future_price_volume_mutation_cannot_change_earlier_geometry_or_filters(sources):
    registered = protocol()
    original = DiagnosticEngine(registered, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    cutoff = int(original.decision_at.timestamp()) * 1000
    future = source(tail_change_at=cutoff + 14400000)
    modified = dict(sources)
    modified[future.history.series.key] = future
    changed = DiagnosticEngine(registered, modified, evaluated_at=AT).batch(limit=1).candidates[0]
    assert changed.formation == original.formation
    assert changed.candidate_id == original.candidate_id
    assert [cell.geometry for cell in changed.arms] == [cell.geometry for cell in original.arms]


def test_missing_decision_bar_is_retained_and_reference_history_restarts(sources):
    first_ms = int(protocol().development.start.timestamp()) * 1000
    broken = source(missing=(first_ms - 14400000,))
    inputs = dict(sources)
    inputs[broken.history.series.key] = broken
    values = DiagnosticEngine(protocol(), inputs, evaluated_at=AT).batch(limit=2).candidates
    assert values[0].formation is None
    assert all(cell.reason == "missing_source_or_decision_bar" for cell in values[0].arms)
    assert all(cell.reason == "formation_prefix_insufficient" for cell in values[1].arms)
    assert all(cell.net_return_percent is None for row in values for cell in row.arms)


def test_primary_daily_input_is_required_without_borrowing_other_product(sources):
    inputs = {k: v for k, v in sources.items() if v.history.series.timeframe == "4h"}
    value = DiagnosticEngine(protocol(), inputs, evaluated_at=AT).batch(limit=1).candidates[0]
    assert all(cell.reason == "primary_or_trigger_trend_insufficient" for cell in value.arms)
    wrong = source("1d", product="SPOT")
    with pytest.raises(ValueError, match="outside_registered_scope"):
        DiagnosticEngine(protocol(), {**inputs, wrong.history.series.key: wrong}, evaluated_at=AT)


def test_prefix_trend_and_atr_match_original_indicators_without_faking_publications(sources):
    history = sources[next(k for k in sources if ":4h:" in k)].history
    prefix = history.model_copy(update={"candles": history.candles[:1000]})
    actual = ResearchPriceAnalysis.model_validate(analyze_history(prefix, now=AT))
    assert _ema_points(list(prefix.candles))[-1] == trend_systems(actual).combined_direction
    assert _original_atr(list(prefix.candles))[-1] == actual.atr_14
    points = prefix_features(sources[history.series.key], 14)
    stamp = prefix.candles[-1].ts_open + history.series.duration_ms
    assert points[stamp].atr == actual.atr_14


def test_prefix_uses_the_published_ema_formula_at_a_reversal():
    original = source(count=760)
    history = original.history
    down = list(range(1000, 256, -1))
    closes = down + [down[-1] + 4 * i for i in range(1, 17)]
    candles = tuple(
        bar.model_copy(update=dict(open=price, high=price + 1, low=price - 1, close=price))
        for bar, price in zip(history.candles, map(Decimal, closes), strict=True)
    )
    history = history.model_copy(update={"candles": candles})
    last = candles[-1].ts_open + history.series.duration_ms
    points = {}
    for formula in ("crypto-price-v2", "crypto-price-v3"):
        root = original.model_copy(update={"history": history, "price_formula_version": formula})
        point = prefix_features(root, 14)[last]
        projected = ResearchPriceAnalysis.model_validate(
            analyze_history(history, now=AT, formula_version=formula)
        )
        assert point.alignment == trend_systems(projected).combined_direction
        points[formula] = point
    assert points["crypto-price-v2"].alignment == "bearish_alignment"
    assert points["crypto-price-v3"].alignment == "conflict"
    assert points["crypto-price-v2"].prefix_hash != points["crypto-price-v3"].prefix_hash


def test_public_contracts_reject_diagnostic_identity_and_pit_claim(sources):
    value = DiagnosticEngine(protocol(), sources, evaluated_at=AT).batch(limit=1).candidates[0]
    geometry = next(cell.geometry for cell in value.arms if cell.geometry)
    with pytest.raises(ValidationError):
        StrategyLevels.model_validate(geometry.model_dump(mode="json"))
    with pytest.raises(ValueError, match="strategy_levels_contract_required"):
        simulate_strategy(geometry, None, None, None, None, as_of=AT)
    with pytest.raises(ValidationError):
        protocol(cohort="prospective_pit")
    with pytest.raises(ValidationError):
        protocol(point_in_time_claim=True)


def test_primary_daily_future_changes_cannot_change_earlier_filters_or_levels(sources):
    registered = protocol()
    original = DiagnosticEngine(registered, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    cutoff = int(original.decision_at.timestamp()) * 1000
    future = source("1d", tail_change_at=cutoff)
    modified = dict(sources)
    modified[future.history.series.key] = future
    changed = DiagnosticEngine(registered, modified, evaluated_at=AT).batch(limit=1).candidates[0]
    assert original.formation == changed.formation
    assert [cell.geometry for cell in original.arms] == [cell.geometry for cell in changed.arms]


def test_arm_order_does_not_pick_a_different_compression_filter(sources):
    registered = protocol()
    raw = registered.model_dump(mode="json")
    compressed = next(a for a in raw["arms"] if a["parameters"]["family"] == "compression_breakout")
    compressed["filters"]["quote_volume_equal_window_ratio_min"] = "2"
    first_protocol = DiagnosticProtocol.model_validate(raw)
    raw["arms"] = list(reversed(raw["arms"]))
    second_protocol = DiagnosticProtocol.model_validate(raw)
    first = DiagnosticEngine(first_protocol, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    second = (
        DiagnosticEngine(second_protocol, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    )
    assert first.formation == second.formation
    assert first.formation.compression_eligibility == "ineligible"
    assert first.arms == second.arms


def test_missing_source_identity_is_bound_in_dataset_instead_of_all_missing_runs_collapsing():
    registered = protocol()
    key = registered.universe[0].key
    common = dict(evaluated_at=AT, source_errors={key: "source_snapshot_not_known"})
    a = DiagnosticEngine(
        registered, {}, source_references={key: "research-price:" + "a" * 64}, **common
    )
    b = DiagnosticEngine(
        registered, {}, source_references={key: "research-price:" + "b" * 64}, **common
    )
    assert a.dataset_hash != b.dataset_hash
    assert a.batch().candidates == b.batch().candidates


def test_oversized_full_grid_is_rejected_before_reading_or_running_paths():
    universe = [
        dict(asset=asset, product=product, timeframe=timeframe)
        for asset in ("BTC", "ETH", "HYPE", "OKB")
        for product in ("SPOT", "SWAP")
        for timeframe in ("4h", "1d")
    ]
    with pytest.raises(ValueError, match="exceeds_250000"):
        protocol(
            universe=universe,
            development=dict(start="2000-01-01T00:00:00Z", end="2020-01-01T00:00:00Z"),
            validation=dict(start="2020-01-01T00:00:00Z", end="2040-01-01T00:00:00Z"),
            test=dict(start="2040-01-01T00:00:00Z", end="2060-01-01T00:00:00Z"),
        )


def test_small_valid_atr_is_not_rounded_to_zero_or_discarded(sources):
    original = next(value for value in sources.values() if value.history.series.timeframe == "4h")
    raw = original.history.model_dump(mode="json")
    with localcontext() as context:
        context.prec = 128
        for index, row in enumerate(raw["candles"]):
            row.update(
                open="1e-20",
                low="1e-20",
                close="1e-20",
                high=str(Decimal("1e-20") + Decimal(index % 7 + 1) * Decimal("1e-64")),
            )
    history = ResearchHistory.model_validate(raw)
    tiny = DiagnosticSource(
        snapshot_id="research-price:" + _digest(history),
        history_document=_digest(history),
        history=history,
        published_at=original.published_at,
        ingested_at=original.ingested_at,
    )
    inputs = dict(sources) | {history.series.key: tiny}
    registered = protocol().model_dump(mode="json")
    for arm in registered["arms"]:
        arm["filters"]["require_trigger_alignment"] = False
    value = DiagnosticEngine(registered, inputs, evaluated_at=AT).batch(limit=1).candidates[0]
    assert value.formation is not None
    assert Decimal(0) < value.formation.atr < Decimal("1e-62")
    assert all(
        arm.reason
        not in {"no_positive_formation_geometry", "source_precision_or_features_unavailable"}
        for arm in value.arms
    )


@pytest.mark.parametrize(
    "offset,limit", [(True, 1), (-1, 1), (217, 1), (0, 0), (0, 129), (0, True)]
)
def test_batch_inputs_cannot_skip_or_expand_the_registered_grid(offset, limit):
    engine = DiagnosticEngine(protocol(), {}, evaluated_at=AT)
    with pytest.raises(ValueError):
        engine.batch(offset=offset, limit=limit)
