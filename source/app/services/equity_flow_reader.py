"""Per-stock, per-provider cache. An outage must never clear other observations."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import httpx
from pydantic import TypeAdapter

from app.core.config import settings
from app.core.paths import app_paths
from app.integrations.equity_eastmoney import fetch_eastmoney
from app.integrations.equity_flow import BENCHMARKS, STOCKS, fetch_stock_flow, flow_through
from app.integrations.equity_prices import fetch_equity_prices
from app.integrations.equity_short import fetch_short_interest, fetch_short_volume
from app.schemas.equity_flow import (
    EastmoneyDay,
    EquityPriceDay,
    ShortPositionDay,
    ShortVolumeDay,
    SourceState,
    StockFlowDay,
)
from app.services.equity_flow_archive import lookup, record

log = logging.getLogger("uvicorn.error")
READERS = {
    "coinglass": (fetch_stock_flow, StockFlowDay),
    "prices": (fetch_equity_prices, EquityPriceDay),
    "short_volume": (fetch_short_volume, ShortVolumeDay),
    "short_interest": (fetch_short_interest, ShortPositionDay),
    "eastmoney": (fetch_eastmoney, EastmoneyDay),
}
_pending: dict[tuple, asyncio.Task] = {}
# Keep an unavailable secondary provider from delaying repeated panel opens.
_retry_after: dict[Path, float] = {}


def _validate(rows, kind, as_of):
    data = TypeAdapter(list[READERS[kind][1]]).validate_python(rows)
    days = [p.day for p in data]
    if not days or len(days) > 500 or days != sorted(set(days)) or days[-1] > as_of.date():
        raise ValueError("invalid equity series")
    if kind == "coinglass":
        from app.services.trading_workspace.equity_calendar import NYSE_US

        if days[-1] > flow_through(as_of) or any(
            not NYSE_US.covers(d) or not NYSE_US.is_trading_day(d) for d in days
        ):
            raise ValueError("invalid CoinGlass receipt")
    return data


def _cached(path, kind, symbol, now):
    try:
        raw = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(raw["fetched_at"])
        if (
            raw["symbol"] == symbol
            and raw["source"] == kind
            and stamp.utcoffset() == timedelta(0)
            and stamp <= now
        ):
            return stamp, _validate(raw["rows"], kind, stamp)
    except FileNotFoundError:
        pass
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError):
        log.warning("equity_cache_invalid source=%s symbol=%s", kind, symbol)
    return None, []


def _publish(path, kind, symbol, stamp, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    data = {
        "symbol": symbol,
        "source": kind,
        "fetched_at": stamp.isoformat(),
        "rows": [x.model_dump(mode="json") for x in rows],
    }
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            json.dump(data, f, ensure_ascii=False)
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _response(kind, stamp, rows, message=None, *, archived=False, as_of=None):
    # A recent HTTP response can still contain an old publication.
    max_age = timedelta(days=35 if kind == "short_interest" else 5)
    if rows and not message and (as_of or datetime.now(UTC)).date() - rows[-1].day > max_age:
        message = "来源最近一条记录较早"
    return SourceState(
        source=kind,
        status=("stale" if message else "ready") if rows else "unavailable",
        fetched_at=stamp,
        archived=archived,
        through=rows[-1].day if rows else None,
        count=len(rows),
        message=message,
    ), rows


def _local_series(path, kind, symbol, now):
    """Recover a committed receipt even if the disposable cache was never replaced."""
    root = app_paths.data_dir
    cached_at, cached = _cached(path, kind, symbol, now)
    # Import legacy caches before any replacement. A conflicting receipt must
    # win at the same time, without destroying the unarchived copy on disk.
    saved = bool(cached) and record(root, kind, symbol, cached_at, cached)
    stamp, rows, warning = lookup(
        root, kind, symbol, now, _validate, newer_than=cached_at if saved else None
    )
    replaceable = not cached or saved
    if rows and (cached_at is None or stamp >= cached_at):
        return stamp, rows, True, replaceable, warning
    return cached_at, cached, saved, replaceable, warning if saved else None


async def _refresh(path, kind, symbol, previous, old, saved, replaceable):
    try:
        fetch = READERS[kind][0]
        rows = await asyncio.wait_for(fetch(symbol), timeout=5 if kind == "eastmoney" else 15)
        stamp = datetime.now(UTC)
        rows = _validate(rows, kind, stamp)
        prior_size = min(len(old), 20) if kind == "coinglass" else len(old)
        if old and (
            rows[-1].day < old[-1].day or (rows[-1].day == old[-1].day and len(rows) < prior_size)
        ):
            raise ValueError("provider_history_regressed")
        # Keep prior observed sessions when the rolling public window advances.
        # All entries represent this exact instrument and feed. No gap filling.
        if kind == "coinglass" and old:
            merged = {row.day: row for row in old}
            merged.update({row.day: row for row in rows})
            rows = [merged[k] for k in sorted(merged)[-250:]]
        archived = await asyncio.to_thread(record, app_paths.data_dir, kind, symbol, stamp, rows)
        try:
            # Never replace the only copy of an older observation.
            if replaceable:
                await asyncio.to_thread(_publish, path, kind, symbol, stamp, rows)
        except OSError:
            log.warning("equity_cache_write_failed source=%s symbol=%s", kind, symbol)
        _retry_after.pop(path, None)
        log.info(
            "equity_published source=%s symbol=%s count=%d through=%s archived=%s",
            kind,
            symbol,
            len(rows),
            rows[-1].day,
            archived,
        )
        return _response(kind, stamp, rows, archived=archived)
    except (
        TimeoutError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        ArithmeticError,
        LookupError,
        OSError,
    ) as exc:
        _retry_after[path] = monotonic() + 90
        log.warning(
            "equity_unavailable source=%s symbol=%s error=%s", kind, symbol, type(exc).__name__
        )
        return _response(kind, previous, old, "读取失败或数据未通过核验", archived=saved)


def covers_collection(kind, stamp, through, cutoff):
    # Short interest is only published twice a month. The receipt time, not
    # the settlement day, proves that we checked for a new publication.
    return bool(
        stamp
        and stamp >= cutoff
        and through
        and (kind == "short_interest" or through >= cutoff.date())
    )


async def read_series(kind, symbol, force=False, *, as_of=None, collect_after=None):
    if kind not in READERS or not (
        symbol in STOCKS.values() or kind == "coinglass" and symbol in BENCHMARKS
    ):
        raise ValueError("invalid equity source")
    if collect_after is not None and (
        as_of is not None
        or force
        or collect_after.utcoffset() != timedelta(0)
        or collect_after > datetime.now(UTC)
    ):
        raise ValueError("invalid equity collection window")
    if as_of is not None:
        if force or as_of.utcoffset() is None or as_of > datetime.now(UTC):
            raise ValueError("invalid equity replay cutoff")
        as_of = as_of.astimezone(UTC)
        stamp, rows, warning = await asyncio.to_thread(
            lookup, app_paths.data_dir, kind, symbol, as_of, _validate
        )
        return _response(kind, stamp, rows, warning, archived=bool(rows), as_of=as_of)
    path = app_paths.cache_dir / "equity-flow-v1" / symbol / (kind + ".json")
    now = datetime.now(UTC)
    stamp, old, saved, replaceable, warning = await asyncio.to_thread(
        _local_series, path, kind, symbol, now
    )
    if warning and old:
        force = True
    if collect_after is not None:
        # The 30-minute interactive TTL can straddle the publication cutoff.
        # Conversely, a valid receipt still covers this session after a restart.
        if old and not force and covers_collection(kind, stamp, old[-1].day, collect_after):
            state, rows = _response(kind, stamp, old, archived=saved)
            if state.status == "ready":
                return state, rows
        force = True
    retry_at = _retry_after.get(path)
    if not force and retry_at is not None and retry_at > monotonic():
        return _response(kind, stamp, old, "等待来源恢复", archived=saved)
    # A forced refresh can fail within the original receipt's 30-minute TTL.
    # Once cooldown ends, recheck the source before treating that receipt as ready.
    if not force and retry_at is None and stamp and now - stamp < timedelta(minutes=30):
        return _response(kind, stamp, old, archived=saved)
    if not settings.research_external_reads_enabled:
        return _response(kind, stamp, old, warning or "未启用外部研究读取", archived=saved)
    key = (asyncio.get_running_loop(), path)
    task = _pending.get(key)
    if task is None:
        task = asyncio.create_task(_refresh(path, kind, symbol, stamp, old, saved, replaceable))
        _pending[key] = task
        task.add_done_callback(lambda _: _pending.pop(key, None))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if collect_after is not None:
            # A page may also be awaiting this bounded refresh. Drain it before
            # shutting down the collector without cancelling the shared read.
            await asyncio.shield(task)
        raise
