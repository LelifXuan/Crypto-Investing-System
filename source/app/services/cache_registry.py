from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_cache,
)
from app.db.models.market import ComputedDatasetCache, PageSnapshotCache

UTC = timezone.utc
# v4 fences pre-upgrade analysis/strategy snapshots that can contain values
# derived from the old unverified macro calendar. Historical rows are retained.
# v5（2026-11-21）：核心指标序列新增 sma_50 / sma_200（合同要求周/日引用日线
# SMA50/200）。序列形状变了，v4 缓存不含这两条键，必须换新键重算，不能拿旧缓存
# 继续冒充"已包含 SMA"。
CACHE_SOURCE_VERSION = "v5"
KNOWLEDGE_CATALOG_VERSION = "v4"

STRATEGY_TTL_SECONDS = {
    "15m": 120,
    "1h": 300,
    "4h": 900,
    "1d": 3600,
    "1w": 21600,
    "30d": 43200,
    "1M": 43200,
}

STRATEGY_DEPENDENCY_MAX_STALE_SECONDS = {
    "15m": 300,
    "1h": 600,
    "4h": 1800,
    "1d": 7200,
    "1w": 43200,
    "30d": 86400,
    "1M": 86400,
}

SOURCE_FRESHNESS_SECONDS = {
    "mark": 60,
    "1h": 90 * 60,
    "4h": 5 * 60 * 60,
    "1d": 36 * 60 * 60,
    "1w": 9 * 24 * 60 * 60,
    "30d": 45 * 24 * 60 * 60,
    "daily": 3 * 24 * 60 * 60,
    "weekly": 14 * 24 * 60 * 60,
    "monthly": 45 * 24 * 60 * 60,
    "quarterly": 120 * 24 * 60 * 60,
}

SOURCE_USABLE_STALE_MULTIPLIER = {
    "mark": 5.0,
    "1h": 2.0,
    "4h": 2.0,
    "1d": 2.0,
    "1w": 1.2,
    "30d": 1.2,
    "daily": 1.5,
    "weekly": 1.5,
    "monthly": 1.5,
    "quarterly": 1.5,
}


@dataclass(frozen=True, slots=True)
class SourceFreshness:
    state: str
    age_seconds: int | None
    fresh_for_seconds: int
    usable_for_seconds: int


def source_freshness(
    source_ts: datetime | None,
    frequency: str,
    *,
    now: datetime | None = None,
) -> SourceFreshness:
    normalized = normalize_timeframe_for_cache(frequency)
    key = normalized if normalized in SOURCE_FRESHNESS_SECONDS else frequency.lower().strip()
    fresh_for = SOURCE_FRESHNESS_SECONDS.get(key, SOURCE_FRESHNESS_SECONDS["daily"])
    multiplier = SOURCE_USABLE_STALE_MULTIPLIER.get(key, 1.5)
    usable_for = int(fresh_for * multiplier)
    if source_ts is None:
        return SourceFreshness("missing", None, fresh_for, usable_for)
    current = now or datetime.now(UTC)
    aware_source = source_ts if source_ts.tzinfo else source_ts.replace(tzinfo=UTC)
    age_seconds = max(0, int((current - aware_source).total_seconds()))
    if age_seconds <= fresh_for:
        state = "fresh"
    elif age_seconds <= usable_for:
        state = "usable_stale"
    else:
        state = "expired"
    return SourceFreshness(state, age_seconds, fresh_for, usable_for)


def analysis_cache_key(
    instrument_id: str,
    timeframe: str,
    limit: int,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "analysis:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:"
        f"{bucket_limit(limit)}:{source_version}"
    )


def structure_bundle_cache_key(
    instrument_id: str,
    timeframe: str,
    include_geometry: bool,
    candles_limit: int,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "structure_bundle:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:"
        f"{include_geometry}:{bucket_limit(candles_limit)}:{source_version}"
    )


def alerts_bundle_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "alerts_bundle:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def monitoring_dashboard_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "monitoring_dashboard:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def strategy_bundle_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "strategy_bundle:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def strategy_snapshot_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    """Cache key for the raw strategy *snapshot* (feature bundle).

    Namespaced apart from ``strategy_bundle_cache_key`` (the validated
    decision bundle): the snapshot has no ``strategy_state`` and must
    never be served as a ``StrategyBundleRead``. Readers that accept
    either shape (monitoring dashboard) try the bundle key first.
    """
    return (
        "strategy_snapshot:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def strategy_unified_cache_key(
    instrument_id: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return f"strategy_unified:{normalize_instrument_id(instrument_id)}:{source_version}"


def btc_derivatives_dashboard_cache_key(
    *,
    expiry: str | None = None,
    expiry_mode: str = "constant_maturity",
    maturity_bucket: str = "60D",
    window: str | None = None,
    strike_range_pct: str = "30",
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    """Published-snapshot key for one BTC derivatives dashboard variant.

    2026-10-11（解耦批）：GET /btc-derivatives/dashboard 改为读已发布快照，
    变体参数全部进 key——默认变体由页面访问持续保鲜，用户选过的变体在
    TTL 内重复访问也直接命中，不再每次切页都全量重建仪表盘。
    """
    return ":".join(
        [
            "btc_derivatives_dashboard",
            expiry or "-",
            expiry_mode,
            maturity_bucket,
            window or "-",
            strike_range_pct,
            source_version,
        ]
    )


def market_context_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "market_context:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def monitoring_decision_brief_cache_key(
    instrument_id: str,
    timeframe: str,
    snapshot_id: str,
    source_version: str = "decision_brief_v1",
) -> str:
    """Cache key for a persisted monitoring decision_brief snapshot.

    ``snapshot_id`` is an ISO-format UTC timestamp; the caller generates it
    so multiple refreshes in the same second do not collide. The key is
    versioned independently of PageSnapshotCache so the dataset can be
    invalidated by a V1.5.1 schema bump without touching other caches.
    """

    return (
        "monitoring_decision_brief:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:"
        f"{snapshot_id}:{source_version}"
    )


def macro_calendar_cache_key(
    limit: int,
    status: str | None,
    event_key: str | None,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return f"macro_calendar:{status or '-'}:{limit}:{source_version}:{event_key or '-'}"


def macro_overview_cache_key(
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return f"macro_overview:{source_version}"


def market_events_cache_key(
    limit: int,
    translate: bool,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return f"market_events:{limit}:{str(bool(translate)).lower()}:{source_version}"


def indicator_series_cache_key(
    instrument_id: str,
    timeframe: str,
    indicator_group: str,
    source_data_ts: datetime | None,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    ts_key = int(source_data_ts.timestamp()) if source_data_ts else "na"
    return (
        "indicator_series:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:"
        f"{indicator_group}:{ts_key}:{source_version}"
    )


def microstructure_cache_key(
    instrument_id: str,
    timeframe: str,
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "microstructure:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:{source_version}"
    )


def knowledge_catalog_cache_key(version: str = KNOWLEDGE_CATALOG_VERSION) -> str:
    return f"knowledge_catalog:{version}"


def strategy_scan_cache_key(
    source_version: str = f"{CACHE_SOURCE_VERSION}-opportunity-v4",
) -> str:
    return f"strategy_scan:{source_version}"


def strategy_ttl_seconds_for_timeframe(timeframe: str) -> int:
    normalized = normalize_timeframe_for_cache(timeframe)
    if normalized == "30d":
        return STRATEGY_TTL_SECONDS["30d"]
    return STRATEGY_TTL_SECONDS.get(normalized, STRATEGY_TTL_SECONDS["1d"])


def strategy_dependency_max_stale_seconds_for_timeframe(timeframe: str) -> int:
    normalized = normalize_timeframe_for_cache(timeframe)
    if normalized == "30d":
        return STRATEGY_DEPENDENCY_MAX_STALE_SECONDS["30d"]
    return STRATEGY_DEPENDENCY_MAX_STALE_SECONDS.get(
        normalized,
        STRATEGY_DEPENDENCY_MAX_STALE_SECONDS["1d"],
    )


def ttl_seconds_for_page(page_type: str) -> int:
    mapping = {
        "analysis": settings.page_snapshot_analysis_ttl_seconds,
        "structure": settings.page_snapshot_structure_ttl_seconds,
        "alerts": settings.page_snapshot_alerts_ttl_seconds,
        "monitoring": settings.page_snapshot_monitoring_ttl_seconds,
        "macro": settings.page_snapshot_macro_ttl_seconds,
        "events": settings.page_snapshot_events_ttl_seconds,
        "strategy": settings.page_snapshot_analysis_ttl_seconds,
        "strategy_unified": settings.page_snapshot_analysis_ttl_seconds,
        "market_context": settings.page_snapshot_monitoring_ttl_seconds,
        "strategy_scan": 3600,
        # BTC 衍生品仪表盘：期权链/OI 变化节奏为分钟级，120s 足够新；
        # 过期后 GET 服务 LKG 并后台重建（解耦批 2026-10-11）。
        "btc_derivatives_dashboard": 120,
    }
    return mapping.get(page_type, settings.page_snapshot_analysis_ttl_seconds)


def dataset_ttl_seconds(dataset_type: str, timeframe: str | None = None) -> int:
    # market_bundle / indicator 数据集跟随 timeframe 自然周期。
    # 1h 蜡烛图在 90min 内不会变，无需每 180s 重新抓取 Gate.io。
    if timeframe and dataset_type in (
        "market_bundle",
        "indicator_matrix",
        "indicator_series_core",
        "indicator_series_secondary",
    ):
        normalized = normalize_timeframe_for_cache(timeframe)
        ttl = TIMEFRAME_TTL_SECONDS.get(normalized)
        if ttl:
            return ttl
    mapping = {
        "contract_snapshot": 30,
        "contract_snapshot_core": 5,
        "contract_snapshot_stats": 60,
        "contract_snapshot_book": 5,
        "contract_snapshot_trades": 20,
        "microstructure": 30,
        "knowledge_catalog": 86400,
        "monitoring_decision_brief": 86400,
    }
    return mapping.get(dataset_type, 120)


# 基于 timeframe 自然周期的 TTL —— 缓存持续到下一根 Bar 收盘后才过期。
# 1h → 90min, 4h → 5h, 1d → 36h。这确保在 Bar 未收盘时缓存始终有效，
# 预热服务只需在 Bar 收盘后刷新一次，不会因 TTL 过短触发前端回退。
TIMEFRAME_TTL_SECONDS: dict[str, int] = {
    "1h": 90 * 60,
    "4h": 5 * 60 * 60,
    "1d": 36 * 60 * 60,
    "1w": 9 * 24 * 60 * 60,
    "30d": 45 * 24 * 60 * 60,
}


def expires_at_for_page(
    page_type: str,
    now: datetime | None = None,
    *,
    timeframe: str | None = None,
) -> datetime:
    now = now or datetime.now(UTC)
    if timeframe:
        normalized = normalize_timeframe_for_cache(timeframe)
        ttl = TIMEFRAME_TTL_SECONDS.get(normalized)
        if ttl:
            return now + timedelta(seconds=ttl)
    return now + timedelta(seconds=ttl_seconds_for_page(page_type))


def expires_at_for_scan(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    # 扫描缓存是单行全局行，预热服务每 120s 刷新一次。
    # TTL = 2h（刷新间隔的 60×），确保即使多次刷新延迟也不会触发冷扫描。
    return now + timedelta(seconds=settings.page_snapshot_strategy_scan_ttl_seconds)


def expires_at_for_strategy(timeframe: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now + timedelta(seconds=strategy_ttl_seconds_for_timeframe(timeframe))


def expires_at_for_dataset(
    dataset_type: str,
    now: datetime | None = None,
    timeframe: str | None = None,
) -> datetime:
    now = now or datetime.now(UTC)
    return now + timedelta(seconds=dataset_ttl_seconds(dataset_type, timeframe))


def _normalize_expires_at(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def is_page_cache_fresh(
    cache: PageSnapshotCache | None,
    now: datetime | None = None,
) -> bool:
    if cache is None or cache.expires_at is None:
        return False
    now = now or datetime.now(UTC)
    return _normalize_expires_at(cache.expires_at) >= now


def is_dataset_cache_fresh(
    cache: ComputedDatasetCache | None,
    now: datetime | None = None,
) -> bool:
    if cache is None or cache.expires_at is None:
        return False
    now = now or datetime.now(UTC)
    return _normalize_expires_at(cache.expires_at) >= now


def cache_status(cache: PageSnapshotCache | None, now: datetime | None = None) -> str:
    if cache is None:
        return "missing"
    current_state = cache.cache_state or cache.status
    if current_state in {"updating", "refreshing"}:
        return "updating"
    # 2026-07-24 v2: warming is its own state. We must NOT let a stale
    # warming record look "stale" — that would cause the strategy
    # scan endpoint to fall through to the cold-load short-circuit
    # again and confuse the frontend. Preserve the warming signal
    # so consumers can decide whether to treat it as "still
    # computing, please wait" or "real result ready".
    if current_state == "warming":
        return "warming"
    if current_state in {"error", "missing", "stale"}:
        return current_state
    return "fresh" if is_page_cache_fresh(cache, now=now) else "stale"


def dataset_cache_status(
    cache: ComputedDatasetCache | None,
    now: datetime | None = None,
) -> str:
    if cache is None:
        return "missing"
    if cache.cache_state in {"error", "missing", "stale"}:
        return cache.cache_state
    return "fresh" if is_dataset_cache_fresh(cache, now=now) else "stale"


def bundle_status_message(status: str) -> str:
    mapping = {
        "fresh": "数据已就绪",
        "ready": "数据已就绪",
        "stale": "快照可用，但可能略有延迟",
        "missing": "暂无快照，已加入预计算队列",
        "updating": "后台正在准备最新数据",
        "refreshing": "后台正在刷新数据",
        "error": "预计算失败，可手动刷新",
        "low_confidence": "策略信号可用，但置信度较低",
    }
    return mapping.get(status, "状态未知")
