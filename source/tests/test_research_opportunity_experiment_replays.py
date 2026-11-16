"""Trusted adapter replays synthetic raw archives; never accepts claimed net inputs."""

from datetime import timedelta
from uuid import uuid4

import pytest
from test_research_opportunity import opportunity_terms
from test_research_opportunity_experiment_metrics import opportunity_registration
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategies import write
from test_research_strategy_revision_replay import evaluation
from test_research_strategy_sources import publications as publications

from app.schemas.research_opportunity import ResearchOpportunityTerms
from app.schemas.research_strategy import ResearchStrategyClose
from app.schemas.research_strategy_experiment import (
    ExperimentEpisodeSelection,
    ExperimentWrite,
)
from app.services.research_experiments import (
    ResearchExperimentError,
    ResearchExperimentService,
)
from app.services.research_opportunity_experiment_replays import (
    registered_opportunity_episode_outcomes,
)


@pytest.fixture
async def paired(registered_inputs):
    strategies, original, time = registered_inputs
    start = time["now"] - timedelta(minutes=1)
    protocol = opportunity_registration("prospective_pit").protocol.model_dump(mode="json")
    protocol.update(
        development=dict(start=start - timedelta(days=120), end=start - timedelta(days=60)),
        validation=dict(start=start - timedelta(days=60), end=start),
        test=dict(start=start, end=start + timedelta(days=30)),
    )
    experiments = ResearchExperimentService(
        strategies.database, clock=lambda: time["now"] - timedelta(minutes=2)
    )
    record = await experiments.register(
        ExperimentWrite(request_id=uuid4(), reason="Prospective three-arm test", protocol=protocol),
        tenant_id="a",
        actor_id="researcher",
    )
    revisions = []
    for arm in record.protocol.arms:
        payload = opportunity_terms(original).model_dump(mode="json")
        payload.update(
            parameters=arm.parameters.model_dump(mode="json"),
            filters=arm.filters.model_dump(mode="json"),
            costs=record.protocol.costs.model_dump(mode="json"),
        )
        value = await strategies.write(
            write(ResearchOpportunityTerms.model_validate(payload)),
            tenant_id="a",
            actor_id="researcher",
        )
        revisions.append(value)
    snapshot = await evaluation(strategies, revisions[0])
    time["now"] = snapshot.published_at
    selection = ExperimentEpisodeSelection(
        revision_ids=tuple(r.revision_id for r in revisions),
        evaluation_snapshot_id=snapshot.snapshot_id,
    )
    return record, selection, strategies, time, revisions


async def test_three_bound_contracts_derive_net_from_real_archive_simulation(paired):
    record, selection, service, time, revisions = paired
    rows, diagnostics = await registered_opportunity_episode_outcomes(
        record, selection, service, tenant_id="a", as_of=time["now"]
    )
    assert len(rows) == 3 and len({r.episode_id for r in rows}) == 1
    baseline = next(r for r in rows if r.arm == "price_breakout")
    assert baseline.status == "completed" and baseline.net_return_percent > 0
    assert baseline.simulation_version == "liquid-aggregate-strategy-simulation-v1"
    assert baseline.recommended_percent == 10
    assert "common_risk_budget_usdt" not in baseline.model_dump(mode="json")
    assert baseline.inputs_known_at <= baseline.decision_at <= baseline.outcome_end_at
    assert baseline.outcome_end_at <= baseline.outcome_known_at
    assert {value["revision_id"] for value in diagnostics} == {r.revision_id for r in revisions}


async def test_revised_evaluation_prefix_does_not_become_zero_or_a_winning_trade(
    paired,
):
    record, _, service, time, revisions = paired
    bad = await evaluation(service, revisions[0], revised_prefix=True)
    time["now"] = bad.published_at
    selection = ExperimentEpisodeSelection(
        revision_ids=tuple(r.revision_id for r in revisions),
        evaluation_snapshot_id=bad.snapshot_id,
    )
    rows, _ = await registered_opportunity_episode_outcomes(
        record, selection, service, tenant_id="a", as_of=time["now"]
    )
    baseline = next(r for r in rows if r.arm == "price_breakout")
    assert baseline.status == "source_unavailable" and baseline.net_return_percent is None


async def test_manual_close_during_experiment_remains_an_unknown_outside_contract_change(
    paired,
):
    record, selection, service, time, revisions = paired
    first = revisions[0]
    await service.write(
        ResearchStrategyClose(
            request_id=uuid4(),
            expected_revision_id=first.revision_id,
            reason="Management close outside experimental rules",
        ),
        tenant_id="a",
        actor_id="researcher",
        strategy_id=first.strategy_id,
    )
    rows, diagnostics = await registered_opportunity_episode_outcomes(
        record, selection, service, tenant_id="a", as_of=time["now"]
    )
    baseline = next(r for r in rows if r.arm == "price_breakout")
    assert baseline.status == "unexecutable" and baseline.net_return_percent is None
    assert diagnostics[0]["reason"] == "contract_changed_outside_registered_experiment_rules"


async def test_diagnostic_or_other_tenant_cannot_be_promoted_to_prospective_cells(
    paired,
):
    record, selection, service, time, _ = paired
    with pytest.raises(ResearchExperimentError, match="not_known_for_tenant"):
        await registered_opportunity_episode_outcomes(
            record, selection, service, tenant_id="b", as_of=time["now"]
        )
    # This bypass-copy exists only to probe the adapter's additional mode gate.
    diagnostic = record.model_copy(
        update={
            "protocol": record.protocol.model_copy(update={"cohort": "archive_prefix_diagnostic"})
        }
    )
    with pytest.raises(ResearchExperimentError, match="diagnostic_adapter_required"):
        await registered_opportunity_episode_outcomes(
            diagnostic, selection, service, tenant_id="a", as_of=time["now"]
        )


async def test_protocol_cost_or_formation_window_mismatch_is_rejected(paired):
    record, selection, service, time, _ = paired
    mismatched = record.model_copy(
        update={"protocol": record.protocol.model_copy(update={"formation_window_days": 7})}
    )
    with pytest.raises(ResearchExperimentError, match="not_bound_to_registered_protocol"):
        await registered_opportunity_episode_outcomes(
            mismatched, selection, service, tenant_id="a", as_of=time["now"]
        )
