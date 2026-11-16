"""Statement assertion journal: no market orders, fills, PnL or automatic DDL."""

import logging
import secrets
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, get_current_user, require_roles
from app.core.db import db_manager
from app.schemas.execution_statement import (
    StatementAPIError,
    StatementBatchImport,
    StatementImportReceipt,
    StatementObservationPage,
    StatementObservationRead,
)
from app.services.execution_statement import StatementJournalService

router = APIRouter(
    prefix="/statement-observations",
    tags=["execution-statements"],
    responses={status: {"model": StatementAPIError} for status in (401, 403, 404, 422, 503)},
)
read_role = require_roles("admin", "trader", "analyst", "viewer")
write_role = require_roles("admin", "trader", "analyst")
logger = logging.getLogger(__name__)
# SQLite execution is single-process. Cursor integrity survives HTTP requests,
# not a service restart. A restart requires a fresh first page, never a new row.
_cursor_key = secrets.token_bytes(32)


def clock():
    return datetime.now(UTC)


def statements(user: CurrentUser = Depends(get_current_user)):
    return StatementJournalService(
        db_manager, user.tenant_id, actor_id=user.user_id, cursor_key=_cursor_key, clock=clock
    )


async def checked(operation):
    try:
        return await operation
    except ValidationError:
        code, status = "statement_persisted_payload_invalid", 503
    except SQLAlchemyError as error:
        # SQL exception parameters can contain raw financial observations. Keep
        # backend availability evidence without logging those parameter values.
        logger.warning("statement storage unavailable: %s", type(error).__name__)
        code, status = "statement_storage_unavailable", 503
    except ValueError as error:
        code = str(error)
        if code in {
            "ledger_account_unavailable",
            "statement_receipt_unavailable",
            "statement_observation_unavailable",
        }:
            status = 404
        elif code == "statement_request_identity_conflict":
            status = 409
        elif (
            code.startswith(("statement_schema_", "statement_persisted_"))
            or code == "statement_ingestion_clock_regressed"
        ):
            status = 503
        elif code.startswith("statement_cursor_") or code in {
            "statement_future_cutoff",
            "statement_page_limit_invalid",
            "statement_declared_knowledge_in_future",
            "ledger_utc_required",
            "ledger_identity_invalid",
        }:
            status = 422
        else:
            raise
    raise HTTPException(status, detail=code, headers={"Cache-Control": "no-store"})


@router.post(
    "",
    response_model=StatementImportReceipt,
    status_code=201,
    responses={
        200: {"model": StatementImportReceipt},
        409: {
            "model": StatementImportReceipt | StatementAPIError,
            "description": "Immutable request identity or reported row conflict",
        },
    },
)
async def append_statement_rows(
    request: StatementBatchImport,
    response: Response,
    service: StatementJournalService = Depends(statements),
    _user: CurrentUser = Depends(write_role),
):
    result = await checked(service.append(request))
    response.status_code = {"created": 201, "duplicate": 200, "conflict": 409}[result.status]
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("", response_model=StatementObservationPage)
async def list_statement_rows(
    response: Response,
    account_id: str = Query(min_length=1, max_length=200),
    as_of: datetime | None = None,
    known_as_of: datetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    cursor: str | None = Query(None, max_length=4096),
    service: StatementJournalService = Depends(statements),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(
        service.page(account_id, as_of=as_of, known_as_of=known_as_of, limit=limit, cursor=cursor)
    )


@router.get("/import-receipts/{request_id}", response_model=StatementImportReceipt)
async def get_statement_receipt(
    request_id: UUID,
    response: Response,
    service: StatementJournalService = Depends(statements),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.get_receipt(request_id))


@router.get("/{fact_id}", response_model=StatementObservationRead)
async def get_statement_observation(
    response: Response,
    fact_id: str = Path(min_length=1, max_length=200),
    service: StatementJournalService = Depends(statements),
    _user: CurrentUser = Depends(read_role),
):
    response.headers["Cache-Control"] = "no-store"
    return await checked(service.get_observation(fact_id))
