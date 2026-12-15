"""Read-only chart research with last-good publications independent of trading state."""

import asyncio
import logging
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.core.config import settings
from app.core.paths import app_paths
from app.schemas.order_flow import OrderFlowFrame, OrderFlowRead
from app.services.closed_candles import candle_close_at
from app.services.order_flow import calculate_order_flow, valid_flow_history, weekly_preview
from app.services.order_flow_review import review
from app.services.order_flow_source import (
    LOWER,
    SYMBOLS,
    FlowSourceError,
    latest_rebase,
    load_order_flow,
    load_week_preview,
)
from app.services.structure.neckline import NECKLINE_LOWER

log = logging.getLogger("uvicorn.error")


@dataclass
class _Refresh:
    task: asyncio.Task
    preview_only: bool
    primary: asyncio.Future | None


_pending: dict[tuple, _Refresh] = {}


def _read(path: Path, iid, tf, now):
    try:
        value = OrderFlowRead.model_validate_json(path.read_bytes())
        if (
            value.status == "ready"
            and value.instrument_id == iid
            and value.symbol == SYMBOLS[iid]
            and value.timeframe == tf
            and value.band_timeframe == NECKLINE_LOWER.get(tf)
            and len(value.stats) == 3
            and value.bars
            and value.bars[-1].close_at <= value.generated_at <= now
        ):
            boundary = latest_rebase(value.symbol, now)
            if boundary and value.bars[0].open_at < boundary:
                return None
            # Early v1 snapshots predate the pending field. A full-window
            # horizon has no split boundary, so every uncounted event is pending.
            for stat in value.stats:
                for horizon in stat.horizons:
                    if "pending" not in horizon.model_fields_set:
                        horizon.pending = stat.events - horizon.samples
            if not valid_flow_history(value):
                raise ValueError("inconsistent order flow history")
            if value.review is None:
                try:
                    value.review = review(value.bars, value.divergences, None, tf)
                except (ArithmeticError, KeyError, ValueError, TypeError):
                    log.warning("order_flow_review_skipped instrument=%s tf=%s", iid, tf)
            return value
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, ArithmeticError):
        log.warning("order_flow_cache_unreadable instrument=%s tf=%s", iid, tf)
    return None


def _save(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(report.model_dump_json().encode())
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _empty(iid, tf, code, note):
    return OrderFlowRead(
        instrument_id=iid,
        timeframe=tf,
        symbol=SYMBOLS.get(iid, ""),
        lower_timeframe=LOWER.get(tf, ""),
        band_timeframe=NECKLINE_LOWER.get(tf),
        status=code,
        message=note,
        generated_at=datetime.now(UTC),
    )


def _fallback(old, iid, tf, note):
    if old:
        return old.model_copy(
            update={
                "status": "stale",
                "message": note + " 保留上次有效结果。" + (old.message or ""),
            }
        )
    return _empty(iid, tf, "unavailable", note)


def _current(report, now):
    return candle_close_at(report.bars[-1].close_at, report.timeframe) > now


def _lost_coverage(old, result):
    # Compare equivalent windows only. A corrected but uncertain trade is
    # different from a missing receipt. Never splice versions to fill gaps.
    if len(result.bars) < len(old.bars):
        return True
    prior = {b.open_at: b for b in old.bars}
    for bar in result.bars:
        before = prior.get(bar.open_at)
        if before and (
            (before.quality != "missing" and bar.quality == "missing")
            or (before.estimated is not None and bar.estimated is None)
        ):
            return True
    return result.bars[-1].cvd is None and old.bars[-1].cvd is not None


async def _refresh(path, iid, tf, old, primary=None):
    try:
        load = (
            load_order_flow(iid, tf, primary.set_result)
            if primary is not None
            else load_order_flow(iid, tf)
        )
        data = await asyncio.wait_for(load, timeout=55)
        result = await asyncio.to_thread(calculate_order_flow, data, iid, tf, datetime.now(UTC))
        if old and (
            result.bars[-1].close_at < old.bars[-1].close_at
            or (result.bars[-1].close_at == old.bars[-1].close_at and _lost_coverage(old, result))
        ):
            return _fallback(old, iid, tf, "本次更新数据不完整。")
        if not _current(result, datetime.now(UTC)):
            return _fallback(old or result, iid, tf, "OKX 尚未提供最新收盘数据。")
        try:
            await asyncio.to_thread(_save, path, result)
        except OSError:
            log.warning("order_flow_cache_write_failed instrument=%s tf=%s", iid, tf)
        log.info(
            "order_flow_published symbol=%s tf=%s count=%s closed=%s",
            result.symbol,
            tf,
            len(result.bars),
            result.bars[-1].close_at.isoformat(),
        )
        return result
    except (TimeoutError, FlowSourceError, ValueError, ArithmeticError, OSError) as exc:
        log.warning(
            "order_flow_unavailable instrument=%s tf=%s error=%s", iid, tf, type(exc).__name__
        )
        return _fallback(old, iid, tf, "OKX 永续成交数据暂不可用或未通过校验，请稍后重试。")


def _hour(at):
    return at.replace(minute=0, second=0, microsecond=0)


def _without_expired_preview(report, now):
    p = report.preview
    if p is None:
        return report
    checked = report.preview_checked_at or report.generated_at
    if (
        report.timeframe == "1w"
        and checked.tzinfo is not None
        and report.generated_at <= checked <= now
        and p.open_at == report.bars[-1].close_at
        and p.close_at == _hour(checked) == _hour(now)
        and p.open_at < p.close_at < p.open_at + timedelta(weeks=1)
        and p.quality == "matched"
        and p.reported is not None
    ):
        return report
    return report.model_copy(update={"preview": None, "preview_checked_at": None})


def _refresh_mode(old, now, force):
    if force or not old or not _current(old, now):
        return "full"
    latest = old.bars[-1]
    complete = latest.cvd is not None and latest.estimated is not None
    recent = now - old.generated_at < timedelta(minutes=15)
    if old.timeframe != "1w":
        return "cached" if recent or complete else "full"

    # Do not freeze an interrupted lower-timeframe load for the whole week.
    # The exchange offers up to 40 weeks of estimates.
    if not complete or any(b.estimated is None for b in old.bars[-40:]):
        return "cached" if recent and _hour(old.generated_at) == _hour(now) else "full"
    if _hour(now) == latest.close_at or old.preview is not None:
        return "cached"
    checked = old.preview_checked_at or old.generated_at
    if (
        checked.tzinfo is not None
        and old.generated_at <= checked <= now
        and _hour(checked) == _hour(now)
        and now - checked < timedelta(minutes=15)
    ):
        return "cached"
    return "preview"


async def _refresh_preview(path, old):
    started = datetime.now(UTC)
    monday = old.bars[-1].close_at
    preview = None
    try:
        hours = await load_week_preview(old.instrument_id, monday, started)
        preview = await asyncio.to_thread(weekly_preview, hours, old.symbol, monday, started)
    except (TimeoutError, FlowSourceError, ValueError, ArithmeticError, OSError) as exc:
        log.warning("order_flow_preview_failed symbol=%s error=%s", old.symbol, type(exc).__name__)
    now = datetime.now(UTC)
    if not _current(old, now):
        return _fallback(old, old.instrument_id, "1w", "新一周的收盘记录待核验。")
    if _hour(started) != _hour(now):
        return old
    result = old.model_copy(update={"preview": preview, "preview_checked_at": started})
    try:
        await asyncio.to_thread(_save, path, result)
    except OSError:
        log.warning("order_flow_preview_write_failed symbol=%s", old.symbol)
    log.info(
        "order_flow_preview_checked symbol=%s ready=%s through=%s",
        old.symbol,
        preview is not None,
        _hour(started).isoformat(),
    )
    return result


async def _first_chart(active, iid, tf):
    # Waiting on shared futures must not propagate a disconnect to the writer.
    await asyncio.wait((active.task, active.primary), return_when=asyncio.FIRST_COMPLETED)
    if active.task.done():
        return None
    try:
        report = await asyncio.to_thread(
            calculate_order_flow,
            active.primary.result(),
            iid,
            tf,
            datetime.now(UTC),
            primary_only=True,
        )
    except (ArithmeticError, ValueError):
        return None
    if active.task.done() or not _current(report, datetime.now(UTC)):
        return None
    return OrderFlowFrame(complete=False, snapshot=report, primary_only=True)


async def stream_order_flow(
    instrument_id: str, timeframe: str, *, force: bool = False, include_primary: bool = True
):
    """At most two frames. One writer per scope, including manual upgrades."""
    iid, tf = instrument_id, timeframe
    if iid not in SYMBOLS or tf not in LOWER:
        yield OrderFlowFrame(
            complete=True,
            snapshot=_empty(iid, tf, "unsupported", "此标的或周期暂无已核验的 OKX 永续订单流。"),
        )
        return
    path = app_paths.cache_dir / "order-flow-v2" / f"{iid}-{tf}.json"
    key = (asyncio.get_running_loop(), path)
    while True:
        old = await asyncio.to_thread(_read, path, iid, tf, datetime.now(UTC))
        now = datetime.now(UTC)
        if old:
            old = _without_expired_preview(old, now)
        mode = _refresh_mode(old, now, force)
        if mode == "cached":
            result = old
            break
        preview_only = mode == "preview"
        if not settings.research_external_reads_enabled:
            result = (
                old if preview_only else _fallback(old, iid, tf, "当前实例未启用外部研究数据读取。")
            )
            break
        active = _pending.get(key)
        if active and active.preview_only and not preview_only:
            # Wait for the current writer before upgrading to a full refresh.
            await asyncio.shield(active.task)
            continue
        if not active:
            # Only an empty or expired window can take the fast path. A
            # same-close correction must pass the full coverage check first.
            primary = None
            if not preview_only and (not old or not _current(old, now)):
                primary = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(
                _refresh_preview(path, old)
                if preview_only
                else _refresh(path, iid, tf, old, primary)
            )
            active = _Refresh(task, preview_only, primary)
            _pending[key] = active
            task.add_done_callback(lambda _: _pending.pop(key, None))
        if active.preview_only:
            yield OrderFlowFrame(complete=False, snapshot=old)
        elif include_primary and not force and active.primary is not None:
            first = await _first_chart(active, iid, tf)
            if first is not None:
                yield first
        result = await asyncio.shield(active.task)
        break
    if result.status == "ready":
        now = datetime.now(UTC)
        result = _without_expired_preview(result, now)
        if not _current(result, now):
            result = _fallback(result, iid, tf, "最新收盘记录待核验。")
    yield OrderFlowFrame(complete=True, snapshot=result)


async def read_order_flow(instrument_id: str, timeframe: str, *, force: bool = False):
    async with aclosing(
        stream_order_flow(instrument_id, timeframe, force=force, include_primary=False)
    ) as frames:
        async for frame in frames:
            if frame.complete:
                return frame.snapshot
