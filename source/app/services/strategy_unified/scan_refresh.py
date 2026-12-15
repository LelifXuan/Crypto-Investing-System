"""Tracked, bounded repair of missing scan inputs; never compute on the GET path."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from app.schemas.refresh import RefreshReceipt
from app.services.cache_registry import strategy_scan_cache_key
from app.services.refresh_jobs import refresh_job_service
from app.services.strategy_unified.opportunity_scanner import SCAN_INSTRUMENT_IDS
from app.services.strategy_unified.rebuild_job import enqueue_unified_rebuild

logger = logging.getLogger(__name__)
_attempts: dict[tuple[str, ...], tuple[float, str]] = {}
RETRY_COOLDOWN_SECONDS = 300


async def _refresh(instruments: tuple[str, ...], job_id: str) -> dict[str, str]:
    # Build one asset at a time to bound six-period builds against SQLite.
    # Each asset has its own deduped job, shared with the detail drawer.
    from app.workers.precompute_worker import precompute_worker

    failures = []
    for index, instrument in enumerate(instruments):
        refresh_job_service.report(
            job_id,
            phase="building_" + instrument.split("-")[0],
            progress=index * 95 // len(instruments),
        )
        receipt = enqueue_unified_rebuild(instrument, reason="scan_missing_input")
        state = await refresh_job_service.wait(receipt.job_id, timeout_seconds=190)
        if state.status != "success":
            failures.append(instrument)
        # Publish completed assets immediately, even if a later asset fails.
        await precompute_worker._refresh_scan_cache()
        logger.info("strategy_scan_input: instrument=%s status=%s", instrument, state.status)
    if failures:
        raise RuntimeError("strategy_scan_inputs_failed: " + ", ".join(failures))
    return {"cache_key": strategy_scan_cache_key()}


def filter_scan_scope(payload: dict) -> dict:
    """Restrict old publications without mutating the stored snapshot or scheduling work."""
    ids = set(payload.get("instruments") or [])
    if ids - SCAN_INSTRUMENT_IDS or any(
        cell.get("instrument_id") not in SCAN_INSTRUMENT_IDS
        for key in ("matrix", "ranked")
        for cell in payload.get(key) or []
        if isinstance(cell, dict) and cell.get("instrument_id")
    ):
        instruments = sorted(ids & SCAN_INSTRUMENT_IDS)
        return {
            **payload,
            "instruments": instruments,
            "matrix": [
                cell
                for cell in payload.get("matrix") or []
                if isinstance(cell, dict) and cell.get("instrument_id") in SCAN_INSTRUMENT_IDS
            ],
            "ranked": [
                cell
                for cell in payload.get("ranked") or []
                if isinstance(cell, dict) and cell.get("instrument_id") in SCAN_INSTRUMENT_IDS
            ],
            "cache_meta": {
                **(payload.get("cache_meta") or {}),
                "instruments_scanned": len(instruments),
            },
        }
    return payload


def ensure_scan_refresh(payload: dict, *, force: bool = False) -> dict:
    """Attach an active/terminal receipt; don't retry failures on every poll."""
    payload = filter_scan_scope(payload)
    instruments = tuple(sorted(set(payload.get("instruments") or [])))
    if not instruments:
        return payload
    matrix = payload.get("matrix") or []
    needed = tuple(
        instrument
        for instrument in instruments
        if force
        or not any(item.get("instrument_id") == instrument for item in matrix)
        or any(
            item.get("instrument_id") == instrument and item.get("cache_state") != "fresh"
            for item in matrix
        )
    )
    previous = _attempts.get(instruments)
    state = refresh_job_service.status(previous[1]) if previous else None
    active = state is not None and state.status in {"queued", "running"}
    if not needed and not active:
        # A worker or another targeted job may already have repaired the inputs.
        # An old failed attempt is history, not this complete matrix's status.
        _attempts.pop(instruments, None)
        if "refresh_job" in (payload.get("cache_meta") or {}):
            payload = {**payload, "cache_meta": dict(payload.get("cache_meta") or {})}
            payload["cache_meta"].pop("refresh_job", None)
        return payload
    elapsed = time.monotonic() - previous[0] if previous else RETRY_COOLDOWN_SECONDS
    if state is not None and state.completed_at is not None:
        elapsed = (datetime.now(UTC) - state.completed_at).total_seconds()
    if needed and not active and (force or not previous or elapsed >= RETRY_COOLDOWN_SECONDS):
        state = refresh_job_service.enqueue(
            scope="strategy_scan",
            dedupe_key="strategy_scan:" + ",".join(instruments),
            operation=lambda: _refresh(needed, state.job_id),
            poll_after_ms=1500,
        )
        _attempts[instruments] = (time.monotonic(), state.job_id)
    if isinstance(state, RefreshReceipt):
        payload = {**payload, "cache_meta": dict(payload.get("cache_meta") or {})}
        payload["cache_meta"]["refresh_job"] = state.model_dump(mode="json")
    return payload
