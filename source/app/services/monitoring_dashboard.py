from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.cache.shared_query_cache import shared_query_cache
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    AlertEventRead,
    CandleRead,
    IndicatorObservationRead,
    MacroOverviewResponse,
    MonitoringDashboardRead,
    PrecomputeHintRequest,
)
from app.services.analysis_bundle import AnalysisBundleService, limit_for_view_window
from app.services.analysis_reference_contract import claims_closed, current_payload
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    alerts_bundle_cache_key,
    analysis_cache_key,
    expires_at_for_page,
    monitoring_decision_brief_cache_key,
    source_freshness,
    strategy_bundle_cache_key,
    strategy_unified_cache_key,
    structure_bundle_cache_key,
)
from app.services.cross_page_consistency import (
    apply_check_to_monitoring_summary,
    compare_published_conclusions,
)
from app.services.indicator_judgement import attach_indicator_judgement
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.page_snapshot_cache import (
    bundle_status_message,
    cache_status,
    expires_at_for_dataset,
    monitoring_dashboard_cache_key,
)
from app.services.structure.snapshot_service import read_published_structure_cache
from app.services.technical_signal_classifier import classify_signals
from app.services.terminal_summary_engine import TechnicalSummaryAdapter, TerminalSummaryEngine

UTC = timezone.utc
logger = logging.getLogger(__name__)


MONITORING_STALE_MAX_AGE = timedelta(days=1)
MONITORING_TECH_INSTRUMENT_ID = "btc-usdt-perp"
MONITORING_TECH_TIMEFRAME = "1d"
MONITORING_TECH_MAX_AGE = timedelta(hours=48)
MONITORING_TECH_MAX_AGE_BY_TIMEFRAME = {
    "1h": timedelta(hours=3),
    "4h": timedelta(hours=12),
    "1d": timedelta(hours=48),
    "1w": timedelta(days=10),
}
MONITORING_SUMMARY_TIMEFRAMES = ("4h", "1d", "1w")
MONITORING_PRIMARY_TIMEFRAME = "1d"


class MonitoringDashboardService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def get_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        allow_refresh: bool = False,
    ) -> MonitoringDashboardRead:
        # T07 audit fix: honor the caller's instrument/timeframe so a 4h
        # ETH dashboard query is not silently redirected to btc/1d. The
        # constant MONITORING_TECH_INSTRUMENT_ID remains the default for
        # the API layer (see app/api/v1/monitoring.py) and for the
        # background indicator scheduler; it is no longer enforced here.
        instrument_id = instrument_id or MONITORING_TECH_INSTRUMENT_ID
        timeframe = timeframe or MONITORING_TECH_TIMEFRAME
        now = datetime.now(timezone.utc)
        cache = await self.repository.get_page_snapshot_cache(
            monitoring_dashboard_cache_key(instrument_id, timeframe)
        )
        status = cache_status(cache)
        freshness = source_freshness(
            cache.source_updated_at if cache is not None else None,
            timeframe,
            now=now,
        )
        payload = cache.payload_json if cache is not None else {}
        technical_observations = self._fresh_technical_observations(
            payload.get("technical_observations", []),
            now,
        )
        displayable_cache = cache is not None and not self._is_effectively_empty(payload)
        needs_refresh = (
            cache is None
            or status in {"missing", "error", "updating"}
            or (status == "stale" and not displayable_cache)
            or not displayable_cache
        )
        refresh_enqueued = False
        refresh_task_key = None
        if (
            allow_refresh
            and displayable_cache
            and (status == "stale" or freshness.state in {"expired", "missing"})
        ):
            refresh_enqueued, refresh_task_key = await self._enqueue_refresh_hint(
                instrument_id=instrument_id,
                timeframe=timeframe,
                reason="monitoring_dashboard_stale_read",
                candidates=["monitoring"],
                priority=3,
            )
        if allow_refresh and needs_refresh:
            logger.info(
                "monitoring dashboard refresh enqueued for %s/%s (status=%s)",
                instrument_id,
                timeframe,
                status,
            )
            refresh_enqueued, refresh_task_key = await self._enqueue_refresh_hint(
                instrument_id=instrument_id,
                timeframe=timeframe,
                reason="monitoring_dashboard_cold_read",
                candidates=["monitoring"],
                priority=2,
            )
            return await self._missing_dashboard_response(
                instrument_id=instrument_id,
                timeframe=timeframe,
                status="missing" if status in {"fresh", "stale"} else status,
                freshness_state=freshness.state,
                source_age_seconds=freshness.age_seconds,
                refresh_enqueued=refresh_enqueued,
                refresh_task_key=refresh_task_key,
                cache=cache,
            )
        macro_overview = payload.get("macro_overview")
        if isinstance(macro_overview, dict) and macro_overview.get("status") == "unavailable":
            macro_overview = None
        if (
            allow_refresh
            and displayable_cache
            and self._technical_observations_need_backfill(
                payload.get("technical_observations", []),
                technical_observations,
            )
        ):
            # A GET must stay on the read lane. AnalysisBundleService can
            # rebuild and publish snapshots, so request that work from the
            # precompute queue and return the displayable macro snapshot now.
            queued, task_key = await self._enqueue_refresh_hint(
                instrument_id=instrument_id,
                timeframe=timeframe,
                reason="monitoring_technical_observations_missing",
                candidates=["monitoring"],
                priority=2,
            )
            refresh_enqueued = refresh_enqueued or queued
            refresh_task_key = refresh_task_key or task_key
        # Read the current published structure even when this monitoring
        # snapshot already embeds an older summary. The structure page may have
        # published independently since the monitoring cache was built.
        payload_structure = payload.get("structure") or {}
        structure_task = self._load_cached_structure_payload(
            instrument_id,
            timeframe,
            strategy_bundle=None,
            alerts_bundle=None,
        )
        (
            alerts_bundle,
            strategy_bundle,
            timeframe_snapshots,
            structure_payload,
            unified_cache,
        ) = await asyncio.gather(
            self._load_cached_alerts_bundle(instrument_id, timeframe),
            self._load_cached_strategy_bundle(instrument_id, timeframe),
            self._load_cached_analysis_timeframes(instrument_id),
            structure_task,
            self._load_cached_unified_row(instrument_id),
        )
        if not structure_payload and (strategy_bundle or alerts_bundle):
            structure_payload = await self._load_cached_structure_payload(
                instrument_id,
                timeframe,
                strategy_bundle=strategy_bundle,
                alerts_bundle=alerts_bundle,
            )
        # A fresh overview does not imply that its structure dependency exists.
        # Desktop light skips periodic reference-page work; a visible read must
        # create a tracked job rather than waiting for an unrelated page visit.
        structure_publication = structure_payload.get("publication") or {}
        if allow_refresh and (
            structure_payload.get("source") != "structure_bundle"
            or structure_publication.get("cache_state") == "stale"
        ):
            queued, task_key = await self._enqueue_structure_refresh(instrument_id, timeframe)
            refresh_enqueued = refresh_enqueued or queued
            refresh_task_key = refresh_task_key or task_key
        if not structure_payload and payload_structure:
            structure_payload = payload_structure
        fresh_ids = {id(item) for item in technical_observations}
        raw_technical = payload.get("technical_observations")
        display_inputs = (
            [
                item if id(item) in fresh_ids else {**item, "freshness_label": "stale"}
                for item in raw_technical
                if isinstance(item, dict)
            ]
            if isinstance(raw_technical, list)
            else []
        )
        display_technical = self._with_indicator_judgements(display_inputs)
        stale_technical = False
        for item in display_technical:
            judgement = item["indicator_judgement"]
            if judgement.get("freshness") == "stale":
                stale_technical = True
                # Historical values remain visible, but cannot carry an
                # actionable direction into a current market conclusion.
                judgement.update(
                    direction="NONE", action_effect="OBSERVE", data_status="stale", confidence=0.0
                )
        if stale_technical and status == "fresh":
            status = "stale"
        technical_observations = self._with_indicator_judgements(technical_observations)
        # PERF-P0b: 终端摘要构建是纯 CPU 重活，让出事件循环。
        terminal_summary = await asyncio.to_thread(
            self._terminal_summary_payload,
            macro_overview,
            technical_observations,
            alerts_bundle=alerts_bundle,
            strategy_bundle=strategy_bundle,
            timeframe_snapshots=timeframe_snapshots,
            structure=structure_payload,
        )
        unified_payload = unified_cache.payload_json if unified_cache else None
        terminal_summary = apply_check_to_monitoring_summary(
            terminal_summary,
            compare_published_conclusions(
                terminal_summary,
                unified_payload,
                instrument_id=instrument_id,
                timeframe=timeframe,
                monitoring_snapshot_at=cache.snapshot_at if cache else None,
                strategy_snapshot_at=unified_cache.snapshot_at if unified_cache else None,
                monitoring_cache_state=status,
                strategy_cache_state=cache_status(unified_cache),
            ),
            unified_payload,
        )
        response_dict = {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "macro_overview": macro_overview,
            "terminal_summary": terminal_summary,
            "technical_observations": display_technical,
            "technical_indicator_count": len(display_technical),
            "alert_events": self._filter_monitoring_alert_events(payload.get("alert_events", [])),
            "cross_asset": payload.get("cross_asset", []),
            "source_status": self._normalize_source_status(payload.get("source_status", {})),
            "status": "ready" if status == "fresh" else status,
            "cache_state": status,
            "freshness_state": freshness.state,
            "source_age_seconds": freshness.age_seconds,
            "refresh_enqueued": refresh_enqueued,
            "refresh_task_key": refresh_task_key,
            "snapshot_at": cache.snapshot_at if cache else None,
            "data_ts": cache.data_ts if cache else None,
            "source_updated_at": cache.source_updated_at if cache else None,
            "expires_at": cache.expires_at if cache else None,
            "source_version": cache.source_version if cache else CACHE_SOURCE_VERSION,
            "cost_ms": cache.cost_ms if cache else None,
            "refreshed": False,
            "status_message": bundle_status_message(status),
        }
        return await self._validate_monitoring_dashboard(
            instrument_id, timeframe, response_dict, status
        )

    async def _enqueue_structure_refresh(self, instrument_id: str, timeframe: str):
        from app.services.precompute import precompute_service

        try:
            result = await precompute_service.enqueue_hint(
                PrecomputeHintRequest(
                    current_page="market-structure",
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    candidates=["structure"],
                    priority=2,
                    visible=True,
                    reason="monitoring_missing_structure",
                )
            )
            key = result.queued_keys[0] if result.queued_keys else None
            if key:
                logger.info("monitoring structure dependency queued: %s", key)
            return bool(key), key
        except Exception:
            logger.warning("monitoring structure dependency enqueue failed", exc_info=True)
            return False, None

    async def _enqueue_refresh_hint(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        reason: str,
        candidates: list[str],
        priority: int,
    ) -> tuple[bool, str | None]:
        try:
            from app.services.precompute import precompute_service

            queued = await precompute_service.enqueue_hint(
                PrecomputeHintRequest(
                    current_page="monitoring",
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    reason=reason,
                    visible=True,
                    candidates=candidates,
                    priority=priority,
                )
            )
            return (
                queued.accepted > 0 or queued.deduped > 0,
                queued.queued_keys[0] if queued.queued_keys else None,
            )
        except Exception:
            logger.warning("monitoring refresh enqueue failed", exc_info=True)
            return False, None

    async def _missing_dashboard_response(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        status: str,
        freshness_state: str,
        source_age_seconds: int | None,
        refresh_enqueued: bool,
        refresh_task_key: str | None,
        cache: Any | None,
    ) -> MonitoringDashboardRead:
        return MonitoringDashboardRead.model_validate(
            {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "macro_overview": None,
                "terminal_summary": None,
                "technical_observations": [],
                "technical_indicator_count": 0,
                "alert_events": [],
                "cross_asset": [],
                "source_status": self._normalize_source_status({}),
                "status": status,
                "cache_state": status,
                "freshness_state": freshness_state,
                "source_age_seconds": source_age_seconds,
                "refresh_enqueued": refresh_enqueued,
                "refresh_task_key": refresh_task_key,
                "snapshot_at": cache.snapshot_at if cache else None,
                "data_ts": cache.data_ts if cache else None,
                "source_updated_at": cache.source_updated_at if cache else None,
                "expires_at": cache.expires_at if cache else None,
                "source_version": cache.source_version if cache else CACHE_SOURCE_VERSION,
                "cost_ms": cache.cost_ms if cache else None,
                "refreshed": False,
                "status_message": bundle_status_message(status),
            }
        )

    async def _validate_monitoring_dashboard(
        self,
        instrument_id: str,
        timeframe: str,
        response_dict: dict[str, Any],
        cache_state: str,
    ) -> MonitoringDashboardRead:
        """V1.5.4 C5: cache the validated ``MonitoringDashboardRead`` so
        the Pydantic round-trip only runs when the source data_ts
        changes. Concurrent monitoring reads in the same worker
        collapse into a single validation pass.
        """
        data_ts = (
            response_dict.get("data_ts").isoformat()
            if response_dict.get("data_ts") is not None
            else "missing"
        )
        technical_items = response_dict.get("technical_observations") or []
        technical_count = len(technical_items)
        technical_signature = hashlib.sha256(
            json.dumps(technical_items, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        summary = response_dict.get("terminal_summary") or {}
        alignment = (summary.get("decision_brief") or {}).get("source_alignment") or {}
        summary_signature = hashlib.sha256(
            json.dumps(
                summary,
                sort_keys=True,
                default=str,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        key = (
            f"monitoring_dashboard_validated:v2:"
            f"{instrument_id}:{timeframe}:{data_ts}:{cache_state}:"
            f"refreshed={bool(response_dict.get('refreshed'))}:"
            f"tech={technical_count}:{technical_signature}:"
            f"direction={summary.get('bias')}:{alignment.get('canonical_strategy_snapshot_id')}:"
            f"summary={summary_signature}"
            f":job={response_dict.get('refresh_task_key')}:{response_dict.get('refresh_enqueued')}"
        )
        ttl = 60

        async def producer() -> MonitoringDashboardRead:
            return MonitoringDashboardRead.model_validate(response_dict)

        # The deepcopy inside shared_query_cache.get_or_set preserves
        # the pydantic model type, so the cache hit returns a fully
        # validated MonitoringDashboardRead that FastAPI can serialise
        # directly without paying Pydantic again.
        return await shared_query_cache.get_or_set(key, ttl, producer)

    async def refresh_bundle(self, instrument_id: str, timeframe: str) -> MonitoringDashboardRead:
        instrument_id = instrument_id or MONITORING_TECH_INSTRUMENT_ID
        timeframe = timeframe or MONITORING_TECH_TIMEFRAME
        started = time.perf_counter()
        now = datetime.now(timezone.utc)
        monitoring_service = IndicatorMonitoringService(self.repository)
        if await self._category_is_stale("macro"):
            try:
                await monitoring_service.sync_macro()
            except (asyncio.TimeoutError, SQLAlchemyError):
                raise
            except Exception:
                logger.warning("sync failed for %s", exc_info=True)

        macro_overview = await self._macro_overview_payload()
        if isinstance(macro_overview, dict) and macro_overview.get("regime_key") == "unknown":
            macro_overview = None
        cross_asset = await self._cross_asset_snapshot()
        source_status = await self._data_source_status()
        technical_from_analysis = await self._technical_observations_from_analysis_bundle(
            instrument_id,
            timeframe,
            now,
        )
        technical_raw = await self.repository.list_indicator_observations(
            category="technical",
            instrument_id=instrument_id,
            timeframe=timeframe,
            limit=50,
        )
        alert_events_raw = await self.repository.list_alert_events(limit=20)
        alert_events = self._filter_monitoring_alert_events(
            [
                AlertEventRead.model_validate(item).model_dump(mode="json")
                for item in alert_events_raw
            ]
        )
        legacy_technical = [
            self._annotate_observation(
                IndicatorObservationRead.model_validate(item).model_dump(mode="json"),
                item,
                now,
            )
            for item in technical_raw
        ]
        technical_observations = self._merge_technical_observations(
            technical_from_analysis,
            legacy_technical,
        )
        technical_observations = self._fresh_technical_observations(
            technical_observations,
            now,
        )
        alerts_bundle = await self._load_cached_alerts_bundle(instrument_id, timeframe)
        strategy_bundle = await self._load_cached_strategy_bundle(instrument_id, timeframe)
        timeframe_snapshots = await self._load_cached_analysis_timeframes(instrument_id)
        # T08: load the real structure module so the terminal summary's
        # structure row does not permanently render the 待确认 fallback.
        structure_payload = await self._load_cached_structure_payload(
            instrument_id,
            timeframe,
            strategy_bundle=strategy_bundle,
            alerts_bundle=alerts_bundle,
        )
        technical_observations = self._with_indicator_judgements(technical_observations)
        # PERF-P0b: 终端摘要构建是纯 CPU 重活，让出事件循环。
        terminal_summary = await asyncio.to_thread(
            self._terminal_summary_payload,
            macro_overview,
            technical_observations,
            alerts_bundle=alerts_bundle,
            strategy_bundle=strategy_bundle,
            timeframe_snapshots=timeframe_snapshots,
            structure=structure_payload,
        )
        unified_cache = await self._load_cached_unified_row(instrument_id)
        unified_payload = unified_cache.payload_json if unified_cache else None
        terminal_summary = apply_check_to_monitoring_summary(
            terminal_summary,
            compare_published_conclusions(
                terminal_summary,
                unified_payload,
                instrument_id=instrument_id,
                timeframe=timeframe,
                monitoring_snapshot_at=now,
                strategy_snapshot_at=unified_cache.snapshot_at if unified_cache else None,
                monitoring_cache_state="fresh",
                strategy_cache_state=cache_status(unified_cache),
            ),
            unified_payload,
        )
        await self._persist_decision_brief_snapshot(
            instrument_id=instrument_id,
            timeframe=timeframe,
            terminal_summary=terminal_summary,
            source_data_ts=now,
        )
        all_ts = [
            *(self._parse_ts(item.get("observation_ts")) for item in technical_observations),
        ]
        all_ts = [item for item in all_ts if item is not None]
        source_updated_at = max(all_ts, default=now)
        payload = {
            "macro_overview": macro_overview,
            "terminal_summary": terminal_summary,
            "structure": structure_payload,
            "technical_observations": technical_observations,
            "technical_indicator_count": len(technical_observations),
            "alert_events": alert_events,
            "cross_asset": cross_asset,
            "source_status": source_status,
        }
        cache = await self.repository.upsert_page_snapshot_cache(
            cache_key=monitoring_dashboard_cache_key(instrument_id, timeframe),
            page_type="monitoring",
            instrument_id=instrument_id,
            timeframe=timeframe,
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=source_updated_at,
            expires_at=expires_at_for_page("monitoring", now, timeframe=timeframe),
            source_updated_at=source_updated_at,
            source_version=CACHE_SOURCE_VERSION,
            cost_ms=int((time.perf_counter() - started) * 1000),
            meta_json={"alert_limit": 20, "technical_limit": 50},
        )
        return MonitoringDashboardRead.model_validate(
            {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                **payload,
                "status": "ready",
                "cache_state": "fresh",
                "freshness_state": source_freshness(
                    source_updated_at,
                    timeframe,
                    now=now,
                ).state,
                "source_age_seconds": 0,
                "refresh_completed_at": now,
                "snapshot_at": cache.snapshot_at,
                "data_ts": cache.data_ts,
                "source_updated_at": cache.source_updated_at,
                "expires_at": cache.expires_at,
                "source_version": cache.source_version,
                "cost_ms": cache.cost_ms,
                "refreshed": True,
                "status_message": bundle_status_message("fresh"),
            }
        )

    async def _load_cached_unified_row(self, instrument_id: str) -> Any | None:
        try:
            return await self.repository.get_page_snapshot_cache(
                strategy_unified_cache_key(instrument_id)
            )
        except SQLAlchemyError:
            raise
        except Exception:
            logger.warning("monitoring unified snapshot read failed", exc_info=True)
            return None

    @classmethod
    def _is_effectively_empty(cls, payload: dict[str, Any] | None) -> bool:
        if not payload:
            return True
        macro_overview = payload.get("macro_overview")
        has_macro = bool(macro_overview) and not (
            isinstance(macro_overview, dict) and macro_overview.get("status") == "unavailable"
        )
        return not any(
            [
                payload.get("technical_observations"),
                cls._filter_monitoring_alert_events(payload.get("alert_events", [])),
                payload.get("cross_asset"),
                has_macro,
            ]
        )

    async def _technical_observations_from_analysis_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        now: datetime,
    ) -> list[dict[str, Any]]:
        service = AnalysisBundleService(self.repository)
        bundle = await service.get_bundle(instrument_id, timeframe, "default")
        if bundle.cache_state in {"missing", "stale", "error"}:
            try:
                bundle = await service.refresh_bundle(instrument_id, timeframe, "default")
            except SQLAlchemyError:
                raise
            except Exception:
                logger.warning("analysis bundle refresh failed for monitoring", exc_info=True)
        series = {
            **(bundle.core_indicator_series or {}),
            **(bundle.secondary_indicator_series or {}),
        }
        candles = bundle.candles or []
        latest_candle = candles[-1] if candles else None
        observation_ts = latest_candle.ts_open if latest_candle else now
        if observation_ts.tzinfo is None:
            observation_ts = observation_ts.replace(tzinfo=UTC)
        max_age = self._technical_max_age(timeframe)
        if now - observation_ts > max_age:
            logger.info(
                "monitoring technical snapshot ignored because %s/%s is older than %s hours",
                instrument_id,
                timeframe,
                int(max_age.total_seconds() // 3600),
            )
            return []
        close = self._to_float(getattr(latest_candle, "close", None))
        previous_candle = candles[-2] if len(candles) >= 2 else None
        previous_close = self._to_float(getattr(previous_candle, "close", None))
        close_change_pct = (
            ((close - previous_close) / previous_close * 100)
            if close is not None and previous_close not in {None, 0}
            else None
        )
        items: list[dict[str, Any]] = []
        for key in [
            "ema_20",
            "ema_50",
            "ema_200",
            "rsi_14",
            "macd_hist",
            "atr_14",
            "natr_14",
            "bbands_width",
            "percent_b",
            "adx_14",
            "plus_di",
            "minus_di",
            "obv",
            "vwap_50",
            "vwap_100",
            "vwap_spread_pct",
            "vwap_slope_10",
            "kdj_j",
            "cci_20",
            "volume",
        ]:
            value = self._latest_series_value(series.get(key))
            if value is None:
                continue
            items.append(
                {
                    "observation_id": f"analysis-bundle:{instrument_id}:{timeframe}:{key}",
                    "indicator_key": key,
                    "category": "technical",
                    "instrument_id": instrument_id,
                    "asset_code": None,
                    "country_code": None,
                    "timeframe": timeframe,
                    "observation_ts": observation_ts.isoformat(),
                    "value_num": value,
                    "value_text": None,
                    "value_json": {
                        "source": "analysis_bundle",
                        "close": close,
                        "previous_close": previous_close,
                        "close_change_pct": close_change_pct,
                    },
                    "baseline_num": None,
                    "delta_num": None,
                    "zscore_num": None,
                    "percentile_num": None,
                    "signal_state": self._analysis_signal_state(key, value, close),
                    "signal_score": None,
                    "source_provider": "analysis_bundle",
                    "source_ref": "analysis_bundle.default",
                    "source_granularity": timeframe,
                    "is_preliminary": False,
                    "quality_score": Decimal("95"),
                    "freshness_label": "current",
                    "freshness_seconds": max(0, int((now - observation_ts).total_seconds())),
                    "comment": self._indicator_comment(key, value, close),
                }
            )

        signals = classify_signals(
            candles, bundle.core_indicator_series or {}, bundle.secondary_indicator_series or {}
        )
        for signal in signals:
            for item in items:
                if item["indicator_key"] == signal.get("indicator_key"):
                    item["signal_state"] = signal.get("signal_state", item["signal_state"])
                    item["signal_label"] = signal.get("signal_label", "")
                    item["tone"] = signal.get("tone", "neutral")
                    item["formula"] = signal.get("formula", "")
                    item["rule"] = signal.get("rule", "")
                    item["comment"] = signal.get("comment", "")
                    break

        return items

    @staticmethod
    def _merge_technical_observations(
        preferred: list[dict[str, Any]],
        fallback: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str | None], dict[str, Any]] = {}
        for item in fallback:
            merged[(str(item.get("indicator_key")), item.get("timeframe"))] = item
        for item in preferred:
            merged[(str(item.get("indicator_key")), item.get("timeframe"))] = item
        return list(merged.values())

    @staticmethod
    def _technical_observations_need_backfill(
        raw_items: Any,
        fresh_items: list[dict[str, Any]],
    ) -> bool:
        if not isinstance(raw_items, list) or not raw_items:
            return True
        valid_count = sum(isinstance(item, dict) for item in raw_items)
        return not valid_count or len(fresh_items) < valid_count

    @classmethod
    def _fresh_technical_observations(
        cls,
        items: Any,
        now: datetime,
    ) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return []
        fresh: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("freshness_label") or "").lower() in {"stale", "expired"}:
                continue
            ts = cls._parse_ts(item.get("observation_ts") or item.get("updated_at"))
            if ts is None:
                item.setdefault("freshness_label", "unknown")
                fresh.append(item)
                continue
            max_age = cls._technical_max_age(
                str(item.get("timeframe") or MONITORING_TECH_TIMEFRAME)
            )
            if now - ts <= max_age:
                fresh.append(item)
        return fresh

    @staticmethod
    def _with_indicator_judgements(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            attach_indicator_judgement(
                item,
                timeframe=str(item.get("timeframe") or MONITORING_TECH_TIMEFRAME),
                freshness=str(item.get("freshness_label") or "current"),
                source_ref=str(item.get("source_ref") or "monitoring_dashboard"),
            )
            for item in items
        ]

    @staticmethod
    def _technical_max_age(timeframe: str | None) -> timedelta:
        key = str(timeframe or MONITORING_TECH_TIMEFRAME).strip().lower()
        return MONITORING_TECH_MAX_AGE_BY_TIMEFRAME.get(key, MONITORING_TECH_MAX_AGE)

    @classmethod
    def _filter_monitoring_alert_events(cls, items: Any) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict) and not cls._is_hidden_alert(item)]

    @staticmethod
    def _is_hidden_alert(item: dict[str, Any]) -> bool:
        parts = [
            item.get("rule_key"),
            item.get("indicator_key"),
            item.get("asset_code"),
            item.get("source_provider"),
            item.get("source_ref"),
        ]
        payload = item.get("event_payload_json") or item.get("payload_json") or {}
        if isinstance(payload, dict):
            parts.extend(str(value) for value in payload.values())
        haystack = " ".join(str(part or "").lower() for part in parts)
        return any(token in haystack for token in ("glassnode", "demo_fallback", "onchain", "链上"))

    @staticmethod
    def _terminal_summary_payload(
        macro_overview: dict[str, Any] | None,
        technical_observations: list[dict[str, Any]],
        *,
        alerts_bundle: Mapping[str, Any] | None = None,
        strategy_bundle: Mapping[str, Any] | None = None,
        timeframe_snapshots: Mapping[str, Any] | None = None,
        structure: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return TerminalSummaryEngine().build(
            macro_overview=macro_overview or {},
            technical_observations=technical_observations,
            alerts_bundle=alerts_bundle,
            strategy_bundle=strategy_bundle,
            timeframe_snapshots=timeframe_snapshots,
            structure=structure,
        )

    async def _load_cached_alerts_bundle(
        self, instrument_id: str, timeframe: str
    ) -> dict[str, Any]:
        """Read the alerts bundle from the existing PageSnapshotCache.

        Does not trigger any refresh. If the cache is missing or stale, an
        empty dict is returned so the decision_brief can mark
        ``source_alignment.missing_sources`` instead of fabricating evidence.
        """

        try:
            cache = await self.repository.get_page_snapshot_cache(
                alerts_bundle_cache_key(instrument_id, timeframe)
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.debug("alerts bundle cache read failed: %s", exc)
            return {}
        if cache is None:
            return {}
        payload = cache.payload_json if isinstance(cache.payload_json, dict) else {}
        return dict(payload)

    @staticmethod
    def _published_structure_display(snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Describe the same screened primary as the default structure page.

        Recognition/lifecycle are display facts. A forming bearish pattern does
        not change the fused direction, score, or trading permission.
        """
        decision = (snapshot.get("overall") or {}).get("text_decision") or {}
        if decision.get("resolved_state") == "pattern_expired":
            return {
                "state": "形态边界已失效",
                "reason": decision.get("message") or "等待新的结构边界形成。",
                "watch_points": [decision["next_trigger"]] if decision.get("next_trigger") else [],
            }
        patterns = snapshot.get("classic_patterns") or {}
        if patterns.get("version") not in {
            "classic-pattern-region-v1",
            "classic-pattern-region-v2",
        }:
            return {}
        candidates = [patterns.get("primary"), *(patterns.get("candidates") or [])]
        primary = next(
            (
                p
                for p in candidates
                if isinstance(p, Mapping)
                and p.get("display_role") == "primary"
                and p.get("renderable") is not False
            ),
            None,
        )
        if primary is None:
            return {}
        explanation = primary.get("explanation") or {}
        label = primary.get("display_name") or "已识别形态"
        status = explanation.get("status_text") or "状态待确认"
        reasons = list(explanation.get("evidence") or [])
        return {
            "state": f"{label} · {status}",
            "reason": "；".join(reasons) or explanation.get("summary") or str(label),
            "watch_points": reasons,
            "pattern_type": primary.get("pattern_type"),
            "pattern_status": primary.get("status"),
        }

    async def _load_cached_structure_payload(
        self,
        instrument_id: str,
        timeframe: str,
        strategy_bundle: Mapping[str, Any] | None = None,
        alerts_bundle: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """T08: surface the real structure module to the terminal summary.

        The audit found that the monitoring overview's structure module
        always rendered ``待确认`` because the cached monitoring payload
        never wrote a ``structure`` key. The terminal summary engine then
        read ``payload.get("structure") or {}`` and the ``_optional_module``
        wrapper fell back to the placeholder. This loader reads the actual
        structure page cache (``structure_bundle_cache_key``) and falls back
        to the strategy bundle's ``structure_overall`` when the page cache
        is missing. As a last resort it derives a structure-shaped payload
        from the alerts bundle's ``chip_structure`` (the only field the
        monitoring cache may actually have when the structure pipeline has
        not run yet).
        """

        try:
            cache = await read_published_structure_cache(
                self.repository,
                instrument_id,
                timeframe,
                include_geometry=True,
                candles_limit=220,
            )
            # Compatibility for flattened pre-snapshot cache rows only. A modern
            # bundle rejected by the page reader must not re-enter through fallback.
            if cache is None:
                for include_geometry in (True, False):
                    for candles_limit in (220, 180):
                        candidate = await self.repository.get_page_snapshot_cache(
                            structure_bundle_cache_key(
                                instrument_id,
                                timeframe,
                                include_geometry,
                                candles_limit,
                            )
                        )
                        legacy = candidate.payload_json if candidate is not None else None
                        if (
                            isinstance(legacy, dict)
                            and "snapshot" not in legacy
                            and (legacy.get("regime") or legacy.get("overall_bias"))
                        ):
                            cache = candidate
                            break
                    if cache is not None:
                        break
        except SQLAlchemyError:
            raise
        except Exception:
            logger.warning("Published structure cache read failed", exc_info=True)
            return {}
        if cache is not None:
            payload = cache.payload_json if isinstance(cache.payload_json, dict) else {}
            if payload:
                # V1.5.5 bug fix: the cached structure payload is a
                # StructureTabBundleRead whose overall judgement lives
                # at payload.snapshot.overall, not at the top level.
                # The previous code read payload.get("score") which
                # always returned None, silently falling through to
                # the chip_structure proxy and producing the
                # "structure page is bearish, overview is neutral"
                # contradiction.
                snapshot = payload.get("snapshot") or {}
                overall = snapshot.get("overall") if isinstance(snapshot, Mapping) else None
                if isinstance(overall, Mapping) and overall:
                    text_decision = overall.get("text_decision")
                    if not isinstance(text_decision, Mapping):
                        text_decision = {}
                    watch_points = list(overall.get("primary_drivers") or [])
                    if not watch_points:
                        watch_points = list(overall.get("opposing_factors") or [])[:4]
                    return {
                        "score": overall.get("overall_score")
                        if overall.get("overall_score") is not None
                        else overall.get("score"),
                        "overall": dict(overall),
                        "publication": {
                            "snapshot_version": snapshot.get("snapshot_version"),
                            "instrument_id": snapshot.get("instrument_id") or instrument_id,
                            "timeframe": snapshot.get("timeframe") or timeframe,
                            "generated_at": snapshot.get("generated_at"),
                            "cache_state": cache_status(cache),
                        },
                        "published_display": self._published_structure_display(snapshot),
                        "state": overall.get("regime") or overall.get("mode"),
                        "label": overall.get("suggested_action") or overall.get("regime"),
                        "reason": text_decision.get("message")
                        or text_decision.get("headline")
                        or overall.get("risk")
                        or overall.get("meaning")
                        or overall.get("suggested_action")
                        or overall.get("mode"),
                        "watch_points": watch_points,
                        "confidence": overall.get("confidence"),
                        "regime": overall.get("regime"),
                        "bias": overall.get("overall_bias"),
                        "mode": overall.get("suggested_action") or overall.get("mode"),
                        "invalidation": overall.get("invalidation"),
                        "source": "structure_bundle",
                    }
                # Snapshot top-level fallbacks for older cached bundles
                # that predate the StructureTabBundleRead migration.
                if payload.get("regime") or payload.get("overall_bias"):
                    return {
                        "score": payload.get("score") or payload.get("overall_score"),
                        "state": payload.get("regime"),
                        "label": payload.get("regime_label") or payload.get("regime"),
                        "reason": payload.get("summary") or payload.get("regime_label"),
                        "watch_points": list(payload.get("watch_points") or []),
                        "confidence": payload.get("confidence"),
                        "regime": payload.get("regime"),
                        "bias": payload.get("overall_bias") or payload.get("bias"),
                        "mode": payload.get("suggested_action") or payload.get("mode"),
                        "invalidation": payload.get("invalidation"),
                        "source": "structure_bundle",
                    }
        # Fallback: the strategy bundle's structure_overall. The snapshot
        # builder already does the same fallback, so the overview stays in
        # sync with what the strategy page is showing.
        strategy = strategy_bundle or {}
        decision = strategy.get("decision") or strategy if isinstance(strategy, Mapping) else {}
        overall = decision.get("structure_overall") if isinstance(decision, Mapping) else None
        if isinstance(overall, Mapping) and overall:
            return {
                "score": overall.get("bias_score") or overall.get("bullish_score"),
                "state": overall.get("regime"),
                "label": overall.get("regime_label_cn") or overall.get("regime"),
                "reason": overall.get("summary")
                or overall.get("suggested_action")
                or overall.get("mode"),
                "watch_points": list(overall.get("watch_points") or []),
                "confidence": overall.get("confidence"),
                "regime": overall.get("regime"),
                "bias": overall.get("bias") or overall.get("overall_bias"),
                "mode": overall.get("mode") or overall.get("suggested_action"),
                "source": "strategy.structure_overall",
            }
        # Last-resort fallback: the alerts bundle's chip_structure. The
        # chip page is the only structure-shaped payload the monitoring
        # cache actually carries on a fresh install (the structure
        # pipeline may not have produced a snapshot yet). This keeps the
        # module_scores.structure row honest — it surfaces the only
        # structure data the system has, with a clear "proxy" label, so
        # the user no longer sees the permanent 待确认 placeholder.
        chip = alerts_bundle.get("chip_structure") if isinstance(alerts_bundle, Mapping) else None
        if isinstance(chip, Mapping) and chip:
            regime = str(chip.get("regime") or chip.get("state") or "low_confidence")
            evidence_quality = str(chip.get("evidence_quality") or "proxy_only")
            evidence_label = chip.get("evidence_quality_label") or "证据不足（仅 K 线涨跌 proxy）"
            return {
                "score": None,
                "state": regime,
                "label": chip.get("direction_label") or regime,
                "reason": (
                    f"结构详情暂未刷新，已用筹码页的 {regime} 作为占位；"
                    f"{evidence_label}（{evidence_quality}）"
                ),
                "watch_points": list(chip.get("invalidation_conditions") or [])[:3],
                # V1.5.5 bug fix: force the chip proxy into
                # low_confidence so the structure module never asserts
                # a real signal when the proxy is in use. Without this
                # the structure module can show "弱偏空" on the
                # monitoring page while the structure page shows
                # something completely different.
                "confidence": 0.2,
                "regime": regime,
                "bias": chip.get("direction"),
                "mode": None,
                "source": "alerts.chip_structure",
                "is_proxy": True,
            }
        return {}

    async def _load_cached_strategy_bundle(
        self, instrument_id: str, timeframe: str
    ) -> dict[str, Any]:
        """Read the strategy bundle from the existing PageSnapshotCache.

        Strictly cache-only. StrategySignalService.build() itself depends on
        MonitoringDashboardService, so a synchronous refresh here would create
        a recursion loop. The decision_brief only needs the cached decision
        payload; if it is missing, missing_sources is populated.
        """

        try:
            cache = await self.repository.get_page_snapshot_cache(
                strategy_bundle_cache_key(instrument_id, timeframe)
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.debug("strategy bundle cache read failed: %s", exc)
            return {}
        if cache is None:
            return {}
        payload = cache.payload_json if isinstance(cache.payload_json, dict) else {}
        return dict(payload)

    async def _load_cached_analysis_timeframes(
        self, instrument_id: str
    ) -> dict[str, dict[str, Any]]:
        """Read compact snapshots of 4h/1d/1w analysis bundles from cache.

        Returns a mapping keyed by timeframe. Each value contains ``bias``,
        ``score`` and ``confidence`` derived from the cached
        ``module_scores.technical_trend`` block, so the decision_brief can
        describe multi-timeframe state without re-running the analysis
        computation. Empty when the cache is missing.
        """

        async def _one(timeframe: str) -> tuple[str, dict[str, Any]] | None:
            # Match the reference page's default window, with legacy LKG fallback.
            keys = dict.fromkeys(
                analysis_cache_key(instrument_id, timeframe, limit)
                for limit in (limit_for_view_window(timeframe, "default"), 240)
            )
            for key in keys:
                try:
                    cache = await self.repository.get_page_snapshot_cache(key)
                    if cache is None or not isinstance(cache.payload_json, dict):
                        continue
                    trend = self._published_analysis_trend(
                        cache.payload_json, instrument_id, timeframe
                    )
                    if not trend:
                        continue
                    return timeframe, {
                        "bias": str(trend.get("impact") or trend.get("state") or "neutral"),
                        "score": trend.get("score"),
                        "confidence": trend.get("confidence"),
                        "regime": trend.get("state"),
                    }
                except SQLAlchemyError:
                    raise
                except Exception:
                    logger.warning(
                        "monitoring analysis publication rejected: %s", key, exc_info=True
                    )
            return None

        results = await asyncio.gather(*(_one(tf) for tf in MONITORING_SUMMARY_TIMEFRAMES))
        snapshots: dict[str, dict[str, Any]] = {}
        for item in results:
            if item is None:
                continue
            tf, value = item
            snapshots[tf] = value
        return snapshots

    def _published_analysis_trend(self, payload, instrument_id, timeframe):
        if payload.get("instrument_id") not in (None, instrument_id) or payload.get(
            "timeframe"
        ) not in (None, timeframe):
            return None
        if not claims_closed(payload):
            return (payload.get("module_scores") or {}).get("technical_trend")
        if not current_payload(payload, instrument_id, timeframe, as_of=datetime.now(UTC)):
            logger.warning("monitoring closed analysis rejected: %s/%s", instrument_id, timeframe)
            return None
        # Reuse the established summary adapter on the published closed values.
        # No indicator recalculation, provider calls, or earlier non-null backfill.
        candles = payload.get("candles") or []
        if not candles:
            return None
        close = self._to_float(CandleRead.model_validate(candles[-1]).close)
        series = {
            **(payload.get("core_indicator_series") or {}),
            **(payload.get("secondary_indicator_series") or {}),
        }
        observations = [
            {
                "indicator_key": key,
                "value_num": self._to_float(values[-1]),
                "value_json": {"close": close},
                "source_provider": "analysis_bundle",
            }
            for key, values in series.items()
            if isinstance(values, list) and values and self._to_float(values[-1]) is not None
        ]
        projected = TechnicalSummaryAdapter().summarize(observations)["technical_trend"]
        return projected.to_dict() if projected.evidence else None

    async def _persist_decision_brief_snapshot(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        terminal_summary: dict[str, Any],
        source_data_ts,
    ) -> None:
        """Persist the just-computed decision_brief to ComputedDatasetCache.

        The snapshot is the raw ``decision_brief`` payload; the wrap
        includes the consistency value so review tooling can filter
        quickly. Failures are logged at debug level only - the live
        terminal_summary is still returned to the caller.
        """

        decision_brief = terminal_summary.get("decision_brief")
        if not isinstance(decision_brief, dict):
            return
        snapshot_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        consistency = decision_brief.get("source_alignment", {}).get("consistency")
        meta = {
            "consistency": consistency,
            "row_keys": [
                row.get("key") for row in decision_brief.get("rows", []) if isinstance(row, dict)
            ],
        }
        try:
            await self.repository.upsert_computed_dataset_cache(
                cache_key=monitoring_decision_brief_cache_key(
                    instrument_id, timeframe, snapshot_id
                ),
                dataset_type="monitoring_decision_brief",
                instrument_id=instrument_id,
                timeframe=timeframe,
                payload_json=decision_brief,
                cache_state="fresh",
                source_data_ts=source_data_ts,
                source_version="decision_brief_v1",
                calculated_at=datetime.now(timezone.utc),
                expires_at=expires_at_for_dataset(
                    "monitoring_decision_brief", datetime.now(timezone.utc)
                ),
                cost_ms=0,
                meta_json=meta,
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.debug("decision_brief snapshot write skipped: %s", exc)

    @staticmethod
    def _latest_series_value(values: Any) -> float | None:
        if not isinstance(values, list):
            return None
        for value in reversed(values):
            parsed = MonitoringDashboardService._to_float(value)
            if parsed is not None:
                return parsed
        return None

    @staticmethod
    def _to_float(value: Any) -> float | None:
        if value in (None, "", "-", "--"):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_ts(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=UTC)
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None

    @staticmethod
    def _analysis_signal_state(key: str, value: float, close: float | None) -> str:
        if key.startswith("ema_"):
            if close is None:
                return "normal"
            return "bullish" if close >= value else "bearish"
        if key == "rsi_14":
            if value >= 70:
                return "overbought"
            if value <= 30:
                return "oversold"
            if value > 55:
                return "strong"
            if value < 45:
                return "weak"
            return "neutral"
        if key == "macd_hist":
            if value > 0:
                return "positive_hist"
            if value < 0:
                return "negative_hist"
            return "neutral"
        if key == "natr_14":
            if value >= 3:
                return "expanded"
            if value <= 1:
                return "compressed"
            return "normal"
        if key == "percent_b":
            if value >= 1:
                return "breakout_up"
            if value <= 0:
                return "breakout_down"
            return "normal"
        if key == "adx_14":
            if value >= 25:
                return "strong_trend"
            if value < 18:
                return "weak_trend"
            return "developing_trend"
        if key == "kdj_j":
            if value >= 90:
                return "overbought"
            if value <= 10:
                return "oversold"
            return "neutral"
        if key == "cci_20":
            if value >= 100:
                return "strong"
            if value <= -100:
                return "weak"
            return "neutral"
        if key in {"vwap_50", "vwap_100"}:
            if close is None:
                return "neutral"
            buffer = abs(value) * 0.01
            if close > value + buffer:
                return "bullish"
            if close < value - buffer:
                return "bearish"
            return "neutral"
        if key == "vwap_spread_pct":
            if value >= 0.5:
                return "bullish"
            if value <= -0.5:
                return "bearish"
            return "neutral"
        if key == "vwap_slope_10":
            if value > 0:
                return "weak_bullish"
            if value < 0:
                return "weak_bearish"
            return "neutral"
        return "normal"

    @staticmethod
    def _indicator_comment(key: str, value: float, close: float | None) -> str:
        c = close or 0
        if key == "ema_20":
            (value / c - 1) * 100 if c else 0
            return "EMA20在价上" if value > c else "EMA20在价下"
        if key == "ema_50":
            (value / c - 1) * 100 if c else 0
            return "EMA50在价上" if value > c else "EMA50在价下"
        if key == "ema_200":
            (value / c - 1) * 100 if c else 0
            return "EMA200在价上" if value > c else "EMA200在价下"
        if key == "bbands_width":
            return f"BOLL带宽 {value:.1f}%"
        if key == "percent_b":
            if value >= 1.0:
                return "PercentB > 1 突破上轨"
            if value <= 0:
                return "PercentB < 0 跌破下轨"
            return "PercentB 带内"
        if key == "natr_14":
            if value >= 3.5:
                return "NATR偏高事件"
            if value >= 2.0:
                return "NATR正常偏高"
            return "NATR波动正常"
        if key == "adx_14":
            if value >= 30:
                return "ADX强趋势"
            if value >= 22:
                return "ADX趋势成形"
            return "ADX趋势偏弱"
        if key == "atr_14":
            natr_val = (value / c * 100) if c > 0 else 0
            if natr_val >= 3.5:
                return "ATR波动偏高"
            if natr_val >= 2.0:
                return "ATR正常偏高"
            return "ATR波动正常"
        if key == "macd_hist":
            return "MACD柱状值"
        if key == "rsi_14":
            return "RSI动量"
        if key == "obv":
            return "OBV量能参考"
        if key == "volume":
            return "成交量参考"
        if key == "plus_di":
            return "+DI方向指示"
        if key == "minus_di":
            return "-DI方向指示"
        if key == "kdj_j":
            if value >= 95:
                return "KDJ超买"
            if value <= 5:
                return "KDJ超卖"
            if value > 50:
                return "KDJ偏多"
            if value < 50:
                return "KDJ偏空"
            return "KDJ中性"
        if key == "cci_20":
            if value >= 200:
                return "CCI过热"
            if value >= 100:
                return "CCI偏多扩张"
            if value <= -200:
                return "CCI超跌"
            if value <= -100:
                return "CCI偏空扩张"
            return "CCI常态"
        if key in {"vwap_50", "vwap_100"}:
            return "VWAP在价上" if value > c else "VWAP在价下" if value < c else "VWAP平价"
        if key == "vwap_spread_pct":
            if value >= 0.5:
                return "VWAP价差偏多"
            if value <= -0.5:
                return "VWAP价差偏空"
            return "VWAP价差中性"
        if key == "vwap_slope_10":
            if value > 0:
                return "VWAP斜率上行"
            if value < 0:
                return "VWAP斜率下行"
            return "VWAP斜率平"
        return ""

    async def _category_is_stale(
        self,
        category: str,
        *,
        instrument_id: str | None = None,
        timeframe: str | None = None,
    ) -> bool:
        items = await self.repository.list_indicator_observations(
            category=category,
            instrument_id=instrument_id,
            timeframe=timeframe,
            limit=1,
        )
        if not items:
            return True
        ts = (
            items[0].observation_ts
            if items[0].observation_ts.tzinfo
            else items[0].observation_ts.replace(tzinfo=UTC)
        )
        return ts < datetime.now(timezone.utc) - MONITORING_STALE_MAX_AGE

    async def _macro_overview_payload(self) -> dict:
        try:
            from app.services.macro_overview import MacroOverviewService

            macro_overview = await MacroOverviewService(self.repository).build_overview()
            return MacroOverviewResponse.model_validate(macro_overview).model_dump(mode="json")
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.warning("macro overview build failed: %s", exc)
            return {
                # This fallback must not be scored as a real macro signal.
                "regime_key": "unknown",
                "regime_label_cn": "宏观暂不可用",
                "regime_summary": f"宏观数据构建异常：{exc}",
                "status": "unavailable",
                "policy_score": None,
                "inflation_score": None,
                "growth_score": None,
                "liquidity_score": None,
                "total_score": None,
                "score_scale": "0-100；高分偏风险偏好，低分偏风险收缩",
                "score_band": "不可用",
                "layer_contributions": {},
                "operation_bias": "unavailable",
                "event_window_status": "inactive",
                "event_window_summary": "无法获取事件窗口信息",
                "next_event_title": None,
                "next_event_at": None,
                "event_items": [],
                "layers": [],
            }

    async def _cross_asset_snapshot(self) -> list[dict]:
        tokens = {
            "xau-usdt-perp": "黄金",
            "xaut-usdt-perp": "Tether Gold",
            "spyx-usdt-perp": "标普500",
            "qqqx-usdt-perp": "纳斯达克100",
            "slvon-usdt-perp": "白银",
        }
        # V1.5.4 C7: pull the latest 2 candles for all 5 instruments in
        # a single SQL query, instead of 5 sequential round-trips.
        try:
            grouped = await self.repository.list_candles_for_instruments(
                list(tokens.keys()),
                timeframe="1d",
                per_instrument_limit=2,
            )
        except SQLAlchemyError:
            raise
        except Exception:
            grouped = {}
        results = []
        for instrument_id, label in tokens.items():
            candles = grouped.get(instrument_id) or []
            if not candles:
                continue
            latest = candles[-1]
            prev = candles[-2] if len(candles) > 1 else None
            change_pct = (
                (float(latest.close) - float(prev.close)) / float(prev.close) * 100
                if prev and prev.close
                else None
            )
            results.append(
                {
                    "instrument_id": instrument_id,
                    "label": label,
                    "price": float(latest.close),
                    "change_pct": round(change_pct, 2) if change_pct is not None else None,
                    "ts": latest.ts_open.isoformat(),
                }
            )
        return results

    async def _data_source_status(self) -> dict[str, dict[str, Any]]:
        status: dict[str, dict[str, Any]] = {}
        try:
            candles = await self.repository.list_candles(
                instrument_id="btc-usdt-perp",
                timeframe="1h",
                limit=1,
            )
            if candles:
                latest_ts = getattr(candles[-1], "ts_open", None)
                updated_at = latest_ts.isoformat() if isinstance(latest_ts, datetime) else None
                status["gateio"] = self._source_status_entry(
                    "online",
                    "Gate.io",
                    "K 线缓存及快照可用。",
                    updated_at=updated_at,
                )
            else:
                status["gateio"] = self._source_status_entry(
                    "no_data",
                    "Gate.io",
                    "本地暂无 K 线缓存；等待手动刷新或后台预计算补齐。",
                )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            status["gateio"] = self._source_status_entry(
                "offline",
                "Gate.io",
                "读取 Gate.io 缓存或连接状态失败。",
                last_error=str(exc),
            )

        try:
            dff = await self.repository.latest_observation("us_dff")
            effr = await self.repository.latest_observation("effr")
            rate_obs = dff or effr
            if rate_obs and rate_obs.value_num is not None:
                updated_at = (
                    rate_obs.observation_ts.isoformat() if rate_obs.observation_ts else None
                )
                status["fred"] = self._source_status_entry(
                    "online",
                    "FRED",
                    "宏观利率观测可用。",
                    updated_at=updated_at,
                )
            else:
                status["fred"] = self._source_status_entry(
                    "no_data",
                    "FRED",
                    "暂未读取到 FRED 最新观测；宏观页会使用缓存或降级展示。",
                )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            status["fred"] = self._source_status_entry(
                "offline",
                "FRED",
                "读取 FRED 观测失败。",
                last_error=str(exc),
            )

        try:
            events = await self.repository.list_recent_market_events(limit=1)
            if events:
                event_ts = getattr(events[0], "ts_event", None)
                updated_at = event_ts.isoformat() if isinstance(event_ts, datetime) else None
                status["market_events"] = self._source_status_entry(
                    "online",
                    "市场事件",
                    "事件信息流缓存可用。",
                    updated_at=updated_at,
                )
            else:
                status["market_events"] = self._source_status_entry(
                    "no_data",
                    "市场事件",
                    "暂未读取到事件缓存；等待同步任务补齐。",
                )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            status["market_events"] = self._source_status_entry(
                "offline",
                "市场事件",
                "读取事件缓存失败。",
                last_error=str(exc),
            )

        status["ashare_etf"] = await self._ashare_etf_source_status()
        return status

    async def _ashare_etf_source_status(self) -> dict[str, Any]:
        try:
            from app.services.ashare_etf_quotes import AShareETFQuoteService

            summary = AShareETFQuoteService.persistent_cache_summary()
        except Exception as exc:
            return self._source_status_entry(
                "offline",
                "A股ETF",
                "读取 A股ETF 本地快照失败。",
                last_error=str(exc),
            )
        if summary.get("has_cache"):
            return self._source_status_entry(
                "stale_cache",
                "A股ETF",
                "A股ETF 行情快照可用。",
                updated_at=summary.get("generated_at"),
            )
        return self._source_status_entry(
            "no_data",
            "A股ETF",
            "A股ETF 行情源暂未形成可用快照；ETF 页面会保留标的列表并等待下次刷新。",
        )

    @staticmethod
    def _source_status_entry(
        status: str,
        label: str,
        message: str,
        *,
        last_error: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "label": label,
            "message": message,
            "last_error": last_error,
            "updated_at": updated_at,
        }

    @classmethod
    def _normalize_source_status(cls, raw: Any) -> dict[str, dict[str, Any]]:
        labels = {
            "gateio": "Gate.io",
            "fred": "FRED",
            "market_events": "市场事件",
            "ashare_etf": "A股ETF",
        }
        messages = {
            "online": "信源在线，缓存可用。",
            "ok": "信源在线，缓存可用。",
            "fresh": "信源在线，缓存可用。",
            "no_data": "信源未返回可用数据，等待后台补齐。",
            "missing": "信源未返回可用数据，等待后台补齐。",
            "not_configured": "信源未配置；系统会使用缓存或降级展示。",
            "auth_missing": "API Key 未配置；这不是系统故障。",
            "offline": "信源读取失败。",
            "error": "信源读取失败。",
            "source_error": "信源读取失败。",
            "stale_cache": "正在使用最近缓存。",
            "stale": "正在使用最近缓存。",
            "cached": "正在使用最近缓存。",
            "updating": "等待监控快照返回信源状态。",
            "pending": "等待监控快照返回信源状态。",
        }
        fallback_message = "状态暂不可用。"
        normalized: dict[str, dict[str, Any]] = {}
        source = raw if isinstance(raw, dict) else {}
        for key, value in source.items():
            if key not in labels:
                continue
            if isinstance(value, dict):
                source_status = str(value.get("status") or "unknown")
                raw_message = value.get("message")
                raw_label = value.get("label")
                normalized[key] = {
                    "status": source_status,
                    "label": cls._clean_cached_text(raw_label) or labels[key],
                    "message": cls._clean_cached_text(raw_message)
                    or messages.get(source_status, fallback_message),
                    "last_error": value.get("last_error"),
                    "updated_at": value.get("updated_at"),
                }
            else:
                source_status = str(value or "unknown")
                normalized[key] = cls._source_status_entry(
                    source_status,
                    labels[key],
                    messages.get(source_status, fallback_message),
                )
        for key, label in labels.items():
            if key not in normalized:
                normalized[key] = cls._source_status_entry(
                    "updating",
                    label,
                    messages["updating"],
                )
        return normalized

    @staticmethod
    def _clean_cached_text(value: Any) -> str | None:
        if not value:
            return None
        text = str(value)
        mojibake_tokens = tuple(chr(codepoint) for codepoint in (0xFFFD, 0x934B, 0x7039, 0x93C6))
        if any(token in text for token in mojibake_tokens):
            return None
        return text

    @staticmethod
    def _annotate_observation(d: dict, item, now: datetime) -> dict:
        obs_ts = item.observation_ts
        if obs_ts.tzinfo is None:
            obs_ts = obs_ts.replace(tzinfo=UTC)
        age_seconds = (now - obs_ts).total_seconds()
        freshness_seconds = 7200
        d["status"] = "fresh" if age_seconds < freshness_seconds else "stale"
        is_demo = (item.value_json or {}).get("is_demo", False)
        is_preliminary = getattr(item, "is_preliminary", False) or False
        d["recommendation_usable"] = not is_demo and not is_preliminary and d["status"] == "fresh"
        return d
