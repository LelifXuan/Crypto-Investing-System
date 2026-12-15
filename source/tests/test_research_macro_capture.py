"""Versioned macro source reconstruction, separate receipt roots and old graphs."""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from research_ema_rule_archive import archived_rules
from test_research_macro_analysis import NOW, add_actual, add_forecast, add_prices
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_archive_inventory import inventory_archive
from app.services.research_macro_analysis import ResearchMacroAnalysisService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    validate_artifact,
)
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


def macro_rules():
    return archived_rules("research-reading-v21")


def macro_output(state):
    with TemporaryDirectory() as folder:
        for name, source in macro_rules().files.items():
            (Path(folder) / name).write_bytes(source.encode())
        return _macro_output(state, Path(folder) / "reading_v21.js")


def _macro_output(state, entry):
    source = (
        f"import{{researchReading}}from{json.dumps(entry.as_uri())};"
        'import{readFileSync}from"node:fs";'
        'const s=JSON.parse(readFileSync(0,"utf8")),before=JSON.stringify(s);'
        "const result=researchReading(s);if(JSON.stringify(s)!==before)"
        'throw Error("input mutated");process.stdout.write(JSON.stringify(result));'
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", source],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


async def macro_request(publisher, *, include_macro=True):
    for name in ("cpi", "ppi"):
        await add_actual(publisher, name)
        await add_forecast(publisher, name)
    four, _ = await add_prices(publisher)
    day, _ = await add_prices(publisher, timeframe="1d")
    state = dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        chart=None,
        data=dict(
            product="SPOT",
            generated_at=NOW.isoformat(),
            prices=[
                dict(
                    series=s.analysis.series.model_dump(mode="json"),
                    snapshot=s.model_dump(mode="json"),
                    status="ready",
                    trend_systems=trend_systems(s.analysis).model_dump(mode="json"),
                )
                for s in (day, four)
            ],
        ),
        priceReadError=False,
    )
    for name in (
        "coinglass",
        "evidence",
        "observations",
        "liquidity",
        "calendar",
        "onchain",
        "macroContext",
        "ethStaking",
        "ethWithdrawals",
    ):
        state[name] = None
        state[name + "Error"] = False
    state.update(macroReleases=None, macroReleasesError=False)
    if include_macro:
        read = await ResearchMacroAnalysisService(publisher, clock=lambda: NOW).read(
            asset="BTC",
            product="SPOT",
            as_of=NOW,
            four_hour_snapshot_id=four.snapshot_id,
            day_snapshot_id=day.snapshot_id,
        )
        state["macroReleases"] = read.model_dump(mode="json")
    rules = macro_rules()
    return ReadingCaptureRequest(
        request_id=uuid4(), rule_digest=rules.rule_digest, inputs=state, output=macro_output(state)
    )


@pytest.mark.parametrize("include_macro", [True, False])
async def test_capture_v21_reconstructs_and_protects_separate_macro_roots(
    publisher, monkeypatch, include_macro
):
    request = await macro_request(publisher, include_macro=include_macro)
    rules = macro_rules()
    monkeypatch.setattr("app.services.research_readings.current_rules", lambda: rules)
    service = ReadingService(publisher, clock=lambda: NOW + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="a")
    detail = await service.get(receipt.reading_id, "local")
    assert len(detail.artifact.rules.files) == 18 and detail.artifact.request == request
    assert macro_output(detail.artifact.request.inputs) == request.output
    assert receipt.execution_authority == "none"
    assert len(receipt.price_snapshot_ids) == 2
    if include_macro:
        assert len(receipt.macro_fact_ids) == 8 and len(receipt.macro_forecast_ids) == 2
        assert len(receipt.macro_release_import_ids) == 2
        assert set(receipt.macro_price_snapshot_ids) == set(receipt.price_snapshot_ids)
        assert set(receipt.macro_fact_ids).isdisjoint(receipt.fact_ids)
        with pytest.raises(ValueError, match="artifact_identity"):
            validate_artifact(
                detail.artifact, receipt.model_copy(update={"macro_forecast_ids": ()})
            )
    else:
        assert request.output["macroReleases"]["status"] == "unknown" and not receipt.macro_fact_ids
    retry = await service.capture(request, tenant_id="local", actor_id="other")
    assert retry == receipt
    report = inventory_archive(
        Path(publisher.database._session_factory.kw["bind"].url.database),
        publisher.documents.root,
        now=NOW + timedelta(minutes=2),
    )
    assert report.status == "ready" and not report.issues
    assert (await counts(publisher))[1] == 0


@pytest.mark.parametrize(
    "fault", ["actual", "summary", "output", "clock", "price", "flag", "reason", "reason_shape"]
)
async def test_forged_macro_source_projection_or_text_never_appends(publisher, monkeypatch, fault):
    request = await macro_request(publisher)
    state, output = deepcopy(request.inputs), deepcopy(request.output)
    event = state["macroReleases"]["current"]["events"][0]
    if fault == "actual":
        event["actual_head"]["measures"][0]["record"]["fact"]["values"]["actual"] = "42"
    elif fault == "summary":
        output["macroTakeaway"] = "风险已经出清，可以追多"
    elif fault == "output":
        output["macroReleases"]["events"][0]["classification"] = "in_line"
    elif fault == "clock":
        state["macroReleases"]["current"]["as_of"] = (NOW + timedelta(microseconds=1)).isoformat()
    elif fault == "price":
        event["reactions"][0]["snapshot_id"] = event["reactions"][1]["snapshot_id"]
    elif fault == "flag":
        state["macroReleasesError"] = "false"
    elif fault == "reason":
        next(r for r in output["reasons"] if r["id"] == "macro_releases")["text"] = (
            "全部指标确认反转"
        )
    else:
        output["reasons"] = "invalid"
    if fault in {"actual", "clock", "price", "flag"}:
        output = macro_output(state)
    monkeypatch.setattr("app.services.research_readings.current_rules", macro_rules)
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="macro_release_"):
        await ReadingService(publisher, clock=lambda: NOW + timedelta(minutes=1)).capture(
            request.model_copy(update={"inputs": state, "output": output}),
            tenant_id="local",
            actor_id="a",
        )
    assert await counts(publisher) == before
