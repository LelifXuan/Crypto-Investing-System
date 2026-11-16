"""Frozen-input structure episodes, exact buckets, revisions and zero-baseline cases."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_research_evidence import fact
from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_workbench_api import current_history

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import EvidenceRecord, ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_observations import (
    CONTRACTS,
    ResearchObservationError,
    ResearchObservationService,
    changes,
    metric_window,
)
from app.services.research_price import analyze_history
from app.services.research_structure_observations import structural_retests

UTC = timezone.utc
BASE = datetime(2020, 1, 1, tzinfo=UTC)
DURATION = 14_400_000


def episode(extra=()):
    values = [
        (100, 102, 98),
        (103, 105, 101),
        (106, 110, 104),
        (104, 106, 102),
        (103, 105, 100),
        (108, 109, 103),
        (112, 113, 107),
    ]
    values += list(extra)
    bars = tuple(
        ResearchCandle(
            ts_open=int(BASE.timestamp() * 1000) + i * DURATION,
            open=str(close),
            close=str(close),
            high=str(high),
            low=str(low),
            volume="2",
            quote_volume="200",
            closed=True,
        )
        for i, (close, high, low) in enumerate(values)
    )
    at = BASE + timedelta(milliseconds=len(bars) * DURATION)
    history = ResearchHistory(
        series=ResearchSeries(asset="BTC", timeframe="4h"),
        received_at=at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
        candles=bars,
    )
    return ResearchPriceAnalysis.model_validate(analyze_history(history, now=at)), bars


@pytest.mark.parametrize(
    "extra,status,age",
    [
        ((), "waiting_retest", None),
        (((111, 114, 109),), "retest_latest", 0),
        (((111, 114, 109), (116, 117, 112)), "retest_held", 1),
        (((111, 114, 109), (108, 112, 107)), "invalidated", 1),
        (((111, 114, 109), (108, 112, 107), (115, 116, 109), (113, 118, 109)), "retest_latest", 0),
    ],
)
def test_confirmed_anchor_distinct_close_retest_and_invalidation(extra, status, age):
    analysis, bars = episode(extra)
    result = structural_retests(analysis, bars)[0]
    assert result.side == "long" and result.anchor.price == 110
    assert result.status == status and result.bars_since_retest == age
    assert result.breakout_close_ms >= result.anchor.confirmed_at_ms + DURATION
    if result.retest_close_ms:
        assert result.retest_close_ms > result.breakout_close_ms


def test_short_is_symmetric_and_equal_boundary_can_hold_without_self_retest():
    analysis, bars = episode(((110, 114, 109),))
    assert structural_retests(analysis, bars)[0].status == "retest_latest"
    # Mirror around 200; support/resistance and high/low swap exactly.
    mirrored = tuple(
        b.model_copy(
            update={
                "open": 200 - b.open,
                "close": 200 - b.close,
                "high": 200 - b.low,
                "low": 200 - b.high,
            }
        )
        for b in bars
    )
    at = BASE + timedelta(milliseconds=len(bars) * DURATION)
    h = ResearchHistory(
        series=analysis.series, received_at=at, source_url=analysis.source_url, candles=mirrored
    )
    a = ResearchPriceAnalysis.model_validate(analyze_history(h, now=at))
    result = structural_retests(a, mirrored)[1]
    assert result.status == "retest_latest" and result.side == "short"


def test_unconfirmed_anchor_corruption_or_gaps_do_not_certify_a_retest():
    a, bars = episode(((111, 114, 109),))
    with pytest.raises(ValueError, match="anchor_input"):
        structural_retests(
            a.model_copy(
                update={
                    "key_levels": tuple(
                        v.model_copy(update={"confirmed_at_ms": v.confirmed_at_ms - DURATION})
                        for v in a.key_levels
                    )
                }
            ),
            bars,
        )
    gapped = a.model_copy(update={"gaps": ({"after_ms": 1, "before_ms": 2},)})
    assert all(
        r.status in {"history_gapped", "anchor_missing"} for r in structural_retests(gapped, bars)
    )


def test_decimal_difference_is_exact_with_explicit_relative_zero_and_rate_units():
    assert changes(Decimal("9007199254740993.000001"), Decimal("9007199254740993.000002"))[
        0
    ] == Decimal("0.000001")
    assert changes(Decimal(0), Decimal(12)) == (Decimal(12), None)
    assert changes(Decimal("-0.01"), Decimal("0.02"), relative=False) == (Decimal("0.03"), None)
    with pytest.raises(ValueError, match="numeric"):
        changes(Decimal("1e999"), Decimal(1))


def metric_fact(slot, stamp, value, known, *, revision="v1", scope=None):
    name, unit, expected_scope = CONTRACTS[slot]
    event = BASE + timedelta(milliseconds=stamp)
    values = (
        {"close": str(value)}
        if slot != "liquidation"
        else {
            "aggregated_long_liquidation_usd": str(value),
            "aggregated_short_liquidation_usd": "2",
        }
    )
    return fact(
        family="leverage",
        source="coinglass",
        availability_basis="first_observed",
        metric=name,
        source_event_id=f"BTC:{slot}:{stamp}",
        event_time=event,
        available_at=known,
        values=values,
        unit=unit,
        formula_version="coinglass-v4-reported-v1",
        revision=revision,
        metadata={
            "scope": scope or expected_scope,
            "interval": "4h",
            "bar_close_ms": int(event.timestamp() * 1000),
            "bar_open_ms": int(event.timestamp() * 1000) - DURATION,
            "settlement_payment": False,
        },
    )


async def publish_case(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    await publisher.refresh(series, client=Client(publisher, current_history(series)))
    snapshot, _ = await publisher.read(series)
    return snapshot


@pytest.mark.parametrize(
    "slot,before,after,delta,percent",
    [
        ("oi", "100", "120", "20", "20.000000"),
        ("funding", "-0.01", "0.02", "0.03", None),
        ("liquidation", "10", "20", "10", "83.333333"),
    ],
)
def test_pair_units_absolute_and_relative_formulas(slot, before, after, delta, percent):
    known = BASE + timedelta(days=2)
    records = [
        EvidenceRecord(
            fact_id=str(i),
            recorded_at=known,
            fact=metric_fact(slot, (4 + i) * DURATION, value, known),
        )
        for i, value in enumerate((before, after))
    ]
    start = int(BASE.timestamp() * 1000) + 4 * DURATION
    result = metric_window(slot, *records, "ready", start, start + DURATION)
    assert result.status == "paired" and result.delta == Decimal(delta)
    assert result.percent_change == (Decimal(percent) if percent is not None else None)
    assert result.change_unit == ("percentage_points" if slot == "funding" else "USD")
    assert isinstance(result.model_dump(mode="json")["delta"], str)


async def capture(repo, slot, records, at, **extra):
    return await repo.append_source_attempt(
        f"coinglass:BTC:{slot}",
        {
            "status": "ready",
            "checked_at": at.isoformat(),
            "fact_ids": [r.fact_id for r in records],
            **extra,
        },
        at=at,
    )


async def test_exact_bucket_cutoff_known_revisions_and_no_writes(publisher):
    snap = await publish_case(publisher)
    at = datetime.now(UTC)
    event_ms = snap.analysis.event_time_ms
    stamp = event_ms - int(BASE.timestamp() * 1000)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        records = []
        for offset, value in (
            (-DURATION, "9007199254740993.000001"),
            (0, "9007199254740993.000002"),
        ):
            records.append(
                await repo.append_fact(metric_fact("oi", stamp + offset, value, at), recorded_at=at)
            )
        await capture(repo, "oi", records, at)
        # A newer known revision is excluded until its actual recording clock.
        revision = await repo.append_fact(
            metric_fact("oi", stamp, "9999999999999999", at + timedelta(seconds=1), revision="v2"),
            recorded_at=at + timedelta(seconds=2),
        )
        await capture(repo, "oi", [records[0], revision], at + timedelta(seconds=2))
    service = ResearchObservationService(publisher, clock=lambda: at + timedelta(seconds=10))
    async with publisher.database.session_factory() as session:
        before = await session.scalar(select(func.count()).select_from(EventStore))
    result = await service.read(asset="BTC", product="SPOT", snapshot_id=snap.snapshot_id, as_of=at)
    oi = result.metrics[0]
    assert oi.status == "paired" and oi.delta == Decimal("0.000001")
    assert len(result.fact_ids) == 2 and result.price.status == "paired"
    later = await service.read(
        asset="BTC", product="SPOT", snapshot_id=snap.snapshot_id, as_of=at + timedelta(seconds=2)
    )
    assert later.metrics[0].after.fact.revision == "v2"
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == before
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_bucket_gap_scope_mismatch_future_and_wrong_market(publisher):
    snap = await publish_case(publisher)
    at = datetime.now(UTC)
    stamp = snap.analysis.event_time_ms - int(BASE.timestamp() * 1000)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        oi = await repo.append_fact(metric_fact("oi", stamp, "100", at), recorded_at=at)
        await capture(repo, "oi", [oi], at)
        records = []
        for offset in (-DURATION, 0):
            records.append(
                await repo.append_fact(
                    metric_fact("funding", stamp + offset, "0.01", at, scope="OTHER"),
                    recorded_at=at,
                )
            )
        await capture(repo, "funding", records, at)
    service = ResearchObservationService(publisher, clock=lambda: at)
    result = await service.read(asset="BTC", product="SPOT", snapshot_id=snap.snapshot_id, as_of=at)
    assert [m.status for m in result.metrics] == [
        "missing_bucket",
        "scope_mismatch",
        "publication_unavailable",
    ]
    with pytest.raises(ResearchObservationError, match="market_mismatch"):
        await service.read(asset="ETH", product="SPOT", snapshot_id=snap.snapshot_id, as_of=at)
    with pytest.raises(ResearchObservationError, match="cutoff_in_future"):
        await service.read(
            asset="BTC",
            product="SPOT",
            snapshot_id=snap.snapshot_id,
            as_of=at + timedelta(seconds=1),
        )
    with pytest.raises(ResearchObservationError, match="snapshot_not_known"):
        await service.read(
            asset="BTC",
            product="SPOT",
            snapshot_id=snap.snapshot_id,
            as_of=snap.analysis.available_at - timedelta(seconds=1),
        )


async def test_capture_reversion_and_corrupt_new_head_preserve_verified_lkg(publisher, monkeypatch):
    from app.services import coinglass_research as cg
    from app.services.refresh_jobs import RefreshJobService

    snap = await publish_case(publisher)
    at = datetime.now(UTC)
    stamp = snap.analysis.event_time_ms - int(BASE.timestamp() * 1000)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        prev = await repo.append_fact(metric_fact("oi", stamp - DURATION, "90", at), recorded_at=at)
        a = await repo.append_fact(metric_fact("oi", stamp, "100", at), recorded_at=at)
        head_a = await capture(repo, "oi", [prev, a], at)
        b = await repo.append_fact(
            metric_fact("oi", stamp, "120", at + timedelta(seconds=1), revision="v2"),
            recorded_at=at + timedelta(seconds=1),
        )
        await capture(repo, "oi", [prev, b], at + timedelta(seconds=1))
        again = await repo.append_fact(
            metric_fact("oi", stamp, "100", at + timedelta(seconds=2)),
            recorded_at=at + timedelta(seconds=2),
        )
        assert again.fact_id == a.fact_id and again.recorded_at == a.recorded_at
        head_c = await capture(repo, "oi", [prev, again], at + timedelta(seconds=2))
        await capture(repo, "oi", [], at + timedelta(seconds=3), fact_ids=["research:missing"])
    service = ResearchObservationService(publisher, clock=lambda: at + timedelta(seconds=10))
    for seconds, expected, head in [
        (0, "100", head_a),
        (1, "120", None),
        (2, "100", head_c),
        (3, "100", head_c),
    ]:
        r = await service.read(
            asset="BTC",
            product="SPOT",
            snapshot_id=snap.snapshot_id,
            as_of=at + timedelta(seconds=seconds),
        )
        assert r.metrics[0].after.fact.values["close"] == Decimal(expected)
        if head:
            assert r.metrics[0].publication_attempt_id == head
        if seconds == 3:
            assert r.metrics[0].availability == "stale"

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at + timedelta(seconds=4)

    monkeypatch.setattr(cg, "datetime", Clock)
    client = type("Offline", (), {"configured": False})()
    view = await cg.CoinGlassResearchService(publisher.database, client).view(
        "BTC", RefreshJobService()
    )
    oi = next(v for v in view.sources if v.metric == "oi")
    assert oi.record.fact.values["close"] == 100 and oi.status == "stale"
    assert oi.error_code == "research_capture_reference_invalid"
