"""Collect cash-equity observations independently of page visits and chart timeframes."""

import asyncio
import json
import logging
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.core.config import settings
from app.core.paths import app_paths
from app.integrations.equity_flow import BENCHMARKS, STOCKS
from app.services.equity_flow_reader import READERS, covers_collection, read_series
from app.services.trading_workspace.equity_calendar import NYSE_US

log = logging.getLogger("uvicorn.error")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_RETRIES = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4))
_JOB_KEY = "equity_flow:after_close:v1"


def collection_windows(now):
    """Find the latest eligible trading session separately for each feed."""
    if now.utcoffset() is None:
        raise ValueError("equity_collection_requires_timezone")
    now = now.astimezone(UTC)
    result = {}
    for offset in range(14):
        day = now.date() - timedelta(days=offset)
        if not NYSE_US.covers(day):
            if offset == 0:
                raise ValueError("equity_collection_calendar_unavailable")
            break
        window = NYSE_US.session_utc_window(day)
        if not window:
            continue
        # US regular hours, including early closes and DST. The other two
        # cutoffs deliberately follow the conservative UTC adapter watermarks.
        closed = _EPOCH + timedelta(milliseconds=window[1], minutes=15)
        for kind in READERS:
            if kind == "coinglass":
                cutoff = max(closed, datetime.combine(day, time(21, 30), UTC))
            elif kind in {"short_interest", "short_volume"}:
                cutoff = max(closed, datetime.combine(day, time(23, 5), UTC))
            else:
                cutoff = closed
            if cutoff <= now:
                result.setdefault(kind, cutoff)
        if len(result) == len(READERS):
            break
    return result


def _enabled():
    return settings.research_external_reads_enabled and settings.research_public_worker_enabled


class EquityFlowCollector:
    """One job per due batch. A failed source never makes other feeds due again."""

    def __init__(self, *, clock, reader=read_series, state_path=None):
        self.clock = clock
        self.reader = reader
        self.path = state_path or app_paths.cache_dir / "equity-flow-v1" / "retry.json"
        self._lock = asyncio.Lock()
        self._active_id = None
        self._finished = {}
        self._failures = None
        self._stopping = False
        self._last_result = None

    @property
    def status(self):
        return {
            "enabled": _enabled(),
            "last_job_id": self._active_id,
            "last_result": self._last_result,
            "pending_sources": sorted(self._failures or {}),
        }

    def _restore(self):
        # Only negative results need a checkpoint. Successful sessions are
        # revalidated from the actual cached rows and archive on restart.
        try:
            payload = json.loads(self.path.read_bytes())
            if not isinstance(payload, dict) or payload.get("version") != 1:
                raise ValueError
            result = {}
            for key, (slot, attempt, checked) in payload["failures"].items():
                cutoff = datetime.fromisoformat(slot)
                stamp = datetime.fromisoformat(checked)
                if (
                    cutoff.utcoffset() != timedelta(0)
                    or stamp.utcoffset() != timedelta(0)
                    or stamp < cutoff
                    or type(attempt) is not int
                    or not 1 <= attempt <= len(_RETRIES) + 1
                ):
                    raise ValueError
                result[key] = (cutoff, attempt, stamp)
            return result
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            log.warning("equity_collection_retry_state_invalid")
            return {}

    def _save(self):
        rows = {
            k: [slot.isoformat(), n, stamp.isoformat()]
            for k, (slot, n, stamp) in self._failures.items()
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with NamedTemporaryFile(
                mode="w", dir=self.path.parent, delete=False, encoding="utf8"
            ) as f:
                tmp = Path(f.name)
                json.dump({"version": 1, "failures": rows}, f)
            tmp.replace(self.path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)

    def _due(self, now):
        for kind, cutoff in collection_windows(now).items():
            symbols = list(STOCKS.values())
            if kind == "coinglass":
                symbols.extend(BENCHMARKS)
            for symbol in symbols:
                key = f"{symbol}:{kind}"
                if self._finished.get(key) == cutoff:
                    continue
                previous = self._failures.get(key)
                if previous and previous[0] == cutoff and previous[2] <= now:
                    _, n, checked = previous
                    if n > len(_RETRIES) or checked + _RETRIES[n - 1] > now:
                        continue
                yield key, cutoff

    async def refresh_if_due(self, jobs):
        if not _enabled():
            return None
        async with self._lock:
            if self._active_id:
                receipt = jobs.status(self._active_id)
                if receipt.status in {"queued", "running"}:
                    return receipt
            if self._failures is None:
                self._failures = await asyncio.to_thread(self._restore)
            due = dict(self._due(self.clock()))
            if not due:
                return None
            self._stopping = False
            receipt = jobs.enqueue(
                scope="equity_flow", dedupe_key=_JOB_KEY, operation=lambda: self._collect(due)
            )
            self._active_id = receipt.job_id
            log.info("equity_collection_scheduled job=%s count=%s", receipt.job_id, len(due))
            return receipt

    async def stop(self, jobs):
        self._stopping = True
        if self._active_id:
            # No new reads after stop. At most three bounded provider calls
            # remain in flight, possibly shared with an interactive request.
            await jobs.wait(self._active_id, timeout_seconds=18)

    async def _collect(self, due):
        slots = asyncio.Semaphore(3)
        results = {}

        async def fetch(key, cutoff):
            async with slots:
                if self._stopping or not _enabled():
                    return
                symbol, kind = key.split(":")
                try:
                    meta, _ = await self.reader(kind, symbol, collect_after=cutoff)
                    ok = (
                        meta.status == "ready"
                        and meta.archived
                        and covers_collection(kind, meta.fetched_at, meta.through, cutoff)
                    )
                except Exception as exc:
                    log.warning(
                        "equity_collection_error source=%s error=%s", key, type(exc).__name__
                    )
                    ok = False
                results[key] = ok
                if ok:
                    self._finished[key] = cutoff
                    self._failures.pop(key, None)
                else:
                    old = self._failures.get(key)
                    attempt = old[1] + 1 if old and old[0] == cutoff else 1
                    self._failures[key] = (cutoff, attempt, self.clock().astimezone(UTC))
                    log.warning(
                        "equity_collection_pending source=%s session=%s attempt=%s",
                        key,
                        cutoff.date(),
                        attempt,
                    )

        # Serialize each provider (including both FINRA datasets), while
        # letting the other providers proceed during a timeout.
        providers = {}
        for key, cutoff in due.items():
            kind = key.split(":")[1]
            provider = "finra" if kind.startswith("short_") else kind
            providers.setdefault(provider, []).append((key, cutoff))

        async def collect_provider(entries):
            for key, cutoff in entries:
                await fetch(key, cutoff)

        async with asyncio.TaskGroup() as group:
            for entries in providers.values():
                group.create_task(collect_provider(entries))

        if results:
            try:
                await asyncio.to_thread(self._save)
            except OSError:
                # The immutable source receipts are independent of the retry index.
                log.warning("equity_collection_retry_state_write_failed")
        count = sum(results.values())
        self._last_result = {
            "verified": count,
            "pending": len(results) - count,
            "skipped": len(due) - len(results),
        }
        log.info(
            "equity_collection_finished verified=%d pending=%d skipped=%d outstanding=%d",
            count,
            len(results) - count,
            len(due) - len(results),
            len(self._failures),
        )
        if results and not count:
            raise RuntimeError("equity_collection_no_verified_observations")
        return self._last_result
