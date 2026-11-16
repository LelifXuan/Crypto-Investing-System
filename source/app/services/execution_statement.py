"""Append/read reported statement rows, never infer fills or account PnL."""

import base64
import binascii
import hashlib
import hmac
import logging
from datetime import UTC, datetime

from app.core.execution_statement_readiness import require_statement_storage
from app.db.models.execution_statement import (
    StatementAccountBinding,
    StatementDocument,
    StatementImportRecord,
    StatementObservation,
)
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_journal import stored_utc
from app.repositories.execution_statement import AMOUNT_FIELDS, StatementRepository, observation_id
from app.schemas.execution_import import body_hash, canonical
from app.schemas.execution_statement import (
    StatementBatchImport,
    StatementImportReceipt,
    StatementObservationCursor,
    StatementObservationPage,
    statement_row_hash,
)

logger = logging.getLogger(__name__)


class StatementJournalService:
    def __init__(self, manager, tenant_id, *, actor_id, cursor_key, clock=None):
        identity(tenant_id)
        identity(actor_id)
        if not isinstance(cursor_key, bytes) or len(cursor_key) < 32:
            raise ValueError("statement_cursor_key_required")
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.cursor_key = cursor_key
        self.clock = clock or (lambda: datetime.now(UTC))

    async def append(self, request):
        if not isinstance(request, StatementBatchImport):
            raise ValueError("statement_import_dto_required")
        # Do not let an internally copied model bypass the same input guards as
        # a JSON request. Also detach the immutable request from its caller.
        request = StatementBatchImport.model_validate(canonical(request))
        request_hash = body_hash(request)
        async with self.manager.writer_session() as session:
            await require_statement_storage(session)
            repo = StatementRepository(session, self.tenant_id)
            await repo.account(request.account_id)
            previous = await repo.receipt(request.request_id)
            if previous is not None:
                return self._read_receipt(previous, request_hash)
            accepted_at = self.clock()
            utc(accepted_at)
            if any(row.known_at > accepted_at for row in request.rows):
                raise ValueError("statement_declared_knowledge_in_future")
            latest = await repo.latest_known(request.account_id)
            if latest is not None and stored_utc(latest) > accepted_at:
                raise ValueError("statement_ingestion_clock_regressed")
            result = await self._append_batch(repo, request, accepted_at)
            session.add(
                StatementImportRecord(
                    tenant_id=self.tenant_id,
                    request_id=str(request.request_id),
                    account_id=request.account_id,
                    request_hash=request_hash,
                    result_hash=body_hash(result),
                    recorded_by=self.actor_id,
                    known_at=accepted_at,
                    request_payload=canonical(request),
                    result_payload=canonical(result),
                )
            )
            await session.flush()
        # The writer gate owns flush, commit and rollback. No success log or
        # result can escape before commit; conflicts commit only their receipt.
        logger.info(
            "statement batch published: status=%s created=%d duplicate=%d conflicts=%d",
            result.status,
            result.created_count,
            result.duplicate_count,
            len(result.conflict_rows),
        )
        return result

    async def _append_batch(self, repo, request, accepted_at):
        first = request.rows[0]
        binding = await repo.binding(request.account_id)
        document = await repo.document(first.source_sha256)
        conflict = bool(
            (binding and binding.account_metadata_sha256 != first.account_metadata_sha256)
            or (
                document
                and (
                    document.account_id != request.account_id
                    or document.account_metadata_sha256 != first.account_metadata_sha256
                )
            )
        )
        if conflict:
            return self._receipt(
                request, accepted_at, conflicts=[r.source_record_number for r in request.rows]
            )
        if document is not None and binding is None:
            raise ValueError("statement_persisted_binding_missing")
        for row in (binding, document):
            if row is not None and stored_utc(row.known_at) > accepted_at:
                raise ValueError("statement_ingestion_clock_regressed")
        existing = await repo.existing_rows(
            first.source_sha256, [row.source_record_number for row in request.rows]
        )
        conflicts = []
        for item in request.rows:
            old = existing.get(item.source_record_number)
            if old is None:
                continue
            previous = repo.read_observation(old)
            if (
                previous.account_id != request.account_id
                or previous.row_body_hash != statement_row_hash(item)
            ):
                conflicts.append(item.source_record_number)
            if previous.known_at > accepted_at:
                raise ValueError("statement_ingestion_clock_regressed")
        if conflicts:
            return self._receipt(request, accepted_at, conflicts=conflicts)
        # Nothing has been inserted before all identities pass. A bad later row
        # cannot leave an earlier row, document or account binding behind.
        if binding is None:
            repo.session.add(
                StatementAccountBinding(
                    tenant_id=self.tenant_id,
                    account_id=request.account_id,
                    account_metadata_sha256=first.account_metadata_sha256,
                    known_at=accepted_at,
                    recorded_by=self.actor_id,
                )
            )
            await repo.session.flush()
        if document is None:
            repo.session.add(
                StatementDocument(
                    tenant_id=self.tenant_id,
                    source_sha256=first.source_sha256,
                    account_id=request.account_id,
                    account_metadata_sha256=first.account_metadata_sha256,
                    known_at=accepted_at,
                    recorded_by=self.actor_id,
                )
            )
            await repo.session.flush()
        new_rows = []
        ids = []
        for item in request.rows:
            fact_id = observation_id(
                self.tenant_id, request.account_id, item.source_sha256, item.source_record_number
            )
            ids.append(fact_id)
            if item.source_record_number in existing:
                continue
            new_rows.append(
                StatementObservation(
                    fact_id=fact_id,
                    tenant_id=self.tenant_id,
                    account_id=request.account_id,
                    source_sha256=item.source_sha256,
                    source_record_number=item.source_record_number,
                    account_metadata_sha256=item.account_metadata_sha256,
                    observed_at=item.observed_at,
                    known_at=accepted_at,
                    recorded_by=self.actor_id,
                    row_body_hash=statement_row_hash(item),
                    row_payload_hash=body_hash(item),
                    currency=item.currency,
                    symbol_reported=item.symbol_reported,
                    payload=canonical(item),
                    **{stored: getattr(item, public) for stored, public in AMOUNT_FIELDS.items()},
                )
            )
        repo.session.add_all(new_rows)
        await repo.session.flush()
        return self._receipt(request, accepted_at, ids=ids, created=len(new_rows))

    def _receipt(self, request, accepted_at, *, ids=(), created=0, conflicts=()):
        return StatementImportReceipt(
            request_id=request.request_id,
            status="conflict" if conflicts else "created" if created else "duplicate",
            accepted_at=accepted_at,
            recorded_by=self.actor_id,
            created_count=created,
            duplicate_count=0 if conflicts else len(ids) - created,
            fact_ids=tuple(ids),
            conflict_rows=tuple(conflicts),
        )

    def _read_receipt(self, row, expected_request_hash=None):
        if expected_request_hash is not None and row.request_hash != expected_request_hash:
            raise ValueError("statement_request_identity_conflict")
        request = StatementBatchImport.model_validate(row.request_payload)
        result = StatementImportReceipt.model_validate(row.result_payload)
        if (
            row.tenant_id != self.tenant_id
            or body_hash(request) != row.request_hash
            or body_hash(result) != row.result_hash
            or str(request.request_id) != row.request_id
            or result.request_id != request.request_id
            or request.account_id != row.account_id
            or result.recorded_by != row.recorded_by
            or result.accepted_at != stored_utc(row.known_at)
        ):
            raise ValueError("statement_persisted_receipt_corrupt")
        numbers = {item.source_record_number for item in request.rows}
        if result.status == "conflict":
            valid = set(result.conflict_rows) <= numbers
        else:
            valid = result.fact_ids == tuple(
                observation_id(
                    self.tenant_id,
                    request.account_id,
                    item.source_sha256,
                    item.source_record_number,
                )
                for item in request.rows
            )
        if not valid:
            raise ValueError("statement_persisted_receipt_corrupt")
        return result

    async def get_receipt(self, request_id):
        async with self.manager.session() as session:
            await require_statement_storage(session)
            repo = StatementRepository(session, self.tenant_id)
            row = await repo.receipt(request_id)
            if row is None:
                raise ValueError("statement_receipt_unavailable")
            await repo.account(row.account_id)
            return self._read_receipt(row)

    async def get_observation(self, fact_id):
        async with self.manager.session() as session:
            await require_statement_storage(session)
            repo = StatementRepository(session, self.tenant_id)
            row = await repo.fact(fact_id)
            if row is None:
                raise ValueError("statement_observation_unavailable")
            await repo.account(row.account_id)
            return repo.read_observation(row)

    def _encode_cursor(self, value):
        raw = value.model_dump_json().encode()
        return (
            base64.urlsafe_b64encode(raw).decode()
            + "."
            + hmac.new(self.cursor_key, raw, hashlib.sha256).hexdigest()
        )

    def _decode_cursor(self, token):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise ValueError()
            body, signature = token.split(".")
            raw = base64.b64decode(body, altchars=b"-_", validate=True)
            expected = hmac.new(self.cursor_key, raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError()
            return StatementObservationCursor.model_validate_json(raw)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as error:
            raise ValueError("statement_cursor_invalid") from error

    async def page(self, account_id, *, as_of=None, known_as_of=None, limit=100, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("statement_page_limit_invalid")
        identity(account_id)
        now = self.clock()
        utc(now)
        if as_of is not None:
            utc(as_of)
        if known_as_of is not None:
            utc(known_as_of)
        previous = self._decode_cursor(cursor) if cursor is not None else None
        if previous is not None:
            if (
                previous.tenant_key != body_hash(self.tenant_id)
                or previous.account_id != account_id
                or (as_of is not None and as_of != previous.as_of)
                or (known_as_of is not None and known_as_of != previous.known_as_of)
            ):
                raise ValueError("statement_cursor_scope_mismatch")
            as_of, known_as_of = previous.as_of, previous.known_as_of
        else:
            as_of = now if as_of is None else as_of
            known_as_of = now if known_as_of is None else known_as_of
        utc(as_of)
        utc(known_as_of)
        if as_of > now or known_as_of > now:
            raise ValueError("statement_future_cutoff")
        async with self.manager.session() as session:
            await require_statement_storage(session)
            repo = StatementRepository(session, self.tenant_id)
            await repo.account(account_id)
            fence = (
                previous.fence_sequence
                if previous is not None
                else await repo.fence(account_id, as_of, known_as_of)
            )
            after = previous.after_sequence if previous is not None else 0
            rows = await repo.page(account_id, as_of, known_as_of, fence, after, limit + 1)
            visible = rows[:limit]
            next_cursor = None
            if len(rows) > limit:
                next_cursor = self._encode_cursor(
                    StatementObservationCursor(
                        tenant_key=body_hash(self.tenant_id),
                        account_id=account_id,
                        as_of=as_of,
                        known_as_of=known_as_of,
                        fence_sequence=fence,
                        after_sequence=visible[-1].sequence,
                    )
                )
            return StatementObservationPage(
                account_id=account_id,
                as_of=as_of,
                known_as_of=known_as_of,
                items=tuple(repo.read_observation(row) for row in visible),
                next_cursor=next_cursor,
            )
