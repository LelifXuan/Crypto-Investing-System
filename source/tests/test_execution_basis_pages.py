"""Frozen sequence pages, namespace-bound cursors and source clock visibility."""

import base64
import hashlib
import hmac
import json
from datetime import timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event
from test_execution_basis_contracts import NOW, command, coverage, wallet
from test_execution_basis_journal import KEY, counts
from test_execution_basis_journal import journal as journal_fixture

from app.schemas.execution_basis import BasisImport
from app.services.execution_basis import BasisJournalService
from app.services.execution_cash import CashJournalService

pytestmark = pytest.mark.asyncio
journal = journal_fixture


async def test_first_sequence_fence_excludes_later_insert_at_identical_knowledge_time(journal):
    _, service, _ = journal
    original = []
    for index in range(5):
        original.append(await service.append(command(wallet(basis_id=str(index)))))
    first = await service.page("a", limit=2)
    await service.append(command(wallet(basis_id="late-same-clock")))
    collected, page = list(first.items), first
    while page.next_cursor:
        page = await service.page("a", limit=2, cursor=page.next_cursor)
        collected.extend(page.items)
    assert [item.fact_id for item in collected] == [item.fact_id for item in original]
    assert len((await service.page("a")).items) == 6


async def test_explicit_report_and_knowledge_cutoffs_and_origin_are_retained(journal):
    _, service, clock = journal
    early = await service.append(command(wallet(basis_id="early")))
    past = clock[0]
    clock[0] += timedelta(hours=1)
    late = await service.append(command(wallet(basis_id="late")))
    page = await service.page("a", as_of=NOW, known_as_of=past)
    assert [row.fact_id for row in page.items] == [early.fact_id]
    assert page.known_as_of == past and page.as_of == NOW
    assert late.fact_id not in [row.fact_id for row in page.items]
    record = await service.get(early.fact_id)
    assert record.origin_request_id == early.request_id
    assert record.origin_evidence.document_sha256 == "a" * 64
    assert record.source_validation == "importer_asserted"


@pytest.mark.parametrize(
    "change", ["account", "tenant", "report", "knowledge", "restarted_key", "cash_namespace"]
)
async def test_cursor_does_not_cross_scope_or_process_key(journal, change):
    manager, service, clock = journal
    await service.append(command(wallet(basis_id="one")))
    await service.append(command(wallet(basis_id="two")))
    token = (await service.page("a", limit=1)).next_cursor
    account, options, selected = "a", {}, service
    if change == "account":
        account = "b"
    elif change == "tenant":
        selected = BasisJournalService(
            manager, "other", actor_id="other", cursor_key=KEY, clock=lambda: clock[0]
        )
    elif change == "report":
        options["as_of"] = NOW
    elif change == "knowledge":
        options["known_as_of"] = NOW
    elif change == "restarted_key":
        selected = BasisJournalService(
            manager,
            "t",
            actor_id="actor",
            cursor_key=b"different-process-key-00000000000",
            clock=lambda: clock[0],
        )
    else:
        cash = CashJournalService(manager, "t", actor_id="actor", cursor_key=KEY)
        with pytest.raises(ValueError, match="cash_cursor_invalid"):
            cash._decode_cursor(token)
        return
    with pytest.raises(ValueError, match="basis_cursor"):
        await selected.page(account, cursor=token, **options)


@pytest.mark.parametrize("token", ["", "invalid", "a.b.c", "?bad.c", "x" * 4097])
async def test_invalid_cursors_are_not_empty_success(journal, token):
    _, service, _ = journal
    with pytest.raises(ValueError, match="cursor_invalid"):
        await service.page("a", cursor=token)


@pytest.mark.parametrize(
    "change",
    [
        dict(version=True),
        dict(version=1.0),
        dict(fence_sequence=True),
        dict(fence_sequence=-1),
        dict(stream="native-cash-v1"),
    ],
)
async def test_mac_valid_but_invalid_cursor_contract_is_rejected(journal, change):
    _, service, _ = journal
    await service.append(command(wallet(basis_id="one")))
    await service.append(command(wallet(basis_id="two")))
    token = (await service.page("a", limit=1)).next_cursor
    raw = json.loads(base64.urlsafe_b64decode(token.split(".")[0]))
    raw.update(change)
    encoded = json.dumps(raw).encode()
    altered = (
        base64.urlsafe_b64encode(encoded).decode()
        + "."
        + hmac.new(KEY, b"basis-cursor-v1:" + encoded, hashlib.sha256).hexdigest()
    )
    with pytest.raises(ValueError, match="cursor_invalid"):
        await service.page("a", cursor=altered)


@pytest.mark.parametrize("limit", [0, 101, True, "1", -1])
async def test_nested_pages_have_explicit_bounds(journal, limit):
    _, service, _ = journal
    with pytest.raises(ValueError, match="page_limit_invalid"):
        await service.page("a", limit=limit)


@pytest.mark.parametrize("field", ["as_of", "known_as_of"])
@pytest.mark.parametrize(
    "stamp",
    [
        NOW.replace(tzinfo=None),
        NOW.astimezone(timezone(timedelta(hours=8))),
        NOW + timedelta(days=3),
    ],
)
async def test_non_utc_or_future_cutoff_rejected(journal, field, stamp):
    _, service, _ = journal
    with pytest.raises(ValueError):
        await service.page("a", **{field: stamp})


async def test_pagination_batch_queries_do_not_grow_per_fact(journal):
    manager, service, _ = journal
    for index in range(10):
        await service.append(command(wallet(basis_id=str(index))))
    statements = []

    def capture(_, __, statement, ___, ____, _____):
        if statement.lstrip().startswith("SELECT"):
            statements.append(statement)

    event.listen(manager.engine.sync_engine, "before_cursor_execute", capture)
    try:
        await service.page("a", limit=1)
        single = len(statements)
        statements.clear()
        await service.page("a", limit=10)
        batch = len(statements)
    finally:
        event.remove(manager.engine.sync_engine, "before_cursor_execute", capture)
    assert single == batch and batch < 15


async def test_reusing_request_uuid_with_different_body_cannot_add_partial_facts(journal):
    manager, service, _ = journal
    request = command(wallet())
    await service.append(request)
    raw = request.model_dump(mode="json")
    raw["fact"]["basis_id"] = "different"
    with pytest.raises(ValueError, match="request_identity_conflict"):
        await service.append(BasisImport.model_validate(raw))
    assert await counts(manager) == (1, 0, 0, 1, 1)


async def test_receipt_lookup_does_not_leak_cross_tenant(journal):
    manager, service, clock = journal
    request = command(wallet())
    await service.append(request)
    other = BasisJournalService(
        manager, "other", actor_id="other", cursor_key=KEY, clock=lambda: clock[0]
    )
    with pytest.raises(ValueError, match="receipt_unavailable"):
        await other.receipt(request.request_id)
    with pytest.raises(ValueError, match="receipt_unavailable"):
        await service.receipt(uuid4())


async def test_late_cash_coverage_declaration_is_not_visible_in_earlier_knowledge(journal):
    _, service, clock = journal
    original_knowledge = clock[0]
    clock[0] += timedelta(hours=1)
    created = await service.append(command(coverage(stream="CASH", spec_id=None, currency="USDT")))
    before = await service.page("a", as_of=NOW + timedelta(hours=4), known_as_of=original_knowledge)
    assert not before.items
    after = await service.page("a", as_of=NOW + timedelta(hours=4))
    assert after.items[0].fact_id == created.fact_id
