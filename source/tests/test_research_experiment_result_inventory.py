"""Archive retention follows real references while result episode hashes stay local."""

from pathlib import Path

import pytest
from test_research_experiment_reports import request as report_request
from test_research_experiment_results import opportunity as opportunity
from test_research_experiment_results import paired as paired
from test_research_experiment_results import publications as publications
from test_research_experiment_results import registered_inputs as registered_inputs
from test_research_experiment_results import request as evaluation_request
from test_research_experiment_results import results as results

from app.db.models.eventing import EventStore
from app.schemas.research_strategy import strategy_payload_hash
from app.services.research_archive_inventory import inventory_archive
from app.services.research_experiment_reports import ResearchExperimentReportService


async def inventory(service):
    async with service.database.session_factory() as session:
        database = Path(session.bind.url.database)
    return inventory_archive(database, service.strategies.publications.documents.root)


async def records(results):
    service, manifest, selection, _, _ = results
    result = await service.evaluate(
        evaluation_request(manifest, selection), tenant_id="a", actor_id="researcher"
    )
    report = await ResearchExperimentReportService(service).snapshot(
        report_request(manifest.registration_id), tenant_id="a", actor_id="researcher"
    )
    return service, result, report


async def test_complete_derived_result_and_report_graph_has_no_missing_episode_event(results):
    service, result, report = await records(results)
    audit = await inventory(service)
    assert audit.status == "ready", [(i.root_id, i.code) for i in audit.issues]
    assert audit.event_type_counts["research.experiment_evaluation.v1"] == 1
    assert audit.event_type_counts["research.experiment_report.v1"] == 1
    assert all(o.status == "protected" for o in audit.objects)


@pytest.mark.parametrize(
    "target", ["evaluation_source", "diagnostic_revision", "report_binding", "report_parent"]
)
async def test_missing_result_references_block_archive_review(results, target):
    service, result, report = await records(results)
    async with service.database.writer_session() as session:
        if target in {"evaluation_source", "diagnostic_revision"}:
            row = await session.get(EventStore, result.evaluation_id)
            body = result.model_dump(mode="json")
            if target == "evaluation_source":
                body["request"]["evaluation_snapshot_id"] = "research-price:" + "f" * 64
                body["request_hash"] = strategy_payload_hash(body["request"])
            else:
                body["diagnostics"][0]["revision_id"] = "research-strategy-revision:" + "f" * 64
                body["result_hash"] = strategy_payload_hash(
                    dict(rows=body["rows"], diagnostics=body["diagnostics"])
                )
        else:
            row = await session.get(EventStore, report.report_id)
            body = report.model_dump(mode="json")
            if target == "report_binding":
                body["bindings"][0]["evaluation_id"] = "research-experiment-evaluation:" + "f" * 64
                body["input_manifest_hash"] = strategy_payload_hash(body["bindings"])
                body["report_hash"] = strategy_payload_hash(
                    {
                        key: body[key]
                        for key in ("metrics", "bindings", "registration_id", "protocol_hash")
                    }
                )
            else:
                body["report_number"] = 2
                body["previous_report_id"] = "research-experiment-report:" + "f" * 64
        row.payload = body  # Deliberate corruption is isolated to this fixture.
    audit = await inventory(service)
    assert audit.status == "blocked"
    assert any(i.code == "missing_referenced_event" for i in audit.issues)


@pytest.mark.parametrize("kind", ["evaluation", "report"])
@pytest.mark.parametrize("corruption", ["identity", "storage_version"])
async def test_result_event_identity_and_storage_version_are_required(results, kind, corruption):
    service, result, report = await records(results)
    value = result if kind == "evaluation" else report
    identity = value.evaluation_id if kind == "evaluation" else value.report_id
    async with service.database.writer_session() as session:
        row = await session.get(EventStore, identity)
        if corruption == "identity":
            row.event_id = identity.split(":")[0] + ":" + "f" * 64
        else:
            row.schema_version = 2
    audit = await inventory(service)
    assert any(i.code == "invalid_reference_root" for i in audit.issues)


async def test_episode_hash_exception_cannot_hide_an_unregistered_nested_reference(results):
    service, result, _ = await records(results)
    async with service.database.writer_session() as session:
        row = await session.get(EventStore, result.evaluation_id)
        row.payload = row.payload | {
            "extra": {"episode_id": "research-compression-episode:" + "f" * 64}
        }
    audit = await inventory(service)
    assert any(
        i.code == "missing_referenced_event" and ".extra.episode_id" in i.root_id
        for i in audit.issues
    )
