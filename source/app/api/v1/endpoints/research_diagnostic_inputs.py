"""Discover bounded existing price references without refreshing or rebuilding anything."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_diagnostic_inputs import DiagnosticInputIndex
from app.services.research_diagnostic_inputs import diagnostic_input_index


def make_diagnostic_input_router(workbench_dependency):
    router = APIRouter()

    @router.get(
        "/historical-diagnostic-inputs",
        response_model=DiagnosticInputIndex,
        summary="Read sixteen compact published references; no source requests, replay or jobs",
    )
    async def index(
        workbench=Depends(workbench_dependency),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ):
        try:
            return await diagnostic_input_index(workbench.publications)
        except (ValueError, OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="diagnostic_input_index_unavailable") from error

    return router
