from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone

from fastapi.encoders import jsonable_encoder
from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_cache,
    normalize_timeframe_for_provider,
    normalize_timeframe_for_ui,
)
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    dataset_cache_status,
    expires_at_for_dataset,
)
from app.services.closed_candles import chart_calendar_matches
from app.services.market import MarketService

UTC = timezone.utc
logger = logging.getLogger(__name__)


def market_bundle_cache_key(
    instrument_id: str,
    timeframe: str,
    limit: int,
    price_kind: str = "last",
    source_version: str = CACHE_SOURCE_VERSION,
) -> str:
    return (
        "market_bundle:"
        f"{normalize_instrument_id(instrument_id)}:"
        f"{normalize_timeframe_for_cache(timeframe)}:"
        f"{bucket_limit(limit)}:{price_kind}:{source_version}"
    )


class MarketDataBundleService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository
        self.market_service = MarketService(repository)

    async def get_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        limit: int,
        *,
        allow_stale: bool = True,
        refresh: bool = False,
        price_kind: str = "last",
        bypass_cache: bool = False,
        persist_cache: bool = True,
        prepared_candles: tuple[MarketCandle, ...] | None = None,
    ) -> dict:
        normalized_instrument = normalize_instrument_id(instrument_id)
        provider_timeframe = normalize_timeframe_for_provider(timeframe)
        cache_timeframe = normalize_timeframe_for_cache(timeframe)
        ui_timeframe = normalize_timeframe_for_ui(timeframe)
        limit_bucket = bucket_limit(limit)
        if prepared_candles is not None and (
            refresh
            or price_kind != "last"
            or not prepared_candles
            or not prepared_candles[0].source
            or any(
                row.instrument_id != normalized_instrument
                or row.timeframe != provider_timeframe
                or row.source != prepared_candles[0].source
                for row in prepared_candles
            )
        ):
            raise ValueError("prepared_market_candles_scope_mismatch")
        cache_key = market_bundle_cache_key(
            normalized_instrument,
            cache_timeframe,
            limit_bucket,
            price_kind=price_kind,
        )
        cached = await self.repository.get_computed_dataset_cache(cache_key)
        # Validate before slicing: a mixed publication can have a clean tail.
        # This also fences the provider-error fallback below.
        if (
            cached is not None
            and cached.payload_json
            and not chart_calendar_matches(
                normalized_instrument,
                cache_timeframe,
                cached.payload_json.get("candles"),
                native_only=True,
            )
        ):
            cached = None
        cached_status = dataset_cache_status(cached)
        if (
            not refresh
            and prepared_candles is None
            and not bypass_cache
            and cached is not None
            and cached.payload_json
            and (cached_status == "fresh" or (allow_stale and cached_status == "stale"))
        ):
            payload = dict(cached.payload_json)
            # 2026-11-21（Codex 复核 T03/T02）：缓存里若含**不可核验的尾根**，
            # 不能原样发给页面。判定不额外读库——缓存行自带 source_data_ts，
            # 而"这根现在还可不可核验"只需要一个归属事实：缓存写入时它是否已收盘。
            #
            # 具体做法：缓存 payload 记录写入时的 verified_max_ts（见 _build_payload）；
            # 命中时若该字段缺失（旧 v5 之前的缓存）或与 source_data_ts 不符，视为
            # 不含可核验窗口，直接落到下方重算。保持"缓存命中零 I/O"的既有契约。
            sentinel = object()
            cached_verified = payload.get("verified_max_ts", sentinel)
            cached_max = payload.get("source_max_ts")
            # 字段缺失 = 旧格式缓存（无法判断）→ 重算；字段存在时只要与
            # source_max_ts 一致即可（null==null 表示"确实是空窗口"）。
            if cached_verified is sentinel or cached_verified != cached_max:
                logger.info(
                    "market_bundle_cache_window_unverified instrument=%s timeframe=%s "
                    "source_max_ts=%s verified_max_ts=%s",
                    normalized_instrument,
                    cache_timeframe,
                    cached_max,
                    cached_verified,
                )
            else:
                payload["cache_state"] = cached_status
                payload["candles"] = payload.get("candles", [])[-limit:]
                payload["requested_limit"] = limit
                return payload

        provider_failed = False
        if refresh or prepared_candles is not None:
            if prepared_candles is not None:
                candles = list(prepared_candles)
            else:
                try:
                    candles = await self.market_service.sync_candles_from_provider(
                        instrument_id=normalized_instrument,
                        timeframe=provider_timeframe,
                        limit=limit_bucket,
                        price_kind=price_kind,
                        persist=True,
                    )
                except SQLAlchemyError:
                    raise
                except Exception:
                    logger.warning(
                        "market_bundle_refresh_failed instrument=%s timeframe=%s",
                        normalized_instrument,
                        cache_timeframe,
                        exc_info=True,
                    )
                    candles = []
                    provider_failed = True
            if candles and not chart_calendar_matches(
                normalized_instrument, cache_timeframe, candles, native_only=True
            ):
                raise ValueError("market_chart_calendar_mismatch")
            if candles and len(candles) < limit_bucket:
                # The caller has stored the fetched facts. Re-read their
                # full local window rather than shrinking an existing history
                # to a provider's short/incremental response.
                live_ts = candles[-1].ts_open
                live_ts = live_ts.astimezone(UTC) if live_ts.tzinfo else live_ts.replace(tzinfo=UTC)
                if prepared_candles is not None:
                    # Do not combine feeds or look beyond the fetched window:
                    # both would manufacture a different market history.
                    stored = await self.repository.list_candles_filtered(
                        instrument_id=normalized_instrument,
                        timeframe=cache_timeframe,
                        limit=limit_bucket,
                        to_ts=live_ts,
                        source=prepared_candles[0].source,
                        verified_only=True,
                    )
                else:
                    stored = await self.repository.list_candles(
                        instrument_id=normalized_instrument,
                        timeframe=cache_timeframe,
                        limit=limit_bucket,
                        verified_only=True,
                    )
                stored_ts = stored[-1].ts_open if stored else None
                stored_ts = (
                    (
                        stored_ts.astimezone(UTC)
                        if stored_ts.tzinfo
                        else stored_ts.replace(tzinfo=UTC)
                    )
                    if stored_ts
                    else None
                )
                if len(stored) > len(candles) and stored_ts >= live_ts:
                    candles = stored
            if not candles:
                if not provider_failed:
                    logger.warning(
                        "market_bundle_refresh_empty instrument=%s timeframe=%s",
                        normalized_instrument,
                        cache_timeframe,
                    )
                provider_failed = True
                if (
                    cached is not None
                    and cached.payload_json
                    and cached.payload_json.get("candles")
                ):
                    # Never replace a usable last-known-good with empty data.
                    payload = dict(cached.payload_json)
                    payload["candles"] = payload["candles"][-limit:]
                    payload["requested_limit"] = limit
                    payload["cache_state"] = "stale"
                    payload["refresh_error"] = "provider_refresh_unavailable"
                    payload["warnings"] = [
                        *payload.get("warnings", []),
                        "行情更新未完成，保留上次价格记录。",
                    ]
                    return payload
                candles = await self.repository.list_candles(
                    instrument_id=normalized_instrument,
                    timeframe=cache_timeframe,
                    limit=limit_bucket,
                    verified_only=True,
                )
        else:
            candles = await self.repository.list_candles(
                instrument_id=normalized_instrument,
                timeframe=cache_timeframe,
                limit=limit_bucket,
                verified_only=True,
            )
            # A partial local window remains partial. Acquisition belongs to
            # an explicit refresh, never a hidden provider call during a read
            # or a producer's sync_inputs=False calculation/replay.

        # PERF-P0b: K 线载荷组装是纯 CPU 重活，必须让出事件循环（to_thread）。
        payload = await asyncio.to_thread(
            self._build_payload,
            normalized_instrument,
            provider_timeframe,
            cache_timeframe,
            ui_timeframe,
            limit,
            limit_bucket,
            candles,
        )
        if provider_failed:
            payload["cache_state"] = "stale" if candles else "missing"
            payload["refresh_error"] = "provider_refresh_unavailable"
            payload["warnings"].append("行情更新未完成；仅保留可用的本地价格记录。")
        source_hash = self._fingerprint(
            normalized_instrument,
            cache_timeframe,
            limit_bucket,
            payload["source_max_ts"],
            len(candles),
        )
        if persist_cache:
            await self.repository.upsert_computed_dataset_cache(
                cache_key=cache_key,
                dataset_type="market_bundle",
                instrument_id=normalized_instrument,
                timeframe=cache_timeframe,
                source_data_ts=payload["source_max_ts"],
                source_hash=source_hash,
                payload_json=jsonable_encoder(payload),
                cache_state=payload["cache_state"],
                source_version=CACHE_SOURCE_VERSION,
                calculated_at=datetime.now(timezone.utc),
                expires_at=expires_at_for_dataset("market_bundle", timeframe=cache_timeframe),
                meta_json={
                    "requested_limit": limit,
                    "limit_bucket": limit_bucket,
                    "price_kind": price_kind,
                    "input_fingerprint": source_hash,
                    "params_version": "market_bundle:v1",
                    "algo_version": "market_bundle:v1",
                },
            )
        return payload

    def _build_payload(
        self,
        instrument_id: str,
        provider_timeframe: str,
        cache_timeframe: str,
        ui_timeframe: str,
        requested_limit: int,
        limit_bucket: int,
        candles: list,
    ) -> dict:
        source_max_ts = candles[-1].ts_open if candles else None
        actual_count = len(candles)
        requested_gap = (
            0.0
            if actual_count >= requested_limit
            else max(0.0, 1 - (actual_count / max(requested_limit, 1)))
        )
        bucket_gap = (
            0.0
            if actual_count >= limit_bucket
            else max(0.0, 1 - (actual_count / max(limit_bucket, 1)))
        )
        coverage = {
            "requested_limit": requested_limit,
            "bucket_limit": limit_bucket,
            "actual_count": actual_count,
            "requested_complete": actual_count >= requested_limit,
            "bucket_complete": actual_count >= limit_bucket,
            "gap_ratio_requested": round(requested_gap, 4),
            "gap_ratio_bucket": round(bucket_gap, 4),
        }
        warnings = []
        if not candles:
            warnings.append("缺少可用 K 线。")
        elif not coverage["requested_complete"]:
            warnings.append("K 线数量不足，当前只使用可用样本进行降级分析。")
        candle_payload = [
            CandleRead.model_validate(item).model_dump(mode="json")
            for item in candles[-requested_limit:]
        ]
        return {
            "instrument_id": instrument_id,
            "timeframe": provider_timeframe,
            "cache_timeframe": cache_timeframe,
            "ui_timeframe": ui_timeframe,
            "requested_limit": requested_limit,
            "limit_bucket": limit_bucket,
            "source_max_ts": source_max_ts,
            # 这份 payload 的最后一根**已核验收盘**时刻。缓存命中时用它判断
            # "窗口是否仍可核验"，不需要再读库（见 get_bundle 的命中分支）。
            "verified_max_ts": source_max_ts,
            "generated_at": datetime.now(timezone.utc),
            "cache_state": "fresh" if candles else "missing",
            "candles": candle_payload,
            "coverage": coverage,
            "warnings": warnings,
        }

    @staticmethod
    def _fingerprint(
        instrument_id: str,
        timeframe: str,
        limit_bucket: int,
        source_max_ts: datetime | None,
        count: int,
    ) -> str:
        payload = {
            "dataset_type": "market_bundle",
            "instrument_id": instrument_id,
            "normalized_timeframe": timeframe,
            "source_max_ts": source_max_ts.isoformat() if source_max_ts else None,
            "limit_bucket": limit_bucket,
            "count": count,
            "source_version": CACHE_SOURCE_VERSION,
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
