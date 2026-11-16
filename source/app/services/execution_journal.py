"""Candidate fill importer, retaining conflicts and immutable retry receipts.

This records importer assertions. Original-document authentication and complete
wallet/PnL handling are separate integration gates. It never creates orders.
"""

import base64
import binascii
import json
from datetime import UTC, datetime

from app.db.models.execution import FillFact, ImportReceipt, SpecificationFact
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_api import ExecutionFillCursor, ExecutionFillPage
from app.schemas.execution_import import FillImport, FillReceipt, body_hash, canonical


class FillJournalService:
    def __init__(self, manager, tenant_id, *, actor_id, clock=None):
        identity(tenant_id)
        identity(actor_id)
        self.manager, self.tenant_id = manager, tenant_id
        self.actor_id = actor_id
        self.clock = clock or (lambda: datetime.now(UTC))

    async def append(self, request: FillImport):
        if not isinstance(request, FillImport):
            raise ValueError("ledger_import_dto_required")
        request_hash = body_hash(request)
        async with self.manager.writer_session() as session:
            repo = JournalRepository(session, self.tenant_id)
            # A response is constructed inside the writer gate and only returned
            # after its commit. A conflict is data, not an exception that would
            # roll back its audit receipt before an eventual HTTP409 response.
            await repo.account(request.fill.account_id)
            existing = await repo.receipt(request.request_id)
            if existing is not None:
                return self._existing_receipt(existing, request_hash)
            await repo.instrument(request.specification.instrument_id)
            accepted_at = self.clock()
            utc(accepted_at)
            if request.fill.executed_at > accepted_at:
                raise ValueError("ledger_execution_in_future")
            spec_values = canonical(request.specification)
            spec_hash = body_hash(spec_values)
            await repo.insert_once(
                SpecificationFact,
                dict(
                    tenant_id=self.tenant_id,
                    spec_id=request.specification.spec_id,
                    body_hash=spec_hash,
                    known_at=accepted_at,
                    payload=spec_values,
                ),
                ["tenant_id", "spec_id"],
            )
            spec = await repo.specification(request.specification.spec_id)
            old_fill = await repo.fill(
                request.fill.source, request.fill.account_id, request.fill.fill_id
            )
            if spec.body_hash != spec_hash or body_hash(spec.payload) != spec_hash:
                receipt = self._receipt(
                    request, "conflict", accepted_at, old_fill, "ledger_spec_identity_conflict"
                )
            else:
                if stored_utc(spec.known_at) > accepted_at:
                    raise ValueError("ledger_ingestion_clock_regressed")
                receipt = await self._append_fill(repo, request, accepted_at)
            await repo.insert_once(
                ImportReceipt,
                dict(
                    tenant_id=self.tenant_id,
                    request_id=str(request.request_id),
                    request_hash=request_hash,
                    recorded_by=self.actor_id,
                    request_payload=canonical(request),
                    result_payload=receipt.model_dump(mode="json"),
                    known_at=accepted_at,
                ),
                ["tenant_id", "request_id"],
            )
            saved = await repo.receipt(request.request_id)
            result = self._existing_receipt(saved, request_hash)
        return result

    @staticmethod
    def _existing_receipt(row, request_hash):
        if row.request_hash != request_hash or body_hash(row.request_payload) != request_hash:
            raise ValueError("ledger_request_identity_conflict")
        result = FillReceipt.model_validate(row.result_payload)
        if str(result.request_id) != row.request_id:
            raise ValueError("ledger_persisted_receipt_corrupt")
        if result.accepted_at != stored_utc(row.known_at):
            raise ValueError("ledger_persisted_receipt_corrupt")
        if result.recorded_by != row.recorded_by:
            raise ValueError("ledger_persisted_receipt_corrupt")
        return result

    def _receipt(self, request, status, accepted_at, row, code=None):
        return FillReceipt(
            request_id=request.request_id,
            status=status,
            fact_id=row.fact_id if row else None,
            fill_known_at=stored_utc(row.known_at) if row else None,
            accepted_at=accepted_at,
            recorded_by=self.actor_id,
            error_code=code,
        )

    async def _append_fill(self, repo, request, accepted_at):
        fill = request.fill
        payload = canonical(dict(fill=fill, specification=request.specification))
        economic_hash = body_hash(payload)
        fact_id = "ledger-fill:" + body_hash(
            (self.tenant_id, fill.source, fill.account_id, fill.fill_id)
        )
        created = await repo.insert_once(
            FillFact,
            dict(
                fact_id=fact_id,
                tenant_id=self.tenant_id,
                account_id=fill.account_id,
                source=fill.source,
                fill_id=fill.fill_id,
                spec_id=request.specification.spec_id,
                executed_at=fill.executed_at,
                known_at=accepted_at,
                signed_quantity=fill.signed_quantity,
                price=fill.price,
                economic_hash=economic_hash,
                payload=payload,
            ),
            ["source", "account_id", "fill_id"],
        )
        row = await repo.fill(fill.source, fill.account_id, fill.fill_id)
        repo.read_fact(row)
        if row.economic_hash != economic_hash:
            return self._receipt(
                request, "conflict", accepted_at, row, "ledger_fill_identity_conflict"
            )
        if stored_utc(row.known_at) > accepted_at:
            raise ValueError("ledger_ingestion_clock_regressed")
        await repo.attach_evidence(row.fact_id, request.evidence, accepted_at)
        return self._receipt(request, "created" if created else "duplicate", accepted_at, row)

    async def list_fills(self, account_id, *, as_of, limit=100, after=None):
        utc(as_of)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("ledger_history_limit_invalid")
        if as_of > self.clock():
            raise ValueError("ledger_history_future_cutoff")
        if after is not None:
            utc(after[0])
        async with self.manager.session() as session:
            return await JournalRepository(session, self.tenant_id).list_fills(
                account_id, as_of, limit, after
            )

    async def get(self, fact_id):
        async with self.manager.session() as session:
            repo = JournalRepository(session, self.tenant_id)
            row = await repo.fact(fact_id)
            if row is None:
                raise ValueError("ledger_fill_unavailable")
            await repo.account(row.account_id)
            return repo.read_fact(row)

    async def get_receipt(self, request_id):
        async with self.manager.session() as session:
            row = await JournalRepository(session, self.tenant_id).receipt(request_id)
            if row is None:
                raise ValueError("ledger_receipt_unavailable")
            return self._existing_receipt(row, row.request_hash)

    async def page(self, account_id, *, as_of=None, cursor=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("ledger_history_limit_invalid")
        after, fence = None, None
        if cursor is not None:
            try:
                if not isinstance(cursor, str) or len(cursor) > 1500:
                    raise ValueError("size")
                decoded = base64.b64decode(
                    cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
                )
                state = ExecutionFillCursor.model_validate(json.loads(decoded))
                if (
                    state.tenant_key != body_hash(self.tenant_id)
                    or state.account_id != account_id
                    or (as_of is not None and as_of != state.as_of)
                ):
                    raise ValueError("scope")
            except (ValueError, TypeError, binascii.Error) as error:
                raise ValueError("ledger_history_cursor_invalid") from error
            as_of, fence = state.as_of, state.fence_sequence
            after = state.after_known_at, state.after_fact_id
        as_of = self.clock() if as_of is None else as_of
        utc(as_of)
        if as_of > self.clock():
            raise ValueError("ledger_history_future_cutoff")
        async with self.manager.session() as session:
            repo = JournalRepository(session, self.tenant_id)
            if fence is None:
                fence = await repo.fence(account_id, as_of)
            rows = await repo.list_fills(account_id, as_of, limit + 1, after, fence)
        selected, next_cursor = rows[:limit], None
        if len(rows) > limit:
            last = selected[-1]
            state = ExecutionFillCursor(
                tenant_key=body_hash(self.tenant_id),
                account_id=account_id,
                as_of=as_of,
                after_known_at=last.known_at,
                after_fact_id=last.fact_id,
                fence_sequence=fence,
            )
            next_cursor = (
                base64.urlsafe_b64encode(state.model_dump_json().encode()).decode().rstrip("=")
            )
        return ExecutionFillPage(
            account_id=account_id, as_of=as_of, items=selected, next_cursor=next_cursor
        )
