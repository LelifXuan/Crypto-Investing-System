"""Real journal, archive and job boundaries; no process-global mock publication."""

import asyncio
import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_research_diagnostic_engine import protocol
from test_research_diagnostic_registry import request as registration_request
from test_research_strategy_sources import END, READ, publish
from test_research_strategy_sources import publications as source_publications

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_diagnostic_execution import (
    ATTEMPT_EVENT,
    BATCH_EVENT,
    REPORT_EVENT,
    TERMINAL_EVENT,
    DiagnosticExecutionRepository,
)
from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic_execution import (
    DiagnosticExecutionAttempt,
    DiagnosticExecutionWrite,
)
from app.schemas.research_diagnostic_registry import DiagnosticRegistrationWrite
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.refresh_jobs import RefreshJobService
from app.services.research_diagnostic_execution import DiagnosticExecutionService
from app.services.research_diagnostic_registry import (
    DiagnosticRegistryError,
    DiagnosticRegistryService,
)
from app.services.research_diagnostic_result_reader import DiagnosticResultReader
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT


@pytest.fixture
async def context(tmp_path):
    async for pub in source_publications.__wrapped__(tmp_path):
        clock = [READ]
        registry = DiagnosticRegistryService(pub, clock=lambda current=clock: current[0])
        jobs = RefreshJobService(state_path=tmp_path / "jobs.sqlite3")
        service = DiagnosticExecutionService(registry, jobs)
        try:
            yield pub, registry, service, DiagnosticResultReader(registry), clock
        finally:
            await jobs.shutdown()


async def register(pub, registry):
    return await registry.register(
        await registration_request(pub), tenant_id="local", actor_id="analyst"
    )


def request(registration, **changes):
    return DiagnosticExecutionWrite.model_validate(
        dict(request_id=uuid4(), registration_id=registration.registration_id) | changes
    )


async def start(service, value):
    return await service.start(value, tenant_id="local", actor_id="analyst")


async def finish(service, value):
    initial = await start(service, value)
    job = await service.jobs.wait(initial.attempt.job_id, timeout_seconds=30)
    assert job.status in {"success", "failed"}, job
    return await service.get(initial.attempt.execution_id, tenant_id="local")


async def counts(pub):
    async with pub.database.session_factory() as session:
        return dict(
            (
                await session.execute(
                    select(EventStore.event_type, func.count()).group_by(EventStore.event_type)
                )
            ).all()
        )


async def completed_fixture_request(pub):
    """Synthetic append-only input with an independently calculable partial exit.

    This is a contract example, not evidence of a profitable historical trade.
    """
    trigger, primary = await publish(pub, "4h"), await publish(pub, "1d")
    terms = protocol(universe=[dict(asset="BTC", product="SPOT", timeframe="4h")])
    history = await pub.history(trigger)
    raw = history.model_dump(mode="json")
    stamp = int(terms.development.start.timestamp()) * 1000
    index = next(i for i, row in enumerate(raw["candles"]) if row["ts_open"] == stamp)
    upper = Decimal(raw["candles"][index - 1]["high"])
    entry = upper + 2
    raw["candles"][index].update(
        open=str(entry),
        high=str(entry + Decimal("0.1")),
        low=str(entry - Decimal("0.1")),
        close=str(entry),
    )
    raw["candles"][index + 1].update(
        open=str(entry),
        low=str(entry - 1),
        high=str(upper + 14),
        close=str(upper + Decimal("13.5")),
    )
    updated = ResearchHistory.model_validate(raw)
    body = updated.model_dump_json().encode()
    root = ResearchPriceSnapshot(
        snapshot_id="research-price:" + hashlib.sha256(body).hexdigest(),
        published_at=trigger.published_at,
        history_document=pub.documents.put(body),
        analysis=analyze_history(updated, now=END),
    )
    async with pub.database.writer_session() as session:
        session.add(
            EventStore(
                event_id=root.snapshot_id,
                event_type=PRICE_EVENT,
                schema_version=1,
                source="okx",
                partition_key=f"research-price:{updated.series.key}",
                ts_event=END,
                ts_ingest=trigger.published_at,
                payload=root.model_dump(mode="json"),
            )
        )
    return (
        DiagnosticRegistrationWrite(
            request_id=uuid4(),
            protocol=terms,
            sources=[
                dict(series=r.analysis.series, snapshot_id=r.snapshot_id) for r in (root, primary)
            ],
        ),
        upper,
        entry,
    )


async def test_completed_partial_exit_keeps_exact_unlevered_cost_and_summary_detail_split(context):
    pub, registry, service, reader, _clock = context
    selected, upper, entry = await completed_fixture_request(pub)
    reg = await registry.register(selected, tenant_id="local", actor_id="analyst")
    result = await finish(service, request(reg))
    assert result.status == "published"
    detail = await reader.detail(result.attempt.execution_id, 0, tenant_id="local")
    arm = next(a for a in detail.candidate.arms if a.family == "price_breakout")
    assert arm.status == "completed", arm
    assert [(e.kind, e.quantity) for e in arm.events if e.quantity is not None] == [
        ("entry", Decimal(1)),
        ("partial_target", Decimal("0.5")),
        ("final_target", Decimal("0.5")),
    ]
    expected = (
        ((Fraction(upper + 8 - entry) + Fraction(upper + 13 - entry)) / 2 - Fraction(entry) / 100)
        / Fraction(entry)
        * 100
    )
    assert abs(Fraction(arm.net_return_percent) - expected) < Fraction(1, 10**100)
    assert arm.recommended_percent == 10 and arm.execution_authority == "none"
    page = await reader.candidates(result.attempt.execution_id, tenant_id="local", limit=1)
    compact = next(a for a in page.items[0].arms if a.family == "price_breakout")
    assert compact.net_return_percent == arm.net_return_percent
    assert not hasattr(compact, "events") and arm.excursions
    assert detail.candidate.source_known_at > detail.candidate.decision_at


async def test_partial_archive_failure_keeps_old_batches_and_new_attempt_rebuilds_original_inputs(
    context, monkeypatch
):
    pub, registry, service, reader, clock = context
    reg = await register(pub, registry)
    original = pub.documents.put

    def broken(body):
        raw = json.loads(body)
        if raw.get("version") == "historical-price-diagnostic-batch-v1" and raw["offset"] == 64:
            raise OSError("fixture full disk after first accepted batch")
        return original(body)

    monkeypatch.setattr(pub.documents, "put", broken)
    failed = await finish(service, request(reg))
    assert failed.status == "failed" and failed.published_candidates == 64
    assert (await counts(pub)).get(REPORT_EVENT, 0) == 0
    monkeypatch.setattr(pub.documents, "put", original)
    clock[0] += timedelta(minutes=1)
    completed = await finish(
        service, request(reg, expected_execution_id=failed.attempt.execution_id)
    )
    assert completed.status == "published" and completed.published_candidates == 216
    assert completed.attempt.source_cutoff == reg.source_cutoff
    assert completed.attempt.recorded_at > failed.attempt.recorded_at
    old = await service.get(failed.attempt.execution_id, tenant_id="local")
    assert old.terminal == failed.terminal and old.published_candidates == 64
    report = await reader.report(completed.attempt.execution_id, tenant_id="local")
    assert report.report.received_candidates == 216


@pytest.mark.parametrize("offset,limit", [(-1, 64), (0, 0), (0, 129), (True, 1), (217, 1)])
async def test_invalid_candidate_windows_do_not_write_or_silently_skip(context, offset, limit):
    pub, registry, service, reader, _clock = context
    result = await finish(service, request(await register(pub, registry)))
    before = await counts(pub)
    with pytest.raises(DiagnosticRegistryError, match="page_bounds_invalid"):
        await reader.candidates(
            result.attempt.execution_id, tenant_id="local", offset=offset, limit=limit
        )
    assert await counts(pub) == before


async def test_full_grid_publication_and_read_paths_are_immutable_and_do_not_replay(
    context, monkeypatch
):
    pub, registry, service, reader, clock = context
    reg = await register(pub, registry)
    value = request(reg)
    result = await finish(service, value)
    assert result.status == "published" and result.job.status == "success"
    assert result.published_candidates == 216 and result.published_batches == 4
    assert result.terminal.report_id == result.job.result_snapshot_id
    identity = result.attempt.execution_id
    report = await reader.report(identity, tenant_id="local")
    assert report.report.grid_candidates == report.report.received_candidates == 216
    assert report.report.evaluated_at == reg.source_cutoff == READ
    first = await reader.candidates(identity, tenant_id="local", limit=70)
    second = await reader.candidates(
        identity, tenant_id="local", offset=first.next_offset, limit=128
    )
    third = await reader.candidates(
        identity, tenant_id="local", offset=second.next_offset, limit=128
    )
    assert [v.offset for page in (first, second, third) for v in page.items] == list(range(216))
    assert third.next_offset is None
    assert len(first.items[0].arms) == 3
    assert all(arm.net_return_percent is None for arm in first.items[0].arms)
    assert "events" not in first.model_dump_json()
    detail = await reader.detail(identity, 0, tenant_id="local")
    assert detail.candidate.candidate_id == first.items[0].candidate_id
    assert "events" in detail.model_dump_json()
    before = await counts(pub)

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("a GET or exact retry must not read sources or start a replay")

    monkeypatch.setattr(registry, "frozen_sources", forbidden)
    monkeypatch.setattr(service, "_engine", forbidden)
    monkeypatch.setattr(pub, "history", forbidden)
    clock[0] += timedelta(days=1)
    assert (await start(service, value)).attempt == result.attempt
    assert await reader.report(identity, tenant_id="local") == report
    assert await reader.candidates(identity, tenant_id="local", limit=70) == first
    assert await reader.detail(identity, 0, tenant_id="local") == detail
    assert await counts(pub) == before
    assert before[ATTEMPT_EVENT] == before[REPORT_EVENT] == before[TERMINAL_EVENT] == 1
    assert before[BATCH_EVENT] == 4
    async with pub.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_cpu_and_archive_work_never_hold_the_writer(context, monkeypatch):
    from app.services import research_diagnostic_execution as module

    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)
    checked = []
    for name in (
        "archive_methodology",
        "bounded_batch",
        "verified_report",
        "require_current_methodology",
    ):
        original = getattr(module, name)

        def wrapped(*args, _name=name, _original=original, **kwargs):
            assert not pub.database._write_lock.locked(), _name
            checked.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, name, wrapped)
    assert (await finish(service, request(reg))).status == "published"
    assert set(checked) == {
        "archive_methodology",
        "bounded_batch",
        "verified_report",
        "require_current_methodology",
    }


async def test_exact_concurrent_requests_dedupe_and_active_attempt_requires_explicit_head(
    context, monkeypatch
):
    pub, registry, service, reader, _clock = context
    reg = await register(pub, registry)
    entered, release = asyncio.Event(), asyncio.Event()
    original = service._engine

    async def paused(value):
        entered.set()
        await release.wait()
        return await original(value)

    monkeypatch.setattr(service, "_engine", paused)
    value = request(reg)
    a, b = await asyncio.gather(start(service, value), start(service, value))
    await asyncio.wait_for(entered.wait(), 3)
    assert a.attempt == b.attempt
    with pytest.raises(DiagnosticRegistryError, match="head_conflict"):
        await start(service, request(reg))
    with pytest.raises(DiagnosticRegistryError, match="still_active"):
        await start(service, request(reg, expected_execution_id=a.attempt.execution_id))
    altered = value.model_copy(update={"expected_execution_id": a.attempt.execution_id})
    with pytest.raises(DiagnosticRegistryError, match="idempotency_conflict"):
        await start(service, altered)
    with pytest.raises(DiagnosticRegistryError, match="not_published"):
        await reader.report(a.attempt.execution_id, tenant_id="local")
    release.set()
    assert (await service.jobs.wait(a.attempt.job_id, timeout_seconds=30)).status == "success"
    assert (await counts(pub))[ATTEMPT_EVENT] == 1


async def test_two_service_handles_keep_uuid_retry_stable_across_the_writer(context):
    pub, registry, service, _reader, _clock = context
    other = DiagnosticExecutionService(registry, service.jobs)
    reg = await register(pub, registry)
    value = request(reg)
    a, b = await asyncio.gather(start(service, value), start(other, value))
    assert a.attempt == b.attempt
    assert (await service.jobs.wait(a.attempt.job_id, timeout_seconds=30)).status == "success"
    assert (await counts(pub))[ATTEMPT_EVENT] == 1


async def test_execution_history_anchor_excludes_later_attempt_at_identical_clock(context):
    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)
    first = await finish(service, request(reg))
    second = await finish(service, request(reg, expected_execution_id=first.attempt.execution_id))
    page = await service.history_page(reg.registration_id, tenant_id="local", limit=1)
    assert page.total_attempts == 2 and page.items == (second.attempt,)
    third = await finish(service, request(reg, expected_execution_id=second.attempt.execution_id))
    assert third.attempt.recorded_at == page.as_of
    older = await service.history_page(
        reg.registration_id,
        tenant_id="local",
        limit=1,
        as_of=page.as_of,
        snapshot_id=page.snapshot_execution_id,
        cursor=page.next_cursor,
    )
    assert (
        older.items == (first.attempt,) and older.total_attempts == 2 and older.next_cursor is None
    )
    with pytest.raises(DiagnosticRegistryError, match="not_found") as error:
        await service.history_page(
            reg.registration_id, tenant_id="foreign", snapshot_id=page.snapshot_execution_id
        )
    assert error.value.status == 404
    raw = reg.request.model_dump(mode="json")
    raw["request_id"], raw["protocol"]["campaign_id"] = str(uuid4()), str(uuid4())
    other = await registry.register(
        DiagnosticRegistrationWrite.model_validate(raw), tenant_id="local", actor_id="analyst"
    )
    with pytest.raises(DiagnosticRegistryError, match="anchor_invalid"):
        await service.history_page(
            other.registration_id, tenant_id="local", snapshot_id=page.snapshot_execution_id
        )


async def test_restart_missing_job_get_is_read_only_and_explicit_resume_preserves_orphan(context):
    pub, registry, service, _reader, clock = context
    reg = await register(pub, registry)
    first = await finish(service, request(reg))
    clock[0] += timedelta(seconds=1)
    value = request(reg, expected_execution_id=first.attempt.execution_id)
    orphan = DiagnosticExecutionAttempt.model_validate(
        first.attempt.model_dump()
        | dict(
            execution_id="research-diagnostic-execution:"
            + strategy_identity("local", value.request_id),
            previous_execution_id=first.attempt.execution_id,
            request=value,
            request_hash=strategy_payload_hash(value),
            execution_number=2,
            job_id=uuid4().hex,
            recorded_at=clock[0],
        )
    )
    async with pub.database.writer_session() as session:
        await DiagnosticExecutionRepository(session, "local").append(orphan, ATTEMPT_EVENT)
    before = await counts(pub)
    interrupted = await service.get(orphan.execution_id, tenant_id="local")
    assert interrupted.status == "interrupted" and interrupted.terminal is None
    assert interrupted.job.status == "missing" and await counts(pub) == before
    assert (await start(service, value)).attempt == orphan
    clock[0] += timedelta(seconds=1)
    resumed = await finish(service, request(reg, expected_execution_id=orphan.execution_id))
    assert resumed.status == "published" and resumed.attempt.execution_number == 3
    old = await service.get(orphan.execution_id, tenant_id="local")
    assert old.terminal.status == "interrupted"
    assert old.terminal.reason == "diagnostic_previous_job_interrupted"
    assert old.attempt == orphan and resumed.attempt.source_cutoff == reg.source_cutoff


async def test_document_bound_halves_batches_without_dropping_any_candidates(context, monkeypatch):
    from app.services import research_diagnostic_artifacts as artifacts

    pub, registry, service, reader, _clock = context
    reg = await register(pub, registry)
    engine = await service._engine(reg)
    original_size = len(artifacts.document_body(engine.batch(offset=0, limit=64)))
    monkeypatch.setattr(artifacts, "MAX_DOCUMENT_BYTES", original_size // 2)
    result = await finish(service, request(reg))
    assert result.status == "published" and result.published_candidates == 216
    assert result.published_batches > 4
    page = await reader.candidates(result.attempt.execution_id, tenant_id="local", limit=128)
    assert [v.offset for v in page.items] == list(range(128))


async def test_reader_byte_budget_fails_explicitly_instead_of_truncating_a_page(
    context, monkeypatch
):
    from app.services import research_diagnostic_result_reader as module

    pub, registry, service, reader, _clock = context
    result = await finish(service, request(await register(pub, registry)))
    before = await counts(pub)
    monkeypatch.setattr(module, "MAX_PAGE_READ_BYTES", 1)
    with pytest.raises(DiagnosticRegistryError, match="byte_budget_reduce_limit") as error:
        await reader.candidates(result.attempt.execution_id, tenant_id="local", limit=128)
    assert error.value.status == 413 and await counts(pub) == before


async def test_unavailable_source_does_not_upgrade_when_it_appears_later(context):
    pub, registry, service, reader, clock = context
    selected = await registration_request(pub)
    clock[0] = END
    reg = await registry.register(selected, tenant_id="local", actor_id="analyst")
    assert not reg.inputs.source_hashes
    clock[0] = READ
    result = await finish(service, request(reg))
    assert result.status == "published"
    page = await reader.candidates(result.attempt.execution_id, tenant_id="local")
    assert all(
        arm.status == "source_unavailable" and arm.net_return_percent is None
        for item in page.items
        for arm in item.arms
    )
    assert page.source_cutoff == END and page.published_at == READ


async def test_previously_verified_source_loss_is_failure_and_never_publishes(context):
    pub, registry, service, reader, _clock = context
    reg = await register(pub, registry)
    pub.documents._path(reg.inputs.receipts[0].history_document).unlink()
    result = await finish(service, request(reg))
    assert result.status == "failed"
    assert result.terminal.reason == "diagnostic_frozen_sources_unavailable_or_changed"
    assert result.published_candidates == 0
    assert (await counts(pub)).get(REPORT_EVENT, 0) == 0
    with pytest.raises(DiagnosticRegistryError, match="not_published"):
        await reader.report(result.attempt.execution_id, tenant_id="local")


async def test_cancellation_keeps_terminal_and_requires_new_attempt_for_resume(
    context, monkeypatch
):
    pub, registry, service, _reader, clock = context
    reg = await register(pub, registry)
    entered = asyncio.Event()
    original = service._engine

    async def paused(_reg):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "_engine", paused)
    value = request(reg)
    first = await start(service, value)
    await asyncio.wait_for(entered.wait(), 3)
    await service.jobs.shutdown()
    first = await service.get(first.attempt.execution_id, tenant_id="local")
    assert (
        first.status == "interrupted" and first.terminal.reason == "diagnostic_execution_cancelled"
    )
    assert (await start(service, value)).attempt == first.attempt
    clock[0] += timedelta(seconds=1)
    monkeypatch.setattr(service, "_engine", original)
    second = await finish(service, request(reg, expected_execution_id=first.attempt.execution_id))
    assert second.status == "published" and second.attempt.execution_number == 2
    assert second.attempt.source_cutoff == first.attempt.source_cutoff == reg.source_cutoff
    assert second.attempt.job_id != first.attempt.job_id
    assert (
        await service.get(first.attempt.execution_id, tenant_id="local")
    ).terminal == first.terminal


async def test_atomic_rollback_does_not_reuse_abandoned_queued_operation(context, monkeypatch):
    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)
    original = DiagnosticExecutionRepository.append
    queue_before = set(service.jobs._jobs)

    async def broken(repo, value, event_type):
        result = await original(repo, value, event_type)
        if event_type == ATTEMPT_EVENT:
            raise RuntimeError("fixture rollback after flush")
        return result

    monkeypatch.setattr(DiagnosticExecutionRepository, "append", broken)
    value = request(reg)
    with pytest.raises(RuntimeError, match="rollback after flush"):
        await start(service, value)
    abandoned = (set(service.jobs._jobs) - queue_before).pop()
    assert (await service.jobs.wait(abandoned, timeout_seconds=3)).status == "failed"
    assert (await counts(pub)).get(ATTEMPT_EVENT, 0) == 0
    assert not pub.database._write_lock.locked()
    monkeypatch.setattr(DiagnosticExecutionRepository, "append", original)
    result = await finish(service, value)
    assert result.status == "published" and result.attempt.job_id != abandoned


async def test_report_and_success_terminal_publish_in_one_transaction(context, monkeypatch):
    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)
    original = DiagnosticExecutionRepository.append

    async def fail_terminal(repo, value, event_type):
        if event_type == TERMINAL_EVENT and value.status == "published":
            raise OSError("fixture terminal flush unavailable")
        return await original(repo, value, event_type)

    monkeypatch.setattr(DiagnosticExecutionRepository, "append", fail_terminal)
    value = request(reg)
    result = await finish(service, value)
    assert result.status == "failed" and result.published_candidates == 216
    assert (await counts(pub)).get(REPORT_EVENT, 0) == 0
    assert result.terminal.report_id is None
    assert (await start(service, value)).terminal == result.terminal
    monkeypatch.setattr(DiagnosticExecutionRepository, "append", original)
    retry = await finish(service, request(reg, expected_execution_id=result.attempt.execution_id))
    assert retry.status == "published"
    assert (await counts(pub))[REPORT_EVENT] == 1


async def test_non_ascii_error_is_sanitized_without_losing_the_failure_receipt(
    context, monkeypatch
):
    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)

    async def broken(_registration):
        raise ValueError("diagnostic_归档错误")

    monkeypatch.setattr(service, "_engine", broken)
    result = await finish(service, request(reg))
    assert result.status == "failed" and result.terminal.reason == "diagnostic_execution_failed"
    assert (await counts(pub)).get(REPORT_EVENT, 0) == 0


async def test_rehashed_changed_batch_is_rebuilt_and_rejected_before_report(context, monkeypatch):
    pub, registry, service, _reader, _clock = context
    reg = await register(pub, registry)
    original = pub.documents.put

    def forged(body):
        value = json.loads(body)
        if value.get("version") == "historical-price-diagnostic-batch-v1" and value["offset"] == 0:
            # An entirely valid model and document hash still cannot bless a
            # different reason or result than the frozen sources reconstruct.
            from app.services.research_diagnostic_artifacts import document_body

            # Keep byte count stable to exercise semantic, rather than size,
            # verification against the receipt captured before this hook.
            old_reason = value["candidates"][0]["arms"][0]["reason"]
            assert old_reason and old_reason != "x" * len(old_reason)
            value["candidates"][0]["arms"][0]["reason"] = "x" * len(old_reason)
            changed = document_body(value)
            assert len(changed) == len(body)
            body = changed
        return original(body)

    monkeypatch.setattr(pub.documents, "put", forged)
    result = await finish(service, request(reg))
    assert result.status == "failed"
    assert result.terminal.reason == "diagnostic_published_candidate_reconstruction_mismatch"
    assert result.published_candidates == 216
    assert (await counts(pub)).get(REPORT_EVENT, 0) == 0


@pytest.mark.parametrize("which", ["get", "report", "candidates", "detail"])
async def test_tenant_boundary_and_missing_identity_are_read_only(context, which):
    pub, registry, service, reader, _clock = context
    result = await finish(service, request(await register(pub, registry)))
    before = await counts(pub)
    method = service.get if which == "get" else getattr(reader, which)
    args = (result.attempt.execution_id, 0) if which == "detail" else (result.attempt.execution_id,)
    with pytest.raises(DiagnosticRegistryError, match="not_found") as error:
        await method(*args, tenant_id="other")
    assert error.value.status == 404
    assert await counts(pub) == before
