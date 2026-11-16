"""Append one independent participation receipt per writer transaction."""

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchHistory
from app.schemas.research_participation import ParticipationPublication

logger = logging.getLogger("uvicorn.error")


async def publish_participation(database, asset, publications, *, clock):
    if not isinstance(publications, dict) or set(publications) - {"spot", "swap", "oi"}:
        raise ValueError("participation_publication_set_invalid")
    validated = {
        kind: ParticipationPublication.model_validate(payload)
        for kind, payload in publications.items()
    }
    for kind, payload in validated.items():
        if payload.participation_asset != asset or payload.participation_kind != kind:
            raise ValueError("participation_publication_scope_invalid")
    failed = []
    for kind, payload in validated.items():
        try:
            async with database.writer_session() as session:
                # Accept inside the writer; no external request or archive I/O under its lock.
                at = ResearchHistory.aware_utc(clock())
                if payload.checked_at > at:
                    raise ValueError("participation_publication_clock_invalid")
                await ResearchRepository(session).append_source_attempt(
                    f"coinglass:{asset}:participation:{kind}",
                    payload.model_dump(mode="json"),
                    at=at,
                )
        except SQLAlchemyError as exc:
            # writer_session rolls back and closes before the next independent source.
            failed.append(kind)
            logger.warning(
                "participation publication failed asset=%s kind=%s code=%s",
                asset,
                kind,
                type(exc).__name__,
            )
            continue
        logger.info(
            "participation published asset=%s kind=%s status=%s code=%s",
            asset,
            kind,
            payload.status,
            payload.error_code,
        )
    if failed:
        raise ResearchSourceError("research_participation_publication_failed")
