"""Tenant-scoped, bounded complete cash reads for source-equity calculation."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.core.execution_report_readiness import require_report_input_storage
from app.db.models.execution_basis import BasisFact
from app.db.models.execution_cash import CashFact
from app.db.models.execution_report_inputs import ReportInputFact
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_basis import BasisRepository
from app.repositories.execution_cash import CashRepository
from app.repositories.execution_report_inputs import ReportInputRepository
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_equity_api import EquityPeriodValue
from app.schemas.execution_equity_reports import EquityCapture
from app.schemas.execution_import import canonical
from app.services.execution_equity import equity_result_values, evaluate_reported_equity_period

MAX_CASH_FACTS = 100000


def calculate_capture(capture):
    if not isinstance(capture, EquityCapture):
        raise ValueError("equity_capture_required")
    capture = EquityCapture.model_validate(capture.model_dump(mode="json"))
    return evaluate_reported_equity_period(
        capture.selection,
        start_wallet=capture.start_wallet,
        end_wallet=capture.end_wallet,
        report_inputs=capture.report_inputs,
        coverage_claims=capture.coverage_claims,
        cash_events=capture.cash_events,
    )


def equity_period_view(result):
    values = equity_result_values(result)
    values.pop("publication_status")
    return EquityPeriodValue.model_validate(values)


async def _selected(repo, model, ids, account_id):
    result = []
    ids = sorted(set(ids))
    for offset in range(0, len(ids), 200):
        batch = ids[offset : offset + 200]
        rows = list(
            await repo.session.scalars(
                select(model).where(
                    model.tenant_id == repo.tenant_id,
                    model.account_id == account_id,
                    model.fact_id.in_(batch),
                )
            )
        )
        if len(rows) != len(batch):
            raise ValueError("equity_selected_fact_unavailable")
        result.extend(await repo.read_many(rows))
    return {row.fact_id: row for row in result}


class ReportedEquityReader:
    def __init__(self, manager, tenant_id, *, clock=None):
        identity(tenant_id)
        self.manager, self.tenant_id = manager, tenant_id
        self.clock = clock or (lambda: datetime.now(UTC))

    async def evaluate(self, selection):
        return calculate_capture(await self.capture(selection))

    async def capture(self, selection, *, session=None):
        if not isinstance(selection, ReportedEquityPeriodSelection):
            raise ValueError("equity_period_selection_required")
        selection = ReportedEquityPeriodSelection.model_validate(canonical(selection))
        now = self.clock()
        utc(now)
        if selection.known_as_of > now:
            raise ValueError("equity_future_knowledge_cutoff")
        report_ids = {
            selection.start.declaration_fact_id,
            selection.end.declaration_fact_id,
            *selection.start.fx_fact_ids,
            *selection.end.fx_fact_ids,
            *(ref for flow in selection.flow_quotes for ref in flow.fx_fact_ids),
        }
        basis_ids = {
            selection.start.wallet_fact_id,
            selection.end.wallet_fact_id,
            *selection.coverage_fact_ids,
        }
        if session is None:
            async with self.manager.session() as owned:
                return await self.capture(selection, session=owned)
        else:
            # Explicit offline migrations remain the only DDL entry point.
            await require_report_input_storage(session)
            basis_repo = BasisRepository(session, self.tenant_id)
            await basis_repo.account(selection.account_id)
            bases = await _selected(basis_repo, BasisFact, basis_ids, selection.account_id)
            inputs = await _selected(
                ReportInputRepository(session, self.tenant_id),
                ReportInputFact,
                report_ids,
                selection.account_id,
            )
            cash_repo = CashRepository(session, self.tenant_id)
            # The request cannot choose which cash rows to omit. Fetch one
            # extra row to detect budget overflow and fail the ENTIRE result.
            # A bounded prefix is never misrepresented as full account history.
            rows = list(
                await session.scalars(
                    select(CashFact)
                    .where(
                        *cash_repo.scope(
                            selection.account_id, selection.period_end, selection.known_as_of
                        ),
                        CashFact.effective_at > selection.period_start,
                    )
                    .order_by(CashFact.sequence)
                    .limit(MAX_CASH_FACTS + 1)
                )
            )
            if len(rows) > MAX_CASH_FACTS:
                raise ValueError("equity_cash_read_budget_exceeded")
            cash_events = tuple(cash_repo.read(row) for row in rows)
            return EquityCapture(
                selection=selection,
                start_wallet=bases[selection.start.wallet_fact_id],
                end_wallet=bases[selection.end.wallet_fact_id],
                report_inputs=tuple(inputs.values()),
                coverage_claims=tuple(bases[ref] for ref in selection.coverage_fact_ids),
                cash_events=cash_events,
            )
