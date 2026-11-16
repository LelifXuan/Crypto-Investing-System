"""Whole-research transitions, point clocks, corrections and dependency integrity."""

import subprocess
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete
from test_research_condition_reading import condition_request
from test_research_evidence import fact
from test_research_macro_parser import NOW
from test_research_macro_publication import macro as macro
from test_research_observations import capture
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts, publish

from app.db.models.eventing import EventStore
from app.repositories.research_repository import ResearchRepository
from app.services.coinglass_research import CoinGlassResearchService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_historical_inputs import HistoricalReadJobs
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import validate_artifact
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


def run(assertions):
    script = (
        "import assert from 'node:assert/strict';"
        f"import {{compareSituationGroups}} from '{(ROOT / 'situation_transitions.js').as_uri()}';"
        "import {classifyTrend,classifyCosts,classifyFlow} from "
        f"'{(ROOT / 'situations.js').as_uri()}';"
        "const make=(groups)=>({groups:{...groups,background:groups.background||{}}});" + assertions
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_all_256_cross_period_direction_pairs_keep_unknown_and_disagreement_separate():
    run("""
      const dirs=['up','down','mixed','unknown'];let count=0;
      for(const pd of dirs)for(const pf of dirs)for(const cd of dirs)for(const cf of dirs){
        const p=make({trend:classifyTrend({availability:'current',daily:pd,fourHour:pf})});
        const c=make({trend:classifyTrend({availability:'current',daily:cd,fourHour:cf})});
        const before=JSON.stringify([p,c]),rows=compareSituationGroups(p,c);
        assert.equal(JSON.stringify([p,c]),before);assert.ok(rows.length<=1);
        if(pd==='unknown'&&pf==='unknown'&&cd==='unknown'&&cf==='unknown')assert.equal(rows.length,0);
        if(rows.length && [pd,pf,cd,cf].includes('unknown'))
          assert.equal(rows[0].kind,'coverage_changed');
        count++;
      }assert.equal(count,256);
    """)


def test_cost_levels_zero_and_missing_comparison_are_not_neutral_votes():
    run("""
      let count=0;for(const pl of [-1,0,1])for(const cl of [-1,0,1]){
        for(const pc of [null,-1,0,1])for(const cc of [null,-1,0,1]){
          const p=make({costs:classifyCosts({availability:'current',level:pl,change:pc})});
          const c=make({costs:classifyCosts({availability:'current',level:cl,change:cc})});
          const rows=compareSituationGroups(p,c);
          if(pl===cl&&pc===cc)assert.equal(rows.length,0);
          if(pl===cl&&(pc===null)!==(cc===null))assert.equal(rows[0].kind,'coverage_changed');
          if(pl!==cl)assert.equal(rows[0].kind,'changed');count++;
        }
      }assert.equal(count,144);
      const old=make({background:{supplyPlan:{state:'planned_not_sellable',sameDay:false}}});
      const rows=compareSituationGroups(old,
        make({background:{supplyPlan:{state:'planned_not_sellable',sameDay:true}}}));
      assert.equal(rows[0].kind,'clock_progress');assert.match(rows[0].text,/不代表/);
    """)


def test_all_6561_complete_flow_pairs_do_not_mislabel_disagreement_as_missing_data():
    run("""
      const flows=[];
      for(const price of [-1,0,1])for(const spot of [-1,0,1])
        for(const swap of [-1,0,1])for(const oi of [-1,0,1])
          flows.push(classifyFlow({availability:'current',price,spot,swap,oi}));
      let count=0;
      for(const p of flows)for(const c of flows){
        const rows=compareSituationGroups(make({flow:p}),make({flow:c}));
        for(const row of rows){assert.equal(row.kind,'changed');
          assert.equal(row.coverageFeaturesChanged.length,0);}
        count++;
      }assert.equal(count,6561);
      const rows=compareSituationGroups(
        make({background:{macro:{state:'policy_document_only',recentPolicy:true}}}),
        make({background:{macro:{state:'documents_and_forecasts',recentPolicy:true,
          lateForecasts:false}}}));
      assert.equal(rows[0].kind,'coverage_changed');
      const book={state:'within_capture',persistence:'insufficient_samples',tapeSample:false};
      const tape={...book,persistence:'observed_samples',tapeSample:true};
      const coverage=compareSituationGroups(make({background:{liquidity:book}}),
        make({background:{liquidity:tape}}));
      assert.equal(coverage[0].kind,'coverage_changed');
    """)


async def scenario_request(publisher, *, revision=False, late_old=False):
    base, _, cutoff = await condition_request(publisher)
    state = deepcopy(base.inputs)
    close = datetime.fromtimestamp(
        state["observations"]["price"]["to_close_ms"] // 1000, cutoff.tzinfo
    )
    old_known = close + timedelta(seconds=5) if late_old else close - timedelta(minutes=5)
    new_known = close + timedelta(seconds=20)
    current_day = close.replace(hour=0, minute=0, second=0, microsecond=0)
    old_day = current_day if revision else current_day - timedelta(days=1)
    records = []
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        for event, known, value, version in (
            (old_day, old_known, "100", "v1"),
            (current_day, new_known, "-200", "v2"),
        ):
            record = await repo.append_fact(
                fact(
                    family="etf",
                    asset="BTC",
                    source="coinglass",
                    metric="etf_net_flow_daily",
                    source_url="https://open-api-v4.coinglass.com/api/etf/bitcoin/flow-history",
                    source_event_id=event.date().isoformat(),
                    revision=version,
                    event_time=event,
                    available_at=known,
                    availability_basis="first_observed",
                    formula_version="coinglass-v4-reported-v1",
                    values={"net_flow_usd": value},
                    unit="USD",
                    metadata={"scope": "provider_etf_roster"},
                ),
                recorded_at=known,
            )
            records.append(record)
            await capture(repo, "etf", [record], known)
    day, four = (p["snapshot"]["snapshot_id"] for p in state["data"]["prices"])
    state["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: cutoff).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=four,
            as_of=cutoff,
            include_context=True,
            include_historical=True,
            day_snapshot_id=day,
        )
    ).model_dump(mode="json")
    state["coinglass"] = (
        await CoinGlassResearchService(publisher.database, clock=lambda: cutoff).view(
            "BTC",
            HistoricalReadJobs(),
            as_of=cutoff,
            allow_refresh=False,
        )
    ).model_dump(mode="json")
    return (
        base.model_copy(update={"inputs": state, "output": reading_output(state)}),
        records,
        cutoff,
    )


async def test_complete_scenario_uses_old_background_and_protects_fact_and_receipt_roots(publisher):
    request, records, cutoff = await scenario_request(publisher)
    changes = request.output["scenarioChanges"]
    assert changes["status"] in {"comparable", "partial"}
    assert changes["change"] == "advanced"
    etf = next(c for c in changes["changes"] if c["group"] == "etf")
    assert etf["kind"] == "changed"
    assert etf["before"]["state"] == "inflow_report" and etf["after"]["state"] == "outflow_report"
    assert "日度ETF" in changes["summary"]
    assert any(r["id"] == "scenario_change" for r in request.output["reasons"])
    assert not any(r["id"] == "condition_change" for r in request.output["reasons"])
    before = await counts(publisher)
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="verification", actor_id="a")
    assert receipt.context_fact_ids == (records[0].fact_id,)
    assert records[1].fact_id in receipt.fact_ids
    assert len(receipt.context_attempt_ids) == 3
    detail = await reader.get(receipt.reading_id, "verification")
    assert len(detail.artifact.rules.files) == 33
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert await reader.capture(request, tenant_id="verification", actor_id="a") == receipt
    assert await counts(publisher) == (before[0] + 1, before[1])
    with pytest.raises(ValueError, match="identity_invalid"):
        validate_artifact(
            detail.artifact.model_dump(mode="json"),
            receipt.model_copy(update={"context_fact_ids": ()}),
        )
    database = publisher.documents.root.parent / "publication.db"
    assert inventory_archive(database, publisher.documents.root).status == "ready"
    async with publisher.database.writer_session() as session:
        await session.execute(delete(EventStore).where(EventStore.event_id == records[0].fact_id))
    report = inventory_archive(database, publisher.documents.root)
    assert any(
        "context_fact_ids" in i.root_id and i.code == "missing_referenced_event"
        for i in report.issues
    )


@pytest.mark.parametrize(
    "revision,late,kind", [(True, False, "data_revision"), (False, True, "coverage_changed")]
)
async def test_corrected_report_and_new_coverage_do_not_become_new_market_signals(
    publisher, revision, late, kind
):
    request, _, _ = await scenario_request(publisher, revision=revision, late_old=late)
    changes = request.output["scenarioChanges"]
    etf = next(c for c in changes["changes"] if c["group"] == "etf")
    assert etf["kind"] == kind
    assert not any(c["group"] == "etf" and c["kind"] == "changed" for c in changes["changes"])
    if revision:
        assert changes["input_basis_changed"]
        assert "同一报告" in etf["text"]


@pytest.mark.parametrize("tamper", ["value", "receipt", "technical"])
async def test_full_historical_capture_recomputes_background_and_technical_inputs(
    publisher, tamper
):
    request, _, cutoff = await scenario_request(publisher)
    raw = deepcopy(request.inputs)
    h = raw["observations"]["historical_research"]
    if tamper == "value":
        next(s for s in h["coinglass"]["sources"] if s["metric"] == "etf")["record"]["fact"][
            "values"
        ]["net_flow_usd"] = "-999"
    elif tamper == "receipt":
        h["coinglass_attempt_ids"] = ["research-attempt:" + "f" * 32]
    else:
        h["current_technical"]["systems"]["price_vs_ema30"] = "below"
    altered = request.model_copy(update={"inputs": raw, "output": reading_output(raw)})
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="verification", actor_id="a"
        )
    assert await counts(publisher) == before


async def test_chart_preferences_and_repeat_reads_do_not_change_complete_comparison(publisher):
    request, _, _ = await scenario_request(publisher)
    original = deepcopy(request.inputs)
    assert reading_output(original) == request.output
    original["timeframe"] = "1d"
    original["chart"] = None
    assert reading_output(original)["scenarioChanges"] == request.output["scenarioChanges"]
    original["observationsError"] = True
    assert reading_output(original)["scenarioChanges"]["status"] == "unavailable"


async def test_historical_macro_forecasts_and_failed_checks_are_explicit_archive_roots(
    publisher, macro
):
    service, state = macro
    good = [await service.sync(source) for source in ("fed_policy", "ff_forecasts")]
    state.update(at=NOW + timedelta(minutes=5), failure={"ff_forecasts"})
    failed = await service.sync("ff_forecasts")
    close = NOW.replace(hour=4, minute=0, second=0, microsecond=0)
    cutoff = close + timedelta(minutes=1)
    state["at"] = cutoff
    day, _ = await publish(publisher, close.replace(hour=0), timeframe="1d")
    await publish(publisher, close - timedelta(hours=4))
    four, _ = await publish(publisher, close)
    base, _, _ = await condition_request(publisher)
    inputs = deepcopy(base.inputs)
    inputs["data"] = {
        "product": "SPOT",
        "generated_at": cutoff.isoformat(),
        "prices": [
            dict(
                series=s.analysis.series.model_dump(mode="json"),
                snapshot=s.model_dump(mode="json"),
                status="ready",
                trend_systems=trend_systems(s.analysis).model_dump(mode="json"),
            )
            for s in (day, four)
        ],
    }
    observations = await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        include_context=True,
        include_historical=True,
        day_snapshot_id=day.snapshot_id,
    )
    inputs["observations"] = observations.model_dump(mode="json")
    inputs["macroContext"] = (
        await service.view(HistoricalReadJobs(), as_of=cutoff, allow_refresh=False)
    ).model_dump(mode="json")
    request = base.model_copy(update={"inputs": inputs, "output": reading_output(inputs)})
    calls = state["requests"]
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="verification", actor_id="a")
    old = observations.historical_research.macro_context
    assert old.sources[1].error_code and old.sources[1].forecasts
    assert receipt.context_forecast_ids == (old.sources[1].forecasts[0].forecast_id,)
    assert receipt.context_fact_ids == (old.sources[0].facts[0].fact_id,)
    assert {r["attempt_id"] for r in good + [failed]} <= set(receipt.context_attempt_ids)
    assert len(receipt.context_calendar_ids) == 1
    detail = await reader.get(receipt.reading_id, "verification")
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert state["requests"] == calls  # Reconstruction and capture never fetch.
    report = inventory_archive(
        publisher.documents.root.parent / "publication.db", publisher.documents.root
    )
    assert report.status == "ready", report.issues
    async with publisher.database.writer_session() as session:
        await session.execute(delete(EventStore).where(EventStore.event_id == failed["attempt_id"]))
    report = inventory_archive(
        publisher.documents.root.parent / "publication.db", publisher.documents.root
    )
    assert any("context_attempt_ids" in i.root_id for i in report.issues)
