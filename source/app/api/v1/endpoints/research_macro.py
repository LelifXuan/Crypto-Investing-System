"""Known-time public macro context, independent from release surprises."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_roles
from app.core.config import settings
from app.schemas.research import ResearchHistory
from app.schemas.research_fomc import FomcHistoryResponse
from app.schemas.research_fomc_context import FomcMarketContext
from app.schemas.research_macro import MacroVerification, ResearchMacroView
from app.schemas.research_macro_analysis import ResearchMacroAnalysis
from app.schemas.research_macro_expectations import (
    MacroExpectationImport,
    MacroExpectationPage,
    MacroExpectationRecord,
    MacroExpectationVerification,
)
from app.schemas.research_macro_import import (
    MacroReleaseImport,
    MacroReleaseResult,
    MacroReleaseVerification,
    MacroReleaseView,
    Release,
)
from app.schemas.research_price import ResearchRefreshResponse
from app.services.research_fomc_context import FomcMarketContextService
from app.services.research_fomc_reader import FomcHistoryService
from app.services.research_macro import SOURCES, ResearchMacroService
from app.services.research_macro_analysis import MacroAnalysisError, ResearchMacroAnalysisService
from app.services.research_macro_expectations import MacroExpectationService
from app.services.research_macro_import import MacroReleaseImportService


def make_macro_router(workbench_dependency):
    router, services, importers = APIRouter(), WeakKeyDictionary(), WeakKeyDictionary()
    expectation_services = WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def get_service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ResearchMacroService(
                workbench.publications.database, workbench.publications.documents
            )
        return services[workbench]

    async def get_importer(workbench=Depends(workbench_dependency)):
        if workbench not in importers:
            importers[workbench] = MacroReleaseImportService(
                workbench.publications.database, workbench.publications.documents
            )
        return importers[workbench]

    async def get_expectations(workbench=Depends(workbench_dependency)):
        if workbench not in expectation_services:
            expectation_services[workbench] = MacroExpectationService(
                workbench.publications.database, workbench.publications.documents
            )
        return expectation_services[workbench]

    @router.get(
        "/fomc-history",
        response_model=FomcHistoryResponse,
        description=(
            "Read registered official FOMC decisions at their original system knowledge cutoff. "
            "Revalidate archived current and previous statements; no network, refresh or writes."
        ),
    )
    async def read_fomc_history(
        as_of: datetime | None = None,
        workbench=Depends(workbench_dependency),
        _=Depends(read_role),
    ):
        service = FomcHistoryService(
            workbench.publications.database, workbench.publications.documents
        )
        try:
            cutoff = ResearchHistory.aware_utc(as_of) if as_of else service.clock()
            return await service.read(as_of=cutoff)
        except (ValueError, TypeError) as error:
            raise HTTPException(422, detail="research_fomc_clock_or_input_invalid") from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_fomc_history_unavailable") from error

    @router.get(
        "/fomc-context/{asset}",
        response_model=FomcMarketContext,
        description=(
            "Known registered FOMC decisions and independent closed 4H/day price brackets "
            "from explicitly bound immutable publications. No fetch, refresh or writes."
        ),
    )
    async def read_fomc_context(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime,
        four_hour_snapshot_id: str | None = None,
        day_snapshot_id: str | None = None,
        previous_as_of: datetime | None = None,
        previous_four_hour_snapshot_id: str | None = None,
        previous_day_snapshot_id: str | None = None,
        workbench=Depends(workbench_dependency),
        _=Depends(read_role),
    ):
        try:
            return await FomcMarketContextService(workbench.publications).read(
                asset=asset,
                product=product,
                as_of=as_of,
                four_hour_snapshot_id=four_hour_snapshot_id,
                day_snapshot_id=day_snapshot_id,
                previous_as_of=previous_as_of,
                previous_four_hour_snapshot_id=previous_four_hour_snapshot_id,
                previous_day_snapshot_id=previous_day_snapshot_id,
            )
        except MacroAnalysisError as error:
            raise HTTPException(error.status, detail=str(error)) from error
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(
                422, detail="research_fomc_context_scope_or_clock_invalid"
            ) from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_fomc_context_unavailable") from error

    @router.get("/macro-release-context/{asset}", response_model=ResearchMacroAnalysis)
    async def read_release_context(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime,
        four_hour_snapshot_id: str | None = None,
        day_snapshot_id: str | None = None,
        previous_as_of: datetime | None = None,
        previous_four_hour_snapshot_id: str | None = None,
        previous_day_snapshot_id: str | None = None,
        workbench=Depends(workbench_dependency),
        _=Depends(read_role),
    ):
        try:
            return await ResearchMacroAnalysisService(workbench.publications).read(
                asset=asset,
                product=product,
                as_of=as_of,
                four_hour_snapshot_id=four_hour_snapshot_id,
                day_snapshot_id=day_snapshot_id,
                previous_as_of=previous_as_of,
                previous_four_hour_snapshot_id=previous_four_hour_snapshot_id,
                previous_day_snapshot_id=previous_day_snapshot_id,
            )
        except MacroAnalysisError as error:
            raise HTTPException(error.status, detail=str(error)) from error
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(
                422, detail="research_macro_context_scope_or_clock_invalid"
            ) from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_context_unavailable") from error

    @router.post("/macro-expectations/import", response_model=MacroExpectationRecord)
    async def import_expectations(
        packet: MacroExpectationImport, service=Depends(get_expectations), _=Depends(write_role)
    ):
        try:
            return await service.publish(packet)
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(422, detail="research_macro_expectation_input_invalid") from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(
                503, detail="research_macro_expectation_write_unavailable"
            ) from error

    @router.get("/macro-expectations", response_model=MacroExpectationPage)
    async def read_expectations(
        release: Release,
        reference_month: str | None = None,
        as_of: datetime | None = None,
        service=Depends(get_expectations),
        _=Depends(read_role),
    ):
        try:
            return await service.page(release, month=reference_month, as_of=as_of)
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(422, detail="research_macro_expectation_scope_invalid") from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(
                503, detail="research_macro_expectation_read_unavailable"
            ) from error

    @router.post(
        "/macro-expectations/{forecast_id}/verify", response_model=MacroExpectationVerification
    )
    async def verify_expectations(
        forecast_id: str, service=Depends(get_expectations), _=Depends(read_role)
    ):
        try:
            record = await service.read(forecast_id)
        except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError) as error:
            raise HTTPException(
                503, detail="research_macro_expectation_archive_unavailable"
            ) from error
        if record is None:
            raise HTTPException(404, detail="research_macro_expectation_not_found")
        return MacroExpectationVerification(forecast_id=record.forecast_id)

    @router.post("/macro-releases/import", response_model=MacroReleaseResult)
    async def import_release(
        packet: MacroReleaseImport, service=Depends(get_importer), _=Depends(write_role)
    ):
        try:
            return await service.publish(packet)
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(
                422, detail="research_macro_release_input_or_archive_invalid"
            ) from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_release_write_unavailable") from error

    @router.get("/macro-releases", response_model=MacroReleaseView)
    async def read_releases(
        release: Release,
        reference_month: str | None = None,
        as_of: datetime | None = None,
        service=Depends(get_importer),
        _=Depends(read_role),
    ):
        try:
            return await service.view(release, month=reference_month, as_of=as_of)
        except (ValueError, TypeError) as error:
            raise HTTPException(
                422, detail="research_macro_release_scope_or_clock_invalid"
            ) from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_release_read_unavailable") from error

    @router.post("/macro-releases/{import_id}/verify", response_model=MacroReleaseVerification)
    async def verify_release(import_id: str, service=Depends(get_importer), _=Depends(read_role)):
        try:
            result = await service.verify(import_id)
        except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_release_archive_unavailable") from error
        if result is None:
            raise HTTPException(404, detail="research_macro_release_import_not_found")
        return result

    @router.get("/macro-context", response_model=ResearchMacroView)
    async def read_macro(
        as_of: datetime | None = None,
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(read_role),
    ):
        try:
            return await service.view(
                workbench.jobs,
                as_of=as_of,
                allow_refresh=settings.research_external_reads_enabled,
            )
        except (ValueError, TypeError) as error:
            raise HTTPException(422, detail="research_macro_scope_or_clock_invalid") from error
        except (OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_read_unavailable") from error

    @router.post("/macro-context/refresh", response_model=ResearchRefreshResponse, status_code=202)
    async def refresh_macro(
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(write_role),
    ):
        if not settings.research_external_reads_enabled:
            raise HTTPException(503, detail="research_external_reads_disabled")
        return ResearchRefreshResponse(
            jobs=[service.refresh(source, workbench.jobs) for source in SOURCES]
        )

    @router.post("/macro-attempts/{attempt_id}/verify", response_model=MacroVerification)
    async def verify_macro(attempt_id: str, service=Depends(get_service), _=Depends(read_role)):
        try:
            result = await service.verify(attempt_id)
        except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_macro_archive_unavailable") from error
        if result is None:
            raise HTTPException(404, detail="research_macro_attempt_not_found")
        return result

    return router
