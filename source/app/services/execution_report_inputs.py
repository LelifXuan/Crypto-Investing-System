"""Append report prerequisites atomically without computing account results."""

import base64
import binascii
import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.execution_report_readiness import require_report_input_storage
from app.db.models.execution import FillFact, SpecificationFact
from app.db.models.execution_cash import CashFact
from app.db.models.execution_report_inputs import (
    ReportInputAmount,
    ReportInputEvidence,
    ReportInputFact,
    ReportInputImportRecord,
)
from app.domain.execution.contracts import Valuation, identity, utc
from app.domain.execution.fx import DirectQuote
from app.repositories.execution_basis import BasisRepository
from app.repositories.execution_cash import CashRepository
from app.repositories.execution_journal import stored_utc
from app.repositories.execution_report_inputs import (
    ReportInputRepository,
    checked_receipt,
    decimal_values,
    identifier,
    scope_columns,
)
from app.schemas.execution_basis import WalletOpeningInput
from app.schemas.execution_import import SpecificationInput, body_hash, canonical
from app.schemas.execution_report_inputs import (
    DeclarationFact,
    DirectFXFact,
    MarkFact,
    PublishedReportInput,
    ReportInputCursor,
    ReportInputImport,
    ReportInputPage,
    ReportInputReceipt,
    SettlementSelectionFact,
    input_clocks,
)
from app.services.execution_boundary_references import prepare_boundary_references

logger = logging.getLogger(__name__)


def report_valuation_input(published):
    """Materialize retained quotes with first server acceptance, not client clocks."""
    if not isinstance(published, PublishedReportInput):
        raise ValueError("report_input_published_fact_required")
    published = PublishedReportInput.model_validate(canonical(published.model_dump(warnings=False)))
    fact = published.fact
    if body_hash(fact) != published.economic_hash:
        raise ValueError("report_input_persisted_fact_corrupt")
    if isinstance(fact, DirectFXFact):
        return DirectQuote(
            quote_id=published.fact_id,
            source=fact.source,
            currency=fact.currency,
            reporting_currency=fact.reporting_currency,
            reporting_units_per_native=fact.reporting_units_per_native,
            price_at=fact.price_at,
            known_at=published.known_at,
        )
    if isinstance(fact, MarkFact):
        return Valuation(
            published.fact_id, fact.spec_id, fact.price_at, published.known_at, fact.price
        )
    raise ValueError("report_input_quote_kind_required")


class ReportInputJournalService:
    def __init__(self, manager, tenant_id, *, actor_id, cursor_key, clock=None):
        identity(tenant_id)
        identity(actor_id)
        if not isinstance(cursor_key, bytes) or len(cursor_key) < 32:
            raise ValueError("report_input_cursor_key_required")
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.cursor_key = cursor_key
        self.clock = clock or (lambda: datetime.now(UTC))

    async def append(self, request):
        if not isinstance(request, ReportInputImport):
            raise ValueError("report_input_import_dto_required")
        request = ReportInputImport.model_validate(canonical(request.model_dump(warnings=False)))
        if len(json.dumps(canonical(request), ensure_ascii=True).encode()) > 2 * 1024 * 1024:
            raise ValueError("report_input_request_budget_exceeded")
        item = request.fact
        async with self.manager.writer_session() as session:
            await require_report_input_storage(session)
            repo = ReportInputRepository(session, self.tenant_id)
            await repo.account(item.account_id)
            previous = await repo.receipt(request.request_id)
            if previous is not None:
                if previous.request_hash != body_hash(request):
                    raise ValueError("report_input_request_identity_conflict")
                return checked_receipt(previous, self.tenant_id)
            now = self.clock()
            utc(now)
            if input_clocks(item)[1] > now:
                raise ValueError("report_input_fact_in_future")
            latest = await repo.latest_known(item.account_id)
            if latest is not None and stored_utc(latest) > now:
                raise ValueError("report_input_ingestion_clock_regressed")
            old = await repo.input(item)
            if old is not None:
                await repo.read_many([old])
                if stored_utc(old.known_at) > now:
                    raise ValueError("report_input_ingestion_clock_regressed")
                status = "duplicate" if old.economic_hash == body_hash(item) else "conflict"
            else:
                await self._references(repo, item, now)
                status = "created"
                old = ReportInputFact(
                    fact_id=identifier(self.tenant_id, item),
                    tenant_id=self.tenant_id,
                    **scope_columns(item),
                    known_at=now,
                    recorded_by=self.actor_id,
                    origin_request_id=str(request.request_id),
                    economic_hash=body_hash(item),
                    payload=canonical(item),
                )
                session.add(old)
                await session.flush()
                session.add_all(
                    ReportInputAmount(fact_id=old.fact_id, amount_path=path, amount=amount)
                    for path, amount in decimal_values(item).items()
                )
                await session.flush()
            if status != "conflict":
                key = old.fact_id, request.evidence.document_sha256, request.evidence.row_reference
                if await session.get(ReportInputEvidence, key) is None:
                    session.add(
                        ReportInputEvidence(
                            fact_id=key[0],
                            document_sha256=key[1],
                            row_reference=key[2],
                            known_at=now,
                            recorded_by=self.actor_id,
                        )
                    )
                    await session.flush()
            result = ReportInputReceipt(
                request_id=request.request_id,
                status=status,
                fact_id=old.fact_id,
                fact_known_at=stored_utc(old.known_at),
                accepted_at=now,
                recorded_by=self.actor_id,
                error_code="report_input_identity_conflict" if status == "conflict" else None,
            )
            session.add(
                ReportInputImportRecord(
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
        logger.info("report input published: kind=%s status=%s", item.kind, result.status)
        return result

    async def _references(self, repo, item, now):
        if isinstance(item, DeclarationFact):
            basis = BasisRepository(repo.session, self.tenant_id)
            row = await basis.by_id(item.declarations.wallet_semantics.wallet_fact_id)
            if row is None or row.account_id != item.account_id:
                raise ValueError("report_input_reference_unavailable")
            (wallet,) = await basis.read_many([row])
            if not isinstance(wallet.fact, WalletOpeningInput) or wallet.known_at > now:
                raise ValueError("report_input_reference_scope_invalid")
        boundary = await prepare_boundary_references(repo, item, now)
        spec_ids = {item.spec_id} if isinstance(item, MarkFact) else set()
        if boundary is not None:
            spec_ids.update(boundary.spec_ids)
        cash_by_id = {}
        if isinstance(item, SettlementSelectionFact):
            selection = item.selection
            cash_ids = {group.cash_fact_id for group in selection.groups}
            fill_ids = {
                key
                for group in selection.groups
                for allocation in group.allocations
                for key in allocation.fill_fact_ids
            }
            spec_ids.update(
                {
                    allocation.spec_id
                    for group in selection.groups
                    for allocation in group.allocations
                    if allocation.spec_id is not None
                }
            )
            for model, ids in ((CashFact, cash_ids), (FillFact, fill_ids)):
                keys = sorted(ids)
                # Bounded batches avoid SQLite bind-variable limits. No prefix
                # truncation can turn a partially checked manifest into success.
                for start in range(0, len(keys), 200):
                    chosen = keys[start : start + 200]
                    rows = list(
                        await repo.session.scalars(
                            select(model).where(
                                model.tenant_id == self.tenant_id,
                                model.account_id == item.account_id,
                                model.fact_id.in_(chosen),
                            )
                        )
                    )
                    if len(rows) != len(chosen):
                        raise ValueError("report_input_reference_unavailable")
                    for row in rows:
                        if stored_utc(row.known_at) > now:
                            raise ValueError("report_input_ingestion_clock_regressed")
                        if model is CashFact:
                            saved = CashRepository(repo.session, self.tenant_id).read(row)
                            cash_by_id[saved.fact_id] = saved
                            if saved.event.kind != "SETTLEMENT":
                                raise ValueError("report_input_reference_scope_invalid")
                            clock = saved.event.effective_at
                            if not selection.from_exclusive < clock <= selection.through_inclusive:
                                raise ValueError("report_input_reference_scope_invalid")
                        else:
                            saved = repo.read_fact(row)
                            if saved.fill.executed_at > selection.through_inclusive:
                                raise ValueError("report_input_reference_scope_invalid")
        specifications = {}
        keys = sorted(spec_ids)
        for start in range(0, len(keys), 200):
            chosen = keys[start : start + 200]
            rows = list(
                await repo.session.scalars(
                    select(SpecificationFact).where(
                        SpecificationFact.tenant_id == self.tenant_id,
                        SpecificationFact.spec_id.in_(chosen),
                    )
                )
            )
            if len(rows) != len(chosen):
                raise ValueError("report_input_reference_unavailable")
            for row in rows:
                spec = SpecificationInput.model_validate(row.payload)
                if (
                    spec.spec_id != row.spec_id
                    or body_hash(spec) != row.body_hash
                    or body_hash(row.payload) != row.body_hash
                ):
                    raise ValueError("report_input_persisted_spec_corrupt")
                if stored_utc(row.known_at) > now:
                    raise ValueError("report_input_ingestion_clock_regressed")
                specifications[spec.spec_id] = spec
        if boundary is not None:
            boundary.validate_dimensions(specifications, cash_by_id)

    def read_receipt(self, row):
        return checked_receipt(row, self.tenant_id)

    async def get(self, fact_id):
        async with self.manager.session() as session:
            await require_report_input_storage(session)
            repo = ReportInputRepository(session, self.tenant_id)
            row = await repo.by_id(fact_id)
            if row is None:
                raise ValueError("report_input_fact_unavailable")
            await repo.account(row.account_id)
            (result,) = await repo.read_many([row])
            return result

    async def receipt(self, request_id):
        async with self.manager.session() as session:
            await require_report_input_storage(session)
            repo = ReportInputRepository(session, self.tenant_id)
            row = await repo.receipt(request_id)
            if row is None:
                raise ValueError("report_input_receipt_unavailable")
            await repo.account(row.account_id)
            return checked_receipt(row, self.tenant_id)

    def _encode_cursor(self, value):
        raw = value.model_dump_json().encode()
        return (
            base64.urlsafe_b64encode(raw).decode()
            + "."
            + hmac.new(
                self.cursor_key, b"report-input-cursor-v1:" + raw, hashlib.sha256
            ).hexdigest()
        )

    def _decode_cursor(self, token):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise ValueError()
            body, signature = token.split(".")
            raw = base64.b64decode(body, altchars=b"-_", validate=True)
            expected = hmac.new(
                self.cursor_key, b"report-input-cursor-v1:" + raw, hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError()
            return ReportInputCursor.model_validate_json(raw)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as error:
            raise ValueError("report_input_cursor_invalid") from error

    async def page(self, account_id, *, as_of=None, known_as_of=None, limit=10, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("report_input_page_limit_invalid")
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
                raise ValueError("report_input_cursor_scope_mismatch")
            as_of, known_as_of = previous.as_of, previous.known_as_of
        else:
            as_of = now if as_of is None else as_of
            known_as_of = now if known_as_of is None else known_as_of
        if as_of > now or known_as_of > now:
            raise ValueError("report_input_future_cutoff")
        async with self.manager.session() as session:
            await require_report_input_storage(session)
            repo = ReportInputRepository(session, self.tenant_id)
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
                    ReportInputCursor(
                        tenant_key=body_hash(self.tenant_id),
                        account_id=account_id,
                        as_of=as_of,
                        known_as_of=known_as_of,
                        fence_sequence=fence,
                        after_sequence=visible[-1].sequence,
                    )
                )
            return ReportInputPage(
                account_id=account_id,
                as_of=as_of,
                known_as_of=known_as_of,
                items=tuple(await repo.read_many(visible)),
                next_cursor=token,
            )
