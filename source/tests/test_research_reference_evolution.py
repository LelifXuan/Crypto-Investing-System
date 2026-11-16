"""The explicit v2 reference contract retains v1 meaning on supplement failure."""

import json
import subprocess
from copy import deepcopy

import pytest
from pydantic import ValidationError
from test_research_divergence_evolution import archived_pair
from test_research_publication import publisher as publisher
from test_research_reference import reference_case as reference_case
from test_research_temporal import counts
from test_research_workbench_api import api as api

from app.schemas.research_reference_evolution import ResearchReferenceEvolutionView
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService
from app.services.research_divergence_reader import ResearchDivergenceService
from app.services.research_reading_rules import RULE_ROOT
from app.services.research_reference import ResearchReferenceService
from app.services.research_reference_evolution import ResearchReferenceEvolutionService


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_v2_reads_same_roots_without_jobs_and_documents_the_real_route(api, asset, product):
    client, workbench, app = api
    old, four, day, _ = await archived_pair(workbench.publications, asset=asset, product=product)
    before = await counts(workbench.publications)
    response = await client.get(
        f"/api/v1/research/reference-divergence-evolution/{asset}", params={"product": product}
    )
    assert response.status_code == 200, response.text
    value = ResearchReferenceEvolutionView.model_validate(response.json())
    assert value.reading_version == "research-reading-v24" and value.status == "available"
    assert value.divergence_evolution.current == value.divergences
    assert value.divergence_evolution.four_hour.previous_snapshot_id == old.snapshot_id
    assert [v.snapshot.snapshot_id for v in value.data.prices] == [
        day.snapshot_id,
        four.snapshot_id,
    ]
    assert not workbench.jobs._tasks and await counts(workbench.publications) == before
    endpoint = app.openapi()["paths"]["/api/v1/research/reference-divergence-evolution/{asset}"][
        "get"
    ]
    assert endpoint["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ResearchReferenceEvolutionView"
    )


async def test_cold_v2_is_explicitly_unavailable_and_rejects_unsupported_scope(api):
    client, workbench, _ = api
    before = await counts(workbench.publications)
    url = "/api/v1/research/reference-divergence-evolution/"
    value = (await client.get(url + "BTC?product=SWAP")).json()
    assert value["status"] == "source_unavailable"
    assert value["divergences"] is value["divergence_evolution"] is None
    for suffix in ("BNB?product=SWAP", "BTC?product=FUTURES", "BTC"):
        assert (await client.get(url + suffix)).status_code == 422
    assert not workbench.jobs._tasks and await counts(workbench.publications) == before


@pytest.mark.parametrize("failure", ["exception", "changed_projection"])
async def test_unreadable_or_concurrently_changed_supplement_preserves_the_base(
    reference_case, monkeypatch, failure
):
    _, workbench, _ = reference_case
    base = await ResearchReferenceService(workbench).read(asset="BTC", product="SWAP")
    actual = await ResearchReferenceEvolutionService(workbench).read(asset="BTC", product="SWAP")

    async def read(self, **kwargs):
        if failure == "exception":
            raise OSError("fixture: supplement unavailable")
        # A second archive read can fail after the first one succeeded. Its
        # projection must not replace the valid base or cause a response 500.
        altered = actual.divergence_evolution.current.model_copy(
            update={"daily": None, "daily_status": "unreadable", "as_of": kwargs["as_of"]}
        )
        return actual.divergence_evolution.model_copy(update={"current": altered})

    monkeypatch.setattr(ResearchDivergenceEvolutionService, "read", read)
    value = await ResearchReferenceEvolutionService(workbench).read(asset="BTC", product="SWAP")
    assert value.status == "partial" and value.divergence_evolution is None
    assert value.divergences.four_hour == base.divergences.four_hour
    assert value.divergences.daily == base.divergences.daily
    assert "research_reference_evolution_unreadable" in value.errors


async def test_v2_reuses_full_reader_and_rejects_bad_supplement_without_changing_v1(reference_case):
    _, workbench, _ = reference_case
    value = (
        await ResearchReferenceEvolutionService(workbench).read(asset="BTC", product="SWAP")
    ).model_dump(mode="json")
    raw = deepcopy(value)
    raw["divergence_evolution"]["asset"] = "ETH"
    with pytest.raises(ValidationError):
        ResearchReferenceEvolutionView.model_validate(raw)
    uri = (RULE_ROOT.parent.parent / "ui/researchDivergence.js").as_uri()
    script = """
import {readFileSync} from 'node:fs';import assert from 'node:assert/strict';
const {referenceReading}=await import(process.argv[1]);
const {researchReading}=await import(process.argv[2]);
const v=JSON.parse(readFileSync(0,'utf8'));
for(const timeframe of ['4h','1d']){
 const scope={asset:v.asset,product:v.product,timeframe},evo=v.divergence_evolution;
 const state={...scope,data:v.data,divergences:{current:v.divergences},
 observations:{snapshot_id:v.divergences.four_hour.snapshot_id,as_of:v.data.generated_at,
 weekly_context:v.weekly_context},divergenceEvolution:evo,divergenceEvolutionError:false};
 const output=researchReading(state),row=referenceReading(v,scope);
 const key=timeframe==='4h'?'fourHour':'daily';
 assert.equal(row.eventId,output.divergenceContext[key].eventId);
 assert(row.details.includes(output.divergenceEvolutionContext[key].weeklySummary));
 assert(row.details.includes(output.divergenceEvolutionContext[key].changeSummary));
 const bad=structuredClone(v);
 bad.divergence_evolution.weekly_four_hour.source_input_hash='f'.repeat(64);
 assert.throws(()=>referenceReading(bad,scope));
}
process.stdout.write('same reader');
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, uri, (RULE_ROOT / "reading_v24.js").as_uri()],
        input=json.dumps(value),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    assert result.stdout == "same reader"


async def test_reference_reuses_its_exact_verified_current_once(reference_case, monkeypatch):
    _, workbench, _ = reference_case
    base = await ResearchReferenceService(workbench).read(asset="BTC", product="SWAP")
    at = base.data.generated_at
    expected = await ResearchDivergenceEvolutionService(workbench.publications).read(
        asset="BTC",
        product="SWAP",
        as_of=at,
        four_hour_snapshot_id=base.divergences.four_hour.snapshot_id,
        day_snapshot_id=base.divergences.day_snapshot_id,
    )
    original, calls = ResearchDivergenceService.read, []

    async def counted(self, **kwargs):
        calls.append(kwargs)
        return await original(self, **kwargs)

    monkeypatch.setattr(ResearchDivergenceService, "read", counted)
    value = await ResearchReferenceEvolutionService(workbench, clock=lambda: at).read(
        asset="BTC", product="SWAP"
    )
    assert len(calls) == 1
    assert value.divergence_evolution == expected
    assert value.divergence_evolution.current == value.divergences
