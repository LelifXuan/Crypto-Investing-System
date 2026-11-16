"""Unattended native OI sampling; no page snapshot, strategy or option-chain rebuild."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import settings
from app.core.paths import app_paths
from app.services.btc_derivatives.archive import NATIVE_OI_SAMPLE_TYPE
from app.services.btc_derivatives.contract_oi_history import native_point
from app.services.btc_derivatives.native_oi_inputs import NATIVE_OI_ENDPOINTS, collect_native_oi
from app.services.btc_derivatives.sources.cache import LiveSourceCache

logger = logging.getLogger(__name__)
VERSION = "native-oi-sampling.v1"
CADENCE = timedelta(minutes=5)
JOB_KEY = "btc_native_oi:sampling:v1"


def utc(value):
    if not isinstance(value, str):
        raise ValueError("native_oi_sampling_clock_invalid")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("native_oi_sampling_utc_required")
    return parsed.astimezone(timezone.utc)


class NativeOiSampler:
    def __init__(self, collector=None, *, state_path=None, clock=None, timeout_seconds=45):
        self.collector = collector
        self.state_path = (
            Path(state_path)
            if state_path
            else app_paths.data_dir / "btc_derivatives_source_control" / "native_oi_sampling.json"
        )
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout_seconds = timeout_seconds
        self._schedule_lock = asyncio.Lock()
        self._run_lock = asyncio.Lock()
        self._active_id = None

    def _collector(self):
        if self.collector is None:
            from app.services.btc_derivatives.live_service import btc_derivatives_live_service

            self.collector = btc_derivatives_live_service.collector
        return self.collector

    def _read(self):
        if not self.state_path.exists():
            return {}
        if self.state_path.stat().st_size > 64 * 1024:
            raise ValueError("native_oi_sampling_state_budget")
        body = json.loads(self.state_path.read_text(encoding="utf-8"))
        if (
            not isinstance(body, dict)
            or body.get("version") != VERSION
            or not isinstance(body.get("providers"), dict)
        ):
            raise ValueError("native_oi_sampling_state_invalid")
        rows = body["providers"]
        for provider, row in rows.items():
            if provider not in NATIVE_OI_ENDPOINTS or not isinstance(row, dict):
                raise ValueError("native_oi_sampling_identity_invalid")
            start, due = utc(row["started_at"]), utc(row["next_due_at"])
            if due - start != CADENCE:
                raise ValueError("native_oi_sampling_cadence_invalid")
            if row.get("status") not in {"running", "ready", "partial", "unavailable", "cancelled"}:
                raise ValueError("native_oi_sampling_status_invalid")
            if type(row.get("rows")) is not int or row["rows"] < 0:
                raise ValueError("native_oi_sampling_count_invalid")
        return rows

    def _record(self, provider, values):
        rows = self._read()
        rows[provider] = values
        LiveSourceCache._write(self.state_path, {"version": VERSION, "providers": rows})

    def _enabled(self):
        return (
            settings.btc_derivatives_live_enabled
            and settings.research_external_reads_enabled
            and settings.research_public_worker_enabled
        )

    def _due(self):
        states, now, collector = self._read(), self.clock(), self._collector()
        due = []
        for provider, names in NATIVE_OI_ENDPOINTS.items():
            previous = states.get(provider)
            if previous and utc(previous["next_due_at"]) > now:
                continue
            http = collector.http
            restricted = http.backoff.active(provider)
            if http.state(provider).is_open() or http.backoff.load_error or restricted:
                continue
            blocked = http.backoff.endpoints(provider)
            if all(name in blocked for name in names):
                continue
            due.append(provider)
        return due

    async def refresh_if_due(self, jobs):
        if not self._enabled():
            return None
        async with self._schedule_lock:
            if self._active_id:
                receipt = jobs.status(self._active_id)
                if receipt.status in {"queued", "running"}:
                    return receipt
            if not self._due():
                return None
            receipt = jobs.enqueue(scope="btc_native_oi", dedupe_key=JOB_KEY, operation=self.sync)
            self._active_id = receipt.job_id
            return receipt

    @property
    def status(self):
        try:
            return {"enabled": self._enabled(), "providers": self._read()}
        except (ValueError, OSError, TypeError, KeyError) as exc:
            return {"enabled": self._enabled(), "error": f"{type(exc).__name__}: {exc}"}

    async def sync(self):
        if not self._enabled():
            return {"status": "disabled", "rows": 0}
        async with self._run_lock:
            providers = self._due()
            if not providers:
                return {"status": "not_due", "rows": 0}
            gate = asyncio.Semaphore(3)

            async def collect(provider):
                async with gate:
                    return await self._sample(provider)

            results = await asyncio.gather(
                *(collect(provider) for provider in providers), return_exceptions=True
            )
            results = [
                value
                if isinstance(value, dict)
                else {
                    "provider": provider,
                    "status": "unavailable",
                    "rows": 0,
                    "error": f"{type(value).__name__}: {value}",
                }
                for provider, value in zip(providers, results, strict=True)
            ]
            count = sum(result["rows"] for result in results)
            if not count:
                details = "; ".join(
                    f"{r['provider']}:{r.get('error') or r['status']}" for r in results
                )
                raise RuntimeError(f"native_oi_sampling_no_verified_observations: {details}")
            maintenance = asyncio.create_task(
                asyncio.to_thread(self._collector().archive.maintain, now=self.clock())
            )
            try:
                await asyncio.shield(maintenance)
            except asyncio.CancelledError:
                await maintenance
                raise
            return {
                "status": "ready" if all(r["status"] == "ready" for r in results) else "partial",
                "rows": count,
                "providers": results,
            }

    async def _sample(self, provider):
        started, collector = self.clock(), self._collector()
        previous = self._read().get(provider)
        if previous and utc(previous["next_due_at"]) > started:
            return {"provider": provider, "status": "not_due", "rows": 0}
        record = {
            "started_at": started.isoformat(),
            "next_due_at": (started + CADENCE).isoformat(),
            "status": "running",
            "rows": 0,
        }
        self._record(provider, record)
        try:
            rows, errors = await asyncio.wait_for(
                collect_native_oi(collector.adapters[provider]), timeout=self.timeout_seconds
            )
            captured = self.clock()
            valid = [
                row
                for row in rows
                if row.provider == provider
                and (point := native_point(row)) is not None
                and -30 <= (captured - point.clock).total_seconds() <= 120
                and (not row.expiry or row.expiry >= captured.date().isoformat())
            ]
            if not valid:
                raise RuntimeError("; ".join(errors) or "native_oi_no_verified_current_quantity")
            # Drain the short publication even if shutdown cancels this job.
            # Archive's root-wide gate includes the file and index commit.
            publish = asyncio.create_task(
                asyncio.to_thread(
                    collector.archive.append,
                    provider=provider,
                    underlying="BTC",
                    data_type=NATIVE_OI_SAMPLE_TYPE,
                    captured_at=captured,
                    records=[row.model_dump(mode="json") for row in valid],
                )
            )
            try:
                archived = await asyncio.shield(publish)
            except asyncio.CancelledError:
                await publish
                raise
            record.update(
                status="partial" if errors else "ready",
                rows=len(valid),
                archive_hash=archived.content_hash,
                observed_at=max(native_point(row).clock for row in valid).isoformat(),
                clock_bases=sorted({native_point(row).clock_basis for row in valid}),
                completed_at=self.clock().isoformat(),
            )
            if errors:
                record["error"] = "; ".join(errors)
            self._record(provider, record)
            logger.info(
                "native OI sampled provider=%s rows=%s status=%s",
                provider,
                len(valid),
                record["status"],
            )
        except asyncio.CancelledError:
            record.update(status="cancelled", error="native_oi_sampling_cancelled")
            try:
                self._record(provider, record)
            except Exception:
                logger.exception(
                    "native OI cancellation state could not be saved provider=%s", provider
                )
            raise
        except Exception as exc:
            detail = str(exc) or (
                "acquisition_deadline_exceeded"
                if isinstance(exc, TimeoutError)
                else "source_unavailable"
            )
            record.update(status="unavailable", error=f"{type(exc).__name__}: {detail}")
            self._record(provider, record)
            logger.warning(
                "native OI sampling unavailable provider=%s error=%s", provider, record["error"]
            )
        return {
            "provider": provider,
            "status": record["status"],
            "rows": record["rows"],
            **({"error": record["error"]} if record.get("error") else {}),
        }
