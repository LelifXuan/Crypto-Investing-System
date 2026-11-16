"""Forecast observations retain their first known clock, distinct from release time."""

import hashlib
import json

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_macro import MacroForecastRecord, MacroSourceAttempt, VendorForecast

FORECAST_TYPE = "research.macro_forecast.v1"


def source_key(source):
    if source not in {"fed_policy", "ff_forecasts"}:
        raise ValueError("macro_public_source_not_supported")
    return f"macro_public:{source}"


def forecast_identity(forecast):
    fields = [
        forecast.source,
        forecast.metric,
        forecast.scheduled_at.isoformat(),
        forecast.input_document,
    ]
    return "research-forecast:" + hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def forecast_record(row):
    forecast = VendorForecast.model_validate(row.payload)
    if (
        row.event_type != FORECAST_TYPE
        or row.source != forecast.source
        or row.partition_key != "research:GLOBAL:macro_forecast"
        or row.event_id != forecast_identity(forecast)
        or _utc(row.ts_event) != forecast.available_at
    ):
        raise ValueError("macro_forecast_identity_invalid")
    return MacroForecastRecord(
        forecast_id=row.event_id, recorded_at=_utc(row.ts_ingest), forecast=forecast
    )


async def append_forecast(session, forecast, *, recorded_at):
    recorded_at = ResearchHistory.aware_utc(recorded_at)
    if recorded_at < forecast.available_at:
        raise ValueError("macro_forecast_not_yet_available")
    identity = forecast_identity(forecast)
    row = await session.get(EventStore, identity)
    if row:
        stored = forecast_record(row)
        # Reobserving an unchanged quote must not erase its pre-scheduled
        # observation. Its actual publication time remains explicitly unknown.
        if stored.forecast.model_dump(exclude={"available_at"}) != forecast.model_dump(
            exclude={"available_at"}
        ):
            raise ValueError("macro_forecast_immutable_conflict")
        return stored
    row = EventStore(
        event_id=identity,
        event_type=FORECAST_TYPE,
        schema_version=1,
        source=forecast.source,
        partition_key="research:GLOBAL:macro_forecast",
        idempotency_key=identity,
        # This event records observing a quote now. scheduled_at, in the
        # payload, may be future and is never promoted into an actual release.
        ts_event=forecast.available_at,
        ts_ingest=recorded_at,
        payload=forecast.model_dump(mode="json"),
    )
    session.add(row)
    await session.flush()
    return forecast_record(row)


def attempt_query(source, cutoff):
    return select(EventStore).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.partition_key == f"research:availability:{source_key(source)}",
        EventStore.ts_ingest <= cutoff,
    )


def parsed_attempt(row, source, cutoff):
    attempt = MacroSourceAttempt.model_validate(row.payload)
    if (
        attempt.source != source
        or row.source != source_key(source)
        or attempt.checked_at != _utc(row.ts_ingest)
        or attempt.checked_at > cutoff
    ):
        raise ValueError("macro_attempt_identity_or_clock_invalid")
    return attempt
