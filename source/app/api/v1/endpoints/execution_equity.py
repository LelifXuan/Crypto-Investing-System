"""Private read-only equity preview and explicit immutable report publication."""

import logging
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.dependencies import CurrentUser, get_current_user, require_roles
from app.core.db import db_manager
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_equity_api import EquityAPIError, EquityPreview
from app.schemas.execution_equity_reports import (
    EquityReportPublication,
    EquityReportReceipt,
    EquityReportReplay,
    PublishedEquityReport,
)
from app.services.execution_equity_reader import ReportedEquityReader, equity_period_view
from app.services.execution_equity_reports import EquityReportService

logger = logging.getLogger(__name__)


class EquityNoStoreRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                response = await original(request)
            except RequestValidationError as error:
                response = await request_validation_exception_handler(request, error)
            except StarletteHTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(
    prefix="/equity",
    tags=["execution-equity"],
    route_class=EquityNoStoreRoute,
    responses={status: {"model": EquityAPIError} for status in (401, 403, 404, 409, 422, 503)},
)
read_role = require_roles("admin", "trader", "analyst", "viewer")
write_role = require_roles("admin", "trader", "analyst")


def clock():
    return datetime.now(UTC)


def equity_reader(user: CurrentUser = Depends(get_current_user)):
    return ReportedEquityReader(db_manager, user.tenant_id, clock=clock)


def equity_reports(user: CurrentUser = Depends(get_current_user)):
    return EquityReportService(db_manager, user.tenant_id, actor_id=user.user_id, clock=clock)


async def checked(operation):
    try:
        return await operation
    except ValidationError:
        status, code = 503, "equity_persisted_payload_invalid"
    except SQLAlchemyError as error:
        logger.warning("equity storage unavailable: %s", type(error).__name__)
        status, code = 503, "equity_storage_unavailable"
    except ValueError as error:
        code = str(error)
        if code in {
            "ledger_account_unavailable",
            "equity_selected_fact_unavailable",
            "equity_report_unavailable",
            "equity_receipt_unavailable",
        }:
            status = 404
        elif (
            "persisted" in code
            or "schema_" in code
            or "origin_" in code
            or code
            in {
                "equity_report_ingestion_clock_regressed",
                "equity_replay_formula_unsupported",
            }
        ):
            status = 503
        elif code in {"equity_report_request_conflict", "equity_replay_result_mismatch"}:
            status = 409
        elif code.startswith(("equity_", "fx_", "coverage_", "ledger_")):
            status = 422
        else:
            logger.warning("equity calculation failed: %s", type(error).__name__)
            status, code = 503, "equity_calculation_unavailable"
    raise HTTPException(status, detail=code, headers={"Cache-Control": "no-store"})


@router.post("/preview", response_model=EquityPreview)
async def preview_equity(
    request: ReportedEquityPeriodSelection,
    service: ReportedEquityReader = Depends(equity_reader),
    _user: CurrentUser = Depends(read_role),
):
    result = await checked(service.evaluate(request))
    return EquityPreview(result=equity_period_view(result))


@router.post(
    "/reports",
    response_model=EquityReportReceipt,
    status_code=201,
    responses={
        200: {"model": EquityReportReceipt},
        409: {"model": EquityReportReceipt | EquityAPIError},
    },
)
async def publish_equity_report(
    request: EquityReportPublication,
    response: Response,
    service: EquityReportService = Depends(equity_reports),
    _user: CurrentUser = Depends(write_role),
):
    receipt = await checked(service.publish(request))
    response.status_code = {"created": 201, "duplicate": 200, "conflict": 409}[receipt.status]
    return receipt


@router.get("/reports/import-receipts/{request_id}", response_model=EquityReportReceipt)
async def equity_publication_receipt(
    request_id: UUID,
    service: EquityReportService = Depends(equity_reports),
    _user: CurrentUser = Depends(read_role),
):
    return await checked(service.receipt(request_id))


@router.get("/reports/{report_id}", response_model=PublishedEquityReport)
async def published_equity_report(
    report_id: str = Path(min_length=1, max_length=200),
    service: EquityReportService = Depends(equity_reports),
    _user: CurrentUser = Depends(read_role),
):
    return await checked(service.get(report_id))


@router.post("/reports/{report_id}/replay", response_model=EquityReportReplay)
async def replay_equity_report(
    report_id: str = Path(min_length=1, max_length=200),
    service: EquityReportService = Depends(equity_reports),
    _user: CurrentUser = Depends(read_role),
):
    return await checked(service.replay(report_id))
