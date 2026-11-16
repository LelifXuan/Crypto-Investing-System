"""Report snapshot from every registered opportunity and stored latest result.

No caller-selected rows, no source replay, no external fetch, no account. A report
is an explicit append, so it is reproducible even after same-clock later facts.
"""

from app.repositories.research_experiment_opportunities import (
    ResearchExperimentOpportunityRepository,
)
from app.repositories.research_experiment_reports import ResearchExperimentReportRepository
from app.repositories.research_experiment_results import ResearchExperimentResultRepository
from app.repositories.research_experiments import ResearchExperimentRepository
from app.schemas.research_experiment_report import (
    ExperimentReportBinding,
    ExperimentReportPage,
    ExperimentReportRecord,
    RegisteredOpportunityMetrics,
)
from app.schemas.research_opportunity_experiment import OpportunityExperimentRegistration
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.research_experiments import ResearchExperimentError
from app.services.research_opportunity_experiment_metrics import opportunity_experiment_metrics


class ResearchExperimentReportService:
    def __init__(self, results):
        self.results, self.database, self.strategies = results, results.database, results.strategies

    @staticmethod
    def _retry(old, digest, at):
        if old.request_hash != digest:
            raise ResearchExperimentError("experiment_report_idempotency_conflict", 409)
        if at < old.recorded_at:
            raise ResearchExperimentError("experiment_report_clock_regression", 409)
        return old

    async def snapshot(self, request, *, tenant_id, actor_id):
        identity = "research-experiment-report:" + strategy_identity(tenant_id, request.request_id)
        digest = strategy_payload_hash(request)
        async with self.database.session_factory() as session:
            old = await ResearchExperimentReportRepository(session, tenant_id).record(identity)
        if old is not None:
            return self._retry(old, digest, self.strategies.cutoff())
        # These bounded local reads plus pure summaries are one writer snapshot;
        # no awaited network/history reconstruction occurs inside the gate.
        async with self.database.writer_session() as session:
            repo = ResearchExperimentReportRepository(session, tenant_id)
            at = self.strategies.cutoff()
            old = await repo.record(identity)
            if old is not None:
                return self._retry(old, digest, at)
            experiments = ResearchExperimentRepository(session, tenant_id)
            registration = await experiments.record(request.registration_id, as_of=at)
            if registration is None:
                raise ResearchExperimentError("experiment_not_found", 404)
            if (
                registration.protocol.version != "opportunity-experiment-protocol-v1"
                or registration.protocol.cohort != "prospective_pit"
            ):
                raise ResearchExperimentError(
                    "experiment_report_requires_prospective_account_free_inventory"
                )
            inventory = ResearchExperimentOpportunityRepository(session, tenant_id)
            values = await inventory.history(registration.registration_id, as_of=at, limit=5001)
            total = await inventory.count(registration.registration_id, as_of=at)
            if total > 5000:
                raise ResearchExperimentError("experiment_report_inventory_limit_exceeded", 409)
            if total != len(values):
                raise ResearchExperimentError("experiment_report_inventory_incomplete", 409)
            values = tuple(reversed(values))
            for index, value in enumerate(values):
                if (
                    value.opportunity_number != index + 1
                    or value.previous_opportunity_id
                    != (values[index - 1].opportunity_id if index else None)
                    or value.protocol_hash != registration.protocol_hash
                ):
                    raise ResearchExperimentError("experiment_report_inventory_chain_invalid", 409)
            results = await ResearchExperimentResultRepository(
                session, tenant_id
            ).latest_for_registration(registration.registration_id, as_of=at)
            by_opportunity = {value.opportunity_id: value for value in results}
            if not set(by_opportunity) <= {value.opportunity_id for value in values}:
                raise ResearchExperimentError(
                    "experiment_report_result_outside_registered_inventory", 409
                )
            rows, bindings = [], []
            for opportunity in values:
                result = by_opportunity.get(opportunity.opportunity_id)
                if result:
                    if (
                        result.protocol_hash != registration.protocol_hash
                        or result.source_key != opportunity.source_key
                        or any(
                            (
                                row.episode_id,
                                row.series,
                                row.price_snapshot_id,
                                row.decision_at,
                                row.inputs_known_at,
                            )
                            != (
                                opportunity.episode.episode_id,
                                opportunity.episode.series,
                                opportunity.episode.price_snapshot_id,
                                opportunity.recorded_at,
                                opportunity.recorded_at,
                            )
                            for row in result.rows
                        )
                    ):
                        raise ResearchExperimentError(
                            "experiment_report_result_binding_invalid", 409
                        )
                    rows.extend(result.rows)
                bindings.append(
                    ExperimentReportBinding(
                        opportunity_id=opportunity.opportunity_id,
                        opportunity_number=opportunity.opportunity_number,
                        evaluation_id=result.evaluation_id if result else None,
                    )
                )
            raw = opportunity_experiment_metrics(
                OpportunityExperimentRegistration(
                    recorded_at=registration.recorded_at, protocol=registration.protocol
                ),
                [value.episode for value in values],
                rows,
                as_of=at,
            )
            raw.update(
                version="registered-opportunity-descriptive-metrics-v1",
                cohort_inventory="immutable_registered_opportunities",
                parameter_search_audit="local_registry_plus_declared_external_unverified",
            )
            metrics = RegisteredOpportunityMetrics.model_validate(raw)
            manifest = [b.model_dump(mode="json") for b in bindings]
            previous = await repo.head(registration.registration_id)
            count = await repo.count(registration.registration_id)
            if count != (previous.report_number if previous else 0):
                raise ResearchExperimentError("experiment_report_history_incomplete", 409)
            if previous and at < previous.recorded_at:
                raise ResearchExperimentError("experiment_report_clock_regression", 409)
            record = ExperimentReportRecord(
                report_id=identity,
                previous_report_id=previous.report_id if previous else None,
                report_number=count + 1,
                registration_id=registration.registration_id,
                protocol_hash=registration.protocol_hash,
                request_hash=digest,
                input_manifest_hash=strategy_payload_hash(manifest),
                report_hash=strategy_payload_hash(
                    dict(
                        metrics=metrics.model_dump(mode="json"),
                        bindings=manifest,
                        registration_id=registration.registration_id,
                        protocol_hash=registration.protocol_hash,
                    )
                ),
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=at,
                request=request,
                inventory_snapshot_opportunity_id=values[-1].opportunity_id if values else None,
                total_registered_opportunities=total,
                evaluated_opportunities=len(by_opportunity),
                bindings=bindings,
                local_attempts_known=await experiments.count(
                    registration.protocol.campaign_id, as_of=at
                ),
                parameter_attempt_number=registration.attempt_number,
                declared_previous_attempts=registration.protocol.declared_previous_attempts,
                metrics=metrics,
            )
            await repo.append(record)
        return record

    async def get(self, identity, *, tenant_id, as_of=None):
        at = self.strategies.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await ResearchExperimentReportRepository(session, tenant_id).record(
                identity, as_of=at
            )
        if value is None:
            raise ResearchExperimentError("experiment_report_not_found", 404)
        return value

    async def history_page(
        self, registration_id, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None
    ):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_report_limit_invalid")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise ResearchExperimentError("experiment_report_cursor_requires_cutoff_and_snapshot")
        at = self.strategies.cutoff(as_of)
        await self.results.opportunities.experiments.get(
            registration_id, tenant_id=tenant_id, as_of=at
        )
        async with self.database.session_factory() as session:
            repo = ResearchExperimentReportRepository(session, tenant_id)
            if snapshot_id is not None:
                anchor = await repo.record(snapshot_id, as_of=at)
                if anchor is None or anchor.registration_id != registration_id:
                    raise ResearchExperimentError("experiment_report_snapshot_invalid")
            else:
                heads = await repo.history(registration_id, as_of=at, limit=1)
                anchor = heads[0] if heads else None
            maximum = anchor.report_number if anchor else 0
            position = await repo.record(cursor, as_of=at) if cursor else None
            if cursor and (
                position is None
                or position.registration_id != registration_id
                or position.report_number > maximum
            ):
                raise ResearchExperimentError("experiment_report_cursor_invalid")
            values = await repo.history(
                registration_id,
                as_of=at,
                limit=limit + 1,
                maximum_number=maximum,
                before_number=position.report_number if position else None,
            )
            total = await repo.count(registration_id, as_of=at, maximum_number=maximum)
        items = values[:limit]
        return ExperimentReportPage(
            items=items,
            as_of=at,
            total_reports=total,
            snapshot_report_id=anchor.report_id if anchor else None,
            next_cursor=items[-1].report_id if len(values) > limit else None,
        )
