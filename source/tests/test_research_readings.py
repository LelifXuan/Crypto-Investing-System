"""Capture/retrieve frozen reasoning without rewriting facts, outbox or old rules."""

import asyncio
import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_plans import BASE, publish
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_archive_inventory import inventory_archive
from app.services.research_observations import ResearchObservationService
from app.services.research_price import FORMULA_VERSION
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import content_hash, current_rules
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems

ROOT = Path(__file__).resolve().parents[1]


def reading_output(inputs, *, reader="reading_v28.js"):
    uri = (ROOT / "app/static/pages/research" / reader).as_uri()
    script = (
        f"import {{researchReading}} from {json.dumps(uri)};"
        'import{readFileSync}from"node:fs";'
        'const state=JSON.parse(readFileSync(0,"utf8"));'
        "process.stdout.write(JSON.stringify(researchReading(state)));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(inputs),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


async def capture_request(
    publisher, *, product="SPOT", observed=True, asset="BTC", formula=FORMULA_VERSION
):
    # Synthetic, already published UTC histories with no live/network reads.
    day, _ = await publish(publisher, timeframe="1d", asset=asset, formula=formula)
    four, _ = await publish(publisher, asset=asset, formula=formula)
    cutoff = BASE + timedelta(minutes=2)
    views = [
        {
            "series": s.analysis.series.model_dump(mode="json"),
            "status": "ready",
            "snapshot": s.model_dump(mode="json"),
            "trend_systems": trend_systems(s.analysis).model_dump(mode="json"),
        }
        for s in (day, four)
    ]
    state = dict(
        participation=None,
        participationError=False,
        compression=None,
        compressionError=False,
        compressionEpisodes={"fourHour": None, "daily": None},
        compressionEpisodeErrors={"fourHour": False, "daily": False},
        asset=asset,
        product=product,
        timeframe="4h",
        data={"product": product, "generated_at": cutoff.isoformat(), "prices": views},
        chart=None,
        coinglass=None,
        evidence=None,
        observations=None,
        priceReadError=False,
        coinglassError=False,
        evidenceError=False,
        observationsError=False,
        liquidity=None,
        liquidityError=False,
        calendar=None,
        calendarError=False,
        onchain=None,
        onchainError=False,
        macroContext=None,
        macroContextError=False,
        ethStaking=None,
        ethStakingError=False,
        ethWithdrawals=None,
        ethWithdrawalsError=False,
    )
    if observed:
        state["observations"] = (
            await ResearchObservationService(publisher, clock=lambda: cutoff).read(
                asset="BTC", product="SPOT", snapshot_id=four.snapshot_id, as_of=cutoff
            )
        ).model_dump(mode="json")
    return ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=current_rules().rule_digest,
        inputs=state,
        output=reading_output(state),
    )


async def test_capture_retrieve_replay_inputs_exact_immutable_and_no_outbox(publisher, monkeypatch):
    request = await capture_request(publisher)
    now = BASE + timedelta(minutes=3)
    service = ReadingService(publisher, clock=lambda: now)
    first = await service.capture(request, tenant_id="local", actor_id="a")
    assert first.verification == "immutable_inputs_verified_browser_output_captured"
    assert first.execution_authority == "none"
    assert first.as_of == BASE + timedelta(minutes=2) and first.recorded_at == now
    # A retry must still return the old receipt after rules change; no re-freeze.
    monkeypatch.setattr(
        "app.services.research_readings.current_rules",
        lambda: (_ for _ in ()).throw(AssertionError("current rules must not run")),
    )
    assert await service.capture(request, tenant_id="local", actor_id="b") == first
    detail = await service.get(first.reading_id, "local")
    assert detail.artifact.request == request
    assert detail.artifact.rules.rule_digest == request.rule_digest
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert (await service.page(tenant_id="local", asset="BTC", product="SPOT")).items == (first,)
    assert not (await service.page(tenant_id="other", asset="BTC", product="SPOT")).items
    with pytest.raises(ReadingError, match="not_found"):
        await service.get(first.reading_id, "other")
    changed = request.model_copy(update={"output": {**request.output, "title": "changed"}})
    with pytest.raises(ReadingError, match="idempotency_conflict"):
        await service.capture(changed, tenant_id="local", actor_id="a")
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == "research.reading_capture.v1")
            )
            == 1
        )


@pytest.mark.parametrize(
    "change,code",
    [
        ("future_cutoff", "cutoff_not_known"),
        ("wrong_product", "price_scope_invalid"),
        ("price_change", "price_identity_or_clock_invalid"),
        ("trend_change", "trend_projection_invalid"),
        ("unknown_ref", "output_references_not_known"),
        ("rules", "rules_changed"),
        ("observations", "observations_changed"),
        ("extra_input", "input_fields_invalid"),
        ("unknown_reason", "reason_references_not_known"),
    ],
)
async def test_forged_identity_clock_projection_references_rejected(publisher, change, code):
    request = await capture_request(publisher)
    body = request.model_dump(mode="json")
    s = body["inputs"]
    if change == "future_cutoff":
        s["data"]["generated_at"] = (BASE + timedelta(days=1)).isoformat()
    elif change == "wrong_product":
        s["product"] = s["data"]["product"] = "SWAP"
    elif change == "price_change":
        s["data"]["prices"][0]["snapshot"]["analysis"]["close"] = "99"
    elif change == "trend_change":
        s["data"]["prices"][0]["trend_systems"]["price_vs_ema6"] = "above"
    elif change == "unknown_ref":
        body["output"]["inputIds"].append("not-known")
    elif change == "rules":
        body["rule_digest"] = "0" * 64
    elif change == "observations":
        s["observations"]["price"]["after_close"] = "999"
    elif change == "extra_input":
        s["permission"] = "allowed"
    elif change == "unknown_reason":
        body["output"]["reasons"][0]["refs"].append("not-known")
    service = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    with pytest.raises((ReadingError, ValidationError), match=code):
        await service.capture(
            ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="a"
        )


async def test_concurrent_retry_one_receipt_and_archive_inventory_protects_document(publisher):
    request = await capture_request(publisher)
    service = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    a, b = await asyncio.gather(
        *(service.capture(request, tenant_id="local", actor_id="a") for _ in range(2))
    )
    assert a == b
    # Inventory opens only this test's tiny database; no full production copy.
    database = Path(publisher.database._session_factory.kw["bind"].url.database)
    inventory = inventory_archive(database, publisher.documents.root, now=BASE + timedelta(days=40))
    assert inventory.status == "ready", inventory.issues
    obj = next(o for o in inventory.objects if o.sha256 == a.reading_document)
    assert obj.status == "protected" and obj.referenced_by
    path = publisher.documents._path(a.reading_document)
    path.write_bytes(b"corrupt")
    with pytest.raises(ReadingError, match="archive_unavailable"):
        await service.get(a.reading_id, "local")
    blocked = inventory_archive(database, publisher.documents.root)
    assert blocked.status == "blocked" and any(
        i.code == "reading_artifact_invalid" for i in blocked.issues
    )


async def test_cold_missing_and_stale_flags_are_frozen_not_market_confirmation(publisher):
    request = await capture_request(publisher, observed=False)
    state = deepcopy(request.inputs)
    for p in state["data"]["prices"]:
        p.update(status="building", snapshot=None, trend_systems=None)
    output = reading_output(state)
    assert output["availability"] == "missing"
    service = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    cold = await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=output
        ),
        tenant_id="local",
        actor_id="a",
    )
    assert not cold.price_snapshot_ids
    stale = deepcopy(request.inputs)
    stale["priceReadError"] = True
    stale["data"]["prices"][1]["status"] = "stale"
    r = await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(),
            rule_digest=request.rule_digest,
            inputs=stale,
            output=reading_output(stale),
        ),
        tenant_id="local",
        actor_id="a",
    )
    assert r.availability == "last_known"


@pytest.mark.parametrize(
    "bad",
    [1.5, float("nan"), 9007199254740992, {"__proto__": {}}, "x" * 64001],
    ids=["float", "nan", "unsafe-int", "prototype", "long-text"],
)
def test_bounded_exact_capture_json(bad):
    with pytest.raises(ValidationError):
        ReadingCaptureRequest(
            request_id=uuid4(), rule_digest="0" * 64, inputs={"bad": bad}, output={}
        )


def test_archived_rule_digest_and_dependency_graph_are_checked():
    from app.services.research_reading_rules import validate_rules

    rules = current_rules()
    assert len(rules.files) == 33
    bad = rules.model_copy(update={"files": {**rules.files, "model.js": "export const ASSETS=[];"}})
    with pytest.raises(ValueError, match="integrity"):
        validate_rules(bad)
    remote = rules.model_copy(
        update={"files": {**rules.files, "model.js": 'import x from "https://example.org/x.js";'}}
    )
    remote = remote.model_copy(update={"rule_digest": content_hash(remote.files)})
    with pytest.raises(ValueError, match="dependency"):
        validate_rules(remote)


def test_legacy_three_module_graphs_remain_valid_after_situation_upgrade():
    from app.schemas.research_reading import ReadingRules
    from app.services.research_reading_rules import validate_rules

    files = {
        "model.js": "export const value=1;",
        "observations.js": 'import {value} from "./model.js"; export const observed=value;',
        "reasoning.js": 'import {value} from "./model.js";'
        'import {observed} from "./observations.js";'
        'export const REASONING_VERSION = "research-reading-v10";',
    }
    rules = ReadingRules(
        reader_version="research-reading-v10", files=files, rule_digest=content_hash(files)
    )
    assert validate_rules(rules) == rules
    corrupt = rules.model_copy(update={"reader_version": "research-reading-v12"})
    with pytest.raises(ValueError, match="integrity"):
        validate_rules(corrupt)


async def test_later_raw_fact_can_be_captured_but_cannot_enter_earlier_reading(publisher):
    from test_research_evidence import fact

    from app.repositories.research_repository import ResearchRepository

    request = await capture_request(publisher, observed=False)
    cutoff = BASE + timedelta(minutes=2)
    known = cutoff + timedelta(seconds=30)
    source = fact(
        family="leverage",
        metric="aggregate_oi_usd_4h",
        source="coinglass",
        event_time=BASE,
        available_at=known,
        unit="USD",
        values={"close": "123456789.123456789012345678"},
        metadata={"scope": "provider_aggregate", "interval": "4h"},
    )
    async with publisher.database.writer_session() as session:
        record = await ResearchRepository(session).append_fact(source, recorded_at=known)
    inputs = deepcopy(request.inputs)
    inputs["coinglass"] = {
        "asset": "BTC",
        "configured": True,
        "sources": [{"metric": "oi", "status": "ready", "record": record.model_dump(mode="json")}],
    }
    output = reading_output(inputs)
    assert record.fact_id not in output["inputIds"]
    service = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    receipt = await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(),
            rule_digest=request.rule_digest,
            inputs=inputs,
            output=output,
        ),
        tenant_id="local",
        actor_id="a",
    )
    assert receipt.fact_ids == (record.fact_id,)
    output["inputIds"].append(record.fact_id)
    with pytest.raises(ReadingError, match="references_not_known"):
        await service.capture(
            ReadingCaptureRequest(
                request_id=uuid4(),
                rule_digest=request.rule_digest,
                inputs=inputs,
                output=output,
            ),
            tenant_id="local",
            actor_id="a",
        )


async def test_chart_selection_is_verified_and_history_retained(publisher):
    from app.services.research_chart import build_research_chart

    request = await capture_request(publisher, observed=False)
    four = await publisher.snapshot(request.inputs["data"]["prices"][1]["snapshot"]["snapshot_id"])
    history = await publisher.history(four)
    chart = build_research_chart(four, history, 20)
    inputs = deepcopy(request.inputs)
    inputs["chart"] = {
        k: chart.model_dump(mode="json")[k]
        for k in ("snapshot_id", "input_hash", "series", "technical")
    }
    service = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    receipt = await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(),
            rule_digest=request.rule_digest,
            inputs=inputs,
            output=reading_output(inputs),
        ),
        tenant_id="local",
        actor_id="a",
    )
    assert (await service.get(receipt.reading_id, "local")).artifact.request.inputs == inputs
    inputs["chart"]["technical"]["fibonacci"]["note"] = "forged selection"
    with pytest.raises(ReadingError, match="chart_projection_invalid"):
        await service.capture(
            ReadingCaptureRequest(
                request_id=uuid4(),
                rule_digest=request.rule_digest,
                inputs=inputs,
                output=reading_output(inputs),
            ),
            tenant_id="local",
            actor_id="a",
        )
