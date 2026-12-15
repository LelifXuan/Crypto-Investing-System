"""Inspect execution storage and a selected sealed read. Never import, value or publish."""

import argparse
import asyncio
import json
import sqlite3
import sys
from collections import Counter
from contextlib import asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import Field, ValidationError
from sqlalchemy import event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.execution_basis_readiness import basis_state
from app.core.execution_cash_readiness import cash_state
from app.core.execution_equity_report_readiness import equity_report_state
from app.core.execution_readiness import execution_state
from app.core.execution_report_readiness import report_input_state
from app.core.execution_statement_readiness import statement_state
from app.schemas.execution_capture import CaptureReadBudgetExceeded, ReconstructionReadPlan
from app.schemas.execution_import import Identifier, LedgerDTO
from app.services.execution_basis_coverage import assess_selected_coverage
from app.services.execution_capture_reader import ReconstructionCaptureReader


class InspectionRequest(LedgerDTO):
    tenant_id: Identifier
    instrument_id: Identifier
    reporting_currency: Identifier
    plan: ReconstructionReadPlan
    # Each key is a spec id (fills) or native currency (cash). Do not infer
    # required sources from whatever happened to be returned by the capture.
    fill_sources: dict[Identifier, tuple[Identifier, ...]] = Field(
        default_factory=dict, max_length=1000
    )
    cash_sources: dict[Identifier, tuple[Identifier, ...]] = Field(
        default_factory=dict, max_length=200
    )


@asynccontextmanager
async def readonly_manager(database):
    # Do not call DatabaseManager.connect(): it configures the user's WAL.
    # mode=ro is also needed when connecting to an as-yet missing database.
    path = Path(database).resolve(strict=True)
    if not path.is_file():
        raise ValueError("database_not_file")
    engine = create_async_engine(
        "sqlite+aiosqlite:///" + path.as_uri() + "?mode=ro&uri=true",
        poolclass=NullPool,
        hide_parameters=True,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def query_only(connection, _):
        with closing(connection.cursor()) as cursor:
            cursor.execute("PRAGMA query_only=ON")

    try:
        yield SimpleNamespace(session=async_sessionmaker(engine, autoflush=False))
    finally:
        await engine.dispose()


async def storage_states(manager):
    async with manager.session() as session:
        await session.execute(text("BEGIN"))
        checks = {
            "ledger": execution_state,
            "cash": cash_state,
            "basis": basis_state,
            "statements": statement_state,
            "report_inputs": report_input_state,
            "equity_reports": equity_report_state,
        }
        return {key: await check(session) for key, check in checks.items()}


def _coverage(header, stream, requested, scopes):
    """Report only explicit source claims, never a source certification."""
    if set(requested) - scopes:
        raise ValueError("scope_not_declared")
    results = []
    for key, sources in requested.items():
        claims = [
            row
            for row in header.coverage
            if row.fact.stream == stream
            and (row.fact.spec_id if stream == "FILLS" else row.fact.currency) == key
            and row.fact.source in sources
        ]
        assessment = assess_selected_coverage(
            claims,
            account_id=header.account_id,
            stream=stream,
            scope_id=key,
            required_sources=sources,
            from_exclusive=header.plan.period_start,
            through_inclusive=header.plan.period_end,
            known_as_of=header.plan.known_as_of,
        )
        gaps = {item.source: len(item.gaps) for item in assessment.sources}
        results.append(
            {
                "declared_for_interval": assessment.declarations_cover_interval,
                # Match input order without writing private source labels to logs.
                "gap_counts_by_source": [gaps[name] for name in sources],
            }
        )
    return {"unassessed_scopes": len(scopes - set(requested)), "requested_scopes": results}


def inventory(capture, request):
    header = capture.header
    plan = header.plan
    declaration = header.declaration.fact.declarations
    instrument = request.instrument_id
    specs = {row.spec_id for row in header.specifications if row.instrument_id == instrument}
    if not specs:
        raise ValueError("instrument_outside_declaration")

    # Reader may start before period_start to reconstruct older opening bases.
    # Reapply the requested (start,end] window before counting period activity.
    start, end = plan.period_start, plan.period_end
    fills = [row for row in capture.fills if start < row.fill.executed_at <= end]
    product = [row for row in fills if row.specification.instrument_id == instrument]
    cash = [row.event for row in capture.cash_events if start < row.event.effective_at <= end]
    kinds = Counter(row.kind for row in cash)
    scopes = Counter(row.transfer_scope for row in cash if row.kind == "TRANSFER")
    currencies = set(declaration.universe.currencies)
    quotes = [r.fact for r in header.valuations]

    def quotes_at(stamp):
        # Two quotes for one currency cannot fill a gap in another currency.
        native = currencies - {request.reporting_currency}
        marks = Counter(
            q.spec_id
            for q in quotes
            if q.kind == "MARK_QUOTE" and q.spec_id in specs and q.price_at == stamp
        )
        fx = Counter(
            q.currency
            for q in quotes
            if q.kind == "FX_QUOTE"
            and q.price_at == stamp
            and q.currency in native
            and q.reporting_currency == request.reporting_currency
        )
        return {
            "product_marks": sum(marks.values()),
            "specs_without_mark": len(specs - marks.keys()),
            "specs_with_multiple_marks": sum(n > 1 for n in marks.values()),
            "direct_fx": sum(fx.values()),
            "currencies_without_direct_fx": len(native - fx.keys()),
            "currencies_with_multiple_fx": sum(n > 1 for n in fx.values()),
        }

    # Cash remains account-scoped. A wallet movement without instrument_id
    # cannot be assigned to this product merely because it traded that day.
    return {
        "capture_version": header.version,
        "period_start_exclusive": start.isoformat(),
        "period_end_inclusive": end.isoformat(),
        "known_as_of": plan.known_as_of.isoformat(),
        "read_complete": capture.seal.read_complete,
        "sealed_rows": {"fills": capture.seal.fill_count, "cash": capture.seal.cash_count},
        "product": {
            "specifications": len(specs),
            "position_bases": sum(
                row.fact.specification.spec_id in specs for row in header.positions
            ),
            "fills": len(product),
            "fills_outside_declared_specs": sum(
                r.specification.spec_id not in specs for r in product
            ),
            "specs_without_position_basis": len(
                specs - {r.fact.specification.spec_id for r in header.positions}
            ),
            "fee_rows_with_product_tag": sum(
                e.kind == "FEE" and e.instrument_id == instrument for e in cash
            ),
            "funding_rows_with_product_tag": sum(
                e.kind == "FUNDING" and e.instrument_id == instrument for e in cash
            ),
            "fill_coverage": _coverage(header, "FILLS", request.fill_sources, specs),
        },
        "account": {
            "fills": len(fills),
            "opening_wallet_at": header.wallet.fact.effective_at.isoformat(),
            "wallet_scope": declaration.wallet_semantics.balance_scope,
            "positions_complete_claim": declaration.universe.positions_complete,
            "currencies_complete_claim": declaration.universe.currencies_complete,
            "cash_outside_declared_currencies": sum(row.currency not in currencies for row in cash),
            "wallet_currencies_complete_claim": header.wallet.fact.complete_currency_set,
            "liability_scope": declaration.wallet_semantics.liability_scope,
            "liabilities_complete_claim": declaration.wallet_semantics.liabilities_complete,
            "cash_counts": {
                kind: kinds[kind] for kind in ("FEE", "FUNDING", "TRANSFER", "SETTLEMENT")
            },
            "fee_currencies": len({e.currency for e in cash if e.kind == "FEE"}),
            "transfers": {k: scopes[k] for k in ("EXTERNAL", "INTERNAL", "UNKNOWN")},
            "cash_coverage": _coverage(header, "CASH", request.cash_sources, currencies),
        },
        "endpoint_quotes": {"start": quotes_at(start), "end": quotes_at(end)},
        "slippage_benchmark": "not_in_capture",
    }


async def inspect(database, request=None):
    async with readonly_manager(database) as manager:
        states = await storage_states(manager)
        report = {
            "storage": states,
            "source_coverage_verified": False,
            "financial_result": "not_computed",
        }
        if states["report_inputs"] != "ready":
            required = ("ledger", "cash", "basis", "report_inputs")
            blocked = [name for name in required if states[name] != "ready"]
            return dict(report, status="storage_unavailable", first_unavailable=blocked[0])
        if request is None:
            return dict(report, status="storage_only")
        reader = ReconstructionCaptureReader(manager, request.tenant_id)
        try:
            capture = await reader.capture(request.plan)
            data = inventory(capture, request)
        except CaptureReadBudgetExceeded:
            return dict(report, status="capture_budget_exceeded")
        except ValueError as error:
            # Deliberate allow-list: validation errors can include raw private inputs.
            reason = str(error)
            if reason not in {
                "capture_selected_fact_unavailable",
                "ledger_account_unavailable",
                "capture_future_knowledge_cutoff",
                "capture_v2_declaration_required",
                "capture_declaration_period_uncovered",
                "instrument_outside_declaration",
                "scope_not_declared",
                "coverage_required_sources_explicit_unique",
            }:
                reason = "unverified_input"
            return dict(report, status="capture_blocked", reason=reason)
        return dict(report, status="inspected", inventory=data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument(
        "--request", type=Path, help="Optional private JSON with explicit plan references"
    )
    args = parser.parse_args(argv)
    try:
        request = (
            InspectionRequest.model_validate_json(args.request.read_bytes())
            if args.request
            else None
        )
        result = asyncio.run(inspect(args.database, request))
    except ValidationError:
        result = {"status": "invalid_request"}
    except (ValueError, OSError, sqlite3.Error, SQLAlchemyError):
        result = {"status": "read_failed"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("inspected", "storage_only") else 2


if __name__ == "__main__":
    raise SystemExit(main())
