"""Tenant-scoped execution journal. No account network calls or order authority."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import ValidationError

from app.api.dependencies import CurrentUser, get_current_user, require_roles
from app.api.v1.endpoints.execution_basis import router as basis_router
from app.api.v1.endpoints.execution_cash import router as cash_router
from app.api.v1.endpoints.execution_equity import router as equity_router
from app.api.v1.endpoints.execution_report_inputs import router as report_inputs_router
from app.api.v1.endpoints.execution_statements import router as statement_router
from app.core.db import db_manager
from app.core.execution_readiness import execution_state
from app.schemas.execution_api import (
    AccountRegistration,
    AccountRegistrationReceipt,
    ExecutionAccountPage,
    ExecutionFillPage,
)
from app.schemas.execution_import import FillImport, FillReceipt, StoredFill
from app.services.execution_accounts import ExecutionAccountService
from app.services.execution_journal import FillJournalService

router = APIRouter(prefix="/execution", tags=["execution-management"])
router.include_router(statement_router)
router.include_router(cash_router)
router.include_router(basis_router)
router.include_router(report_inputs_router)
router.include_router(equity_router)
read_role = require_roles("admin", "trader", "analyst", "viewer")
write_role = require_roles("admin", "trader", "analyst")


def clock():
    return datetime.now(UTC)


def journal(user: CurrentUser = Depends(get_current_user)):
    return FillJournalService(db_manager, user.tenant_id, actor_id=user.user_id, clock=clock)


def accounts(user: CurrentUser = Depends(get_current_user)):
    return ExecutionAccountService(db_manager, user.tenant_id, actor_id=user.user_id, clock=clock)


async def ensure_ready():
    async with db_manager.session() as session:
        state = await execution_state(session)
    if state != "ready":
        raise HTTPException(503, detail="ledger_schema_" + state)


async def checked(operation):
    try:
        return await operation
    except ValidationError as error:
        raise HTTPException(503, detail="ledger_persisted_payload_invalid") from error
    except ValueError as error:
        code = str(error)
        if code in {
            "ledger_account_unavailable",
            "ledger_fill_unavailable",
            "ledger_receipt_unavailable",
            "ledger_instrument_unavailable",
            "ledger_tenant_unavailable",
        }:
            status = 404
        elif code in {"ledger_request_identity_conflict", "ledger_account_metadata_drift"}:
            status = 409
        elif code.startswith("ledger_persisted_") or code in {
            "ledger_ingestion_clock_regressed",
            "ledger_account_guard_unavailable",
        }:
            status = 503
        elif code in {
            "ledger_history_limit_invalid",
            "ledger_history_future_cutoff",
            "ledger_history_cursor_invalid",
            "ledger_execution_in_future",
            "ledger_utc_required",
        }:
            status = 422
        else:
            raise
        raise HTTPException(status, detail=code) from error


@router.get(
    "/accounts",
    response_model=ExecutionAccountPage,
    responses={503: {"description": "Persisted account registration is inconsistent"}},
)
async def list_accounts(
    response: Response,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, max_length=200),
    service: ExecutionAccountService = Depends(accounts),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.list(limit=limit, after=cursor))


@router.post(
    "/accounts",
    response_model=AccountRegistrationReceipt,
    status_code=201,
    responses={
        409: {"description": "Request identity was reused with different content"},
        503: {
            "description": (
                "Account registration is inconsistent or its SQLite guard is not installed"
            )
        },
    },
)
async def register_account(
    request: AccountRegistration,
    service: ExecutionAccountService = Depends(accounts),
    _user: CurrentUser = Depends(write_role),
):
    return await checked(service.register(request))


@router.post(
    "/fills",
    response_model=FillReceipt,
    status_code=201,
    responses={
        200: {"model": FillReceipt},
        409: {"model": FillReceipt},
        503: {"description": "Execution schema unavailable or persisted facts inconsistent"},
    },
)
async def append_fill(
    request: FillImport,
    response: Response,
    service: FillJournalService = Depends(journal),
    _user: CurrentUser = Depends(write_role),
):
    await ensure_ready()
    result = await checked(service.append(request))
    response.status_code = {"created": 201, "duplicate": 200, "conflict": 409}[result.status]
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/fills", response_model=ExecutionFillPage)
async def list_fills(
    response: Response,
    account_id: str = Query(min_length=1, max_length=200),
    as_of: datetime | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, max_length=1500),
    service: FillJournalService = Depends(journal),
    _user: CurrentUser = Depends(read_role),
):
    await ensure_ready()
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.page(account_id, as_of=as_of, cursor=cursor, limit=limit))


@router.get("/fills/{fact_id}", response_model=StoredFill)
async def get_fill(
    response: Response,
    fact_id: str = Path(min_length=1, max_length=200),
    service: FillJournalService = Depends(journal),
    _user: CurrentUser = Depends(read_role),
):
    await ensure_ready()
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.get(fact_id))


@router.get("/import-receipts/{request_id}", response_model=FillReceipt)
async def get_receipt(
    request_id: UUID,
    response: Response,
    service: FillJournalService = Depends(journal),
    _user: CurrentUser = Depends(read_role),
):
    await ensure_ready()
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.get_receipt(request_id))
