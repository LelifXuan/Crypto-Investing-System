"""Candidate signed native-money journal; never maps ambiguous statement fees."""

import base64
import binascii
import hashlib
import hmac
import logging
from datetime import UTC, datetime

from app.core.execution_cash_readiness import require_cash_storage
from app.db.models.execution_cash import CashEvidence, CashFact, CashImportRecord
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_cash import CashRepository, fact_id
from app.repositories.execution_journal import stored_utc
from app.schemas.execution_cash import CashCursor, CashEventPage, CashImport, CashReceipt
from app.schemas.execution_import import body_hash, canonical

logger = logging.getLogger(__name__)


class CashJournalService:
    def __init__(self, manager, tenant_id, *, actor_id, cursor_key, clock=None):
        identity(tenant_id)
        identity(actor_id)
        if not isinstance(cursor_key, bytes) or len(cursor_key) < 32:
            raise ValueError("cash_cursor_key_required")
        self.cursor_key = cursor_key
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.clock = clock or (lambda: datetime.now(UTC))

    async def append(self, request):
        if not isinstance(request, CashImport):
            raise ValueError("cash_import_dto_required")
        request = CashImport.model_validate(canonical(request))
        async with self.manager.writer_session() as session:
            await require_cash_storage(session)
            repo = CashRepository(session, self.tenant_id)
            await repo.account(request.event.account_id)
            previous = await repo.receipt(request.request_id)
            if previous is not None:
                if previous.request_hash != body_hash(request):
                    raise ValueError("cash_request_identity_conflict")
                return self.read_receipt(previous)
            now = self.clock()
            utc(now)
            if request.event.effective_at > now:
                raise ValueError("cash_event_in_future")
            latest = await repo.latest_known(request.event.account_id)
            if latest is not None and stored_utc(latest) > now:
                raise ValueError("cash_ingestion_clock_regressed")
            if request.event.instrument_id is not None:
                await repo.instrument(request.event.instrument_id)
            if request.event.fill_fact_id is not None:
                fill = await repo.fact(request.event.fill_fact_id)
                if fill is None or fill.account_id != request.event.account_id:
                    raise ValueError("cash_fill_reference_unavailable")
                stored = repo.read_fact(fill)
                if stored.known_at > now or (
                    request.event.instrument_id is not None
                    and stored.specification.instrument_id != request.event.instrument_id
                ):
                    raise ValueError("cash_fill_reference_mismatch")
            old = await repo.event(request.event)
            if old is not None:
                stored = repo.read(old)
                if stored.known_at > now:
                    raise ValueError("cash_ingestion_clock_regressed")
                status = (
                    "duplicate" if stored.economic_hash == body_hash(request.event) else "conflict"
                )
            else:
                status = "created"
                old = CashFact(
                    fact_id=fact_id(self.tenant_id, request.event),
                    tenant_id=self.tenant_id,
                    account_id=request.event.account_id,
                    source=request.event.source,
                    event_id=request.event.event_id,
                    currency=request.event.currency,
                    wallet_delta=request.event.wallet_delta,
                    effective_at=request.event.effective_at,
                    known_at=now,
                    recorded_by=self.actor_id,
                    instrument_id=request.event.instrument_id,
                    fill_fact_id=request.event.fill_fact_id,
                    economic_hash=body_hash(request.event),
                    payload=canonical(request.event),
                )
                session.add(old)
                await session.flush()
            if status != "conflict":
                evidence_key = (
                    old.fact_id,
                    request.evidence.document_sha256,
                    request.evidence.row_reference,
                )
                if await session.get(CashEvidence, evidence_key) is None:
                    session.add(
                        CashEvidence(
                            fact_id=old.fact_id,
                            document_sha256=evidence_key[1],
                            row_reference=evidence_key[2],
                            known_at=now,
                            recorded_by=self.actor_id,
                        )
                    )
                    await session.flush()
            result = CashReceipt(
                request_id=request.request_id,
                status=status,
                fact_id=old.fact_id,
                fact_known_at=stored_utc(old.known_at),
                accepted_at=now,
                recorded_by=self.actor_id,
            )
            session.add(
                CashImportRecord(
                    tenant_id=self.tenant_id,
                    request_id=str(request.request_id),
                    account_id=request.event.account_id,
                    request_hash=body_hash(request),
                    result_hash=body_hash(result),
                    known_at=now,
                    recorded_by=self.actor_id,
                    request_payload=canonical(request),
                    result_payload=canonical(result),
                )
            )
            await session.flush()
        logger.info("cash event published: status=%s", result.status)
        return result

    def read_receipt(self, row):
        request = CashImport.model_validate(row.request_payload)
        result = CashReceipt.model_validate(row.result_payload)
        if not (
            row.tenant_id == self.tenant_id
            and body_hash(request) == row.request_hash
            and body_hash(result) == row.result_hash
            and str(result.request_id) == row.request_id
            and request.request_id == result.request_id
            and request.event.account_id == row.account_id
            and result.accepted_at == stored_utc(row.known_at)
            and result.recorded_by == row.recorded_by
            and result.fact_id == fact_id(self.tenant_id, request.event)
        ):
            raise ValueError("cash_persisted_receipt_corrupt")
        return result

    async def get(self, identifier):
        async with self.manager.session() as session:
            await require_cash_storage(session)
            repo = CashRepository(session, self.tenant_id)
            row = await repo.cash_fact(identifier)
            if row is None:
                raise ValueError("cash_fact_unavailable")
            await repo.account(row.account_id)
            return repo.read(row)

    async def receipt(self, request_id):
        async with self.manager.session() as session:
            await require_cash_storage(session)
            repo = CashRepository(session, self.tenant_id)
            row = await repo.receipt(request_id)
            if row is None:
                raise ValueError("cash_receipt_unavailable")
            await repo.account(row.account_id)
            return self.read_receipt(row)

    def _encode_cursor(self, value):
        raw = value.model_dump_json().encode()
        return (
            base64.urlsafe_b64encode(raw).decode()
            + "."
            + hmac.new(self.cursor_key, b"cash-cursor-v1:" + raw, hashlib.sha256).hexdigest()
        )

    def _decode_cursor(self, token):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise ValueError()
            body, signature = token.split(".")
            raw = base64.b64decode(body, altchars=b"-_", validate=True)
            expected = hmac.new(
                self.cursor_key, b"cash-cursor-v1:" + raw, hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError()
            return CashCursor.model_validate_json(raw)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as error:
            raise ValueError("cash_cursor_invalid") from error

    async def page(self, account_id, *, as_of=None, known_as_of=None, limit=100, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("cash_page_limit_invalid")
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
                raise ValueError("cash_cursor_scope_mismatch")
            as_of, known_as_of = previous.as_of, previous.known_as_of
        else:
            as_of = now if as_of is None else as_of
            known_as_of = now if known_as_of is None else known_as_of
        utc(as_of)
        utc(known_as_of)
        if as_of > now or known_as_of > now:
            raise ValueError("cash_future_cutoff")
        async with self.manager.session() as session:
            await require_cash_storage(session)
            repo = CashRepository(session, self.tenant_id)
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
                    CashCursor(
                        tenant_key=body_hash(self.tenant_id),
                        account_id=account_id,
                        as_of=as_of,
                        known_as_of=known_as_of,
                        fence_sequence=fence,
                        after_sequence=visible[-1].sequence,
                    )
                )
            return CashEventPage(
                account_id=account_id,
                as_of=as_of,
                known_as_of=known_as_of,
                items=tuple(repo.read(row) for row in visible),
                next_cursor=next_cursor,
            )
