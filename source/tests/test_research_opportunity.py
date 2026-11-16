"""Account-free allocation, independent price evidence and immutable old records."""

from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from test_research_strategies import count, write
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategy_revision_replay import evaluation
from test_research_strategy_sources import publications as publications

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_strategies import make_strategy_router
from app.schemas.research_opportunity import (
    OpportunityAllocation,
    OpportunityAllocationPolicy,
    ResearchOpportunityTerms,
)
from app.schemas.research_strategy import ResearchStrategyRevision
from app.services.research_opportunity import finalize_opportunity


def opportunity_terms(legacy, *, family="price_breakout", cap="20", **changes):
    body = legacy.model_dump(mode="json")
    body.pop("risk_budget")
    body["parameters"].update(
        version="liquid-strategy-parameters-v1",
        family=family,
        confirmation_closes=2 if family == "compression_breakout" else 1,
    )
    body["parameters"].pop("entry_model")
    body["parameters"].pop("small_partial_policy")
    body["filters"].update(
        range_midrank_max="1", true_range_midrank_max="1", quote_volume_equal_window_ratio_min="0"
    )
    body.update(
        version="research-opportunity-terms-v1",
        allocation_policy=dict(cap_percent=cap),
        costs=dict(round_trip_rate="0.01"),
    )
    return ResearchOpportunityTerms.model_validate(body | changes)


@pytest.mark.parametrize(
    "family,expected",
    [
        ("left_trial", "5"),
        ("price_breakout", "10"),
        ("compression_breakout", "20"),
    ],
)
async def test_allocation_tiers_need_no_balance_exposure_or_margin_inputs(
    registered_inputs, family, expected
):
    service, legacy, _ = registered_inputs
    terms = opportunity_terms(legacy, family=family)
    proposal = await service.preview(terms)
    assert proposal.status == "ready_for_opportunity_decision", proposal.blockers
    assert proposal.allocation.recommended_percent == int(expected)
    assert proposal.allocation.account_data == "not_read"
    assert proposal.allocation.activation == "only_after_registered_entry_conditions"
    assert proposal.allocation.policy.calibration == "rule_based_not_backtest_optimized"
    wire = proposal.model_dump(mode="json")
    assert "risk_budget" not in wire["terms"] and "sizing" not in wire
    assert "equity" not in str(wire) and "remaining_portfolio_risk" not in str(wire)
    assert await count(service) == 0


async def test_lower_cap_is_exact_and_balance_payloads_are_not_accepted(registered_inputs):
    service, legacy, _ = registered_inputs
    terms = opportunity_terms(legacy, cap="19.12345678901234567890123456789")
    proposal = await service.preview(terms)
    assert str(proposal.allocation.recommended_percent) == "9.561728394506172839450617283945"
    with pytest.raises(ValidationError):
        opportunity_terms(legacy, risk_budget=legacy.risk_budget.model_dump(mode="json"))
    for cap in (20.0, "20.01", "-1"):
        with pytest.raises(ValidationError):
            OpportunityAllocationPolicy(cap_percent=cap)
    with pytest.raises(ValidationError, match="percentage_invalid"):
        OpportunityAllocation(
            status="conditional",
            recommended_percent="20",
            family="left_trial",
            policy=OpportunityAllocationPolicy(cap_percent="20"),
        )


async def test_real_filter_failure_is_zero_but_source_outage_is_unknown(registered_inputs):
    service, legacy, time = registered_inputs
    terms = opportunity_terms(legacy)
    source = await service.preview(terms)
    # Same real prices, opposite direction: this is a known filter rejection.
    opposite = await service.preview(opportunity_terms(legacy, direction="short"))
    assert opposite.status == "blocked" and opposite.allocation.recommended_percent == 0
    assert "spot_short_instrument_not_supported" in opposite.blockers
    missing = source.price_qualification.model_dump(mode="json")
    missing.update(
        status="unavailable",
        blockers=["price_archive_unreadable_or_analysis_mismatch"],
        checks={"archive_reconstruction": "unavailable"},
    )
    q = type(source.price_qualification).model_validate(missing)
    unavailable = finalize_opportunity(
        terms, q, source.instrument_projection, None, list(q.blockers), time["now"]
    )
    assert unavailable.system_availability == "unavailable"
    assert unavailable.allocation.recommended_percent is None
    stale = finalize_opportunity(
        terms,
        source.price_qualification,
        source.instrument_projection,
        source.levels,
        ["trigger_price_stale"],
        time["now"] + timedelta(days=1),
    )
    assert stale.system_availability == "stale" and stale.allocation.recommended_percent is None


async def test_legacy_record_and_new_revision_roundtrip_keep_distinct_models(registered_inputs):
    service, legacy, _ = registered_inputs
    old = await service.write(write(legacy), tenant_id="a", actor_id="researcher")
    frozen = old.model_dump(mode="json")
    new = await service.write(
        write(opportunity_terms(legacy), expected=old.revision_id),
        tenant_id="a",
        actor_id="researcher",
        strategy_id=old.strategy_id,
    )
    assert new.proposal.allocation.recommended_percent == 10
    assert (await service.get(old.revision_id, tenant_id="a")).model_dump(mode="json") == frozen
    assert ResearchStrategyRevision.model_validate_json(new.model_dump_json()) == new
    assert ResearchStrategyRevision.model_validate(frozen).model_dump(mode="json") == frozen


async def test_normalized_replay_is_independent_of_account_amount(registered_inputs):
    service, legacy, time = registered_inputs
    record = await service.write(write(opportunity_terms(legacy)), tenant_id="a", actor_id="r")
    snapshot = await evaluation(service, record)
    time["now"] = snapshot.published_at
    from app.schemas.research_strategy import ResearchStrategyReplayRequest

    replay = await service.replay(
        record.revision_id,
        ResearchStrategyReplayRequest(
            evaluation_snapshot_id=snapshot.snapshot_id, as_of=time["now"]
        ),
        tenant_id="a",
    )
    sim = replay.simulation
    assert sim.version == "liquid-aggregate-strategy-simulation-v1"
    assert sim.state == "completed" and sim.net_return_percent > 0
    assert sim.quantity_basis == "one_native_unit_return_normalization_not_order"
    assert sim.actual_pnl_evaluation == "not_evaluated"
    assert type(replay).model_validate_json(replay.model_dump_json()) == replay
    assert await count(service) == 1


async def test_opportunity_api_openapi_accepts_no_account_and_preserves_legacy(registered_inputs):
    service, legacy, _ = registered_inputs

    class Workbench:
        publications = service.publications

    workbench = Workbench()
    app = FastAPI()
    app.include_router(
        make_strategy_router(lambda: workbench, service_factory=lambda _: service),
        prefix="/api/v1/research",
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="r", tenant_id="a", username="research", roles=["analyst"], is_active=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        prefix = "/api/v1/research"
        terms = opportunity_terms(legacy)
        preview = await client.post(
            prefix + "/strategy-proposals", json=terms.model_dump(mode="json")
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["allocation"]["recommended_percent"] == "10"
        assert "sizing" not in preview.json() and "risk_budget" not in preview.json()["terms"]
        saved = await client.post(prefix + "/strategies", json=write(terms).model_dump(mode="json"))
        assert saved.status_code == 201, saved.text
        record = saved.json()
        read = await client.get(prefix + "/strategy-revisions/" + record["revision_id"])
        assert read.json() == record
        old = await client.post(prefix + "/strategy-proposals", json=legacy.model_dump(mode="json"))
        assert old.status_code == 200 and "sizing" in old.json() and "allocation" not in old.json()
        assert (await client.get("/openapi.json")).status_code == 200
