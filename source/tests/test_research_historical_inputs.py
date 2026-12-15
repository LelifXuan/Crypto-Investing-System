"""Pre-close source projections never borrow later facts or refresh jobs."""

import asyncio
from copy import deepcopy
from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_research_condition_reading import condition_request
from test_research_evidence import fact
from test_research_observations import BASE, capture, metric_fact
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import CLOSE, counts, publish
from test_research_workbench_api import api as api

from app.repositories.research_repository import ResearchRepository
from app.schemas.research_observations import ResearchSnapshotObservations
from app.services.coinglass_research import CoinGlassResearchService
from app.services.research_evidence import ResearchEvidenceService
from app.services.research_historical_inputs import HistoricalReadJobs
from app.services.research_macro import ResearchMacroService
from app.services.research_observations import ResearchObservationError, ResearchObservationService
from app.services.research_onchain import ResearchOnchainService
from app.services.research_readings import ReadingService


async def setup_prices(publisher, *, asset="BTC", product="SPOT", late=False):
    old, _ = await publish(
        publisher,
        CLOSE - timedelta(hours=4),
        asset=asset,
        product=product,
        seen=CLOSE + timedelta(seconds=1) if late else None,
    )
    day, _ = await publish(
        publisher, CLOSE.replace(hour=0), asset=asset, product=product, timeframe="1d"
    )
    current, _ = await publish(publisher, CLOSE, asset=asset, product=product)
    return old, day, current


async def read_history(publisher, day, current):
    cutoff = CLOSE + timedelta(minutes=1)
    return await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset=current.analysis.series.asset,
        product=current.analysis.series.product,
        snapshot_id=current.snapshot_id,
        as_of=cutoff,
        day_snapshot_id=day.snapshot_id,
        include_context=True,
        include_historical=True,
    )


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_scoped_historical_bundle_is_read_only_repeatable_and_has_no_recursion(
    publisher, asset, product
):
    old, day, current = await setup_prices(publisher, asset=asset, product=product)
    before = await counts(publisher)
    result = await read_history(publisher, day, current)
    history = result.historical_research
    assert history.status == "ready" and not history.source_errors
    assert history.as_of == CLOSE - timedelta(milliseconds=1)
    assert history.current_as_of == CLOSE + timedelta(minutes=1)
    assert history.current_snapshot_id == current.snapshot_id
    assert history.current_day_snapshot_id == day.snapshot_id
    assert {p.series.timeframe for p in history.prices} == {"1d", "4h"}
    assert all(p.series.asset == asset and p.series.product == product for p in history.prices)
    assert history.observations.snapshot_id == old.snapshot_id
    assert history.observations.condition_context is None
    assert "historical_research" not in history.observations.model_dump()
    assert history.volatility_baseline.source_snapshot_id == old.snapshot_id
    assert history.volatility_baseline.event_time_ms == old.analysis.event_time_ms - 14_400_000
    assert not history.coinglass.configured and history.coinglass.refresh_job_id is None
    assert history.evidence.refresh_job_id is None
    assert all(s.refresh_job_id is None for s in history.macro_context.sources)
    assert result == await read_history(publisher, day, current)
    assert await counts(publisher) == before


async def test_late_price_backfill_does_not_get_reconstructed_as_old_known_research(publisher):
    _, day, current = await setup_prices(publisher, late=True)
    before = await counts(publisher)
    result = await read_history(publisher, day, current)
    assert result.historical_research.status == "price_unavailable"
    assert not result.historical_research.prices
    assert result.historical_research.coinglass is None
    assert await counts(publisher) == before


async def test_later_metric_revision_and_release_are_excluded_from_prior_sources(publisher):
    _, day, current = await setup_prices(publisher)
    oldclose = CLOSE - timedelta(hours=4)
    initial = oldclose + timedelta(minutes=1)
    fresh = CLOSE - timedelta(minutes=5)
    later = CLOSE + timedelta(seconds=20)
    stamp = int((oldclose - BASE).total_seconds() * 1000)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        records = [
            await repo.append_fact(
                metric_fact("oi", stamp + offset, value, initial), recorded_at=initial
            )
            for offset, value in ((-14_400_000, "99"), (0, "100.1234567890123456789"))
        ]
        await capture(repo, "oi", records, fresh)
        revised = await repo.append_fact(
            metric_fact("oi", stamp, "999", later, revision="v2"), recorded_at=later
        )
        await capture(repo, "oi", [records[0], revised], later)
        etf = await repo.append_fact(
            fact(
                asset="BTC",
                source="coinglass",
                metric="etf_net_flow_daily",
                unit="USD",
                event_time=CLOSE.replace(hour=0),
                available_at=later,
                values={"net_flow_usd": "100000000"},
                metadata={"scope": "provider_etf_roster"},
            ),
            recorded_at=later,
        )
        await capture(repo, "etf", [etf], later)
    before = await counts(publisher)
    history = (await read_history(publisher, day, current)).historical_research
    oi = next(s for s in history.coinglass.sources if s.metric == "oi")
    assert str(oi.record.fact.values["close"]) == "100.1234567890123456789"
    assert oi.status == "ready"
    assert next(s for s in history.coinglass.sources if s.metric == "etf").record is None
    paired = next(m for m in history.observations.metrics if m.slot == "oi")
    assert paired.status == "paired" and paired.availability == "ready"
    assert str(paired.delta) == "1.1234567890123456789"
    assert revised.fact_id not in history.observations.fact_ids
    assert await counts(publisher) == before


async def test_public_supply_view_uses_first_known_time_without_refresh(publisher):
    old = CLOSE - timedelta(minutes=10)
    late = CLOSE + timedelta(seconds=1)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        for revision, value, known in (("v1", "10", old), ("v2", "999", late)):
            await repo.append_fact(
                fact(
                    asset="HYPE",
                    source="hyperliquid",
                    family="supply",
                    metric="assistance_buyback_gross",
                    source_event_id="one-buyback",
                    event_time=CLOSE - timedelta(hours=1),
                    available_at=known,
                    values={"amount_usdc": value},
                    revision=revision,
                ),
                recorded_at=known,
            )
            await repo.append_source_attempt(
                "hyperliquid", {"status": "ready", "checked_at": known.isoformat()}, at=known
            )
    service = ResearchEvidenceService(publisher.database, clock=lambda: late)
    before = await counts(publisher)
    historical = await service.view("HYPE", HistoricalReadJobs(), as_of=old)
    assert str(historical.records[0].fact.values["amount_usdc"]) == "10"
    current = await service.view("HYPE", HistoricalReadJobs(), as_of=late)
    assert str(current.records[0].fact.values["amount_usdc"]) == "999"
    assert historical.refresh_job_id is current.refresh_job_id is None
    assert await counts(publisher) == before


async def test_one_corrupt_paid_metric_clock_does_not_discard_other_slots(publisher):
    fresh = CLOSE - timedelta(minutes=5)
    oldclose = CLOSE - timedelta(hours=4)
    stamp = int((oldclose - BASE).total_seconds() * 1000)
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        record = await repo.append_fact(metric_fact("oi", stamp, "123", fresh), recorded_at=fresh)
        await capture(repo, "oi", [record], fresh)
        await repo.append_source_attempt(
            "coinglass:BTC:funding", {"status": "ready", "checked_at": "broken"}, at=fresh
        )
    result = await CoinGlassResearchService(publisher.database, clock=lambda: CLOSE).view(
        "BTC", HistoricalReadJobs(), as_of=CLOSE - timedelta(milliseconds=1)
    )
    assert next(s for s in result.sources if s.metric == "oi").record.fact_id == record.fact_id
    assert next(s for s in result.sources if s.metric == "oi").status == "ready"
    invalid = next(s for s in result.sources if s.metric == "funding")
    assert invalid.status == "source_unavailable"
    assert invalid.error_code == "coinglass_attempt_clock_invalid"


@pytest.mark.parametrize("service", ["coinglass", "public"])
async def test_historical_reads_never_require_a_key_or_schedule_a_job(publisher, service):
    class ForbiddenClient:
        configured = True

        async def fetch(self, *args, **kwargs):
            raise AssertionError("historical view must not use network")

    jobs = HistoricalReadJobs()
    if service == "coinglass":
        reader = CoinGlassResearchService(
            publisher.database, ForbiddenClient(), clock=lambda: CLOSE
        )
        result = await reader.view("BTC", jobs, as_of=CLOSE)
        assert result.configured  # Current reader capability, never a historical market fact.
    else:
        reader = ResearchEvidenceService(publisher.database, clock=lambda: CLOSE)
        result = await reader.view("ETH", jobs, as_of=CLOSE)
    assert result.refresh_job_id is None
    for cutoff in (CLOSE + timedelta(seconds=1), CLOSE.replace(tzinfo=None)):
        with pytest.raises(ValueError):
            await reader.view("BTC", jobs, as_of=cutoff)


async def test_one_broken_background_preserves_other_groups_and_is_explicit(publisher, monkeypatch):
    _, day, current = await setup_prices(publisher)

    async def broken(*args, **kwargs):
        raise OSError("fixture archive unavailable")

    monkeypatch.setattr(ResearchMacroService, "view", broken)
    result = await read_history(publisher, day, current)
    history = result.historical_research
    assert history.status == "partial" and history.source_errors == ("macro_context",)
    assert history.macro_context is None and history.coinglass is not None
    assert history.observations is not None and history.current_technical is not None
    assert result == await read_history(publisher, day, current)


async def test_cancel_joins_all_historical_readers(publisher, monkeypatch):
    _, day, current = await setup_prices(publisher)
    started, ended = asyncio.Event(), asyncio.Event()

    async def stalled(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    monkeypatch.setattr(ResearchMacroService, "view", stalled)
    operation = asyncio.create_task(read_history(publisher, day, current))
    await asyncio.wait_for(started.wait(), 5)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert ended.is_set()


async def test_midnight_uses_the_daily_input_known_before_the_new_daily_close(publisher):
    closing = CLOSE.replace(hour=0)
    await publish(publisher, closing - timedelta(hours=4))
    old_day, _ = await publish(publisher, closing - timedelta(days=1), timeframe="1d")
    current_day, _ = await publish(publisher, closing, timeframe="1d")
    current, _ = await publish(publisher, closing)
    cutoff = closing + timedelta(minutes=1)
    result = await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset="BTC",
        product="SPOT",
        snapshot_id=current.snapshot_id,
        as_of=cutoff,
        include_context=True,
        include_historical=True,
        day_snapshot_id=current_day.snapshot_id,
    )
    historical = result.historical_research
    assert historical.status == "ready"
    assert historical.current_day_snapshot_id == current_day.snapshot_id
    previous_daily = next(p.snapshot for p in historical.prices if p.series.timeframe == "1d")
    assert previous_daily.snapshot_id == old_day.snapshot_id
    assert previous_daily.analysis.event_time_ms < current_day.analysis.event_time_ms
    assert result.condition_context.previous_daily.source_published_at > historical.as_of


async def test_forbidden_refresh_fails_closed_without_background_work(publisher, monkeypatch):
    _, day, current = await setup_prices(publisher)

    async def broken(self, asset, jobs, **kwargs):
        jobs.enqueue(scope="forbidden", operation=lambda: None)

    monkeypatch.setattr(ResearchOnchainService, "view", broken)
    before = await counts(publisher)
    with pytest.raises(ExceptionGroup) as exc:
        await read_history(publisher, day, current)
    assert any(isinstance(e, AssertionError) for e in exc.value.exceptions)
    assert await counts(publisher) == before


@pytest.mark.parametrize(
    "tamper", ["clock", "current_clock", "market", "recursive", "baseline", "missing_source"]
)
async def test_historical_contract_rejects_cross_scope_or_unmarked_missing_source(
    publisher, tamper
):
    _, day, current = await setup_prices(publisher)
    raw = (await read_history(publisher, day, current)).model_dump(mode="json")
    historical = raw["historical_research"]
    if tamper == "clock":
        historical["calendar"]["as_of"] = CLOSE.isoformat()
    elif tamper == "current_clock":
        historical["current_as_of"] = historical["as_of"]
    elif tamper == "market":
        historical["prices"][0]["series"]["product"] = "SWAP"
    elif tamper == "recursive":
        historical["observations"]["historical_research"] = deepcopy(historical)
    elif tamper == "baseline":
        historical["volatility_baseline"]["source_snapshot_id"] = current.snapshot_id
    else:
        historical["onchain"] = None
    with pytest.raises(ValidationError):
        ResearchSnapshotObservations.model_validate(raw)


async def test_rest_opt_in_and_openapi_leave_old_v13_default_unchanged(api):
    client, service, app = api
    _, day, current = await setup_prices(service.publications)
    params = {
        "product": "SPOT",
        "snapshot_id": current.snapshot_id,
        "as_of": (CLOSE + timedelta(minutes=1)).isoformat(),
        "include_context": "true",
        "day_snapshot_id": day.snapshot_id,
    }
    result = await client.get("/api/v1/research/observations/BTC", params=params)
    assert result.status_code == 200 and result.json()["historical_research"] is None
    result = await client.get(
        "/api/v1/research/observations/BTC", params={**params, "include_historical": "true"}
    )
    assert result.status_code == 200 and result.json()["historical_research"]["status"] == "ready"
    assert not service.jobs._tasks
    parameters = app.openapi()["paths"]["/api/v1/research/observations/{asset}"]["get"][
        "parameters"
    ]
    assert "include_historical" in {p["name"] for p in parameters}
    with pytest.raises(ResearchObservationError, match="context_required"):
        await ResearchObservationService(service.publications).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=current.snapshot_id,
            as_of=CLOSE,
            include_historical=True,
        )


async def test_current_reader_canonically_captures_full_historical_inputs(publisher):
    request, _, cutoff = await condition_request(publisher)
    views = request.inputs["data"]["prices"]
    day, four = (v["snapshot"]["snapshot_id"] for v in views)
    raw = deepcopy(request.inputs)
    raw["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: cutoff).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=four,
            as_of=cutoff,
            day_snapshot_id=day,
            include_context=True,
            include_historical=True,
        )
    ).model_dump(mode="json")
    altered = request.model_copy(update={"inputs": raw, "output": reading_output(raw)})
    before = await counts(publisher)
    receipt = await ReadingService(publisher, clock=lambda: cutoff).capture(
        altered, tenant_id="verification", actor_id="a"
    )
    assert receipt.reader_version == "research-reading-v28"
    assert altered.output["scenarioChanges"]["status"] in {"comparable", "partial"}
    after = await counts(publisher)
    assert after == (before[0] + 1, before[1])


async def test_price_only_request_keeps_its_original_dictionary_hash_and_replay(publisher):
    from app.services.research_reading_rules import content_hash

    request, _, cutoff = await condition_request(publisher)
    raw = deepcopy(request.inputs)
    raw["observations"].pop("historical_research", None)
    original = request.model_copy(update={"inputs": raw, "output": reading_output(raw)})
    digest = content_hash(original.model_dump(mode="json"))
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(original, tenant_id="verification", actor_id="a")
    detail = await reader.get(receipt.reading_id, "verification")
    assert receipt.request_hash == digest
    assert "historical_research" not in detail.artifact.request.inputs["observations"]
    assert reading_output(detail.artifact.request.inputs) == original.output
