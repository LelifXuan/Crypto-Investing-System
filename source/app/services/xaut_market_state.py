"""XAUT 代理市场状态（黄金工作台行情/技术统计来源）。

float 口径（T3 清偿，见 app/core/float_caliber.py）：价格与数量（close/high/
low/volume、sma、price/xaut_price/sma_50/sma_200 输出）一律 Decimal 承载，
不再经 float 往返；无量纲比率（ret/drawdown/natr/volume_zscore/*_pct）在
Decimal 内完成价格运算后一次性转 float 出口（登记项）。下游 gold_direction
的 _num() 消费与 gold_workbench 的 drawdown 阈值比较均按 Python 精确值语义
（Decimal<float 比较可行）。
"""

from __future__ import annotations

# ruff: noqa: E501
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from statistics import mean, pstdev
from typing import Any

from app.core.decimal_utils import DECIMAL_ZERO, D
from app.core.timeframes import normalize_timeframe_for_cache, normalize_timeframe_for_provider
from app.repositories.market_repository import MarketRepository
from app.services.market import MarketService

XAUT_INSTRUMENT_ID = "xaut-usdt-perp"
XAUT_SYMBOL = "XAUT_USDT"


def _decimal(value: Any) -> Decimal | None:
    """Decode a price/quantity value without a float round-trip (合同口径).

    None stays None（缺失不是 0）；bool 视为无效输入（True 不能当价格 1）。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = D(value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _field(candle: Any, key: str) -> Any:
    return candle.get(key) if isinstance(candle, dict) else getattr(candle, key, None)


def _close(candle: Any) -> Decimal | None:
    return _decimal(_field(candle, "close"))


def _volume(candle: Any) -> Decimal | None:
    return _decimal(_field(candle, "volume"))


def _utc_datetime(value: Any) -> datetime | None:
    """Normalize internal UTC timestamps, including SQLite's naive datetimes."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _timestamp(candle: Any) -> str | None:
    value = _field(candle, "ts_open") or _field(candle, "timestamp") or _field(candle, "updated_at")
    normalized = _utc_datetime(value)
    return normalized.isoformat() if normalized else None


def _sma(values: list[Decimal], window: int) -> Decimal | None:
    if len(values) < window:
        return None
    return mean(values[-window:])


def recent_contiguous_daily_candles(candles: list[Any]) -> list[Any]:
    """Use the latest same-source UTC daily run; never bridge a gap or bad close."""
    recent: list[Any] = []
    later: datetime | None = None
    source: str | None = None
    for candle in reversed(candles):
        current_source = _field(candle, "source")
        if not isinstance(current_source, str) or not current_source.strip():
            break
        if source is not None and current_source != source:
            break
        source = current_source
        raw_time = _field(candle, "ts_open") or _field(candle, "timestamp")
        current = _utc_datetime(raw_time)
        if current is None:
            break
        if later is not None and later - current != timedelta(days=1):
            # Two publications for the latest day have no authoritative
            # ordering here; do not pick one as the current price.
            if len(recent) == 1 and later == current:
                return []
            break
        later = current
        raw_close = _field(candle, "close")
        close = _close(candle) if not isinstance(raw_close, bool) else None
        if close is None or close <= 0:
            break
        recent.append(candle)
    return list(reversed(recent))


def _complete_daily_closes(candles: list[Any], window: int) -> list[Decimal] | None:
    """Require a complete daily window before using its high."""
    if len(candles) < window:
        return None
    recent = recent_contiguous_daily_candles(candles[-window:])
    if len(recent) != window:
        return None
    return [_close(candle) for candle in recent]


def _ret(closes: list[Decimal], days: int) -> float | None:
    """Return ratio over `days` bars: 价格/价格无量纲比率（登记 float 出口）。"""
    if len(closes) <= days:
        return None
    previous = closes[-days - 1]
    latest = closes[-1]
    if not previous:
        return None
    return float((latest - previous) / previous)


def _natr(candles: list[Any], window: int = 14) -> float | None:
    if len(candles) < window + 1:
        return None
    ranges: list[Decimal] = []
    for candle in candles[-window:]:
        high = _decimal(_field(candle, "high"))
        low = _decimal(_field(candle, "low"))
        if high is not None and low is not None:
            ranges.append(max(DECIMAL_ZERO, high - low))
    close = _close(candles[-1])
    if not ranges or not close:
        return None
    return float(mean(ranges) / close)


def _volume_zscore(candles: list[Any], window: int = 30) -> float | None:
    volumes = [
        value for value in (_volume(candle) for candle in candles[-window:]) if value is not None
    ]
    if len(volumes) < 10:
        return None
    sigma = pstdev(volumes)
    if not sigma:
        return 0.0
    return float((volumes[-1] - mean(volumes)) / sigma)


def _window_payload(
    candles: list[Any], label: str, ma_window: int, return_window: int
) -> dict[str, Any]:
    closes = [value for value in (_close(candle) for candle in candles) if value is not None]
    latest = closes[-1] if closes else None
    ma = _sma(closes, ma_window)
    ret_window = _ret(closes, return_window) if len(closes) > return_window else None
    recent_high = max(closes[-26:]) if closes else None
    drawdown = (
        float((latest - recent_high) / recent_high) if latest is not None and recent_high else None
    )
    if latest is None:
        logic = f"{label}窗口暂无 XAUT 代理行情，执行判断降级。"
        trend = "missing"
    elif ma is not None and latest >= ma:
        logic = f"{label}仍在关键均线之上，长期配置结构未被破坏。"
        trend = "above_key_ma"
    elif ma is not None:
        logic = f"{label}跌破关键均线，新增配置需要更强调分批和等待稳定。"
        trend = "below_key_ma"
    else:
        logic = f"{label}样本不足，暂以最近价格变化辅助判断。"
        trend = "sample_limited"
    return {
        "label": label,
        "trend": trend,
        "ret_30d" if label == "日线" else "ret_12w": ret_window,
        "drawdown": drawdown,
        "logic": logic,
        "updated_at": _timestamp(candles[-1]) if candles else None,
    }


def build_xaut_market_state_from_candles(
    candles_1d: list[Any],
    candles_1w: list[Any] | None = None,
) -> dict[str, Any]:
    candles_1w = candles_1w or []
    closes = [value for value in (_close(candle) for candle in candles_1d) if value is not None]
    latest = closes[-1] if closes else None
    sma_50 = _sma(closes, 50)
    sma_200 = _sma(closes, 200)
    drawdown_closes = _complete_daily_closes(candles_1d, 60)
    recent_high = max(drawdown_closes) if drawdown_closes else None
    drawdown_60d = (
        float((drawdown_closes[-1] - recent_high) / recent_high)
        if drawdown_closes is not None and recent_high is not None
        else None
    )
    natr_14 = _natr(candles_1d)
    ret_7d = _ret(closes, 7)
    state = {
        "instrument_id": XAUT_INSTRUMENT_ID,
        "xaut_symbol": XAUT_SYMBOL,
        "source": "gateio",
        "role": "real_time_gold_proxy",
        "timeframes": ["4h", "1d", "1w"],
        "price": latest,
        "ret_1d": _ret(closes, 1),
        "ret_7d": ret_7d,
        "ret_30d": _ret(closes, 30),
        "drawdown_60d": drawdown_60d,
        "natr_14": natr_14,
        "volume_zscore": _volume_zscore(candles_1d),
        "above_ma50": latest > sma_50 if latest is not None and sma_50 is not None else None,
        "above_ma200": latest > sma_200 if latest is not None and sma_200 is not None else None,
        "updated_at": _timestamp(candles_1d[-1]) if candles_1d else None,
        "daily_window": _window_payload(candles_1d, "日线", 50, 30),
        "weekly_window": _window_payload(candles_1w, "周线", 40, 12),
        "sma_50": sma_50,
        "sma_200": sma_200,
        "evidence_level": "proxy" if latest is not None else "missing",
        "data_quality_note": "XAUT_USDT Gate.io 日线代理行情"
        if latest is not None
        else "XAUT 代理行情暂缺",
    }
    state.update(
        {
            "xaut_price": state["price"],
            "xaut_change_7d_pct": ret_7d * 100 if ret_7d is not None else None,
            "natr_pct": natr_14 * 100 if natr_14 is not None else None,
            "distance_to_ma50_pct": float((latest - sma_50) / sma_50 * 100)
            if latest is not None and sma_50
            else None,
            "drawdown_pct": drawdown_60d * 100 if drawdown_60d is not None else None,
        }
    )
    return state


class XautMarketStateService:
    def __init__(self, repository: MarketRepository | None = None) -> None:
        self.repository = repository

    async def _load_candles(self, timeframe: str, limit: int, *, force: bool) -> list[Any]:
        if self.repository is None:
            return []
        if force:
            try:
                return await MarketService(self.repository).sync_candles_from_provider(
                    XAUT_INSTRUMENT_ID,
                    normalize_timeframe_for_provider(timeframe),
                    limit=limit,
                )
            except Exception:
                pass
        return await self.repository.list_candles(
            XAUT_INSTRUMENT_ID,
            normalize_timeframe_for_cache(timeframe),
            limit=limit,
        )

    async def build_state(self, *, force: bool = False) -> dict[str, Any]:
        if self.repository is None:
            return build_xaut_market_state_from_candles([])
        try:
            candles = await self._load_candles("1d", 220, force=force)
            weekly = await self._load_candles("1w", 120, force=force)
        except Exception:
            candles = []
            weekly = []
        return build_xaut_market_state_from_candles(candles, weekly)
