"""Liquidity adds explainable context without changing trend or permission."""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from test_research_liquidity import BASE
from test_research_liquidity import liquidity as liquidity
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output

from app.schemas.research_liquidity import LiquidityMarket
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.refresh_jobs import RefreshJobService
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


async def input_with_liquidity(publisher, liquidity):
    service, client = liquidity
    request = await capture_request(publisher, observed=False)
    client.now = BASE + timedelta(minutes=1)
    await service.sync(LiquidityMarket(asset="BTC"))
    client.now = BASE + timedelta(minutes=2)
    view = await service.view(
        LiquidityMarket(asset="BTC"), RefreshJobService(), allow_refresh=False
    )
    state = deepcopy(request.inputs)
    state["liquidity"] = view.model_dump(mode="json")
    return state, request


async def test_liquidity_context_preserves_price_direction_and_scopes_frozen_references(
    publisher, liquidity
):
    state, request = await input_with_liquidity(publisher, liquidity)
    original = reading_output(request.inputs)
    current = reading_output(state)
    assert current["version"] == "research-reading-v28"
    assert current["regime"] == original["regime"] and current["scenarios"] == original["scenarios"]
    assert "尚无可比的已确认" in current["liquidityTakeaway"]
    ids = {source["record"]["fact_id"] for source in state["liquidity"]["sources"]}
    assert ids <= set(current["inputIds"])
    reasons = {row["id"]: row for row in current["reasons"]}
    assert "不能判断挂单是否反复出现" in reasons["liquidity_samples"]["text"]
    assert "完整 4H" in reasons["liquidity_trades"]["text"]
    captured = ReadingCaptureRequest.model_validate(
        {**request.model_dump(mode="json"), "inputs": state, "output": current}
    )
    reader = ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3))
    receipt = await reader.capture(captured, tenant_id="local", actor_id="analyst")
    assert ids <= set(receipt.fact_ids)
    assert (await reader.get(receipt.reading_id, "local")).artifact.request.inputs == state


@pytest.mark.parametrize("defect", ["product", "future", "error", "stale"])
async def test_wrong_scope_or_old_liquidity_never_becomes_current_confirmation(
    publisher, liquidity, defect
):
    state, _ = await input_with_liquidity(publisher, liquidity)
    if defect == "product":
        state["liquidity"]["product"] = "SWAP"
    if defect == "future":
        state["liquidity"]["as_of"] = (BASE + timedelta(minutes=4)).isoformat()
    if defect == "error":
        state["liquidityError"] = True
    if defect == "stale":
        for source in state["liquidity"]["sources"]:
            source["status"] = "stale"
    result = reading_output(state)
    if defect in {"product", "future"}:
        assert result["liquidityTakeaway"] == ""
        assert not [row for row in result["reasons"] if row["id"].startswith("liquidity_")]
    else:
        assert "保留上次" in result["liquidityTakeaway"]


async def test_capture_rejects_modified_derived_visibility_and_unknown_future_clock(
    publisher, liquidity
):
    state, request = await input_with_liquidity(publisher, liquidity)
    state["liquidity"]["persistence"]["levels"][0]["visible_samples"] = 0
    body = {
        **request.model_dump(mode="json"),
        "request_id": str(uuid4()),
        "inputs": state,
        "output": reading_output(state),
    }
    with pytest.raises(ReadingError, match="liquidity_projection_changed"):
        await ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3)).capture(
            ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="analyst"
        )


async def test_raw_originals_and_sample_references_are_protected(publisher, liquidity, tmp_path):
    from app.services.research_archive_inventory import inventory_archive

    state, request = await input_with_liquidity(publisher, liquidity)
    body = {**request.model_dump(mode="json"), "inputs": state, "output": reading_output(state)}
    await ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3)).capture(
        ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="analyst"
    )
    inventory = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert inventory.status == "ready" and not inventory.issues
    inputs = {
        record["fact"]["metadata"]["input_document"]
        for record in state["liquidity"]["persistence"]["observations"]
    }
    assert inputs <= {obj.sha256 for obj in inventory.objects if obj.referenced_by}
