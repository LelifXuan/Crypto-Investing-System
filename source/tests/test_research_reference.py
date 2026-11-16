"""Reference consumption is readonly, market bound and identical to frozen v23."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_research_divergence import history_case
from test_research_divergence_reader import archived_case
from test_research_dynamic_horizons import dynamic_request
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import CLOSE, counts, publish
from test_research_workbench_api import api as api

from app.schemas.research_reference import ResearchReferenceView
from app.services.research_divergence_reader import ResearchDivergenceService
from app.services.research_reference import ResearchReferenceService

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def reference_case(api):
    _, workbench, _ = api
    for timeframe in ("1d", "4h"):
        await archived_case(
            workbench.publications,
            timeframe=timeframe,
            product="SWAP",
            shift_days=100 if timeframe == "4h" else 0,
        )
    return api


async def test_cold_reference_read_has_no_refresh_jobs_or_writes(api, monkeypatch):
    client, workbench, app = api

    def forbidden(*args, **kwargs):
        pytest.fail("reference GET must not enqueue or fetch")

    monkeypatch.setattr(workbench, "refresh", forbidden)
    monkeypatch.setattr(workbench.publications, "refresh", forbidden)
    before = await counts(workbench.publications)
    result = await client.get("/api/v1/research/reference-divergence/BTC?product=SWAP")
    assert result.status_code == 200
    value = result.json()
    assert value["status"] == "source_unavailable" and value["divergences"] is None
    assert all(p["refresh"] is None and p["snapshot"] is None for p in value["data"]["prices"])
    assert not workbench.jobs._tasks and await counts(workbench.publications) == before
    for suffix in ("BNB?product=SWAP", "BTC?product=FUTURES", "BTC"):
        response = await client.get("/api/v1/research/reference-divergence/" + suffix)
        assert response.status_code == 422
    schema = app.openapi()["paths"]["/api/v1/research/reference-divergence/{asset}"]["get"]
    assert schema["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ResearchReferenceView"
    )


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_reference_reads_published_pair_in_all_supported_markets(api, asset, product):
    client, workbench, _ = api
    four, _ = await archived_case(
        workbench.publications, asset=asset, product=product, shift_days=100
    )
    day, _ = await archived_case(
        workbench.publications, asset=asset, product=product, timeframe="1d"
    )
    before = await counts(workbench.publications)
    response = await client.get(
        f"/api/v1/research/reference-divergence/{asset}", params={"product": product}
    )
    assert response.status_code == 200, response.text
    value = ResearchReferenceView.model_validate(response.json())
    assert value.status == "available"
    assert [p.snapshot.snapshot_id for p in value.data.prices] == [
        day.snapshot_id,
        four.snapshot_id,
    ]
    assert value.divergences.four_hour.events
    assert value.divergences.daily_status == "projected" and value.weekly_context is not None
    assert value.divergences.as_of == value.data.generated_at
    assert not workbench.jobs._tasks and await counts(workbench.publications) == before


async def test_corrupt_daily_archive_retains_valid_four_hour_and_reports_gap(
    reference_case, monkeypatch
):
    client, workbench, _ = reference_case
    original = workbench.publications.history

    async def history(snapshot):
        if snapshot.analysis.series.timeframe == "1d":
            raise OSError("fixture: unreadable daily archive")
        return await original(snapshot)

    monkeypatch.setattr(workbench.publications, "history", history)
    before = await counts(workbench.publications)
    response = await client.get("/api/v1/research/reference-divergence/BTC?product=SWAP")
    assert response.status_code == 200
    value = response.json()
    assert value["status"] == "partial" and value["divergences"]["four_hour"]["events"]
    assert value["divergences"]["daily_status"] == "unreadable"
    assert value["weekly_context"] is None and value["errors"]
    assert await counts(workbench.publications) == before


async def test_primary_corruption_and_missing_head_do_not_publish_empty_success(
    reference_case, monkeypatch
):
    client, workbench, _ = reference_case
    original = workbench.publications.history

    async def history(snapshot):
        if snapshot.analysis.series.timeframe == "4h":
            raise OSError("fixture: unreadable four hour archive")
        return await original(snapshot)

    monkeypatch.setattr(workbench.publications, "history", history)
    response = await client.get("/api/v1/research/reference-divergence/BTC?product=SWAP")
    value = response.json()
    assert value["status"] == "source_unavailable" and value["divergences"] is None
    assert "research_reference_divergence_unreadable" in value["errors"]
    assert all(p["snapshot"] is not None for p in value["data"]["prices"])


async def test_weekly_success_does_not_mask_independent_daily_divergence_failure(
    reference_case, monkeypatch
):
    _, workbench, _ = reference_case
    service = ResearchReferenceService(workbench)
    original = await service.read(asset="BTC", product="SWAP")

    async def failed_daily(self, **kwargs):
        return original.divergences.model_copy(
            update={"as_of": kwargs["as_of"], "daily": None, "daily_status": "unreadable"}
        )

    monkeypatch.setattr(ResearchDivergenceService, "read", failed_daily)
    value = await service.read(asset="BTC", product="SWAP")
    assert value.weekly_context is not None and value.divergences.four_hour.events
    assert value.status == "partial"
    assert "research_reference_daily_unreadable" in value.errors


@pytest.mark.parametrize("price_status", ["ready", "stale", "source_unavailable"])
async def test_same_inputs_use_exact_frozen_v23_meaning_and_reject_cross_scope(
    reference_case, price_status
):
    _, workbench, _ = reference_case
    view = await ResearchReferenceService(workbench).read(asset="BTC", product="SWAP")
    value = view.model_dump(mode="json")
    for price in value["data"]["prices"]:
        price["status"] = price_status
    uri = (ROOT / "app/static/ui/researchDivergence.js").as_uri()
    script = (
        "import {referenceReading,referenceScope,researchScopeFromSearch} "
        f"from {json.dumps(uri)};"
        'import{readFileSync}from"node:fs";'
        'const v=JSON.parse(readFileSync(0,"utf8")),s={asset:"BTC",product:"SWAP",timeframe:"4h"};'
        'const rejects=[{...v,asset:"ETH"},{...v,product:"SPOT"},'
        '{...v,data:{...v.data,generated_at:"invalid"}},'
        "{...v,divergences:{...v.divergences,day_snapshot_id:null}}];"
        "for(const bad of rejects){let caught=false;try{referenceReading(bad,s)}catch{caught=true}"
        'if(!caught)throw Error("accepted mismatched input")} '
        'if(referenceScope({instrumentId:"bnb-usdt-perp",timeframe:"4h"})!==null'
        '||referenceScope({instrumentId:"btc-usdt-perp",timeframe:"1h"})!==null)'
        'throw Error("scope");'
        'if(researchScopeFromSearch("?asset=ETH&product=SWAP&timeframe=1d").asset!=="ETH")'
        'throw Error("link scope");'
        "process.stdout.write(JSON.stringify([referenceReading(v,s),"
        'referenceReading(v,{...s,timeframe:"1d"})]));'
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(value),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    rows = json.loads(result.stdout)
    state = dict(
        asset="BTC",
        product="SWAP",
        timeframe="4h",
        data=value["data"],
        divergences={"current": value["divergences"]},
        observations=dict(
            snapshot_id=value["data"]["prices"][1]["snapshot"]["snapshot_id"],
            as_of=value["data"]["generated_at"],
            weekly_context=value["weekly_context"],
        ),
    )
    expected = reading_output(state)["divergenceContext"]
    assert rows == [expected["fourHour"], expected["daily"]]
    # Frozen v23 rules are reused; no reference-page confidence/permission added.
    assert "DIF底背离" in rows[0]["summary"]
    for path, replacement in [
        ("asset", "ETH"),
        ("product", "SPOT"),
        ("divergences", {**value["divergences"], "day_snapshot_id": None}),
    ]:
        bad = deepcopy(value)
        bad[path] = replacement
        with pytest.raises(ValidationError):
            ResearchReferenceView.model_validate(bad)


@pytest.mark.parametrize("price_status", ["ready", "stale"])
async def test_weekly_direction_cannot_be_revived_past_v23_availability(api, price_status):
    _, workbench, _ = api
    # A complete 90+ week source makes this different from a short-history test:
    # stale prices must not revive its trend merely because a weekly row exists.
    _, at = await dynamic_request(workbench.publications, daily_count=700)
    _, history = history_case()
    duration = history.series.duration_ms
    shift = int(CLOSE.timestamp() * 1000) - history.candles[-1].ts_open - duration
    bars = tuple(b.model_copy(update={"ts_open": b.ts_open + shift}) for b in history.candles)
    await publish(workbench.publications, CLOSE, bars=bars, seen=at)
    value = (
        await ResearchReferenceService(workbench).read(asset="BTC", product="SPOT")
    ).model_dump(mode="json")
    assert value["weekly_context"]["status"] == "ready"
    assert value["weekly_context"]["ema_direction"] == "up"
    for price in value["data"]["prices"]:
        price["status"] = price_status
    state = dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        data=value["data"],
        divergences={"current": value["divergences"]},
        observations=dict(
            snapshot_id=value["data"]["prices"][1]["snapshot"]["snapshot_id"],
            as_of=value["data"]["generated_at"],
            weekly_context=value["weekly_context"],
        ),
    )
    uri = (ROOT / "app/static/ui/researchDivergence.js").as_uri()
    script = (
        f"import {{referenceReading}} from {json.dumps(uri)};"
        'import{readFileSync}from"node:fs";const v=JSON.parse(readFileSync(0,"utf8"));'
        "process.stdout.write(JSON.stringify(referenceReading(v,"
        '{asset:"BTC",product:"SPOT",timeframe:"4h"})));'
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(value),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout) == reading_output(state)["divergenceContext"]["fourHour"]
