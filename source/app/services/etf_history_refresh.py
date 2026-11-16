"""Track bounded ETF history acquisition separately from simulation reads."""

import hashlib
import json
import logging
import time
from datetime import date
from typing import Callable

from app.schemas.refresh import RefreshReceipt
from app.services.ashare_etf_history import EtfHistoryService, EtfHistorySnapshot
from app.services.refresh_jobs import RefreshJobService, refresh_job_service

logger = logging.getLogger(__name__)
REFRESH_COOLDOWN_SECONDS = 300


def history_snapshot_id(snapshots: dict[str, EtfHistorySnapshot], codes: tuple[str, ...]) -> str:
    """Identify actual bars and provenance; do not use a fetch or wall-clock timestamp."""
    material = []
    count = 0
    for code in sorted(codes):
        snapshot = snapshots.get(code)
        points = [point.to_dict() for point in snapshot.points] if snapshot else []
        count += len(points)
        material.append(
            {"code": code, "latest_source": snapshot.source if snapshot else None, "points": points}
        )
    raw = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(raw.encode("utf8")).hexdigest()
    return ("etf-history:" if count else "missing:") + digest


class EtfHistoryAutoRefresh:
    def __init__(self, jobs: RefreshJobService = refresh_job_service) -> None:
        self.jobs = jobs
        self._last_job_id: str | None = None
        self._last_attempt = 0.0
        self._last_range: tuple[date, date] | None = None

    def enqueue(
        self,
        *,
        codes: tuple[str, ...],
        from_date: date,
        to_date: date,
        history_factory: Callable[[], EtfHistoryService],
    ) -> RefreshReceipt | None:
        if self._last_job_id:
            last = self.jobs.status(self._last_job_id)
            if last.status in {"queued", "running"}:
                return last
            covered = self._last_range is not None and (
                self._last_range[0] <= from_date and to_date <= self._last_range[1]
            )
            if covered and time.monotonic() - self._last_attempt < REFRESH_COOLDOWN_SECONDS:
                return last if last.status == "failed" else None
        holder: dict[str, str] = {}

        async def acquire() -> dict:
            failures: list[str] = []
            service = history_factory()
            logger.info("etf_history_refresh_started symbols=%s", len(codes))
            for index, code in enumerate(codes):
                self.jobs.report(
                    holder["job_id"],
                    phase="fetching_history",
                    progress=int(index * 90 / len(codes)),
                )
                try:
                    snapshot = await service.get_snapshot(
                        code, from_date=from_date, to_date=to_date, fetch=True, strict_fetch=True
                    )
                    logger.info(
                        "etf_history_refresh_symbol_ok code=%s source=%s bars=%s",
                        code,
                        snapshot.source,
                        len(snapshot.points),
                    )
                    if snapshot.checked_from_date and snapshot.checked_from_date > from_date:
                        failures.append(f"{code}:source_history_truncated")
                        logger.warning("etf_history_refresh_truncated code=%s", code)
                except Exception as error:  # noqa: BLE001
                    reason = (
                        "replacement_incomplete"
                        if "etf_history_replacement_incomplete" in str(error)
                        else "cache_changed"
                        if "etf_history_changed_during_refresh" in str(error)
                        else "source_unavailable"
                    )
                    failures.append(f"{code}:{reason}")
                    logger.warning("etf_history_refresh_failed code=%s reason=%s", code, reason)
            if failures:
                raise RuntimeError("etf_history_refresh_incomplete:" + ",".join(failures))
            snapshots = {}
            for code in codes:
                snapshots[code] = await service.get_snapshot(
                    code, from_date=from_date, to_date=to_date, fetch=False
                )
            logger.info("etf_history_refresh_completed symbols=%s", len(codes))
            return {"snapshot_id": history_snapshot_id(snapshots, codes)}

        receipt = self.jobs.enqueue(
            scope="etf_history",
            dedupe_key="etf-history:simulation-universe",
            operation=acquire,
        )
        holder["job_id"] = receipt.job_id
        self._last_job_id = receipt.job_id
        self._last_attempt = time.monotonic()
        self._last_range = (from_date, to_date)
        return receipt


etf_history_auto_refresh = EtfHistoryAutoRefresh()
