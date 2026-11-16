"""Refresh diagnostic signal observations outside the review read request."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.schemas.refresh import RefreshReceipt
from app.services.refresh_jobs import refresh_job_service
from app.services.strategy_signal.outcome_engine import StrategyOutcomeEngine

logger = logging.getLogger("uvicorn.error")
_attempts: dict[tuple[str | None, str | None], str] = {}
_RETRY_SECONDS = 300


async def _refresh(instrument: str | None, timeframe: str | None) -> dict:
    try:
        # All writes and commit/rollback share one SQLite writer transaction.
        async with db_manager.writer_session() as session:
            result = await StrategyOutcomeEngine(MarketRepository(session)).update_signal_outcomes(
                instrument_id=instrument, timeframe=timeframe, limit=100
            )
            if result and result.get("status") == "migration_required":
                raise RuntimeError("strategy_review_schema_migration_required")
    except Exception:
        logger.exception(
            "strategy_review_refresh_failed instrument=%s timeframe=%s", instrument, timeframe
        )
        raise
    logger.info(
        "strategy_review_refresh_succeeded instrument=%s timeframe=%s updated=%s skipped=%s total=%s",
        instrument,
        timeframe,
        (result or {}).get("updated"),
        (result or {}).get("skipped"),
        (result or {}).get("total"),
    )
    return {}


def ensure_review_refresh(instrument: str | None, timeframe: str | None) -> RefreshReceipt:
    """Coalesce active work and prevent repeated reads from starting a hot loop."""
    key = (instrument, timeframe)
    previous_id = _attempts.get(key)
    if previous_id:
        previous = refresh_job_service.status(previous_id)
        if previous.status in {"queued", "running"}:
            return previous
        if previous.status in {"success", "failed"} and previous.completed_at is not None:
            completed = previous.completed_at
            if completed.tzinfo is None:
                completed = completed.replace(tzinfo=UTC)
            elapsed = (datetime.now(UTC) - completed).total_seconds()
            if 0 <= elapsed < _RETRY_SECONDS:
                return previous
    receipt = refresh_job_service.enqueue(
        scope="strategy_review",
        dedupe_key="strategy_review:" + json.dumps([instrument, timeframe], separators=(",", ":")),
        operation=lambda: _refresh(instrument, timeframe),
        poll_after_ms=1500,
    )
    _attempts[key] = receipt.job_id
    return receipt
