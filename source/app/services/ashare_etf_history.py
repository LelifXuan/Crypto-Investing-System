"""Cached ETF history NAV service.

Reads/writes per-symbol history JSON files under ``runtime/cache/fund_history``.
A single symbol's history is stored as::

    {
      "code": "563010",
      "market": "SH",
      "secid": "1.563010",
      "name": "...",
      "source": "eastmoney_kline",
      "coverage_start": "2020-08-12",
      "coverage_end": "2026-08-04",
      "last_updated": "2026-08-04T16:00:00Z",
      "points": [{"date": "...", "close": 1.234, ...}, ...]
    }

The published cache is one coherent series per symbol. Refreshes fetch the
complete cached window so that source changes and price revisions can be
detected. An incompatible series is replaced only
after the new source covers every previously cached day; the old input is
archived by content hash for audit and is never used as an active series.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable
from weakref import WeakKeyDictionary, WeakValueDictionary

from app.core.paths import app_paths
from app.integrations.cn_etf_history import (
    DEFAULT_HISTORY_YEARS,
    EastmoneyFundKlineClient,
    EtfHistoryFetchResult,
    EtfKlinePoint,
    _decimal_or_none,
)

logger = logging.getLogger(__name__)

UTC = timezone.utc
CHINA_TIME = timezone(timedelta(hours=8))
# Allow the close feed a short publication interval; live quotes remain a
# separate valuation, never a durable daily bar before this time.
DAILY_PUBLICATION_HOUR = 15
DAILY_PUBLICATION_MINUTE = 10

CACHE_SUBDIR = "fund_history"
_LOOP_LOCKS: WeakKeyDictionary = WeakKeyDictionary()


def _history_lock(code: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _LOOP_LOCKS.setdefault(loop, WeakValueDictionary())
    lock = locks.get(code)
    if lock is None:
        lock = asyncio.Lock()
        locks[code] = lock
    return lock


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def closed_history_end(requested: date, now: datetime) -> date:
    """Cap an upstream daily request at the last potentially closed day."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(CHINA_TIME)
    cutoff = local.replace(
        hour=DAILY_PUBLICATION_HOUR, minute=DAILY_PUBLICATION_MINUTE, second=0, microsecond=0
    )
    last_possible = local.date() if local >= cutoff else local.date() - timedelta(days=1)
    return min(requested, last_possible)


def is_final_daily_point(point: EtfKlinePoint, snapshot: EtfHistorySnapshot, now: datetime) -> bool:
    """Accept a day only if its recorded observation was after that close."""
    if point.trade_date > closed_history_end(point.trade_date, now):
        return False
    try:
        observed = (
            datetime.fromisoformat(point.observed_at)
            if point.observed_at
            else snapshot.last_updated
        )
    except (ValueError, TypeError):
        return False
    if observed.tzinfo is None or observed.utcoffset() is None:
        return False
    local_observed = observed.astimezone(CHINA_TIME)
    if local_observed.date() > point.trade_date:
        return True
    return local_observed.date() == point.trade_date and (
        local_observed.hour,
        local_observed.minute,
    ) >= (DAILY_PUBLICATION_HOUR, DAILY_PUBLICATION_MINUTE)


def _same_market_values(left: EtfKlinePoint, right: EtfKlinePoint) -> bool:
    for key in ("open", "close", "high", "low", "volume", "amount", "amplitude_pct"):
        old = getattr(left, key)
        new = getattr(right, key)
        if old is None or new is None:
            if old is not new:
                return False
        elif Decimal(str(old)) != Decimal(str(new)):
            return False
    return True


def cache_dir() -> Path:
    """Return the per-symbol history cache directory, creating it lazily."""

    root = app_paths.cache_dir / CACHE_SUBDIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def normalize_etf_code(code: str) -> str:
    """Accept only a six-digit mainland security code, never a filesystem path."""
    normalized = str(code).strip()
    if len(normalized) != 6 or not normalized.isascii() or not normalized.isdigit():
        raise ValueError("invalid_etf_code")
    return normalized


def cache_path_for_code(code: str) -> Path:
    root = cache_dir()
    path = root / f"{normalize_etf_code(code)}.json"
    if path.resolve().parent != root.resolve():
        raise ValueError("etf_history_path_outside_cache")
    return path


@dataclass(slots=True)
class EtfHistorySnapshot:
    """Resolved view of cached history for one ETF symbol."""

    code: str
    market: str
    secid: str
    name: str | None
    source: str
    coverage_start: date
    coverage_end: date
    last_updated: datetime
    points: list[EtfKlinePoint]
    previous_history_archive_sha256: str | None = None
    checked_from_date: date | None = None
    unconfirmed_dates: tuple[date, ...] = ()

    @property
    def nav_by_date(self) -> dict[date, Decimal]:
        return {p.trade_date: p.close for p in self.points}


def history_source_metadata(snapshot: EtfHistorySnapshot) -> dict[str, Any]:
    """Report only the provenance and clock actually retained for these bars."""
    updated = snapshot.last_updated
    if updated.tzinfo is None or updated.utcoffset() is None:
        updated = None
    else:
        updated = updated.astimezone(UTC)
    return {
        "latest_source": snapshot.source if snapshot.source != "unknown" else None,
        "coverage_start": snapshot.coverage_start,
        "coverage_end": snapshot.coverage_end,
        "checked_from_date": snapshot.checked_from_date,
        "cache_updated_at": updated,
        "observed_sources": sorted({p.source for p in snapshot.points if p.source}),
        "price_adjustments": sorted(
            {p.price_adjustment for p in snapshot.points if p.price_adjustment}
        ),
        "unattributed_bars": sum(not p.source or not p.price_adjustment for p in snapshot.points),
        "previous_history_archive_sha256": snapshot.previous_history_archive_sha256,
    }


def history_price_basis(snapshots: Iterable[EtfHistorySnapshot]) -> str:
    """Describe actual bars; missing or mixed adjustment is never guessed."""
    known = {"unadjusted", "forward_adjusted", "backward_adjusted"}
    bases = {
        p.price_adjustment if p.price_adjustment in known else "unknown"
        for snapshot in snapshots
        for p in snapshot.points
    }
    if not bases:
        return "unknown"
    return next(iter(bases)) if len(bases) == 1 else "mixed"


class EtfHistoryService:
    """Async service for read-through cached ETF NAV history."""

    def __init__(
        self,
        *,
        client: EastmoneyFundKlineClient | None = None,
        default_beg: date | None = None,
    ) -> None:
        self.client = client or EastmoneyFundKlineClient()
        self.default_beg = default_beg

    async def get_snapshot(
        self,
        code: str,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
        force_refresh: bool = False,
        fetch: bool = True,
        strict_fetch: bool = False,
    ) -> EtfHistorySnapshot:
        """Return the cached snapshot, fetching from upstream if necessary.

        ``from_date`` / ``to_date`` only narrow the returned ``points``;
        they do not shrink the underlying cache. If the requested window
        extends past the checked interval, a full-window comparison is
        triggered — UNLESS ``fetch=False``, in which case the
        cache is read as-is (the caller wants "database-only" history:
        today's new bars are appended by an explicit import step, never
        pulled implicitly during a computation).
        """
        normalized = normalize_etf_code(code)
        now = utc_now()
        today = now.astimezone(CHINA_TIME).date()

        if to_date is None:
            to_date = today
        if from_date is None:
            from_date = self.default_beg or (today - timedelta(days=365 * DEFAULT_HISTORY_YEARS))

        existing = self._read_cache(normalized)
        safe_end = closed_history_end(to_date, now)
        needs_fetch = (
            force_refresh
            or existing is None
            or self.needs_refresh(existing, from_date, safe_end, now=now)
        )

        if needs_fetch and fetch:
            async with _history_lock(normalized):
                existing = self._read_cache(normalized)
                if (
                    force_refresh
                    or existing is None
                    or self.needs_refresh(existing, from_date, safe_end, now=now)
                ):
                    await self._fetch_and_merge(
                        normalized, from_date, safe_end, existing, strict_fetch=strict_fetch
                    )
                existing = self._read_cache(normalized)

        if existing is None:
            raise FileNotFoundError(f"etf_history_empty:{normalized}")

        # Narrow points to the requested window (inclusive on both sides).
        # With ``fetch=False`` the window may extend past cached coverage;
        # we simply return everything the cache holds inside it (the
        # coverage metadata tells the caller how fresh the data is).
        narrowed = [
            p
            for p in existing.points
            if from_date <= p.trade_date <= to_date and is_final_daily_point(p, existing, now)
        ]
        unconfirmed = tuple(
            p.trade_date
            for p in existing.points
            if from_date <= p.trade_date <= to_date and not is_final_daily_point(p, existing, now)
        )
        return EtfHistorySnapshot(
            code=existing.code,
            market=existing.market,
            secid=existing.secid,
            name=existing.name,
            source=existing.source,
            coverage_start=existing.coverage_start,
            coverage_end=existing.coverage_end,
            last_updated=existing.last_updated,
            points=narrowed,
            previous_history_archive_sha256=existing.previous_history_archive_sha256,
            checked_from_date=existing.checked_from_date,
            unconfirmed_dates=unconfirmed,
        )

    async def prefetch_universe(self, codes: Iterable[str]) -> None:
        """Cold-start helper: prefetch all HALO + cashflow symbols.

        Runs sequentially to avoid hammering the upstream endpoint.
        """
        for code in codes:
            try:
                await self.get_snapshot(code)
            except Exception as exc:  # noqa: BLE001
                logger.warning("etf_history_prefetch_failed code=%s err=%s", code, exc)

    # --- internals ------------------------------------------------------

    @staticmethod
    def needs_refresh(
        snapshot: EtfHistorySnapshot, from_date: date, to_date: date, *, now: datetime | None = None
    ) -> bool:
        # A checked start can precede the first listing day. Remember it so
        # an empty pre-listing interval does not trigger endless refreshes.
        checked_from = snapshot.checked_from_date or snapshot.coverage_start
        expected = {"eastmoney_kline": "unadjusted", "sina_kline": "unadjusted"}.get(
            snapshot.source
        )
        provenance_unknown = expected is None or any(
            p.source != snapshot.source or p.price_adjustment != expected for p in snapshot.points
        )
        observed = now or utc_now()
        safe_end = closed_history_end(to_date, observed)
        unconfirmed = any(
            p.trade_date <= safe_end and not is_final_daily_point(p, snapshot, observed)
            for p in snapshot.points
        ) or any(day <= safe_end for day in snapshot.unconfirmed_dates)
        return (
            provenance_unknown
            or unconfirmed
            or from_date < checked_from
            or safe_end > snapshot.coverage_end
        )

    def _read_cache(self, code: str) -> EtfHistorySnapshot | None:
        path = cache_path_for_code(code)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("etf_history_cache_corrupt code=%s err=%s", code, exc)
            raise ValueError("etf_history_cache_corrupt") from exc
        snapshot = _snapshot_from_dict(raw)
        if snapshot.code != normalize_etf_code(code):
            raise ValueError("etf_history_cache_identity_mismatch")
        return snapshot

    async def _fetch_and_merge(
        self,
        code: str,
        from_date: date,
        to_date: date,
        existing: EtfHistorySnapshot | None,
        *,
        strict_fetch: bool = False,
    ) -> None:
        # Compare the full cached window so revisions and old adjusted
        # series cannot be silently combined with new unadjusted prices.
        fetch_beg = min(from_date, existing.coverage_start) if existing else from_date
        fetch_end = max(to_date, existing.coverage_end) if existing else to_date
        path = cache_path_for_code(code)
        original = path.read_bytes() if path.exists() else None
        try:
            if fetch_beg > fetch_end:
                return
            result = await self.client.fetch_history(code, beg=fetch_beg, end=fetch_end)
            actual_source = (
                getattr(self.client, "last_success_source", None) or self.client.provider_id
            )
            latest_existing = self._read_cache(code)
            current = path.read_bytes() if path.exists() else None
            if current != original:
                raise ValueError("etf_history_changed_during_refresh")
            if result.code != code or result.fetched_at.utcoffset() != timedelta(0):
                raise ValueError("etf_history_source_identity_invalid")
            adjustment = result.price_adjustment or "unknown"
            if actual_source in {"eastmoney_kline", "sina_kline"} and adjustment != "unadjusted":
                raise ValueError("etf_history_price_basis_unverified")
            unique = {}
            safe_result_end = closed_history_end(fetch_end, result.fetched_at)
            for point in result.points:
                if not fetch_beg <= point.trade_date <= safe_result_end:
                    continue
                if not math.isfinite(point.close) or point.close <= 0:
                    raise ValueError("etf_history_invalid_close")
                if point.trade_date in unique and unique[point.trade_date] != point:
                    raise ValueError("etf_history_duplicate_conflict")
                unique[point.trade_date] = point
            points = [
                replace(
                    point,
                    source=actual_source,
                    price_adjustment=adjustment,
                    observed_at=result.fetched_at.isoformat(),
                )
                for day, point in sorted(unique.items())
            ]
            if not points:
                raise ValueError("etf_history_empty_provider_response")
            checked_from = fetch_beg
            if result.window_start_limited:
                # If the response fills the requested limit, earlier days
                # cannot be classified as pre-listing or absent on that basis.
                checked_from = max(fetch_beg, min(point.trade_date for point in result.points))
            previous = {p.trade_date: p for p in latest_existing.points} if latest_existing else {}
            if not previous.keys() <= unique.keys():
                raise ValueError("etf_history_replacement_incomplete")
            # Unknown provenance, revised prices, or changed source/adjustment
            # require a whole-series replacement, never a mixed tail.
            replace_series = latest_existing is not None and (
                latest_existing.source != actual_source
                or any(
                    old.source != actual_source
                    or old.price_adjustment != adjustment
                    or not _same_market_values(old, unique[day])
                    for day, old in previous.items()
                )
            )
            archive_hash = None
            if replace_series:
                assert original is not None
                archive_hash = self._archive_previous(code, original)
            elif latest_existing:
                # A previously intraday observation can have the same final
                # values. Confirm its provenance without archiving unchanged
                # market facts; otherwise it would remain unconfirmed forever.
                confirmed = {
                    point.trade_date: point
                    for point in points
                    if point.trade_date in previous
                    and not is_final_daily_point(
                        previous[point.trade_date], latest_existing, result.fetched_at
                    )
                }
                if confirmed:
                    latest_existing = replace(
                        latest_existing,
                        points=[confirmed.get(p.trade_date, p) for p in latest_existing.points],
                        last_updated=result.fetched_at,
                    )
                points = [point for point in points if point.trade_date not in previous]
                if (
                    not points
                    and (
                        latest_existing.checked_from_date is not None
                        and latest_existing.checked_from_date <= checked_from
                    )
                    and not confirmed
                ):
                    return
            result = replace(result, points=points)
            existing = None if replace_series else latest_existing
        except Exception as exc:  # noqa: BLE001
            logger.warning("etf_history_fetch_failed code=%s err=%s", code, exc)
            if existing is None or strict_fetch:
                raise
            # Stale-but-readable: keep cache.
            return
        merged = _merge_points(existing, result)
        if archive_hash:
            merged.previous_history_archive_sha256 = archive_hash
        merged.checked_from_date = checked_from
        self._write_cache(code, merged, result)

    @staticmethod
    def _archive_previous(code: str, original: bytes) -> str:
        digest = hashlib.sha256(original).hexdigest()
        directory = cache_dir() / "source" / "history_archive" / code
        directory.mkdir(parents=True, exist_ok=True)
        archive = directory / f"{digest}.json"
        try:
            with archive.open("xb") as target:
                target.write(original)
        except FileExistsError:
            if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
                raise ValueError("etf_history_archive_hash_conflict") from None
        return digest

    def _write_cache(
        self, code: str, snapshot: EtfHistorySnapshot, latest: EtfHistoryFetchResult
    ) -> None:
        # Reflect the real provider that returned data (e.g. "sina_kline"
        # when Eastmoney's CDN was unreachable). Falls back to the client's
        # nominal provider_id when the chain has no success marker yet.
        actual_source = getattr(self.client, "last_success_source", None) or self.client.provider_id
        payload = {
            "code": snapshot.code,
            "market": snapshot.market,
            "secid": snapshot.secid,
            "name": snapshot.name or latest.name,
            "source": actual_source,
            "coverage_start": snapshot.coverage_start.isoformat(),
            "coverage_end": snapshot.coverage_end.isoformat(),
            "last_updated": snapshot.last_updated.isoformat(),
            "previous_history_archive_sha256": snapshot.previous_history_archive_sha256,
            "checked_from_date": (
                snapshot.checked_from_date.isoformat() if snapshot.checked_from_date else None
            ),
            "points": [p.to_dict() for p in snapshot.points],
        }
        path = cache_path_for_code(code)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


# --- pure helpers (no I/O, easy to unit test) ---------------------------


def _snapshot_from_dict(raw: dict[str, Any]) -> EtfHistorySnapshot:
    coverage_start = date.fromisoformat(raw["coverage_start"])
    coverage_end = date.fromisoformat(raw["coverage_end"])
    last_updated = datetime.fromisoformat(raw["last_updated"])
    points = [_point_from_dict(p) for p in raw.get("points", [])]
    return EtfHistorySnapshot(
        code=raw["code"],
        market=raw["market"],
        secid=raw["secid"],
        name=raw.get("name"),
        source=raw.get("source") or "unknown",
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        last_updated=last_updated,
        points=points,
        previous_history_archive_sha256=raw.get("previous_history_archive_sha256"),
        checked_from_date=(
            date.fromisoformat(raw["checked_from_date"]) if raw.get("checked_from_date") else None
        ),
    )


def _point_from_dict(d: dict[str, Any]) -> EtfKlinePoint:
    close = _decimal_or_none(d.get("close"))
    if close is None:
        raise ValueError("etf_history_invalid_close")
    return EtfKlinePoint(
        trade_date=date.fromisoformat(d["date"]),
        open=_decimal_or_none(d.get("open")),
        close=close,
        high=_decimal_or_none(d.get("high")),
        low=_decimal_or_none(d.get("low")),
        volume=_decimal_or_none(d.get("volume")),
        amount=_decimal_or_none(d.get("amount")),
        amplitude_pct=_decimal_or_none(d.get("amplitude_pct")),
        source=d.get("source"),
        price_adjustment=d.get("price_adjustment"),
        observed_at=d.get("observed_at"),
        source_document_sha256=d.get("source_document_sha256"),
    )


def _merge_points(
    existing: EtfHistorySnapshot | None,
    latest: EtfHistoryFetchResult,
) -> EtfHistorySnapshot:
    if existing is None:
        coverage_start = latest.points[0].trade_date if latest.points else utc_now().date()
        coverage_end = latest.points[-1].trade_date if latest.points else utc_now().date()
        return EtfHistorySnapshot(
            code=latest.code,
            market=latest.market,
            secid=latest.secid,
            name=latest.name,
            source=(
                latest.points[0].source if latest.points and latest.points[0].source else "unknown"
            ),
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            last_updated=latest.fetched_at,
            points=list(latest.points),
        )

    by_date: dict[date, EtfKlinePoint] = {p.trade_date: p for p in existing.points}
    for p in latest.points:
        by_date.setdefault(p.trade_date, p)
    merged = sorted(by_date.values(), key=lambda p: p.trade_date)
    return EtfHistorySnapshot(
        code=existing.code,
        market=existing.market,
        secid=existing.secid,
        name=existing.name or latest.name,
        source=existing.source,
        coverage_start=merged[0].trade_date,
        coverage_end=merged[-1].trade_date,
        last_updated=latest.fetched_at,
        points=merged,
        previous_history_archive_sha256=existing.previous_history_archive_sha256,
        checked_from_date=existing.checked_from_date,
    )


def run_async(coro: Any) -> Any:
    """Helper for tests: run a coroutine in a fresh event loop."""

    return asyncio.get_event_loop().run_until_complete(coro)


def point_close_decimal(point: EtfKlinePoint) -> Decimal:
    """Return close price as Decimal to avoid float drift in equity math."""
    return Decimal(str(point.close))


__all__ = [
    "CACHE_SUBDIR",
    "EtfHistoryService",
    "EtfHistorySnapshot",
    "cache_dir",
    "cache_path_for_code",
    "point_close_decimal",
    "run_async",
    "utc_now",
]
