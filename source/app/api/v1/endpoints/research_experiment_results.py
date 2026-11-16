"""Derived evaluations, immutable reports and read-only snapshot history."""

from datetime import datetime
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_experiment_opportunity import OPPORTUNITY_ID, REGISTRATION_ID
from app.schemas.research_experiment_report import (
    REPORT_ID,
    ExperimentReportPage,
    ExperimentReportRecord,
    ExperimentReportWrite,
)
from app.schemas.research_experiment_results import (
    EVALUATION_ID,
    ExperimentEvaluationPage,
    ExperimentEvaluationRecord,
    ExperimentEvaluationWrite,
)
from app.services.research_experiment_opportunities import ResearchExperimentOpportunityService
from app.services.research_experiment_reports import ResearchExperimentReportService
from app.services.research_experiment_results import ResearchExperimentResultService
from app.services.research_experiments import ResearchExperimentError
from app.services.research_strategies import ResearchStrategyError, ResearchStrategyService


def make_experiment_result_router(workbench_dependency, *, result_factory=None):
    router, services = APIRouter(), WeakKeyDictionary()
    read = require_roles("admin", "trader", "analyst", "viewer")
    write = require_roles("admin", "trader", "analyst")

    async def domains(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            results = (
                result_factory(workbench)
                if result_factory
                else ResearchExperimentResultService(
                    ResearchExperimentOpportunityService(
                        ResearchStrategyService(workbench.publications)
                    )
                )
            )
            services[workbench] = (results, ResearchExperimentReportService(results))
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except (ResearchExperimentError, ResearchStrategyError) as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (SQLAlchemyError, ValueError, OSError) as exc:
            raise HTTPException(503, detail="experiment_result_archive_unavailable") from exc

    @router.post(
        "/experiment-evaluations", response_model=ExperimentEvaluationRecord, status_code=201
    )
    async def evaluate(
        request: ExperimentEvaluationWrite,
        bundle=Depends(domains),
        user: CurrentUser = Depends(write),
    ):
        return await checked(
            bundle[0].evaluate(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.get(
        "/experiment-evaluations/{evaluation_id}", response_model=ExperimentEvaluationRecord
    )
    async def get_evaluation(
        evaluation_id: str = Path(pattern=EVALUATION_ID),
        as_of: datetime | None = None,
        bundle=Depends(domains),
        user: CurrentUser = Depends(read),
    ):
        return await checked(bundle[0].get(evaluation_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get(
        "/experiment-opportunities/{opportunity_id}/evaluations",
        response_model=ExperimentEvaluationPage,
    )
    async def history(
        opportunity_id: str = Path(pattern=OPPORTUNITY_ID),
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=EVALUATION_ID),
        snapshot_id: str | None = Query(None, pattern=EVALUATION_ID),
        bundle=Depends(domains),
        user: CurrentUser = Depends(read),
    ):
        return await checked(
            bundle[0].history_page(
                opportunity_id,
                tenant_id=user.tenant_id,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
                snapshot_id=snapshot_id,
            )
        )

    @router.post("/experiment-reports", response_model=ExperimentReportRecord, status_code=201)
    async def snapshot_report(
        request: ExperimentReportWrite, bundle=Depends(domains), user: CurrentUser = Depends(write)
    ):
        return await checked(
            bundle[1].snapshot(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.get("/experiment-reports/{report_id}", response_model=ExperimentReportRecord)
    async def get_report(
        report_id: str = Path(pattern=REPORT_ID),
        as_of: datetime | None = None,
        bundle=Depends(domains),
        user: CurrentUser = Depends(read),
    ):
        return await checked(bundle[1].get(report_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get("/experiments/{registration_id}/reports", response_model=ExperimentReportPage)
    async def report_history(
        registration_id: str = Path(pattern=REGISTRATION_ID),
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=REPORT_ID),
        snapshot_id: str | None = Query(None, pattern=REPORT_ID),
        bundle=Depends(domains),
        user: CurrentUser = Depends(read),
    ):
        return await checked(
            bundle[1].history_page(
                registration_id,
                tenant_id=user.tenant_id,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
                snapshot_id=snapshot_id,
            )
        )

    return router
