"""Read indexed scalar projections only; no head repair, archive decompression or jobs."""

from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_diagnostic_inputs import DiagnosticInputChoice, DiagnosticInputIndex


async def diagnostic_input_index(publications, *, now=None):
    at = ResearchHistory.aware_utc(now or datetime.now(timezone.utc))
    choices = []
    async with publications.database.session_factory() as session:
        for asset in ("BTC", "ETH", "HYPE", "OKB"):
            for product in ("SPOT", "SWAP"):
                for timeframe in ("1d", "4h"):
                    series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
                    body = EventStore.payload
                    query = (
                        select(
                            EventStore.event_id,
                            EventStore.schema_version,
                            EventStore.ts_ingest,
                            body["snapshot_id"].as_string(),
                            body["published_at"].as_string(),
                            body["analysis"]["series"],
                            body["analysis"]["available_at"].as_string(),
                            body["analysis"]["first_open_ms"].as_integer(),
                            body["analysis"]["event_time_ms"].as_integer(),
                            body["analysis"]["closed_bars"].as_integer(),
                        )
                        .where(
                            EventStore.event_type == "research.price_snapshot.v1",
                            EventStore.partition_key == f"research-price:{series.key}",
                            EventStore.ts_ingest <= at,
                            EventStore.ts_event <= at,
                        )
                        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                        .limit(8)
                    )
                    selected = None
                    rows = (await session.execute(query)).all()
                    for row in rows:
                        try:
                            (
                                identity,
                                version,
                                ingest,
                                snapshot_id,
                                published,
                                scope,
                                available,
                                first,
                                last,
                                count,
                            ) = row
                            published = ResearchHistory.aware_utc(datetime.fromisoformat(published))
                            available = ResearchHistory.aware_utc(datetime.fromisoformat(available))
                            if (
                                version != 1
                                or snapshot_id != identity
                                or ResearchSeries.model_validate(scope) != series
                            ):
                                continue
                            known = max(_utc(ingest), published, available)
                            if known > at:
                                continue
                            selected = DiagnosticInputChoice(
                                series=series,
                                status="published",
                                snapshot_id=identity,
                                published_at=published,
                                source_known_at=known,
                                first_open_ms=first,
                                last_close_ms=last,
                                closed_bars=count,
                            )
                            break
                        except (ValueError, TypeError):
                            continue
                    choices.append(
                        selected
                        or DiagnosticInputChoice(
                            series=series,
                            status="unavailable",
                            reason="diagnostic_input_reference_missing"
                            if not rows
                            else "diagnostic_input_recent_references_not_verifiable",
                        )
                    )
    return DiagnosticInputIndex(as_of=at, items=tuple(choices))
