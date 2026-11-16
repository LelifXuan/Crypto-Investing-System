"""Opening/coverage journal; explicit assertions never become orders."""

import base64
import binascii
import hashlib
import hmac
import logging
from datetime import UTC, datetime

from app.core.execution_basis_readiness import require_basis_storage
from app.db.models.execution import SpecificationFact
from app.db.models.execution_basis import (
    BasisEvidence,
    BasisFact,
    BasisImportRecord,
    PositionLot,
    WalletBalance,
)
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_basis import (
    BasisRepository,
    checked_receipt,
    economic_values,
    identifier,
    scope_columns,
)
from app.repositories.execution_journal import stored_utc
from app.schemas.execution_basis import (
    BasisImport,
    CoverageInput,
    PositionOpeningInput,
    WalletOpeningInput,
)
from app.schemas.execution_basis_api import BasisCursor, BasisPage, BasisReceipt
from app.schemas.execution_import import SpecificationInput, body_hash, canonical

logger = logging.getLogger(__name__)


class BasisJournalService:
    def __init__(self, manager, tenant_id, *, actor_id, cursor_key, clock=None):
        identity(tenant_id)
        identity(actor_id)
        if not isinstance(cursor_key, bytes) or len(cursor_key) < 32:
            raise ValueError("basis_cursor_key_required")
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.cursor_key = cursor_key
        self.clock = clock or (lambda: datetime.now(UTC))

    async def append(self, request):
        if not isinstance(request, BasisImport):
            raise ValueError("basis_import_dto_required")
        request = BasisImport.model_validate(canonical(request))
        item = request.fact
        async with self.manager.writer_session() as session:
            await require_basis_storage(session)
            repo = BasisRepository(session, self.tenant_id)
            await repo.account(item.account_id)
            previous = await repo.receipt(request.request_id)
            if previous is not None:
                if previous.request_hash != body_hash(request):
                    raise ValueError("basis_request_identity_conflict")
                return self.read_receipt(previous)
            now = self.clock()
            utc(now)
            through = (
                item.through_inclusive if isinstance(item, CoverageInput) else item.effective_at
            )
            if through > now:
                raise ValueError("basis_fact_in_future")
            latest = await repo.latest_known(item.account_id)
            if latest is not None and stored_utc(latest) > now:
                raise ValueError("basis_ingestion_clock_regressed")
            old = await repo.basis(item)
            error = None
            if old is not None:
                (stored,) = await repo.read_many([old])
                if stored.known_at > now:
                    raise ValueError("basis_ingestion_clock_regressed")
                status = (
                    "duplicate"
                    if old.economic_hash == body_hash(economic_values(item))
                    else "conflict"
                )
                if status == "conflict":
                    error = "basis_identity_conflict"
            elif await self._spec_conflict(repo, item, now):
                status, error = "conflict", "basis_spec_identity_conflict"
            else:
                status = "created"
                old = BasisFact(
                    fact_id=identifier(self.tenant_id, item),
                    tenant_id=self.tenant_id,
                    **scope_columns(item),
                    known_at=now,
                    recorded_by=self.actor_id,
                    origin_request_id=str(request.request_id),
                    economic_hash=body_hash(economic_values(item)),
                    payload=economic_values(item),
                )
                session.add(old)
                await session.flush()
                if isinstance(item, WalletOpeningInput):
                    session.add_all(
                        WalletBalance(
                            fact_id=old.fact_id, currency=value.currency, amount=value.amount
                        )
                        for value in item.balances
                    )
                elif isinstance(item, PositionOpeningInput):
                    session.add_all(
                        PositionLot(fact_id=old.fact_id, fifo_order=index, **value.model_dump())
                        for index, value in enumerate(item.lots)
                    )
                await session.flush()
            if status != "conflict":
                key = old.fact_id, request.evidence.document_sha256, request.evidence.row_reference
                if await session.get(BasisEvidence, key) is None:
                    session.add(
                        BasisEvidence(
                            fact_id=key[0],
                            document_sha256=key[1],
                            row_reference=key[2],
                            known_at=now,
                            recorded_by=self.actor_id,
                        )
                    )
                    await session.flush()
            result = BasisReceipt(
                request_id=request.request_id,
                status=status,
                fact_id=old.fact_id if old else None,
                fact_known_at=stored_utc(old.known_at) if old else None,
                accepted_at=now,
                recorded_by=self.actor_id,
                error_code=error,
            )
            session.add(
                BasisImportRecord(
                    tenant_id=self.tenant_id,
                    request_id=str(request.request_id),
                    account_id=item.account_id,
                    request_hash=body_hash(request),
                    result_hash=body_hash(result),
                    request_payload=canonical(request),
                    result_payload=canonical(result),
                    known_at=now,
                    recorded_by=self.actor_id,
                )
            )
            await session.flush()
        logger.info("basis fact published: kind=%s status=%s", item.kind, result.status)
        return result

    async def _spec_conflict(self, repo, item, now):
        if (
            isinstance(item, WalletOpeningInput)
            or isinstance(item, CoverageInput)
            and item.stream == "CASH"
        ):
            return False
        spec_id = (
            item.specification.spec_id if isinstance(item, PositionOpeningInput) else item.spec_id
        )
        old = await repo.specification(spec_id)
        if old is not None:
            terms = SpecificationInput.model_validate(old.payload)
            if (
                terms.spec_id != spec_id
                or body_hash(old.payload) != old.body_hash
                or body_hash(terms) != old.body_hash
            ):
                raise ValueError("basis_persisted_spec_corrupt")
            if stored_utc(old.known_at) > now:
                raise ValueError("basis_ingestion_clock_regressed")
        if isinstance(item, PositionOpeningInput):
            await repo.instrument(item.specification.instrument_id)
            if old is not None:
                return body_hash(item.specification) != old.body_hash
            repo.session.add(
                SpecificationFact(
                    tenant_id=self.tenant_id,
                    spec_id=spec_id,
                    body_hash=body_hash(item.specification),
                    payload=canonical(item.specification),
                    known_at=now,
                )
            )
            await repo.session.flush()
        elif old is None:
            raise ValueError("basis_coverage_spec_unavailable")
        return False

    def read_receipt(self, row):
        return checked_receipt(row, self.tenant_id)

    async def get(self, fact_id):
        async with self.manager.session() as session:
            await require_basis_storage(session)
            repo = BasisRepository(session, self.tenant_id)
            row = await repo.by_id(fact_id)
            if row is None:
                raise ValueError("basis_fact_unavailable")
            await repo.account(row.account_id)
            (result,) = await repo.read_many([row])
            return result

    async def receipt(self, request_id):
        async with self.manager.session() as session:
            await require_basis_storage(session)
            repo = BasisRepository(session, self.tenant_id)
            row = await repo.receipt(request_id)
            if row is None:
                raise ValueError("basis_receipt_unavailable")
            await repo.account(row.account_id)
            return self.read_receipt(row)

    def _encode_cursor(self, value):
        raw = value.model_dump_json().encode()
        return (
            base64.urlsafe_b64encode(raw).decode()
            + "."
            + hmac.new(self.cursor_key, b"basis-cursor-v1:" + raw, hashlib.sha256).hexdigest()
        )

    def _decode_cursor(self, token):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise ValueError()
            body, signature = token.split(".")
            raw = base64.b64decode(body, altchars=b"-_", validate=True)
            expected = hmac.new(
                self.cursor_key, b"basis-cursor-v1:" + raw, hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError()
            return BasisCursor.model_validate_json(raw)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as error:
            raise ValueError("basis_cursor_invalid") from error

    async def page(self, account_id, *, as_of=None, known_as_of=None, limit=50, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("basis_page_limit_invalid")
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
                raise ValueError("basis_cursor_scope_mismatch")
            as_of, known_as_of = previous.as_of, previous.known_as_of
        else:
            as_of = now if as_of is None else as_of
            known_as_of = now if known_as_of is None else known_as_of
        if as_of > now or known_as_of > now:
            raise ValueError("basis_future_cutoff")
        async with self.manager.session() as session:
            await require_basis_storage(session)
            repo = BasisRepository(session, self.tenant_id)
            await repo.account(account_id)
            fence = (
                previous.fence_sequence
                if previous is not None
                else await repo.fence(account_id, as_of, known_as_of)
            )
            rows = await repo.page(
                account_id,
                as_of,
                known_as_of,
                fence,
                previous.after_sequence if previous else 0,
                limit + 1,
            )
            visible, token = rows[:limit], None
            if len(rows) > limit:
                token = self._encode_cursor(
                    BasisCursor(
                        tenant_key=body_hash(self.tenant_id),
                        account_id=account_id,
                        as_of=as_of,
                        known_as_of=known_as_of,
                        fence_sequence=fence,
                        after_sequence=visible[-1].sequence,
                    )
                )
            return BasisPage(
                account_id=account_id,
                as_of=as_of,
                known_as_of=known_as_of,
                items=tuple(await repo.read_many(visible)),
                next_cursor=token,
            )
