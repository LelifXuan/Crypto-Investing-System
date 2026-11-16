"""Derive prospective cells from immutable contracts and real archive replay only.

No caller-provided net results enter this adapter. Late historical archives need
a separate diagnostic adapter; they cannot be relabeled as prospective samples.
"""

from datetime import datetime, timedelta, timezone

from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_opportunity_experiment import OpportunityExperimentOutcome
from app.schemas.research_strategy import (
    ResearchStrategyReplayRequest,
    strategy_payload_hash,
)
from app.services.research_experiments import ResearchExperimentError
from app.services.research_strategies import ResearchStrategyError
from app.services.research_strategy_instrument import read_strategy_instrument
from app.services.research_strategy_sources import project_strategy_sources

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


async def bound_opportunity_contracts(
    registration, revision_ids, strategies, *, tenant_id, as_of, decision_at=None
):
    """Validate the same three frozen arms without evaluating any outcome bars."""
    protocol = registration.protocol
    if (
        protocol.version != "opportunity-experiment-protocol-v1"
        or registration.version != "research-experiment-registration-v2"
    ):
        raise ResearchExperimentError("opportunity_experiment_account_free_registration_required")
    at = strategies.cutoff(as_of)
    if registration.tenant_id != tenant_id or at < registration.recorded_at:
        raise ResearchExperimentError("experiment_registration_not_known_for_tenant", 404)
    if protocol.cohort != "prospective_pit":
        raise ResearchExperimentError("experiment_archive_diagnostic_adapter_required")
    revisions = [
        await strategies.get(identity, tenant_id=tenant_id, as_of=at) for identity in revision_ids
    ]
    arms = {arm.parameters.family: arm for arm in protocol.arms}
    if {r.proposal.terms.parameters.family for r in revisions} != set(arms):
        raise ResearchExperimentError("experiment_three_registered_families_required")
    contracts_known_at = max(revision.recorded_at for revision in revisions)
    decision = strategies.cutoff(decision_at) if decision_at is not None else contracts_known_at
    if not contracts_known_at <= decision <= at:
        raise ResearchExperimentError("experiment_selection_precedes_contracts_or_cutoff")
    original = revisions[0].proposal.terms.sources
    original_instrument = revisions[0].proposal.terms.instrument
    activation = None
    for revision in revisions:
        terms = revision.proposal.terms
        arm = arms[terms.parameters.family]
        if (
            revision.recorded_at < registration.recorded_at
            or revision.revision_number != 1
            or revision.status != "active"
            or terms.sources != original
            or terms.sources.window_days != protocol.formation_window_days
            or terms.sources.series not in protocol.universe
            or terms.direction != protocol.direction
            or terms.parameters != arm.parameters
            or terms.filters != arm.filters
            or terms.costs != protocol.costs
            or terms.instrument != original_instrument
            or terms.version != "research-opportunity-terms-v1"
            or terms.allocation_policy != protocol.allocation_policy
        ):
            raise ResearchExperimentError("experiment_contract_not_bound_to_registered_protocol")
        levels = revision.proposal.levels
        if levels is not None:
            if activation is None:
                activation = levels.activation_open_ms
            if levels.activation_open_ms != activation or (
                EPOCH + timedelta(milliseconds=activation) <= decision
            ):
                raise ResearchExperimentError("experiment_contract_activation_clocks_not_paired")
    duration = original.series.duration_ms
    # Rejected arms still have an entry horizon: they must not be selectively
    # added after outcomes just because no concrete executable levels exist.
    activation = activation or (_epoch_ms(contracts_known_at) // duration + 1) * duration
    return revisions, decision, original, activation


async def registered_opportunity_episode_outcomes(
    registration, selection, strategies, *, tenant_id, as_of, decision_at=None
):
    at = strategies.cutoff(as_of)
    revisions, decision, original, _ = await bound_opportunity_contracts(
        registration,
        selection.revision_ids,
        strategies,
        tenant_id=tenant_id,
        as_of=at,
        decision_at=decision_at,
    )
    protocol = registration.protocol
    episode_id = strategy_payload_hash(
        dict(
            registration_id=registration.registration_id,
            sources=original.model_dump(mode="json"),
        )
    )
    rows, diagnostics = [], []
    for revision in revisions:
        proposal, terms = revision.proposal, revision.proposal.terms
        family = terms.parameters.family
        row = dict(
            episode_id=episode_id,
            arm=family,
            direction=terms.direction,
            parameters_hash=strategy_payload_hash(terms.parameters),
            filters_hash=strategy_payload_hash(terms.filters),
            costs_hash=strategy_payload_hash(terms.costs),
            allocation_policy=protocol.allocation_policy,
            recommended_percent=proposal.allocation.recommended_percent,
            simulation_version="liquid-aggregate-strategy-simulation-v1",
            series=terms.sources.series,
            price_snapshot_id=terms.sources.snapshot_id,
            decision_at=decision,
            inputs_known_at=decision,
            outcome_known_at=at,
            outcome_end_at=None,
            status="unexecutable",
            net_return_percent=None,
        )
        reason = "registered_proposal_not_ready"
        q = proposal.price_qualification
        failed = [name for name, state in q.checks.items() if state == "failed"]
        price_false = (
            q.status == "price_blocked"
            and failed
            and all(
                name in {"primary_alignment", "trigger_alignment"}
                or name.startswith("compression_")
                for name in failed
            )
            and not any(state == "unavailable" for state in q.checks.values())
        )
        if proposal.allocation.status == "unavailable":
            row["status"], reason = ("source_unavailable", "original_allocation_source_unavailable")
        elif price_false:
            rebuilt = await project_strategy_sources(
                strategies.publications,
                terms.sources,
                terms.filters,
                terms.parameters,
                direction=terms.direction,
                now=revision.recorded_at,
            )
            catalog = await read_strategy_instrument(
                strategies.publications,
                terms.instrument,
                now=revision.recorded_at,
            )
            if rebuilt != q or catalog != proposal.instrument_projection:
                row["status"], reason = (
                    "source_unavailable",
                    "original_qualification_not_reproducible",
                )
            else:
                row.update(
                    status="no_trade",
                    net_return_percent="0",
                    outcome_end_at=decision,
                    no_trade_reason="qualification_false",
                )
                reason = "registered_price_qualification_false"
        elif q.status == "unavailable" or proposal.instrument_projection.status != "available":
            row["status"], reason = (
                "source_unavailable",
                "original_source_qualification_unavailable",
            )
        elif proposal.status != "ready_for_opportunity_decision":
            reason = "registered_opportunity_not_ready"
        else:
            try:
                result = await strategies.replay(
                    revision.revision_id,
                    ResearchStrategyReplayRequest(
                        evaluation_snapshot_id=selection.evaluation_snapshot_id,
                        as_of=at,
                    ),
                    tenant_id=tenant_id,
                )
            except ResearchStrategyError as exc:
                row["status"], reason = "source_unavailable", str(exc)
            else:
                sim = result.simulation
                reason = sim.reason or sim.state
                if result.entry_end_at is not None:
                    reason = "contract_changed_outside_registered_experiment_rules"
                elif sim.version != "liquid-aggregate-strategy-simulation-v1":
                    reason = "registered_opportunity_simulation_version_mismatch"
                elif sim.net_pnl_scenario is not None:
                    end = EPOCH + timedelta(
                        milliseconds=proposal.levels.activation_open_ms
                        + sim.evaluated_bars * terms.sources.series.duration_ms
                    )
                    row.update(outcome_end_at=end)
                    if sim.attempts:
                        if sim.net_return_percent is None:
                            raise ResearchExperimentError(
                                "opportunity_experiment_normalized_return_missing"
                            )
                        row["net_return_percent"] = sim.net_return_percent
                        row["status"] = "completed"
                    else:
                        if sim.net_pnl_scenario != 0 or sim.entry_notional_total != 0:
                            raise ResearchExperimentError(
                                "opportunity_experiment_nontrade_nonzero_result"
                            )
                        row.update(
                            status="no_trade",
                            net_return_percent="0",
                            no_trade_reason="entry_expired"
                            if sim.state == "expired"
                            else "entry_cancelled",
                        )
                else:
                    row["status"] = (
                        "ambiguous"
                        if sim.state == "ambiguous"
                        else "coverage_gap"
                        if sim.state == "insufficient_coverage"
                        else "unexecutable"
                        if sim.state == "blocked"
                        else "open"
                        if sim.remaining_quantity
                        else "waiting"
                    )
        rows.append(OpportunityExperimentOutcome.model_validate(row))
        diagnostics.append(dict(arm=family, revision_id=revision.revision_id, reason=reason))
    return tuple(rows), tuple(diagnostics)
