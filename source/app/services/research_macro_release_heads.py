"""Select known metric heads by reference period, without changing history API."""

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_macro_import import receipt_record, source_key
from app.schemas.research import ResearchHistory
from app.schemas.research_macro_release_context import MacroReleaseHead, SelectedMacroActual
from app.services.research_macro_import import MacroReleaseImportService


async def known_release_head(database, documents, release, cutoff):
    cutoff = ResearchHistory.aware_utc(cutoff)
    if release not in {"cpi", "ppi"}:
        raise ValueError("macro_release_head_kind_invalid")
    query = (
        select(EventStore)
        .where(
            EventStore.event_type == "research.source_attempt.v1",
            EventStore.partition_key == "research:availability:" + source_key(release),
            EventStore.ts_ingest <= cutoff,
        )
        .order_by(
            EventStore.payload["reference_month"].as_string().desc(),
            EventStore.ts_ingest.desc(),
            EventStore.event_id,
        )
        .limit(65)
    )
    service = MacroReleaseImportService(database, documents, clock=lambda: cutoff)
    selected = {}
    month = None
    newest = None
    issues = set()
    async with database.session_factory() as session:
        rows = list(await session.scalars(query))
        for row in rows[:64]:
            declared_month = (
                row.payload.get("reference_month") if isinstance(row.payload, dict) else None
            )
            if month is not None and isinstance(declared_month, str) and declared_month < month:
                break
            try:
                receipt = receipt_record(row)
                if receipt.release != release:
                    raise ValueError("macro_release_head_scope_invalid")
                newest = max(newest or receipt.reference_month, receipt.reference_month)
                value = await service._replay(receipt, session)
            except (ValueError, TypeError, KeyError, OSError):
                issues.add("archive_unreadable")
                continue
            if month is not None and receipt.reference_month != month:
                continue
            month = receipt.reference_month
            for record in value.facts:
                if record.fact.metric not in selected:
                    selected[record.fact.metric] = SelectedMacroActual(
                        import_id=receipt.import_id, record=record
                    )
            if len(selected) == 4:
                break
        if len(rows) > 64 and len(selected) < 4:
            issues.add("scan_limit_reached")
    measures = tuple(selected[k] for k in sorted(selected))
    times = {m.record.fact.event_time for m in measures}
    if len(times) > 1:
        issues.add("release_time_conflict")
    # Unreadable older months cannot degrade an already complete newer period.
    # Until the newest period can be read completely, coverage stays explicit.
    status = (
        "source_unavailable"
        if not measures
        else "stale"
        if issues
        else "ready"
        if len(measures) == 4
        else "partial"
    )
    return MacroReleaseHead(
        release=release,
        status=status,
        reference_month=month,
        newest_observed_month=newest,
        measures=measures,
        event_time=next(iter(times)) if len(times) == 1 else None,
        issues=sorted(issues),
    )
