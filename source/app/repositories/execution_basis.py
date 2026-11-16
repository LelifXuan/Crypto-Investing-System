"""Tenant-scoped basis reads with redundant-column/child/spec integrity checks."""

from collections import defaultdict

from pydantic import TypeAdapter
from sqlalchemy import func, select, tuple_

from app.db.models.execution import SpecificationFact
from app.db.models.execution_basis import (
    BasisEvidence,
    BasisFact,
    BasisImportRecord,
    PositionLot,
    WalletBalance,
)
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_basis import (
    BasisImport,
    CoverageInput,
    PositionOpeningInput,
    WalletOpeningInput,
)
from app.schemas.execution_basis_api import BasisReceipt, PublishedBasis, effective_at
from app.schemas.execution_import import SpecificationInput, body_hash, canonical

FACT_ADAPTER = TypeAdapter(PositionOpeningInput | WalletOpeningInput | CoverageInput)


def identity_key(item):
    return item.coverage_id if isinstance(item, CoverageInput) else item.basis_id


def economic_values(item):
    values = canonical(item)
    if isinstance(item, WalletOpeningInput):
        values["balances"].sort(key=lambda value: value["currency"])
    return values


def identifier(tenant, item):
    return "ledger-basis:" + body_hash(
        (tenant, item.source, item.account_id, item.kind, identity_key(item))
    )


def scope_columns(item):
    position = isinstance(item, PositionOpeningInput)
    coverage = isinstance(item, CoverageInput)
    return dict(
        kind=item.kind,
        source=item.source,
        account_id=item.account_id,
        identity_key=identity_key(item),
        effective_at=effective_at(item),
        through_at=item.through_inclusive if coverage else None,
        spec_id=item.specification.spec_id if position else item.spec_id if coverage else None,
        currency=item.currency if coverage else None,
        complete_currency_set=item.complete_currency_set
        if isinstance(item, WalletOpeningInput)
        else None,
    )


def checked_receipt(row, tenant):
    request = BasisImport.model_validate(row.request_payload)
    result = BasisReceipt.model_validate(row.result_payload)
    if not (
        row.tenant_id == tenant
        and str(request.request_id) == row.request_id
        and request.request_id == result.request_id
        and request.fact.account_id == row.account_id
        and body_hash(request) == row.request_hash
        and body_hash(row.request_payload) == row.request_hash
        and body_hash(result) == row.result_hash
        and body_hash(row.result_payload) == row.result_hash
        and result.accepted_at == stored_utc(row.known_at)
        and result.recorded_by == row.recorded_by
        and (result.fact_id is None or result.fact_id == identifier(tenant, request.fact))
    ):
        raise ValueError("basis_persisted_receipt_corrupt")
    return result


class BasisRepository(JournalRepository):
    async def receipt(self, request_id):
        return await self.session.get(BasisImportRecord, (self.tenant_id, str(request_id)))

    async def basis(self, item):
        return await self.session.scalar(
            select(BasisFact).where(
                BasisFact.tenant_id == self.tenant_id,
                BasisFact.source == item.source,
                BasisFact.account_id == item.account_id,
                BasisFact.kind == item.kind,
                BasisFact.identity_key == identity_key(item),
            )
        )

    async def by_id(self, fact_id):
        return await self.session.scalar(
            select(BasisFact).where(
                BasisFact.tenant_id == self.tenant_id,
                BasisFact.fact_id == fact_id,
            )
        )

    async def latest_known(self, account_id):
        return await self.session.scalar(
            select(func.max(BasisImportRecord.known_at)).where(
                BasisImportRecord.tenant_id == self.tenant_id,
                BasisImportRecord.account_id == account_id,
            )
        )

    async def read_many(self, rows):
        if not rows:
            return []
        ids = [row.fact_id for row in rows]
        balances, lots = defaultdict(list), defaultdict(list)
        for child in await self.session.scalars(
            select(WalletBalance)
            .where(WalletBalance.fact_id.in_(ids))
            .order_by(WalletBalance.fact_id, WalletBalance.currency)
        ):
            balances[child.fact_id].append((child.currency, child.amount))
        for child in await self.session.scalars(
            select(PositionLot)
            .where(PositionLot.fact_id.in_(ids))
            .order_by(PositionLot.fact_id, PositionLot.fifo_order)
        ):
            lots[child.fact_id].append(
                (child.fifo_order, child.lot_id, child.signed_quantity, child.entry_price)
            )
        spec_ids = {row.spec_id for row in rows if row.spec_id is not None}
        specs = (
            {
                row.spec_id: row
                for row in await self.session.scalars(
                    select(SpecificationFact).where(
                        SpecificationFact.tenant_id == self.tenant_id,
                        SpecificationFact.spec_id.in_(spec_ids),
                    )
                )
            }
            if spec_ids
            else {}
        )
        origins = {
            row.request_id: row
            for row in await self.session.scalars(
                select(BasisImportRecord).where(
                    BasisImportRecord.tenant_id == self.tenant_id,
                    BasisImportRecord.request_id.in_({row.origin_request_id for row in rows}),
                )
            )
        }
        origin_commands = {}
        for key, origin in origins.items():
            checked_receipt(origin, self.tenant_id)
            origin_commands[key] = BasisImport.model_validate(origin.request_payload)
        evidence_keys = [
            (
                row.fact_id,
                origin_commands[row.origin_request_id].evidence.document_sha256,
                origin_commands[row.origin_request_id].evidence.row_reference,
            )
            for row in rows
            if row.origin_request_id in origin_commands
        ]
        evidence = (
            {
                (row.fact_id, row.document_sha256, row.row_reference): row
                for row in await self.session.scalars(
                    select(BasisEvidence).where(
                        tuple_(
                            BasisEvidence.fact_id,
                            BasisEvidence.document_sha256,
                            BasisEvidence.row_reference,
                        ).in_(evidence_keys)
                    )
                )
            }
            if evidence_keys
            else {}
        )
        results = []
        for row in rows:
            item = FACT_ADAPTER.validate_python(row.payload)
            columns = scope_columns(item)
            if (
                any(
                    (
                        stored_utc(getattr(row, name))
                        if name in {"effective_at", "through_at"} and getattr(row, name) is not None
                        else getattr(row, name)
                    )
                    != value
                    for name, value in columns.items()
                )
                or row.tenant_id != self.tenant_id
                or row.fact_id != identifier(self.tenant_id, item)
                or body_hash(economic_values(item)) != row.economic_hash
                or body_hash(row.payload) != row.economic_hash
                or canonical(item) != economic_values(item)
            ):
                raise ValueError("basis_persisted_fact_corrupt")
            expected_balances = (
                [(entry.currency, entry.amount) for entry in item.balances]
                if isinstance(item, WalletOpeningInput)
                else []
            )
            expected_lots = (
                [
                    (index, entry.lot_id, entry.signed_quantity, entry.entry_price)
                    for index, entry in enumerate(item.lots)
                ]
                if isinstance(item, PositionOpeningInput)
                else []
            )
            if balances[row.fact_id] != expected_balances or lots[row.fact_id] != expected_lots:
                raise ValueError("basis_persisted_children_corrupt")
            origin = origins.get(row.origin_request_id)
            if origin is None:
                raise ValueError("basis_origin_receipt_missing")
            command = origin_commands[row.origin_request_id]
            receipt = checked_receipt(origin, self.tenant_id)
            proof = evidence.get(
                (row.fact_id, command.evidence.document_sha256, command.evidence.row_reference)
            )
            if (
                receipt.status != "created"
                or receipt.fact_id != row.fact_id
                or receipt.accepted_at != stored_utc(row.known_at)
                or receipt.recorded_by != row.recorded_by
                or body_hash(economic_values(command.fact)) != row.economic_hash
                or proof is None
                or stored_utc(proof.known_at) != stored_utc(row.known_at)
                or proof.recorded_by != row.recorded_by
            ):
                raise ValueError("basis_origin_provenance_corrupt")
            if row.spec_id is not None:
                spec = specs.get(row.spec_id)
                if spec is None:
                    raise ValueError("basis_persisted_spec_missing")
                terms = SpecificationInput.model_validate(spec.payload)
                if (
                    terms.spec_id != row.spec_id
                    or body_hash(terms) != spec.body_hash
                    or stored_utc(spec.known_at) > stored_utc(row.known_at)
                ):
                    raise ValueError("basis_persisted_spec_corrupt")
                if isinstance(item, PositionOpeningInput) and item.specification != terms:
                    raise ValueError("basis_persisted_spec_corrupt")
            results.append(
                PublishedBasis(
                    fact_id=row.fact_id,
                    sequence=row.sequence,
                    fact=item,
                    economic_hash=row.economic_hash,
                    known_at=stored_utc(row.known_at),
                    recorded_by=row.recorded_by,
                    origin_request_id=row.origin_request_id,
                    origin_evidence=command.evidence,
                )
            )
        return results

    def scope(self, account_id, as_of, known_as_of):
        return (
            BasisFact.tenant_id == self.tenant_id,
            BasisFact.account_id == account_id,
            BasisFact.effective_at <= as_of,
            BasisFact.known_at <= known_as_of,
        )

    async def fence(self, account_id, as_of, known_as_of):
        return await self.session.scalar(
            select(func.coalesce(func.max(BasisFact.sequence), 0)).where(
                *self.scope(account_id, as_of, known_as_of)
            )
        )

    async def page(self, account_id, as_of, known_as_of, fence, after, limit):
        return list(
            await self.session.scalars(
                select(BasisFact)
                .where(
                    *self.scope(account_id, as_of, known_as_of),
                    BasisFact.sequence <= fence,
                    BasisFact.sequence > after,
                )
                .order_by(BasisFact.sequence)
                .limit(limit)
            )
        )
