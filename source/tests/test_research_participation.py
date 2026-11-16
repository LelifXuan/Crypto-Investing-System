"""Independent sources, bounded clock witnesses, exact interval sums and native units."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_divergence import reanalyze
from test_research_momentum import projection

from app.schemas.research_participation import (
    ParticipationCoverageFrame,
    ParticipationSource,
    TakerBucket,
    TakerInput,
)
from app.services.research_participation import (
    cvd_interval,
    cvd_trace,
    obv_trace,
    quantity_oi_trace,
)
from app.services.research_participation_parser import decode, normalize_response, verify_request

D = 14_400_000
UTC = timezone.utc


def inputs(*, count=8, asset="BTC", product="SPOT", indices=None, deltas=None, oi_values=None):
    snapshot, history = projection([100 + i for i in range(count)], asset=asset, product=product)
    start = history.candles[0].ts_open
    indices = indices or {}
    kinds = {kind: indices.get(kind, list(range(count))) for kind in ("spot", "swap", "oi")}
    end = start + (max([count - 1, *[i for values in kinds.values() for i in values]]) + 1) * D
    known = datetime.fromtimestamp(end // 1000, UTC) + timedelta(seconds=10)
    data = {}
    bodies = {}
    for kind, native in kinds.items():
        rows = []
        for i in native:
            if kind == "oi":
                value = str(oi_values[i] if oi_values is not None else 100 + i)
                rows.append(
                    dict(time=start + i * D, open=value, high=value, low=value, close=value)
                )
            else:
                delta = (
                    Decimal(deltas[i])
                    if deltas is not None and kind == "spot"
                    else Decimal(i + 1 if kind == "spot" else -2)
                )
                rows.append(
                    dict(
                        time=start + i * D,
                        taker_buy_volume_usd=str(max(delta, Decimal(0))),
                        taker_sell_volume_usd=str(max(-delta, Decimal(0))),
                    )
                )
        body = json.dumps(dict(code="0", data=rows), separators=(",", ":")).encode()
        source = ParticipationSource(
            kind=kind,
            source_key=f"coinglass:{asset}:flow",
            availability="ready",
            attempt_id="research-attempt:" + "b" * 32,
            published_at=known,
            checked_at=known - timedelta(seconds=1),
            source_document=hashlib.sha256(body).hexdigest(),
            closed_cutoff_ms=end,
            close_clock_basis="joint_fact_witness",
            close_witness_fact_id="research:" + "c" * 64,
            scope_basis="published_source_claim_not_archived_request",
        )
        data[kind] = normalize_response(source, body, asset=asset)
        bodies[kind] = body
    return snapshot, history, data, known + timedelta(seconds=1), bodies


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
@pytest.mark.parametrize("limit", [1, 2, 5])
def test_obv_matches_manual_signed_volume_and_never_reseeds_tail(asset, product, limit):
    snap, history = projection([10, 12, 12, 11, 13], asset=asset, product=product)
    history = history.model_copy(
        update={
            "candles": tuple(
                b.model_copy(update={"volume": Decimal(v)})
                for b, v in zip(history.candles, [100, 2, 3, 4, 5], strict=True)
            )
        }
    )
    snap = reanalyze(snap, history)
    result = obv_trace(snap, history, limit=limit)
    assert [p.value for p in result.points] == [0, 2, 2, -2, 3][-limit:]
    assert [p.delta for p in result.points] == [None, 2, 0, -4, 5][-limit:]
    assert result.origin_close_ms == history.candles[0].ts_open + history.series.duration_ms
    assert result.unit == (asset if product == "SPOT" else "contracts")
    with localcontext() as context:
        context.prec, context.rounding = 8, ROUND_DOWN
        assert obv_trace(snap, history, limit=limit) == result


@pytest.mark.parametrize("timeframe", ["4h", "1d"])
def test_obv_zero_seed_identity_and_independent_unsupported_volume(timeframe):
    snap, history = projection([100] * 10, timeframe=timeframe)
    result = obv_trace(snap, history)
    assert result.points[0].delta is None and all(p.value == 0 for p in result.points)
    changed = history.model_copy(
        update={
            "candles": tuple(b.model_copy(update={"volume": Decimal(2)}) for b in history.candles)
        }
    )
    with pytest.raises(ValueError, match="history_identity"):
        obv_trace(snap, changed)
    huge = history.model_copy(
        update={
            "candles": tuple(
                b.model_copy(update={"volume": Decimal("1e200")}) for b in history.candles
            )
        }
    )
    result = obv_trace(reanalyze(snap, huge), huge)
    assert result.status == "unsupported_precision" and not result.points


@pytest.mark.parametrize("limit", [1, 2, 8])
def test_cvd_raw_market_origin_and_tail_are_stable(limit):
    snap, history, data, cutoff, _ = inputs()
    result = cvd_trace(snap, data["spot"], as_of=cutoff, limit=limit)
    assert result.status == "ready" and result.missing_buckets == 0
    assert [p.value for p in result.points] == [1, 3, 6, 10, 15, 21, 28, 36][-limit:]
    assert result.segments[0].origin_open_ms == history.candles[0].ts_open
    assert result.segments[0].buckets == 8 and result.unit == "provider_USD_not_USDT"
    with localcontext() as context:
        context.prec, context.rounding = 8, ROUND_DOWN
        assert cvd_trace(snap, data["spot"], as_of=cutoff, limit=limit) == result


def test_taker_markets_and_oi_do_not_intersect_or_poison_each_other():
    snap, _, data, cutoff, _ = inputs(indices={"swap": [1, 2, 3, 4, 5, 6, 7], "oi": []})
    spot = cvd_trace(snap, data["spot"], as_of=cutoff)
    swap = cvd_trace(snap, data["swap"], as_of=cutoff)
    oi = quantity_oi_trace(snap, data["oi"], as_of=cutoff)
    assert spot.actual_buckets == 8 and spot.points[-1].value == 36
    assert swap.actual_buckets == 7 and swap.points[-1].value == -14
    assert swap.relation_to_price == "cross_market_context"
    assert oi.status == "coverage_missing" and not oi.points
    assert spot.source.kind == "spot" and swap.source.kind == "swap"


def test_gap_restarts_only_that_market_and_blocks_interval():
    snap, history, data, cutoff, _ = inputs(indices={"spot": [0, 1, 4, 5]})
    result = cvd_trace(snap, data["spot"], as_of=cutoff)
    assert [p.value for p in result.points] == [1, 3, 5, 11]
    assert [s.restart_reason for s in result.segments] == ["capture_start", "coverage_gap"]
    assert (result.actual_buckets, result.missing_buckets) == (4, 4)
    assert quantity_oi_trace(snap, data["oi"], as_of=cutoff).actual_buckets == 8
    start = history.candles[0].ts_open
    failed = cvd_interval(data["spot"], first_open_ms=start, second_open_ms=start + 5 * D)
    assert failed.status == "coverage_missing" and failed.delta is None
    okay = cvd_interval(data["spot"], first_open_ms=start + 4 * D, second_open_ms=start + 5 * D)
    assert okay.delta == 6 and okay.known_at == data["spot"].source.published_at


def test_quantity_oi_first_observation_survives_missing_previous_and_real_zero():
    snap, _, data, cutoff, _ = inputs(count=3, oi_values=[0, 2, 1])
    result = quantity_oi_trace(snap, data["oi"], as_of=cutoff)
    a, b, c = result.points
    assert a.quantity == 0 and a.change is None and a.previous_quantity is None
    assert b.previous_quantity == 0 and b.change == 2 and b.percent_change is None
    assert c.change == -1 and c.percent_change == -50
    tail = quantity_oi_trace(snap, data["oi"], as_of=cutoff, limit=2)
    assert tail.points == (b, c)


def test_interval_uses_raw_sums_when_rounded_cumulative_values_are_equal():
    snap, history, data, cutoff, _ = inputs(count=3, deltas=["1e64", "1", "-1"])
    result = cvd_trace(snap, data["spot"], as_of=cutoff)
    assert result.points[0].value == result.points[1].value
    start = history.candles[0].ts_open
    assert cvd_interval(data["spot"], first_open_ms=start, second_open_ms=start + D).delta == 1
    assert (
        cvd_interval(data["spot"], first_open_ms=start + D, second_open_ms=start + 2 * D).delta
        == -1
    )


def test_source_and_price_cutoffs_precede_math_and_unrelated_precision_checks():
    snap, history, data, cutoff, _ = inputs(
        count=4, deltas=["1e200", "1", "-1", "2"], indices={"swap": list(range(6))}
    )
    assert cvd_trace(snap, data["spot"], as_of=cutoff).status == "unsupported_precision"
    start = history.candles[0].ts_open
    assert (
        cvd_interval(data["spot"], first_open_ms=start + D, second_open_ms=start + 3 * D).delta == 1
    )
    swap = cvd_trace(snap, data["swap"], as_of=cutoff)
    assert len(swap.points) == 4 and swap.points[-1].close_ms == snap.analysis.event_time_ms
    assert quantity_oi_trace(snap, data["oi"], as_of=cutoff).status == "ready"
    with pytest.raises(ValueError, match="input_not_known"):
        cvd_trace(
            snap, data["spot"], as_of=data["spot"].source.published_at - timedelta(microseconds=1)
        )


def test_legacy_checked_at_cannot_promote_response_forming_at_4h_boundary():
    snap, _, data, cutoff, bodies = inputs()
    source = data["spot"].source.model_copy(
        update={"closed_cutoff_ms": snap.analysis.event_time_ms - D}
    )
    parsed = normalize_response(source, bodies["spot"], asset="BTC")
    result = cvd_trace(snap, parsed, as_of=cutoff)
    assert result.actual_buckets == 7 and result.missing_buckets == 1
    assert result.source.close_clock_basis == "joint_fact_witness"
    assert result.source.response_received_at is None


@pytest.mark.parametrize("value", [True, 1.5, "NaN", "-1"])
def test_exact_inputs_do_not_accept_float_bool_nonfinite_or_negative(value):
    with pytest.raises(ValidationError):
        TakerBucket(open_ms=1767225600000, buy_usd=value, sell_usd="0", row_sha256="a" * 64)


@pytest.mark.parametrize(
    "change",
    ["duplicate", "seconds", "unaligned", "bad_range", "duplicate_json", "code", "negative"],
)
def test_provider_errors_are_not_missing_or_zero(change):
    _, _, data, _, bodies = inputs()
    kind = "oi" if change == "bad_range" else "spot"
    raw = json.loads(bodies[kind])
    if change == "duplicate":
        raw["data"].append(raw["data"][0])
    if change == "seconds":
        raw["data"][0]["time"] //= 1000
    if change == "unaligned":
        raw["data"][0]["time"] += 1
    if change == "bad_range":
        raw["data"][0]["high"] = "0"
    if change == "negative":
        raw["data"][0]["taker_buy_volume_usd"] = "-1"
    if change == "code":
        raw["code"] = "403"
    body = json.dumps(raw).encode()
    if change == "duplicate_json":
        body = b'{"code":"0","code":"1","data":[]}'
    source = data[kind].source.model_copy(
        update={"source_document": hashlib.sha256(body).hexdigest()}
    )
    with pytest.raises((ValueError, KeyError)):
        normalize_response(source, body, asset="BTC")


def request_source(kind="spot", *, received_before_close=False):
    snap, _, data, _, bodies = inputs()
    source = data[kind].source
    received = datetime.fromtimestamp(snap.analysis.event_time_ms // 1000, UTC) + timedelta(
        microseconds=-1 if received_before_close else 1
    )
    params = dict(
        exchange="OKX",
        symbol="BTC-USDT" if kind == "spot" else "BTC-USDT-SWAP",
        interval="4h",
        limit="180",
    )
    if kind == "oi":
        params["unit"] = "coin"
    from app.schemas.research_participation import SOURCE_PATHS

    raw = dict(
        version="coinglass-public-request-v1",
        method="GET",
        source_url="https://open-api-v4.coinglass.com" + SOURCE_PATHS[kind],
        parameters=params,
        received_at=received.isoformat(),
        status_code=200,
        body_sha256=source.source_document,
    )
    content = json.dumps(raw).encode()
    source = ParticipationSource(
        **{
            **source.model_dump(),
            "scope_basis": "archived_request_verified",
            "request_document": hashlib.sha256(content).hexdigest(),
            "response_received_at": received,
            "close_clock_basis": "archived_response_received_at",
            "close_witness_fact_id": None,
            "closed_cutoff_ms": (
                snap.analysis.event_time_ms - D
                if received_before_close
                else snap.analysis.event_time_ms
            ),
        }
    )
    return snap, source, raw, content, bodies[kind]


@pytest.mark.parametrize("kind", ["spot", "swap", "oi"])
def test_hash_bound_request_and_per_response_clock_are_required(kind):
    snap, source, _, content, body = request_source(kind, received_before_close=True)
    assert verify_request(source, content, asset="BTC")
    data = normalize_response(source, body, asset="BTC")
    assert len(data.buckets) == 7
    assert source.closed_cutoff_ms == snap.analysis.event_time_ms - D
    with pytest.raises(ValidationError):
        ParticipationSource(
            **{**source.model_dump(), "closed_cutoff_ms": snap.analysis.event_time_ms}
        )


@pytest.mark.parametrize(
    "change", ["symbol", "exchange", "interval", "unit", "body", "clock", "credentials"]
)
def test_request_scope_cannot_be_upgraded_from_metadata_claims(change):
    _, source, raw, _, _ = request_source("oi")
    if change == "symbol":
        raw["parameters"]["symbol"] = "ETH-USDT-SWAP"
    if change == "exchange":
        raw["parameters"]["exchange"] = "Binance"
    if change == "interval":
        raw["parameters"]["interval"] = "1h"
    if change == "unit":
        raw["parameters"]["unit"] = "usd"
    if change == "body":
        raw["body_sha256"] = "f" * 64
    if change == "clock":
        raw["received_at"] = (source.checked_at + timedelta(seconds=1)).isoformat()
    if change == "credentials":
        raw["parameters"]["api_key"] = "fixture-not-a-real-key"
    content = json.dumps(raw).encode()
    source = source.model_copy(update={"request_document": hashlib.sha256(content).hexdigest()})
    with pytest.raises(ValueError):
        verify_request(source, content, asset="BTC")


@pytest.mark.parametrize("limit", [True, 0, 481, 1.5])
def test_trace_budgets_are_strict(limit):
    snap, history, data, cutoff, _ = inputs()
    for call in (
        lambda: obv_trace(snap, history, limit=limit),
        lambda: cvd_trace(snap, data["spot"], as_of=cutoff, limit=limit),
    ):
        with pytest.raises(ValueError, match="limit_invalid"):
            call()


def test_cross_asset_and_source_product_mismatch_are_not_relabelled():
    snap, _, data, cutoff, _ = inputs()
    eth, _ = projection([100] * 8, asset="ETH")
    with pytest.raises(ValueError, match="scope_mismatch"):
        cvd_trace(eth, data["spot"], as_of=cutoff)
    with pytest.raises(ValidationError):
        TakerInput(
            asset="BTC", product="SPOT", source=data["swap"].source, buckets=data["swap"].buckets
        )
    assert cvd_trace(snap, data["swap"], as_of=cutoff).relation_to_price == "cross_market_context"


@pytest.mark.parametrize("change", ["shorter_coverage", "shorter_history", "future_price"])
def test_coverage_cannot_hide_missing_history_or_look_past_cutoff(change):
    snap, _, data, cutoff, _ = inputs()
    trace = cvd_trace(snap, data["spot"], as_of=cutoff)
    frame = {
        k: v for k, v in trace.model_dump().items() if k in ParticipationCoverageFrame.model_fields
    }
    if change == "shorter_coverage":
        frame.update(
            expected_buckets=7,
            actual_buckets=7,
            requested_start_open_ms=frame["requested_start_open_ms"] + D,
        )
    elif change == "shorter_history":
        frame["closed_bars"] = 7
    else:
        frame["event_time_ms"] += 48 * D
        frame["requested_start_open_ms"] += 48 * D
    with pytest.raises(ValidationError, match="participation_coverage_invalid"):
        ParticipationCoverageFrame.model_validate(frame)


@pytest.mark.parametrize(
    "body", [b"[" * 1100 + b"0" + b"]" * 1100, b"[" + b"0," * 20000 + b"0]"], ids=["deep", "wide"]
)
def test_source_structure_budget_is_an_explicit_parse_error(body):
    with pytest.raises(ValueError, match="participation_response_structure_invalid"):
        decode(body)
