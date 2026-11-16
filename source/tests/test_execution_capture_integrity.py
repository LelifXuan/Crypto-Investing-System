"""Only a complete server-owned read can be handed to financial consumers."""

from dataclasses import replace

import pytest
from test_execution_capture_reader import add_fill, add_money, setup
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal

from app.schemas.execution_capture import CaptureReadBudgetExceeded, CaptureSeal, FactChunk
from app.services.execution_capture_integrity import verify_execution_capture

pytestmark = pytest.mark.asyncio


async def test_materialized_capture_verifies_full_server_stream_without_coverage_inference(journal):
    reader, plan, position = await setup(journal, page_size=1)
    for i in range(3):
        await add_fill(journal, position, str(i))
    await add_money(journal, "fee", kind="FEE")
    capture = await reader.capture(plan)
    assert len(capture.fills) == 3 and len(capture.cash_events) == 1
    assert capture.seal.read_complete and not capture.seal.source_coverage_verified
    assert verify_execution_capture(capture) is capture
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0


async def test_materializer_never_returns_a_prefix_when_economic_kernel_budget_is_smaller(journal):
    reader, plan, p = await setup(journal, page_size=2)
    for i in range(5):
        await add_fill(journal, p, str(i))
    with pytest.raises(CaptureReadBudgetExceeded) as caught:
        await reader.capture(plan, max_materialized_facts=3)
    assert caught.value.kind == "MATERIALIZATION"
    assert caught.value.counts == {"FILLS": 2, "CASH": 0}
    assert not caught.value.read_complete
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0
    assert len((await reader.capture(plan, max_materialized_facts=5)).fills) == 5


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("count", "seal_count_mismatch"),
        ("digest", "terminal_digest"),
        ("bytes", "terminal_digest"),
        ("header", "header_digest"),
        ("source_proof", "completeness_scope"),
        ("missing_last", "seal_count"),
        ("reordered", "scope_or_order"),
        ("economic_hash", "economic_hash_mismatch"),
        ("untyped", "complete_packet_types"),
        ("false_count_type", "boundary_counts"),
        ("version", "version_unsupported"),
    ],
)
async def test_corrupt_or_incomplete_capsule_is_rejected_before_computation(
    journal, mutation, error
):
    reader, plan, p = await setup(journal)
    await add_fill(journal, p, "one")
    await add_fill(journal, p, "two")
    capture = await reader.capture(plan)
    if mutation == "count":
        capture = replace(capture, seal=replace(capture.seal, fill_count=3))
    elif mutation == "digest":
        capture = replace(capture, seal=replace(capture.seal, facts_digest="a" * 64))
    elif mutation == "bytes":
        capture = replace(capture, seal=replace(capture.seal, accounted_bytes=1))
    elif mutation == "header":
        capture = replace(capture, header=replace(capture.header, header_hash="a" * 64))
    elif mutation == "source_proof":
        capture = replace(capture, seal=replace(capture.seal, source_coverage_verified=True))
    elif mutation == "missing_last":
        capture = replace(capture, fills=capture.fills[:-1])
    elif mutation == "reordered":
        capture = replace(capture, fills=tuple(reversed(capture.fills)))
    elif mutation == "economic_hash":
        fake = capture.fills[0].model_copy(update={"economic_hash": "a" * 64})
        capture = replace(capture, fills=(fake, *capture.fills[1:]))
    elif mutation == "untyped":
        capture = replace(capture, header={})
    elif mutation == "version":
        capture = replace(capture, header=replace(capture.header, version="unsupported"))
    else:
        capture = replace(capture, seal=replace(capture.seal, fill_count=True))
    with pytest.raises(ValueError, match=error):
        verify_execution_capture(capture)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("no_seal", "complete_seal_required"),
        ("wrong_chunk_digest", "chunk_digest"),
        ("extra_after_seal", "packet_after_seal"),
    ],
)
async def test_packet_protocol_cannot_promote_truncated_or_reordered_streams(
    journal, monkeypatch, mutation, error
):
    reader, plan, p = await setup(journal, page_size=1)
    await add_fill(journal, p, "one")
    original = reader.stream

    async def packets(plan):
        async for packet in original(plan):
            if isinstance(packet, CaptureSeal) and mutation == "no_seal":
                return
            if isinstance(packet, FactChunk) and mutation == "wrong_chunk_digest":
                packet = replace(packet, digest_after="a" * 64)
            yield packet
            if isinstance(packet, CaptureSeal) and mutation == "extra_after_seal":
                yield packet

    monkeypatch.setattr(reader, "stream", packets)
    with pytest.raises(ValueError, match=error):
        await reader.capture(plan)
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0


@pytest.mark.parametrize("limit", [-1, True, 1.5])
async def test_materialization_budget_is_an_internal_strict_nonnegative_integer(journal, limit):
    reader, plan, _ = await setup(journal)
    with pytest.raises(ValueError, match="materialization_limit_invalid"):
        await reader.capture(plan, max_materialized_facts=limit)
