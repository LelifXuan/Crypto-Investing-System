"""Read old native forecast observations through their original captured feeds."""

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_macro import FORECAST_TYPE, attempt_query, forecast_record
from app.schemas.research import ResearchHistory
from app.schemas.research_macro_import import SPECS
from app.schemas.research_macro_release_context import MacroForecastCandidate
from app.services.research_macro import ResearchMacroService


async def known_native_forecasts(database, documents, release, cutoff):
    cutoff = ResearchHistory.aware_utc(cutoff)
    metrics = [metric for metric, spec in SPECS.items() if spec[0] == release]
    if not metrics:
        raise ValueError("macro_native_forecast_release_invalid")
    query = (
        select(EventStore)
        .where(
            EventStore.event_type == FORECAST_TYPE,
            EventStore.partition_key == "research:GLOBAL:macro_forecast",
            EventStore.ts_ingest <= cutoff,
            EventStore.payload["metric"].as_string().in_(metrics),
        )
        .order_by(
            EventStore.payload["scheduled_at"].as_string().desc(),
            EventStore.ts_ingest.desc(),
            EventStore.event_id,
        )
        .limit(65)
    )
    service = ResearchMacroService(database, documents, clock=lambda: cutoff)
    records = []
    unreadable = 0
    checked = {}
    async with database.session_factory() as session:
        rows = list(await session.scalars(query))
        for row in rows[:64]:
            try:
                record = forecast_record(row)
                # IDs have a fixed full SHA256 suffix; a substring cannot match
                # a different valid ID. The typed attempt revalidation below
                # also checks membership and the complete HTTP original.
                parents = list(
                    await session.scalars(
                        attempt_query("ff_forecasts", cutoff)
                        .where(
                            EventStore.payload["status"].as_string() == "ready",
                            EventStore.payload["forecast_ids"]
                            .as_string()
                            .contains(record.forecast_id),
                        )
                        .order_by(EventStore.ts_ingest, EventStore.event_id)
                        .limit(8)
                    )
                )
                matched = None
                for parent in parents:
                    if parent.event_id not in checked:
                        try:
                            checked[parent.event_id] = await service._read_attempt(
                                session, parent, "ff_forecasts", cutoff
                            )
                        except (ValueError, TypeError, KeyError, OSError):
                            checked[parent.event_id] = None
                    value = checked[parent.event_id]
                    if value is not None and record in value[2]:
                        matched = (parent.event_id, value[0])
                        break
                if matched is None:
                    raise ValueError("macro_forecast_original_attempt_unavailable")
                attempt_id, attempt = matched
                forecast = record.forecast
                source = next(d for d in attempt.documents if d.status_code == 200)
                spec = SPECS[forecast.metric]
                records.append(
                    MacroForecastCandidate(
                        forecast_id=record.forecast_id,
                        source_attempt_id=attempt_id,
                        provider="forex_factory",
                        metric=forecast.metric,
                        reference_month=None,
                        period_basis="scheduled_event_link",
                        series=spec[1],
                        change=spec[2],
                        adjustment=spec[3],
                        value=forecast.value,
                        scheduled_at=forecast.scheduled_at,
                        known_at=max(record.recorded_at, forecast.available_at),
                        source_url=forecast.source_url,
                        source_kind="native_weekly_feed",
                        survey_method="not_exposed",
                        input_document=forecast.input_document,
                        source_document_sha256=source.body_sha256,
                    )
                )
            except (ValueError, TypeError, KeyError, OSError, StopIteration):
                unreadable += 1
    return records, unreadable, len(rows) > 64
