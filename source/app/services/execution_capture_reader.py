"""SQLite immutable-prefix capture; short snapshot header then fenced seek pages.

A terminal seal proves only complete reading within captured database bounds,
never complete exchange history, economic matching, equity or PnL.
"""

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime

from sqlalchemy import func, select, text

from app.core.execution_report_readiness import require_report_input_storage
from app.db.models.execution import FillFact, SpecificationFact
from app.db.models.execution_basis import BasisFact
from app.db.models.execution_cash import CashFact
from app.db.models.execution_report_inputs import ReportInputFact
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_basis import BasisRepository
from app.repositories.execution_cash import CashRepository
from app.repositories.execution_journal import JournalRepository
from app.repositories.execution_report_inputs import ReportInputRepository
from app.schemas.execution_account_boundaries import AccountDeclarationsV2, SettlementSelectionV2
from app.schemas.execution_basis import CoverageInput, PositionOpeningInput, WalletOpeningInput
from app.schemas.execution_capture import (
    CAPTURE_VERSION,
    CaptureHeader,
    CaptureReadBudgetExceeded,
    CaptureSeal,
    CompleteExecutionCapture,
    FactChunk,
    ReadFences,
    ReconstructionReadPlan,
)
from app.schemas.execution_import import SpecificationInput, body_hash, canonical
from app.schemas.execution_report_inputs import (
    DeclarationFact,
    DirectFXFact,
    MarkFact,
    SettlementSelectionFact,
)
from app.services.execution_capture_integrity import verify_execution_capture

VERSION = CAPTURE_VERSION


def encoded_size(value):
    return len(json.dumps(canonical(value), ensure_ascii=True, separators=(",", ":")).encode())


async def selected(repo, model, ids, account, known_at, fence, consume):
    keys, result = sorted(set(ids)), {}
    # A published context fact can be close to the journal's 2 MiB limit.
    # Eight records bound transient memory; 200 is only the SQL bind ceiling.
    for offset in range(0, len(keys), 8):
        wanted = keys[offset : offset + 8]
        rows = list(
            await repo.session.scalars(
                select(model).where(
                    model.tenant_id == repo.tenant_id,
                    model.account_id == account,
                    model.fact_id.in_(wanted),
                    model.known_at <= known_at,
                    model.sequence <= fence,
                )
            )
        )
        if len(rows) != len(wanted):
            raise ValueError("capture_selected_fact_unavailable")
        for row in await repo.read_many(rows):
            consume(row)
            result[row.fact_id] = row
    return result


class ReconstructionCaptureReader:
    def __init__(
        self,
        manager,
        tenant_id,
        *,
        clock=None,
        page_size=200,
        max_facts=1000000,
        max_bytes=64 * 1024 * 1024,
    ):
        identity(tenant_id)
        if type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError("capture_page_size_invalid")
        if (
            type(max_facts) is not int
            or max_facts < 0
            or type(max_bytes) is not int
            or max_bytes < 1
        ):
            raise ValueError("capture_budget_invalid")
        self.manager, self.tenant_id = manager, tenant_id
        self.clock, self.page_size = clock or (lambda: datetime.now(UTC)), page_size
        self.max_facts, self.max_bytes = max_facts, max_bytes

    async def capture(self, plan, *, max_materialized_facts=100000):
        """Materialize only a fully sealed server read within the current kernel budget.

        The separately available stream can read larger histories with bounded
        pages. Current tuple-based economic kernels cannot accept such a prefix
        as a full account; fail before returning a complete materialized object.
        """
        if type(max_materialized_facts) is not int or max_materialized_facts < 0:
            raise ValueError("capture_materialization_limit_invalid")
        stream = self.stream(plan)
        header, seal, fills, cash = None, None, [], []
        digest, cash_started = None, False
        try:
            async for packet in stream:
                if seal is not None:
                    raise ValueError("capture_packet_after_seal")
                if isinstance(packet, CaptureHeader):
                    if header is not None or fills or cash:
                        raise ValueError("capture_header_order_invalid")
                    header = packet
                    digest = header.header_hash
                elif isinstance(packet, FactChunk):
                    if header is None or packet.kind not in {"FILLS", "CASH"}:
                        raise ValueError("capture_chunk_scope_invalid")
                    if not packet.facts or (packet.kind == "FILLS" and cash_started):
                        raise ValueError("capture_chunk_order_invalid")
                    if packet.kind == "CASH":
                        cash_started = True
                    if packet.digest_before != digest:
                        raise ValueError("capture_chunk_digest_mismatch")
                    for fact in packet.facts:
                        digest = body_hash((digest, packet.kind, fact))
                    if packet.digest_after != digest:
                        raise ValueError("capture_chunk_digest_mismatch")
                    if len(fills) + len(cash) + len(packet.facts) > max_materialized_facts:
                        rows = fills if packet.kind == "FILLS" else cash
                        raise CaptureReadBudgetExceeded(
                            header.header_hash,
                            "MATERIALIZATION",
                            rows[-1].sequence if rows else 0,
                            header.fences.fills if packet.kind == "FILLS" else header.fences.cash,
                            {"FILLS": len(fills), "CASH": len(cash)},
                        )
                    (fills if packet.kind == "FILLS" else cash).extend(packet.facts)
                elif isinstance(packet, CaptureSeal):
                    seal = packet
                else:
                    raise ValueError("capture_packet_type_invalid")
            if header is None or seal is None:
                raise ValueError("capture_complete_seal_required")
            return verify_execution_capture(
                CompleteExecutionCapture(header, tuple(fills), tuple(cash), seal)
            )
        finally:
            await stream.aclose()

    async def header(self, plan):
        if not isinstance(plan, ReconstructionReadPlan):
            raise ValueError("capture_read_plan_required")
        plan = ReconstructionReadPlan.model_validate(canonical(plan))
        now = self.clock()
        utc(now)
        if plan.known_as_of > now:
            raise ValueError("capture_future_knowledge_cutoff")
        context_bytes = encoded_size(plan)
        context_key = "unsealed-context:" + body_hash(plan)

        def consume(value):
            nonlocal context_bytes
            context_bytes += encoded_size(value)
            if context_bytes > self.max_bytes:
                raise CaptureReadBudgetExceeded(
                    context_key, "CONTEXT", 0, 0, {"FILLS": 0, "CASH": 0}
                )

        consume(())
        async with self.manager.session() as session:
            if session.bind.dialect.name != "sqlite":
                raise ValueError("capture_snapshot_dialect_unsupported")
            # aiosqlite's legacy transaction control does NOT start a real
            # snapshot for SELECT alone. This owned read session starts BEGIN
            # before its first read; WAL writers can continue. No writer lock,
            # DDL, schema auto-repair or user database copy is performed.
            await session.execute(text("BEGIN"))
            await require_report_input_storage(session)
            journal = JournalRepository(session, self.tenant_id)
            await journal.account(plan.account_id)
            models = (FillFact, CashFact, BasisFact, ReportInputFact)
            query = select(
                *(
                    select(func.coalesce(func.max(model.sequence), 0))
                    .where(
                        model.tenant_id == self.tenant_id,
                        model.account_id == plan.account_id,
                        model.known_at <= plan.known_as_of,
                    )
                    .scalar_subquery()
                    for model in models
                )
            )
            fences = ReadFences(*(await session.execute(query)).one())
            report_ids = (
                plan.declaration_fact_id,
                *plan.selection_fact_ids,
                *plan.valuation_fact_ids,
            )
            reports = await selected(
                ReportInputRepository(session, self.tenant_id),
                ReportInputFact,
                report_ids,
                plan.account_id,
                plan.known_as_of,
                fences.report_inputs,
                consume,
            )
            declaration = reports[plan.declaration_fact_id]
            if not isinstance(declaration.fact, DeclarationFact) or not isinstance(
                declaration.fact.declarations, AccountDeclarationsV2
            ):
                raise ValueError("capture_v2_declaration_required")
            data = declaration.fact.declarations
            if (
                data.universe.from_exclusive != plan.period_start
                or data.universe.through_inclusive < plan.period_end
            ):
                raise ValueError("capture_declaration_period_uncovered")
            selections = tuple(reports[key] for key in sorted(plan.selection_fact_ids))
            if any(
                not isinstance(row.fact, SettlementSelectionFact)
                or not isinstance(row.fact.selection, SettlementSelectionV2)
                for row in selections
            ):
                raise ValueError("capture_v2_selection_required")
            if any(
                row.fact.selection.from_exclusive < data.claims_opening.effective_at
                or row.fact.selection.through_inclusive > plan.period_end
                for row in selections
            ):
                raise ValueError("capture_selection_period_uncovered")
            valuations = tuple(reports[key] for key in sorted(plan.valuation_fact_ids))
            if any(not isinstance(row.fact, (DirectFXFact, MarkFact)) for row in valuations):
                raise ValueError("capture_valuation_kind_invalid")
            position_ids = set(plan.additional_position_fact_ids) | {
                row.position_basis_fact_id for row in data.economic_conventions
            }
            wallet_id = data.wallet_semantics.wallet_fact_id
            if (
                wallet_id in position_ids
                or wallet_id in plan.coverage_fact_ids
                or position_ids & set(plan.coverage_fact_ids)
            ):
                raise ValueError("capture_basis_role_overlap")
            basis_ids = {wallet_id, *position_ids, *plan.coverage_fact_ids}
            bases = await selected(
                BasisRepository(session, self.tenant_id),
                BasisFact,
                basis_ids,
                plan.account_id,
                plan.known_as_of,
                fences.basis,
                consume,
            )
            wallet = bases[wallet_id]
            positions = tuple(bases[key] for key in sorted(position_ids))
            coverage = tuple(bases[key] for key in sorted(plan.coverage_fact_ids))
            if (
                not isinstance(wallet.fact, WalletOpeningInput)
                or any(not isinstance(row.fact, PositionOpeningInput) for row in positions)
                or any(not isinstance(row.fact, CoverageInput) for row in coverage)
            ):
                raise ValueError("capture_basis_kind_invalid")
            if wallet.fact.effective_at > plan.period_start or any(
                row.fact.effective_at > plan.period_start for row in positions
            ):
                raise ValueError("capture_basis_after_period_start")
            specifications = []
            spec_ids = sorted(data.universe.spec_ids)
            for offset in range(0, len(spec_ids), 200):
                batch = spec_ids[offset : offset + 200]
                rows = list(
                    await session.scalars(
                        select(SpecificationFact).where(
                            SpecificationFact.tenant_id == self.tenant_id,
                            SpecificationFact.spec_id.in_(batch),
                            SpecificationFact.known_at <= plan.known_as_of,
                        )
                    )
                )
                if len(rows) != len(batch):
                    raise ValueError("capture_specification_unavailable")
                for row in rows:
                    spec = SpecificationInput.model_validate(row.payload)
                    if row.spec_id != spec.spec_id or row.body_hash != body_hash(spec):
                        raise ValueError("capture_specification_corrupt")
                    consume(spec)
                    specifications.append(spec)
            cash_after = min(wallet.fact.effective_at, data.claims_opening.effective_at)
            fills_after = min((plan.period_start, *(row.fact.effective_at for row in positions)))
            header = CaptureHeader(
                VERSION,
                plan.account_id,
                now,
                plan,
                fences,
                declaration,
                selections,
                wallet,
                positions,
                coverage,
                valuations,
                tuple(sorted(specifications, key=lambda row: row.spec_id)),
                fills_after,
                cash_after,
                "",
            )
        # Context is bounded and fully detached before yielding to a potentially
        # slow consumer. No SQL read transaction survives an async yield.
        return replace(header, header_hash=body_hash(asdict(header)))

    async def stream(self, plan):
        header = await self.header(plan)
        digest = header.header_hash
        size = encoded_size(asdict(header))
        counts = {"FILLS": 0, "CASH": 0}
        if size > self.max_bytes:
            raise CaptureReadBudgetExceeded(header.header_hash, "CONTEXT", 0, 0, counts.copy())
        yield header
        for kind, model, lower, fence, stamp in (
            ("FILLS", FillFact, header.fills_after, header.fences.fills, FillFact.executed_at),
            ("CASH", CashFact, header.cash_after, header.fences.cash, CashFact.effective_at),
        ):
            after = 0
            while True:
                async with self.manager.session() as session:
                    rows = list(
                        await session.scalars(
                            select(model)
                            .where(
                                model.tenant_id == self.tenant_id,
                                model.account_id == header.account_id,
                                model.known_at <= header.plan.known_as_of,
                                stamp > lower,
                                stamp <= header.plan.period_end,
                                model.sequence > after,
                                model.sequence <= fence,
                            )
                            .order_by(model.sequence)
                            .limit(self.page_size)
                        )
                    )
                    if kind == "FILLS":
                        facts = tuple(JournalRepository.read_fact(row) for row in rows)
                    else:
                        repo = CashRepository(session, self.tenant_id)
                        facts = tuple(repo.read(row) for row in rows)
                if not facts:
                    break
                next_size = size + sum(encoded_size(row) for row in facts)
                if sum(counts.values()) + len(facts) > self.max_facts or next_size > self.max_bytes:
                    raise CaptureReadBudgetExceeded(
                        header.header_hash, kind, after, fence, counts.copy()
                    )
                previous = digest
                for row in facts:
                    digest = body_hash((digest, kind, row))
                counts[kind] += len(facts)
                size = next_size
                after = rows[-1].sequence
                yield FactChunk(kind, facts, previous, digest)
        yield CaptureSeal(header.header_hash, digest, counts["FILLS"], counts["CASH"], size)
