from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from copy import deepcopy
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext

from fastapi.encoders import jsonable_encoder
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.quant.directional import DMI_FORMULA_VERSION
from app.quant.indicators import (
    BBANDS_FORMULA_VERSION,
    RSI_FORMULA_VERSION,
    adx_wilder_series,
    atr_wilder_series,
    bbands_series,
    ema_series,
    kdj_series,
    macd_series,
    obv_series,
    rsi_wilder_series,
    sma_series,
    vwap_series,
)
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    expires_at_for_dataset,
    indicator_series_cache_key,
)
from app.services.closed_candles import (
    CORE_EMA_PROFILE_VERSION,
    REFERENCE_INPUT_CONTRACT,
    REFERENCE_NUMERIC_CODEC,
    decimal_text,
    series_hash,
)

UTC = timezone.utc
CURRENCY_SERIES_CODEC = "decimal-text-v2"
CURRENCY_SERIES_FIELDS = {
    "core": (
        "ema_12",
        "ema_20",
        "ema_6",
        "ema_50",
        "ema_24",
        "ema_52",
        "ema_120",
        "ema_200",
        # 周/日背景使用 SMA50/200（合同 §当前统一边界：周/日 MA50/200 为日线 SMA，
        # 4h EMA 参数候选身份保留）。此前 core 只有 EMA 族，BTC 日线页面因此只能
        # 显示 EMA30/60，看不到合同要求的 SMA50/200（2026-11-21 Codex 复核 T02）。
        "sma_50",
        "sma_200",
        "macd_line",
        "macd_signal",
        "macd_hist",
        "atr_14",
    ),
    "secondary": (
        "bbands_upper",
        "bbands_middle",
        "bbands_lower",
        "obv",
        "obv_change_5",
        "vwap_50",
        "vwap_100",
        "vwap_short",
        "vwap_long",
        "volume",
    ),
}
logger = logging.getLogger(__name__)


# V1.5.4 C1: in-process cache for indicator series.
# The full indicator series (~30 floats per indicator x 240 candles) is
# requested by IndicatorMatrixService.get_matrix, the analysis bundle
# builder, the snapshot builder and the divergence service. The DB-backed
# ComputedDatasetCache returns the same data within one process but
# still pays the JSON-decoder cost on every read. A tiny in-process
# cache keyed on the cache_key string collapses concurrent and
# sequential same-key reads into a single fetch.
_INDICATOR_SERIES_CACHE: dict[str, dict] = {}
_INDICATOR_SERIES_LOCKS: dict[str, asyncio.Lock] = {}
_INDICATOR_SERIES_LOCKS_GUARD = asyncio.Lock()


def _publish_committed_series(session) -> None:
    # A released savepoint is not a committed outer transaction.
    if session.in_nested_transaction():
        return
    pending = session.info.pop("indicator_cache_pending", {})
    for key, payload in pending.items():
        try:
            ComputedDatasetCacheService._remember_series(key, payload)
        except Exception:
            # The database commit already succeeded; a dispensable in-process
            # cache failure must not turn that success into a reported failure.
            logger.warning("indicator process cache publication failed", exc_info=True)


def _discard_uncommitted_series(session) -> None:
    # Clearing entries from an outer transaction on savepoint rollback is
    # conservative: they can be read and cached again after the outer commit.
    session.info.pop("indicator_cache_pending", None)


def _to_decimal_list(values: list) -> list[Decimal]:
    return [item if isinstance(item, Decimal) else Decimal(str(item)) for item in values]


def _field(item, key: str):
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key)


def _to_datetime(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _series_to_json(values: list) -> list[float | None]:
    output: list[float | None] = []
    for item in values:
        if item is None:
            output.append(None)
        else:
            output.append(float(item))
    return output


def _decimal_series_to_json(values: list) -> list[str | None]:
    return [decimal_text(value) if value is not None else None for value in values]


def _valid_currency_series(payload: dict, group: str, count: int) -> bool:
    """A version marker alone cannot make lossy or truncated prices valid."""
    keys = CURRENCY_SERIES_FIELDS["core" if group == "core" else "secondary"]
    try:
        for key in keys:
            values = payload.get(key)
            if not isinstance(values, list) or len(values) != count:
                return False
            if any(
                value is not None and (not isinstance(value, str) or not Decimal(value).is_finite())
                for value in values
            ):
                return False
    except (InvalidOperation, ValueError):
        return False
    return True


def _rolling_change(values: list[Decimal | None], period: int) -> list[Decimal | None]:
    output: list[Decimal | None] = []
    for index, value in enumerate(values):
        if index < period or value is None or values[index - period] is None:
            output.append(None)
            continue
        output.append(value - values[index - period])
    return output


def _obv_slope(
    values: list[Decimal | None],
    volumes: list[Decimal],
    period: int = 5,
) -> list[Decimal | None]:
    output: list[Decimal | None] = []
    for index, value in enumerate(values):
        if index < period or value is None or values[index - period] is None:
            output.append(None)
            continue
        volume_window = volumes[max(0, index - period + 1) : index + 1]
        denominator = sum((abs(item) for item in volume_window), Decimal("0"))
        if denominator == 0:
            output.append(None)
            continue
        output.append((value - values[index - period]) / denominator)
    return output


def _spread_pct(
    first: list[Decimal | None],
    second: list[Decimal | None],
) -> list[Decimal | None]:
    output: list[Decimal | None] = []
    for left, right in zip(first, second, strict=False):
        if left is None or right is None or right == 0:
            output.append(None)
            continue
        output.append(((left - right) / right) * Decimal("100"))
    return output


def _value_slope_pct(values: list[Decimal | None], period: int) -> list[Decimal | None]:
    output: list[Decimal | None] = []
    for index, value in enumerate(values):
        previous = values[index - period] if index >= period else None
        if value is None or previous is None or previous == 0:
            output.append(None)
            continue
        output.append(((value - previous) / previous) * Decimal("100"))
    return output


def _adx_part(adx: dict, canonical: str, legacy: str):
    value = adx.get(canonical) or adx.get(legacy)
    if value is None:
        raise KeyError(f"ADX output missing {canonical}/{legacy}; keys={sorted(adx.keys())}")
    return value


def _cci_series(
    highs: list[Decimal],
    lows: list[Decimal],
    closes: list[Decimal],
    period: int = 20,
    *,
    flat_missing: bool = False,
) -> list[Decimal | None]:
    typical = [
        (highs[index] + lows[index] + close) / (Decimal("1") if flat_missing else Decimal("3"))
        for index, close in enumerate(closes)
    ]
    series: list[Decimal | None] = []
    for index in range(len(typical)):
        if index + 1 < period:
            series.append(None)
            continue
        sample = typical[index - period + 1 : index + 1]
        if flat_missing and all(v == sample[0] for v in sample):
            series.append(None)
            continue
        mean = sum(sample, Decimal("0")) / Decimal(period)
        mean_deviation = sum(abs(item - mean) for item in sample) / Decimal(period)
        if mean_deviation == 0:
            series.append(None if flat_missing else Decimal("0"))
        else:
            series.append((typical[index] - mean) / (Decimal("0.015") * mean_deviation))
    return series


class ComputedDatasetCacheService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def get_or_build_indicator_series(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        candles: list,
        indicator_group: str,
        input_contract: str | None = None,
        closed_input_hash: str | None = None,
        persist_cache: bool = True,
    ) -> dict:
        exact = input_contract == REFERENCE_INPUT_CONTRACT
        if input_contract is not None and not exact:
            raise ValueError("unsupported_indicator_input_contract")
        if exact and not closed_input_hash:
            raise ValueError("closed_indicator_input_hash_required")
        source_data_ts = _to_datetime(_field(candles[-1], "ts_open")) if candles else None
        cache_key = indicator_series_cache_key(
            instrument_id, timeframe, indicator_group, source_data_ts, CACHE_SOURCE_VERSION
        )
        # Timestamp alone cannot identify a series: view windows differ and
        # providers can correct OHLCV without changing the last bar timestamp.
        fingerprint = hashlib.sha256(
            json.dumps(
                [
                    [
                        str(_field(row, field))
                        for field in ("ts_open", "high", "low", "close", "volume")
                    ]
                    for row in candles
                ],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        revision = (
            f":{DMI_FORMULA_VERSION}:{BBANDS_FORMULA_VERSION}:{CURRENCY_SERIES_CODEC}"
            if indicator_group != "core"
            else f":{CORE_EMA_PROFILE_VERSION}:{RSI_FORMULA_VERSION}:{CURRENCY_SERIES_CODEC}"
        )
        cache_key = f"{cache_key}{revision}:{fingerprint}"
        if exact:
            cache_key += (
                f":{REFERENCE_INPUT_CONTRACT}:{REFERENCE_NUMERIC_CODEC}:{closed_input_hash}"
            )
        memory_key = f"{settings.database_url}|{cache_key}"

        # V1.5.4 C1: in-process cache layer.
        # The key includes the complete candle window and content, so a
        # new or corrected candle selects a new entry. We only share
        # the result across concurrent reads in the same worker, not
        # across processes - the DB layer is the source of truth.
        # A transient HTTP projection may race an uncommitted writer. It must
        # consult the committed database, not that writer's process cache.
        if persist_cache and memory_key in _INDICATOR_SERIES_CACHE:
            return deepcopy(_INDICATOR_SERIES_CACHE[memory_key])
        async with _INDICATOR_SERIES_LOCKS_GUARD:
            lock = _INDICATOR_SERIES_LOCKS.get(memory_key)
            if lock is None:
                lock = asyncio.Lock()
                _INDICATOR_SERIES_LOCKS[memory_key] = lock
        async with lock:
            # Re-check after acquiring the lock.
            if persist_cache and memory_key in _INDICATOR_SERIES_CACHE:
                return deepcopy(_INDICATOR_SERIES_CACHE[memory_key])
            cached = await self.repository.get_computed_dataset_cache(cache_key)
            if (
                (
                    not exact
                    or cached is not None
                    and (cached.payload_json or {}).get("_input_contract") == input_contract
                    and (cached.payload_json or {}).get("_input_hash") == closed_input_hash
                    and (cached.payload_json or {}).get("_values_hash")
                    == series_hash(cached.payload_json or {})
                )
                and cached is not None
                and cached.payload_json
                and cached.cache_state in {"fresh", "ready"}
                and cached.payload_json.get("_currency_codec") == CURRENCY_SERIES_CODEC
                and _valid_currency_series(cached.payload_json, indicator_group, len(candles))
                and (
                    indicator_group != "core"
                    or cached.payload_json.get("_ema_profile_version") == CORE_EMA_PROFILE_VERSION
                    and cached.payload_json.get("_rsi_formula") == RSI_FORMULA_VERSION
                )
                and (
                    indicator_group == "core"
                    or cached.payload_json.get("_dmi_formula") == DMI_FORMULA_VERSION
                    and cached.payload_json.get("_bbands_formula") == BBANDS_FORMULA_VERSION
                )
            ):
                if persist_cache:
                    self._remember_after_commit(memory_key, cached.payload_json)
                return deepcopy(cached.payload_json)

            started = time.perf_counter()
            # PERF-P0b: 指标序列构建与 JSON 归一化是纯 CPU 重活（数百根 K 线 ×
            # 全指标组），必须让出事件循环——后台构建期间裸跑会把全服务请求
            # 拖入秒级停摆。
            if exact:
                payload = await asyncio.to_thread(
                    self._build_closed_indicator_series, candles, indicator_group
                )
            else:
                payload = await asyncio.to_thread(
                    self._build_indicator_series, candles, indicator_group
                )
            if exact:
                payload.update(
                    _input_contract=input_contract,
                    _input_hash=closed_input_hash,
                    _numeric_codec=REFERENCE_NUMERIC_CODEC,
                )
                payload["_values_hash"] = series_hash(payload)
            cost_ms = int((time.perf_counter() - started) * 1000)
            if not persist_cache:
                # A read may calculate a transient projection, but must not
                # publish through its read session or suppress a later writer.
                payload["_cache"] = {"cost_ms": cost_ms, "cache_key": cache_key}
                return deepcopy(payload)
            encoded_payload = await asyncio.to_thread(jsonable_encoder, payload)
            await self.repository.upsert_computed_dataset_cache(
                cache_key=cache_key,
                dataset_type=f"indicator_series_{indicator_group}",
                instrument_id=instrument_id,
                timeframe=timeframe,
                source_data_ts=source_data_ts,
                payload_json=encoded_payload,
                cache_state="fresh",
                source_version=CACHE_SOURCE_VERSION,
                calculated_at=datetime.now(timezone.utc)
                if exact
                else source_data_ts
                if source_data_ts
                else datetime.now(timezone.utc),
                expires_at=expires_at_for_dataset(
                    f"indicator_series_{indicator_group}", timeframe=timeframe
                ),
                cost_ms=cost_ms,
                meta_json={"points": len(candles)},
            )
            payload["_cache"] = {"cost_ms": cost_ms, "cache_key": cache_key}
            self._remember_after_commit(memory_key, payload)
            return deepcopy(payload)

    def _remember_after_commit(self, key: str, payload: dict) -> None:
        """Do not publish a transaction's cache entry before it commits."""
        session = getattr(self.repository, "session", None)
        if not isinstance(session, AsyncSession):
            # Lightweight repository stand-ins do not own a DB transaction.
            self._remember_series(key, payload)
            return
        sync_session = session.sync_session
        if not sync_session.info.get("indicator_cache_hooks_installed"):
            event.listen(sync_session, "after_commit", _publish_committed_series)
            event.listen(sync_session, "after_rollback", _discard_uncommitted_series)
            sync_session.info["indicator_cache_hooks_installed"] = True
        sync_session.info.setdefault("indicator_cache_pending", {})[key] = deepcopy(payload)

    @staticmethod
    def _remember_series(key: str, payload: dict) -> None:
        _INDICATOR_SERIES_CACHE[key] = deepcopy(payload)
        while len(_INDICATOR_SERIES_CACHE) > 128:
            oldest = next(iter(_INDICATOR_SERIES_CACHE))
            _INDICATOR_SERIES_CACHE.pop(oldest, None)
            lock = _INDICATOR_SERIES_LOCKS.get(oldest)
            if lock is not None and not lock.locked():
                _INDICATOR_SERIES_LOCKS.pop(oldest, None)

    def _build_closed_indicator_series(self, candles: list, indicator_group: str) -> dict:
        # Keep reference formulas/parameters deterministic; BBands owns its
        # versioned 80-digit context, the other legacy formulas use 28 digits.
        # The closed profile enforces full lookbacks,
        # leaves undefined flat RSI/CCI/KDJ missing, and persists decimal text.
        with localcontext() as ctx:
            ctx.prec = 28
            ctx.rounding = ROUND_HALF_EVEN
            values = self._build_indicator_series(candles, indicator_group, exact=True)
            if indicator_group == "core":
                periods = {"rsi_14": 15, "macd_line": 26, "macd_signal": 34, "macd_hist": 34}
            else:
                periods = {"vwap_50": 50, "vwap_short": 50, "vwap_100": 100, "vwap_long": 100}
                highs = _to_decimal_list([_field(c, "high") for c in candles])
                lows = _to_decimal_list([_field(c, "low") for c in candles])
                closes = _to_decimal_list([_field(c, "close") for c in candles])
                previous_k = previous_d = Decimal(50)
                for key in ("kdj_k", "kdj_d", "kdj_j"):
                    values[key] = [None] * len(candles)
                for i in range(8, len(candles)):
                    top = max(highs[i - 8 : i + 1])
                    bottom = min(lows[i - 8 : i + 1])
                    if top == bottom:
                        continue
                    rsv = 100 * (closes[i] - bottom) / (top - bottom)
                    previous_k = (2 * previous_k + rsv) / 3
                    previous_d = (2 * previous_d + previous_k) / 3
                    for key, value in (
                        ("kdj_k", previous_k),
                        ("kdj_d", previous_d),
                        ("kdj_j", 3 * previous_k - 2 * previous_d),
                    ):
                        values[key][i] = decimal_text(value)
            if indicator_group == "secondary":
                values["percent_b"] = [
                    None if top is None or top == bottom else value
                    for top, bottom, value in zip(
                        values["bbands_upper"],
                        values["bbands_lower"],
                        values["percent_b"],
                        strict=True,
                    )
                ]
            for key, period in periods.items():
                values[key] = [
                    value if i + 1 >= period else None for i, value in enumerate(values[key])
                ]
            return values

    def _build_indicator_series(self, candles: list, indicator_group: str, *, exact=False) -> dict:
        encode = (
            (lambda values: [decimal_text(v) if v is not None else None for v in values])
            if exact
            else _series_to_json
        )
        closes = _to_decimal_list([_field(item, "close") for item in candles])
        highs = _to_decimal_list([_field(item, "high") for item in candles])
        lows = _to_decimal_list([_field(item, "low") for item in candles])
        volumes = _to_decimal_list([_field(item, "volume") for item in candles])
        if indicator_group == "core":
            macd = macd_series(closes)
            atr = atr_wilder_series(highs, lows, closes, 14)
            return {
                "_currency_codec": CURRENCY_SERIES_CODEC,
                "_rsi_formula": RSI_FORMULA_VERSION,
                "_ema_profile_version": CORE_EMA_PROFILE_VERSION,
                "ema_20": _decimal_series_to_json(ema_series(closes, 20).series),
                "ema_50": _decimal_series_to_json(ema_series(closes, 50).series),
                "ema_200": _decimal_series_to_json(ema_series(closes, 200).series),
                "ema_6": _decimal_series_to_json(ema_series(closes, 6).series),
                "ema_24": _decimal_series_to_json(ema_series(closes, 24).series),
                "ema_52": _decimal_series_to_json(ema_series(closes, 52).series),
                "ema_120": _decimal_series_to_json(ema_series(closes, 120).series),
                "ema_12": _decimal_series_to_json(ema_series(closes, 12).series),
                # 合同要求周/日引用日线 SMA50/200；与 EMA 族并存，不互相替代。
                "sma_50": _decimal_series_to_json(sma_series(closes, 50).series),
                "sma_200": _decimal_series_to_json(sma_series(closes, 200).series),
                "rsi_14": encode(rsi_wilder_series(closes, 14).series),
                "macd_line": _decimal_series_to_json(macd.macd.series),
                "macd_signal": _decimal_series_to_json(macd.signal.series),
                "macd_hist": _decimal_series_to_json(macd.histogram.series),
                "atr_14": _decimal_series_to_json(atr.series),
                "natr_14": encode(
                    [
                        ((value / close) * Decimal("100")) if value is not None and close else None
                        for value, close in zip(atr.series, closes, strict=False)
                    ]
                ),
            }
        adx = adx_wilder_series(highs, lows, closes, 14)
        boll = bbands_series(closes, 20, Decimal("2"))
        kdj = kdj_series(highs, lows, closes, 9)
        obv_values = obv_series(closes, volumes).series
        vwap_50 = vwap_series(highs, lows, closes, volumes, 50).series
        vwap_100 = vwap_series(highs, lows, closes, volumes, 100).series
        return {
            "_currency_codec": CURRENCY_SERIES_CODEC,
            "bbands_upper": _decimal_series_to_json(boll.upper.series),
            "bbands_middle": _decimal_series_to_json(boll.middle.series),
            "bbands_lower": _decimal_series_to_json(boll.lower.series),
            "bbands_width": encode(boll.bandwidth.series),
            "percent_b": encode(boll.percent_b.series),
            "_bbands_formula": BBANDS_FORMULA_VERSION,
            "adx_14": encode(adx["adx"].series),
            "_dmi_formula": DMI_FORMULA_VERSION,
            "plus_di": encode(_adx_part(adx, "plus_di", "+di").series),
            "minus_di": encode(_adx_part(adx, "minus_di", "-di").series),
            "obv": _decimal_series_to_json(obv_values),
            "obv_change_5": _decimal_series_to_json(_rolling_change(obv_values, 5)),
            "obv_slope": encode(_obv_slope(obv_values, volumes, 5)),
            "vwap_50": _decimal_series_to_json(vwap_50),
            "vwap_100": _decimal_series_to_json(vwap_100),
            "vwap_short": _decimal_series_to_json(vwap_50),
            "vwap_long": _decimal_series_to_json(vwap_100),
            "price_vs_vwap_short_pct": encode(_spread_pct(closes, vwap_50)),
            "price_vs_vwap_long_pct": encode(_spread_pct(closes, vwap_100)),
            "vwap_spread_pct": encode(_spread_pct(vwap_50, vwap_100)),
            "vwap_slope_10": encode(_value_slope_pct(vwap_50, 10)),
            "vwap_slope_short_10": encode(_value_slope_pct(vwap_50, 10)),
            "vwap_slope_long_10": encode(_value_slope_pct(vwap_100, 10)),
            "kdj_k": encode(kdj.k.series),
            "kdj_d": encode(kdj.d.series),
            "kdj_j": encode(kdj.j.series),
            "cci_20": encode(_cci_series(highs, lows, closes, 20, flat_missing=exact)),
            "volume": _decimal_series_to_json(volumes),
        }
