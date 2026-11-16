from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_evidence import sessions as sessions
from test_research_public_archive import public_pipeline as public_pipeline

from app.db.models.eventing import EventStore
from app.schemas.research import PlannedSupplyNode
from app.services.refresh_jobs import RefreshJobService
from app.services.research_supply_schedule import (
    BUILTIN_HYPE_SCHEDULE,
    import_schedule,
    published_schedule,
)


async def test_planned_future_dates_visible_without_api_or_claims_and_preserve_first_known(
    public_pipeline,
):
    service, clock, _, _ = public_pipeline
    at = BUILTIN_HYPE_SCHEDULE.observed_at - timedelta(days=1)
    clock[0] = at
    nodes = [
        {"scheduled_date": "2026-11-06", "quantity": "9920000"},
        {"scheduled_date": "2027-11-06", "quantity": "7380000"},
    ]
    schedule = await import_schedule(
        service.database, service.documents, nodes, b"captured image", observed_at=at
    )
    again = await import_schedule(
        service.database,
        service.documents,
        nodes,
        b"captured image",
        observed_at=at + timedelta(seconds=1),
    )
    assert again == schedule
    jobs = RefreshJobService()
    view = await service.view("HYPE", jobs, allow_refresh=False)
    assert view.supply_schedule == schedule
    assert view.records == () and view.status == "source_unavailable"
    assert schedule.decision_use == "planned_supply_only_neutral_not_claimed_or_sold"
    assert schedule.nodes[0].stage == "SCHEDULED" and schedule.quality == "reported"
    assert (await service.view("ETH", jobs, allow_refresh=False)).supply_schedule is None
    async with service.database.session_factory() as session:
        assert await published_schedule(session, as_of=at - timedelta(seconds=1)) is None
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 1
    assert service.documents.get(schedule.source_document_sha256) == b"captured image"


async def test_fixed_calendar_works_in_empty_database_without_api_or_document(public_pipeline):
    service, clock, _, _ = public_pipeline
    clock[0] = BUILTIN_HYPE_SCHEDULE.observed_at
    jobs = RefreshJobService()
    for _ in range(2):
        view = await service.view("HYPE", jobs, allow_refresh=False)
        assert view.supply_schedule == BUILTIN_HYPE_SCHEDULE
        assert view.records == () and view.refresh_job_id is None
    nodes = view.supply_schedule.nodes
    assert [(node.scheduled_date, str(node.quantity)) for node in nodes] == [
        ("2026-11-06", "9920000"),
        ("2026-12-06", "9920000"),
        ("2027-01-06", "9920000"),
        ("2027-02-06", "9920000"),
        ("2027-03-06", "9920000"),
        ("2027-04-06", "9920000"),
        ("2027-05-06", "9920000"),
        ("2027-06-06", "9920000"),
        ("2027-07-06", "9920000"),
        ("2027-08-06", "9920000"),
        ("2027-09-06", "9920000"),
        ("2027-10-06", "9920000"),
        ("2027-11-06", "7380000"),
    ]
    assert {node.stage for node in nodes} == {"SCHEDULED"}
    for asset in ("BTC", "ETH", "OKB"):
        assert (await service.view(asset, jobs, allow_refresh=False)).supply_schedule is None
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 0
        assert await published_schedule(session, as_of=clock[0] - timedelta(microseconds=1)) is None


async def test_imported_schedule_cannot_override_fixed_owner_calendar(public_pipeline):
    service, clock, _, _ = public_pipeline
    clock[0] = datetime.now(timezone.utc)
    await import_schedule(
        service.database,
        service.documents,
        [{"scheduled_date": "2026-11-07", "quantity": "1"}],
        b"different imported calendar",
        observed_at=clock[0] - timedelta(seconds=1),
    )
    view = await service.view("HYPE", RefreshJobService(), allow_refresh=False)
    assert view.supply_schedule == BUILTIN_HYPE_SCHEDULE
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 1


@pytest.mark.parametrize("value", [9.92, True, "NaN", "Infinity", "0"])
def test_bad_or_inexact_quantities_rejected(value):
    with pytest.raises(ValidationError):
        PlannedSupplyNode(scheduled_date="2026-11-06", quantity=value)


def test_invalid_calendar_date_rejected():
    with pytest.raises(ValidationError):
        PlannedSupplyNode(scheduled_date="2026-02-30", quantity="9920000")
