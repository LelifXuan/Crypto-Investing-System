"""Read verified frozen sources; never fetch, precompute or manufacture old heads."""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic import (
    DiagnosticInputReceipt,
    DiagnosticSource,
    DiagnosticSourceSelection,
)
from app.services.research_publication import PRICE_EVENT
from app.services.research_strategy_sources import _rebuild

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiagnosticLoadedInputs:
    sources: dict[str, DiagnosticSource]
    receipts: tuple[DiagnosticInputReceipt, ...]

    @property
    def errors(self):
        return {
            value.selection.series.key: value.reason
            for value in self.receipts
            if value.status == "unavailable"
        }

    @property
    def references(self):
        return {value.selection.series.key: value.selection.snapshot_id for value in self.receipts}


async def load_diagnostic_sources(publications, selections, *, as_of):
    at = ResearchHistory.aware_utc(as_of)
    selections = tuple(DiagnosticSourceSelection.model_validate(item) for item in selections)
    if len(selections) > 16 or len({s.series.key for s in selections}) != len(selections):
        raise ValueError("diagnostic_source_selections_invalid")
    limit = asyncio.Semaphore(2)

    async def read(selection):
        async with limit:
            reason = None
            try:
                snapshot = await publications.snapshot(selection.snapshot_id, as_of=at)
                if snapshot is None:
                    reason = "source_snapshot_not_known"
                elif snapshot.analysis.series != selection.series:
                    reason = "source_snapshot_scope_mismatch"
                else:
                    history = await publications.history(snapshot)
                    await asyncio.to_thread(_rebuild, snapshot, history)
                    async with publications.database.session_factory() as session:
                        event = await session.get(EventStore, snapshot.snapshot_id)
                    if (
                        event is None
                        or event.event_type != PRICE_EVENT
                        or _utc(event.ts_ingest) > at
                    ):
                        reason = "source_publication_receipt_not_known"
                    else:
                        source = DiagnosticSource(
                            snapshot_id=snapshot.snapshot_id,
                            history_document=snapshot.history_document,
                            price_formula_version=snapshot.analysis.formula_version,
                            published_at=snapshot.published_at,
                            ingested_at=_utc(event.ts_ingest),
                            history=history,
                        )
                        return source, DiagnosticInputReceipt(
                            selection=selection,
                            status="verified",
                            history_document=source.history_document,
                            source_known_at=max(
                                source.published_at, source.ingested_at, history.received_at
                            ),
                        )
            except (ValueError, KeyError, TypeError, OSError, SQLAlchemyError) as exc:
                reason = "source_archive_not_reproducible"
                logger.warning(
                    "diagnostic source unavailable series=%s error=%s",
                    selection.series.key,
                    type(exc).__name__,
                )
            return None, DiagnosticInputReceipt(
                selection=selection, status="unavailable", reason=reason
            )

    results = await asyncio.gather(*(read(value) for value in selections))
    return DiagnosticLoadedInputs(
        sources={value.history.series.key: value for value, _ in results if value is not None},
        receipts=tuple(receipt for _, receipt in results),
    )
