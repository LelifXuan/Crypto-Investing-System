"""Current-history recalculation and known publications cannot replace each other."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from test_research_observations import episode
from test_research_plans import bar
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_repository import ResearchRepository
from app.repositories.research_temporal import known_price_attempts
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_observations import ResearchConditionContext
from app.schemas.research_price import ResearchPriceAnalysis, ResearchPriceSnapshot
from app.services.research_observations import ResearchObservationError, ResearchObservationService
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT

UTC = timezone.utc
CLOSE = datetime(2026, 10, 2, 12, tzinfo=UTC)


async def publish(
    publisher,
    close,
    *,
    timeframe="4h",
    asset="BTC",
    product="SPOT",
    bars=None,
    seen=None,
    receipt=True,
    price="100",
    formula="crypto-price-v2",
    parent=None,
):
    """Explicit synthetic knowledge clocks, using the real archive and writer."""
    series = ResearchSeries(asset=asset, timeframe=timeframe, product=product)
    at = seen or close
    rows = bars or tuple(
        bar(close - timedelta(milliseconds=series.duration_ms * (200 - i)), close=price)
        for i in range(200)
    )
    history = ResearchHistory(
        series=series,
        candles=rows,
        received_at=at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=at, formula_version=formula)
    )
    digest = await publisher._archive_input(history, analysis)
    identity = hashlib.sha256(f"{series.key}:{analysis.input_hash}".encode()).hexdigest()
    snap = ResearchPriceSnapshot(
        snapshot_id="research-price:" + identity,
        published_at=at,
        history_document=digest,
        analysis=analysis,
        parent_snapshot_id=parent,
    )
    async with publisher.database.writer_session() as session:
        session.add(
            EventStore(
                event_id=snap.snapshot_id,
                event_type=PRICE_EVENT,
                schema_version=1,
                source="okx",
                partition_key=f"research-price:{series.key}",
                ts_event=close,
                ts_ingest=at,
                payload=snap.model_dump(mode="json"),
            )
        )
        if receipt:
            await ResearchRepository(session).append_source_attempt(
                series.key,
                {
                    "status": "ready",
                    "checked_at": at.isoformat(),
                    "snapshot_id": snap.snapshot_id,
                },
                at=at + timedelta(milliseconds=1),
            )
    return snap, history


async def read(publisher, four, day=None):
    cutoff = four.published_at + timedelta(minutes=1)
    return await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset=four.analysis.series.asset,
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        include_context=True,
        day_snapshot_id=day.snapshot_id if day else None,
    )


async def counts(publisher):
    async with publisher.database.session_factory() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(model))
                for model in (EventStore, EventOutbox)
            ]
        )


@pytest.mark.parametrize("formula,fast_period", [("crypto-price-v2", 30), ("crypto-price-v3", 6)])
async def test_exact_prefix_has_current_source_clocks_and_does_not_write(
    publisher, formula, fast_period
):
    exact = "100.1234567890123456789012345"
    current, history = await publish(publisher, CLOSE, price=exact, formula=formula)
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d", formula=formula)
    before = await counts(publisher)
    result = await read(publisher, current, day)
    ctx = result.condition_context
    assert ctx.status == "ready" and ctx.previous_four_hour.close == Decimal(exact)
    assert ctx.previous_four_hour.closed_bars == 199
    assert ctx.previous_four_hour.event_time_ms == current.analysis.event_time_ms - 14_400_000
    assert ctx.previous_four_hour.source_published_at == current.published_at
    assert ctx.previous_four_hour.basis == "truncated_current_history"
    assert ctx.historical.status == "missing_publication"
    expected = analyze_history(
        history.model_copy(update={"candles": history.candles[:-1]}),
        now=CLOSE,
        formula_version=formula,
    )
    assert ctx.previous_four_hour.input_hash == expected["input_hash"]
    assert getattr(ctx.previous_four_hour, f"ema_{fast_period}") == Decimal(exact)
    assert exact in ctx.model_dump_json()
    assert await read(publisher, current, day) == result
    assert await counts(publisher) == before


async def test_midnight_excludes_new_daily_and_cannot_backdate_current_knowledge(publisher):
    closing = CLOSE.replace(hour=0)
    current, _ = await publish(publisher, closing)
    day, _ = await publish(publisher, closing, timeframe="1d")
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.previous_daily.event_time_ms == int((closing - timedelta(days=1)).timestamp() * 1000)
    assert ctx.previous_daily.closed_bars == 199
    assert ctx.previous_daily.source_published_at > ctx.historical.as_of
    assert ctx.historical.daily is None
    raw = ctx.model_dump(mode="json")
    raw["historical"]["daily"] = {**raw["previous_daily"], "basis": "published_input"}
    with pytest.raises(ValidationError, match="not_known"):
        ResearchConditionContext.model_validate(raw)


async def test_correction_and_retest_do_not_rewrite_the_genuinely_known_previous_bar(publisher):
    analysis, bars = episode(((111, 114, 109),))
    end = datetime.fromtimestamp(analysis.event_time_ms // 1000, UTC)
    earlier = end - timedelta(hours=4)
    corrected = bars[:-1]
    oldbars = (*corrected[:-1], corrected[-1].model_copy(update={"close": Decimal("109")}))
    old, _ = await publish(publisher, earlier, bars=oldbars)
    day, _ = await publish(publisher, earlier.replace(hour=0), timeframe="1d")
    current, _ = await publish(publisher, end, bars=bars)
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.previous_four_hour.close == 112
    assert ctx.previous_four_hour.retests[0].status == "waiting_retest"
    assert ctx.historical.status == "ready"
    assert ctx.historical.four_hour.close == 109
    assert ctx.previous_input_relation == "overlap_revised"
    assert ctx.comparable_bars == len(corrected)
    assert ctx.historical.four_hour.retests[0].status == "waiting_break"
    assert ctx.historical.four_hour.source_snapshot_id == old.snapshot_id
    assert ctx.historical.as_of == end - timedelta(milliseconds=1)
    assert await publisher.snapshot(old.snapshot_id) == old


async def test_a_b_a_follows_transition_receipt_instead_of_last_first_publication(publisher):
    earlier = CLOSE - timedelta(hours=4)
    a, _ = await publish(publisher, earlier)
    b, _ = await publish(publisher, earlier, seen=earlier + timedelta(minutes=1), price="101")
    async with publisher.database.writer_session() as session:
        at = earlier + timedelta(minutes=2)
        attempt = await ResearchRepository(session).append_source_attempt(
            a.analysis.series.key,
            {"status": "ready", "checked_at": at.isoformat(), "snapshot_id": a.snapshot_id},
            at=at,
        )
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    current, _ = await publish(publisher, CLOSE)
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.historical.status == "ready"
    assert ctx.historical.four_hour.source_snapshot_id == a.snapshot_id != b.snapshot_id
    assert ctx.historical.four_hour_attempt_id == attempt
    assert ctx.previous_input_relation == "window_changed"


@pytest.mark.parametrize("representation_change", [False, True])
async def test_window_identity_is_not_confused_with_a_price_correction(
    publisher, representation_change
):
    earlier = CLOSE - timedelta(hours=4)
    previous, history = await publish(publisher, earlier)
    prefix = history.candles
    if representation_change:
        prefix = tuple(b.model_copy(update={"close": Decimal("100.0")}) for b in prefix)
    current, _ = await publish(publisher, CLOSE, bars=(*prefix, bar(earlier)))
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.previous_input_relation == (
        "equivalent_values" if representation_change else "same_input"
    )
    assert ctx.comparable_bars == len(prefix)
    assert ctx.historical.four_hour.source_snapshot_id == previous.snapshot_id


@pytest.mark.parametrize("defect", ["failure", "missing", "future", "clock"])
async def test_latest_failure_or_bad_reference_cannot_promote_old_success(publisher, defect):
    previous, _ = await publish(publisher, CLOSE - timedelta(hours=4))
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    current, _ = await publish(publisher, CLOSE)
    at = CLOSE - timedelta(minutes=1)
    payload = {"status": "ready", "checked_at": at.isoformat(), "snapshot_id": previous.snapshot_id}
    if defect == "failure":
        payload["status"] = "source_unavailable"
    if defect == "missing":
        payload["snapshot_id"] = "research-price:" + "f" * 64
    if defect == "future":
        payload["snapshot_id"] = current.snapshot_id
    if defect == "clock":
        payload["checked_at"] = (CLOSE + timedelta(hours=1)).isoformat()
    async with publisher.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            previous.analysis.series.key, payload, at=at
        )
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.status == "ready"
    assert ctx.historical.status == (
        "source_unavailable" if defect == "failure" else "invalid_publication"
    )
    if defect == "failure":
        assert ctx.historical.four_hour.source_snapshot_id == previous.snapshot_id
    else:
        assert ctx.historical.four_hour is None


async def test_backfilled_publication_cannot_appear_before_its_first_knowledge(publisher):
    await publish(publisher, CLOSE - timedelta(hours=4), seen=CLOSE + timedelta(seconds=1))
    current, _ = await publish(publisher, CLOSE, seen=CLOSE + timedelta(seconds=2))
    ctx = (await read(publisher, current)).condition_context
    assert ctx.previous_four_hour is not None and ctx.historical.status == "missing_publication"


async def test_legacy_publication_without_transition_is_explicitly_not_a_known_head(publisher):
    await publish(publisher, CLOSE - timedelta(hours=4), receipt=False)
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d", receipt=False)
    current, _ = await publish(publisher, CLOSE)
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.historical.status == "publication_only"
    assert ctx.historical.four_hour_attempt_id is None


@pytest.mark.parametrize("kind", ["one_bar", "gap", "old_profile"])
async def test_unusable_history_is_not_promoted_to_a_condition_transition(publisher, kind):
    rows = None
    formula = "crypto-price-v2"
    if kind == "one_bar":
        rows = (bar(CLOSE - timedelta(hours=4)),)
    if kind == "gap":
        rows = tuple(bar(CLOSE - timedelta(hours=4 * (200 - i))) for i in range(200) if i != 100)
    if kind == "old_profile":
        formula = "crypto-price-v1"
    current, _ = await publish(publisher, CLOSE, bars=rows, formula=formula)
    result = await read(publisher, current)
    assert (
        result.condition_context.status
        == {
            "one_bar": "insufficient_history",
            "gap": "history_gapped",
            "old_profile": "unsupported_profile",
        }[kind]
    )
    assert result.condition_context.previous_four_hour is None
    assert result.condition_context.historical.status == "not_evaluated"


async def test_parent_pointer_is_not_proof_of_an_adjacent_publication(publisher):
    older, _ = await publish(publisher, CLOSE - timedelta(hours=8))
    current, _ = await publish(publisher, CLOSE, parent=older.snapshot_id)
    ctx = (await read(publisher, current)).condition_context
    assert current.parent_snapshot_id == older.snapshot_id
    assert ctx.historical.status == "missing_publication"
    assert ctx.previous_four_hour is not None


async def test_unreadable_daily_archive_preserves_comparable_4h(publisher, monkeypatch):
    current, _ = await publish(publisher, CLOSE)
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    original = publisher.documents.get

    def get(digest):
        if digest == day.history_document:
            raise OSError("fixture missing daily")
        return original(digest)

    monkeypatch.setattr(publisher.documents, "get", get)
    ctx = (await read(publisher, current, day)).condition_context
    assert ctx.status == "daily_archive_unavailable"
    assert ctx.previous_four_hour is not None and ctx.previous_daily is None


async def test_missing_daily_and_missing_old_archive_preserve_current_4h(publisher, monkeypatch):
    previous, _ = await publish(publisher, CLOSE - timedelta(hours=4))
    current, _ = await publish(publisher, CLOSE)
    ctx = (await read(publisher, current)).condition_context
    assert ctx.status == "four_hour_only" and ctx.historical.status == "incomplete_daily"
    original = publisher.documents.get

    def get(digest):
        if digest == previous.history_document:
            raise OSError("fixture archive unavailable")
        return original(digest)

    monkeypatch.setattr(publisher.documents, "get", get)
    ctx = (await read(publisher, current)).condition_context
    assert ctx.previous_four_hour is not None and ctx.historical.status == "archive_unavailable"


async def test_lookup_uses_partition_known_index_and_rejects_bad_clocks(publisher):
    snapshot, _ = await publish(publisher, CLOSE)
    async with publisher.database.session_factory() as session:
        rows = await session.execute(
            text(
                "EXPLAIN QUERY PLAN SELECT event_id FROM event_store "
                "WHERE event_type=:kind AND partition_key=:key AND ts_ingest>=:start "
                "AND ts_ingest<=:end ORDER BY ts_ingest DESC,event_id LIMIT 8"
            ),
            {
                "kind": "research.source_attempt.v1",
                "key": "research:availability:" + snapshot.analysis.series.key,
                "start": CLOSE.isoformat(),
                "end": (CLOSE + timedelta(hours=4)).isoformat(),
            },
        )
        assert "ix_research_event_partition_known" in str(rows.all())
        for stamp, at in [(1, CLOSE), (0, CLOSE.replace(tzinfo=None))]:
            with pytest.raises(ValueError):
                await known_price_attempts(
                    session, snapshot.analysis.series, closed_at_ms=stamp, as_of=at
                )


async def test_rest_opt_in_openapi_readonly_and_market_scope(api):
    client, service, app = api
    current, _ = await publish(service.publications, CLOSE)
    day, _ = await publish(service.publications, CLOSE.replace(hour=0), timeframe="1d")
    params = {
        "product": "SPOT",
        "snapshot_id": current.snapshot_id,
        "as_of": (CLOSE + timedelta(minutes=1)).isoformat(),
    }
    before = await counts(service.publications)
    result = await client.get("/api/v1/research/observations/BTC", params=params)
    assert result.status_code == 200 and result.json()["condition_context"] is None
    result = await client.get(
        "/api/v1/research/observations/BTC",
        params={**params, "include_context": "true", "day_snapshot_id": day.snapshot_id},
    )
    assert result.status_code == 200 and result.json()["condition_context"]["status"] == "ready"
    assert await counts(service.publications) == before and not service.jobs._tasks
    params_schema = app.openapi()["paths"]["/api/v1/research/observations/{asset}"]["get"][
        "parameters"
    ]
    assert {"include_context", "day_snapshot_id"} <= {p["name"] for p in params_schema}
    other, _ = await publish(
        service.publications, CLOSE.replace(hour=0), timeframe="1d", asset="ETH"
    )
    result = await client.get(
        "/api/v1/research/observations/BTC",
        params={**params, "include_context": "true", "day_snapshot_id": other.snapshot_id},
    )
    assert result.status_code == 422
    with pytest.raises(ResearchObservationError, match="flag_required"):
        await ResearchObservationService(service.publications).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=current.snapshot_id,
            as_of=CLOSE + timedelta(minutes=1),
            day_snapshot_id=day.snapshot_id,
        )
