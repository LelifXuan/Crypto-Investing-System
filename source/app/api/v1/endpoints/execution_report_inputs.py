"""Immutable report prerequisites; no inferred account result or automatic DDL."""

import logging
import secrets
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, get_current_user, require_roles
from app.core.db import db_manager
from app.schemas.execution_report_inputs import (
    PublishedReportInput,
    ReportInputAPIError,
    ReportInputImport,
    ReportInputPage,
    ReportInputReceipt,
)
from app.services.execution_report_inputs import ReportInputJournalService

router = APIRouter(
    prefix="/report-inputs",
    tags=["execution-report-inputs"],
    responses={status: {"model": ReportInputAPIError} for status in (401, 403, 404, 422, 503)},
)
read_role = require_roles("admin", "trader", "analyst", "viewer")
write_role = require_roles("admin", "trader", "analyst")
logger = logging.getLogger(__name__)
# SQLite execution is single-process. Cursor integrity survives HTTP requests,
# not a service restart. A restart requires a fresh first page, never a new row.
_cursor_key = secrets.token_bytes(32)


def clock():
    return datetime.now(UTC)


def report_input_journal(user: CurrentUser = Depends(get_current_user)):
    return ReportInputJournalService(
        db_manager, user.tenant_id, actor_id=user.user_id, cursor_key=_cursor_key, clock=clock
    )


async def checked(operation):
    try:
        return await operation
    except ValidationError:
        code, status = "report_input_persisted_payload_invalid", 503
    except SQLAlchemyError as error:
        # SQL exception parameters can contain raw financial observations. Keep
        # backend availability evidence without logging those parameter values.
        logger.warning("report_input storage unavailable: %s", type(error).__name__)
        code, status = "report_input_storage_unavailable", 503
    except ValueError as error:
        code = str(error)
        if code in {
            "ledger_account_unavailable",
            "report_input_receipt_unavailable",
            "report_input_fact_unavailable",
            "report_input_reference_unavailable",
            "ledger_instrument_unavailable",
        }:
            status = 404
        elif code == "report_input_request_identity_conflict":
            status = 409
        elif (
            code.startswith(
                (
                    "report_input_schema_",
                    "report_input_persisted_",
                    "report_input_origin_",
                    "ledger_persisted_",
                    "basis_persisted_",
                    "basis_origin_",
                    "cash_persisted_",
                )
            )
            or code == "report_input_ingestion_clock_regressed"
        ):
            status = 503
        elif code.startswith("report_input_cursor_") or code in {
            "report_input_future_cutoff",
            "report_input_page_limit_invalid",
            "report_input_fact_in_future",
            "ledger_utc_required",
            "ledger_identity_invalid",
            "report_input_reference_scope_invalid",
            "report_input_request_budget_exceeded",
            "report_input_claim_mapping_budget_exceeded",
        }:
            status = 422
        else:
            raise
    raise HTTPException(status, detail=code, headers={"Cache-Control": "no-store"})


@router.post(
    "",
    response_model=ReportInputReceipt,
    status_code=201,
    responses={
        200: {"model": ReportInputReceipt},
        409: {
            "model": ReportInputReceipt | ReportInputAPIError,
            "description": "Immutable request or account-report input identity conflict",
        },
    },
)
async def append_report_input_rows(
    request: ReportInputImport,
    response: Response,
    service: ReportInputJournalService = Depends(report_input_journal),
    _user: CurrentUser = Depends(write_role),
):
    result = await checked(service.append(request))
    response.status_code = {"created": 201, "duplicate": 200, "conflict": 409}[result.status]
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("", response_model=ReportInputPage)
async def list_report_input_rows(
    response: Response,
    account_id: str = Query(min_length=1, max_length=200),
    as_of: datetime | None = None,
    known_as_of: datetime | None = None,
    limit: int = Query(10, ge=1, le=20),
    cursor: str | None = Query(None, max_length=4096),
    service: ReportInputJournalService = Depends(report_input_journal),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(
        service.page(account_id, as_of=as_of, known_as_of=known_as_of, limit=limit, cursor=cursor)
    )


@router.get("/import-receipts/{request_id}", response_model=ReportInputReceipt)
async def get_report_input_receipt(
    request_id: UUID,
    response: Response,
    service: ReportInputJournalService = Depends(report_input_journal),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.receipt(request_id))


@router.get("/{fact_id}", response_model=PublishedReportInput)
async def get_report_input_observation(
    response: Response,
    fact_id: str = Path(min_length=1, max_length=200),
    service: ReportInputJournalService = Depends(report_input_journal),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.get(fact_id))
