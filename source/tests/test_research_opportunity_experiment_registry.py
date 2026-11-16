"""Versioned account-free registry, legacy facts and unit boundaries."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_research_experiment_api import api as api
from test_research_experiment_registry import register, request
from test_research_experiment_registry import registry as registry
from test_research_opportunity_experiment_metrics import opportunity_registration
from test_research_strategy_sources import publications as publications

from app.db.models.eventing import EventStore
from app.repositories.research_experiments import OPPORTUNITY_EXPERIMENT_EVENT
from app.schemas.research_strategy import strategy_payload_hash
from app.schemas.research_strategy_experiment import ExperimentRecord
from app.services.research_experiment_replays import registered_episode_outcomes
from app.services.research_experiments import ResearchExperimentError
from app.services.research_strategy_experiment_metrics import experiment_metrics


async def test_account_free_v2_retry_append_paging_and_old_v1_bytes_remain(registry):
    service, clock = registry
    old = await register(service, request())
    raw, digest = old.model_dump(mode="json"), strategy_payload_hash(old)
    req = request(protocol=opportunity_registration().protocol)
    first = await register(service, req)
    assert first.version == "research-experiment-registration-v2"
    assert "common_risk_budget_usdt" not in first.protocol.model_dump(mode="json")
    assert await register(service, req, actor="retry") == first
    clock["now"] += timedelta(seconds=1)
    second = await register(
        service, request(protocol=req.protocol, previous=first.registration_id, count=1)
    )
    assert second.attempt_number == 2
    page = await service.history_page(req.protocol.campaign_id, tenant_id="a", limit=1)
    assert page.items == (second,) and page.total_registered_attempts == 2
    earlier = await service.history_page(
        req.protocol.campaign_id,
        tenant_id="a",
        limit=1,
        cursor=page.next_cursor,
        snapshot_id=page.snapshot_registration_id,
        as_of=page.as_of,
    )
    assert earlier.items == (first,) and earlier.next_cursor is None
    recovered = await service.get(old.registration_id, tenant_id="a")
    assert recovered.model_dump(mode="json") == raw and strategy_payload_hash(recovered) == digest
    async with service.database.session_factory() as session:
        event = await session.get(EventStore, first.registration_id)
        assert event.event_type == OPPORTUNITY_EXPERIMENT_EVENT and event.schema_version == 2
    with pytest.raises(ValidationError, match="identity_invalid"):
        ExperimentRecord.model_validate(
            first.model_dump(mode="json") | {"version": "research-experiment-registration-v1"}
        )


async def test_campaign_cannot_mix_dollar_and_normalized_units_or_move_holdout(registry):
    service, _ = registry
    old = await register(service, request())
    new = opportunity_registration(campaign_id=old.protocol.campaign_id).protocol
    with pytest.raises(ResearchExperimentError, match="scope_or_split_changed"):
        await register(service, request(protocol=new, previous=old.registration_id, count=1))
    assert len(await service.history(old.protocol.campaign_id, tenant_id="a")) == 1
    first = await register(service, request(protocol=opportunity_registration().protocol))
    raw = first.protocol.model_dump(mode="json")
    raw["test"]["end"] = (first.protocol.test.end + timedelta(hours=4)).isoformat()
    with pytest.raises(ResearchExperimentError, match="scope_or_split_changed"):
        await register(
            service,
            request(
                protocol=first.protocol.model_validate(raw), previous=first.registration_id, count=1
            ),
        )


async def test_old_risk_adapter_and_kernel_explicitly_refuse_new_protocol(registry):
    service, clock = registry
    first = await register(service, request(protocol=opportunity_registration().protocol))
    with pytest.raises(ValueError, match="episode_inventory_and_normalized_kernel"):
        experiment_metrics(first, [], as_of=clock["now"])
    # The account-free path must be implemented explicitly, never fake a $1
    # account/risk amount to pass the old adapter.
    with pytest.raises(ResearchExperimentError, match="account_free_archive_adapter_required"):
        await registered_episode_outcomes(first, None, None, tenant_id="a", as_of=clock["now"])


async def test_account_free_protocol_openapi_and_rest_reject_account_or_return_claims(api):
    client, _, _, _, app = api
    body = request(protocol=opportunity_registration().protocol).model_dump(mode="json")
    response = await client.post("experiments", json=body)
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["version"] == "research-experiment-registration-v2"
    assert record["protocol"]["allocation_policy"]["cap_percent"] == "2E+1"
    assert (await client.post("experiments", json=body)).json() == record
    assert (await client.get("experiments/" + record["registration_id"])).json() == record
    for change in (
        dict(common_risk_budget_usdt="100"),
        dict(equity="1000"),
        dict(net_return_percent="200"),
    ):
        rejected = body | {"protocol": body["protocol"] | change}
        assert (await client.post("experiments", json=rejected)).status_code == 422
    schemas = app.openapi()["components"]["schemas"]
    new = next(
        value
        for key, value in schemas.items()
        if key.startswith("OpportunityExperimentProtocol") and key.endswith("Input")
    )
    assert "common_risk_budget_usdt" not in new["properties"]
    assert "equity" not in new["properties"]
    assert new["additionalProperties"] is False
    assert len(app.openapi()["paths"]) == 3
