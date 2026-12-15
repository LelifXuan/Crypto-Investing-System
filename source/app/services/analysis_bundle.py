from __future__ import annotations

import logging
import math
import time
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_provider,
)
from app.quant.directional import DMI_FORMULA_VERSION
from app.repositories.market_repository import MarketRepository
from app.schemas.market import AnalysisBundleRead, CandleRead, MarkPriceRead
from app.services.analysis_reference_contract import (
    AnalysisInputUnavailable,
    claims_closed,
    current_payload,
    input_metadata,
    verified_ema_profile,
)
from app.services.cache_registry import CACHE_SOURCE_VERSION
from app.services.closed_candles import (
    CORE_EMA_PROFILE_VERSION,
    REFERENCE_INPUT_CONTRACT,
    candle_close_at,
    chart_calendar_matches,
    output_hash,
    select_closed_window,
    utc,
    valid_candle,
)
from app.services.data_freshness import bar_close_freshness
from app.services.indicator_matrix import IndicatorMatrixService
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    PreparedCandleRefresh,
    apply_candle_refresh,
    prepare_candle_refresh,
)
from app.services.market_data_bundle import MarketDataBundleService
from app.services.page_snapshot_cache import (
    alerts_bundle_cache_key,
    analysis_cache_key,
    bundle_status_message,
    cache_status,
    expires_at_for_page,
)
from app.services.range_regime import RangeClassification, classify_range
from app.services.strategy_signal.config_loader import detect_asset_class, detect_mode
from app.services.us_stock_references import US_STOCK_IDS

UTC = timezone.utc
# Uvicorn configures its own application logger at INFO while leaving the
# process root logger at WARNING. Use that operational channel so per-stage
# timings are present in the runtime log instead of being silently filtered.
logger = logging.getLogger("uvicorn.error")


PreparedAnalysisInputs = PreparedCandleRefresh


def _extract_latest_adx(adx_series) -> float | None:
    """Read the current slot only; older values cannot fill a missing endpoint."""
    if not isinstance(adx_series, list) or not adx_series:
        return None
    try:
        numeric = float(adx_series[-1])
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) and 0 <= numeric <= 100 else None


def _compute_payload_mode(payload: dict) -> tuple[str | None, str, RangeClassification]:
    """Derive ``mode`` / ``asset_class`` from a freshly built payload.

    Used by both :meth:`get_bundle` (read path) and :meth:`refresh_bundle`
    (write path) so the frontend can render the regime badge consistently
    regardless of which code path produced the page-snapshot cache.
    """
    instrument_id = str(payload.get("instrument_id") or "")
    timeframe = str(payload.get("timeframe") or "")
    # Compatibility context has a separate source clock, not this indicator window.
    final_decision = {} if payload.get("_closed_input") else payload.get("final_decision") or {}
    components = final_decision.get("components") if isinstance(final_decision, dict) else {}
    structure_overall = (
        components.get("structure_overall") if isinstance(components, dict) else None
    )
    if not isinstance(structure_overall, dict):
        structure_overall = {}
    secondary = payload.get("secondary_indicator_series") or {}
    adx_value = _extract_latest_adx(secondary.get("adx_14"))
    regime = structure_overall.get("regime") or final_decision.get("chip_regime") or ""
    asset_class = detect_asset_class(instrument_id)
    if adx_value is None and regime not in {
        "trend",
        "trending",
        "balance",
        "range",
        "ranging",
        "transition",
        "shock",
    }:
        return None, asset_class, RangeClassification()
    mode = detect_mode(
        regime=regime if isinstance(regime, str) else "",
        adx=adx_value,
        asset_class=asset_class,
        timeframe=timeframe,
    )
    if structure_overall.get("range_state") in {"UPWARD_RANGE", "DOWNWARD_RANGE", "NEUTRAL_RANGE"}:
        range_classification = RangeClassification(
            range_state=str(structure_overall.get("range_state")),
            range_label=str(structure_overall.get("range_label") or ""),
            range_score=float(structure_overall.get("range_score") or 0.0),
            range_basis=list(structure_overall.get("range_basis") or []),
            range_conflicts=list(structure_overall.get("range_conflicts") or []),
        )
    else:
        range_classification = classify_range(
            regime=mode,
            structure_score=final_decision.get("direction_score"),
        )
    return mode, asset_class, range_classification


WINDOW_PROFILES = {
    "1h": {
        "short": {"visibleBars": 96, "calcBars": 360},
        "default": {"visibleBars": 240, "calcBars": 720},
        "long": {"visibleBars": 480, "calcBars": 1200},
    },
    "4h": {
        "short": {"visibleBars": 90, "calcBars": 300},
        "default": {"visibleBars": 180, "calcBars": 480},
        "long": {"visibleBars": 360, "calcBars": 900},
    },
    "1d": {
        "short": {"visibleBars": 90, "calcBars": 240},
        "default": {"visibleBars": 180, "calcBars": 420},
        "long": {"visibleBars": 360, "calcBars": 900},
    },
    "1w": {
        "short": {"visibleBars": 52, "calcBars": 156},
        "default": {"visibleBars": 104, "calcBars": 260},
        "long": {"visibleBars": 208, "calcBars": 520},
    },
    "30d": {
        "short": {"visibleBars": 36, "calcBars": 120},
        "default": {"visibleBars": 60, "calcBars": 180},
        "long": {"visibleBars": 120, "calcBars": 360},
    },
}


class AnalysisBundleService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def get_bundle(
        self, instrument_id, timeframe, view_window="default"
    ) -> AnalysisBundleRead:
        timeframe = "30d" if timeframe == "1M" else timeframe
        now = datetime.now(UTC)
        limit = limit_for_view_window(timeframe, view_window)
        key = analysis_publication_key(instrument_id, timeframe, limit)
        cache = await self.repository.get_page_snapshot_cache(key)
        legacy = analysis_cache_key(instrument_id, timeframe, limit)
        if cache is None and key != legacy:
            # Before window separation an explicitly labelled non-default
            # publication could live at the default key. Read it in place.
            old = await self.repository.get_page_snapshot_cache(legacy)
            if _published_limit(old, timeframe) == limit:
                cache = old
        if _published_limit(cache, timeframe) not in (None, limit):
            # A different window's series cannot be relabelled as current.
            # Verified local candles remain available below during refresh.
            cache = None
        status = cache_status(cache)
        payload = deepcopy(cache.payload_json) if cache is not None else {}
        if not isinstance(payload, dict):
            payload = {}
        profile = verified_ema_profile(payload, instrument_id, timeframe, as_of=now)
        if claims_closed(payload) and profile is None:
            logger.warning(
                "analysis snapshot contract rejected instrument=%s timeframe=%s",
                instrument_id,
                timeframe,
            )
            payload = {}
        published = payload.get("candles") or []
        # An LKG is an indivisible candle/series window. Do not align its old
        # curves with new prices, or discard it because a local history is short.
        try:
            display = [CandleRead.model_validate(row) for row in published]
            if not all(valid_candle(row) and utc(row.ts_open) <= now for row in display):
                raise ValueError("analysis_legacy_price_unreadable")
        except ValueError:
            display = []
            payload = {}
            profile = None
        # 2026-11-21（Codex 复核 T03/T02）：只取可核验的已收盘事实。盘中入库的
        # 半根（旧库 BTC 11/19 = 62638.7）不能进入分析窗口，否则「最新收盘」与
        # 均线/形态判断都会基于一个从未成立过的价位。
        rows = await self.repository.list_candles(
            instrument_id, timeframe, limit + 1, verified_only=True
        )
        local = select_closed_window(rows, timeframe, as_of=now, limit=limit)
        if display and not chart_calendar_matches(
            instrument_id, timeframe, display, local=local.candles
        ):
            # Discard curves with their original window, even when its last
            # timestamp is newer than the archive's native daily close.
            display, payload, profile, cache = [], {}, None, None
        origin = "snapshot" if display else "missing"
        source_changed = False
        if display and local.candles:
            old_by_time = {utc(row.ts_open): row for row in display}
            source_changed = utc(local.candles[-1].ts_open) > utc(display[-1].ts_open) or any(
                utc(row.ts_open) in old_by_time
                and any(
                    getattr(row, key) != getattr(old_by_time[utc(row.ts_open)], key)
                    for key in ("open", "high", "low", "close", "volume", "source")
                )
                for row in local.candles
            )
        if not display and local.candles:
            display = local.candles
            payload = {"candles": [row.model_dump(mode="json") for row in display]}
            origin = "stored_candles"
        # 已发布快照里的 K 线是**发布当时冻结**的窗口；若其中最后一根现在已不可
        # 核验（当时是盘中半根，或此后被证明不可信），不能继续把它当已收盘事实
        # 展示。此时退回本地可核验窗口——宁可显示少一根，也不显示一个假收盘。
        if display and local.candles and utc(display[-1].ts_open) > utc(local.candles[-1].ts_open):
            logger.info(
                "analysis snapshot window leads verified local window instrument=%s "
                "timeframe=%s snapshot_last=%s verified_last=%s",
                instrument_id,
                timeframe,
                utc(display[-1].ts_open).isoformat(),
                utc(local.candles[-1].ts_open).isoformat(),
            )
            display = local.candles
            payload = {"candles": [row.model_dump(mode="json") for row in display]}
            origin = "stored_candles"
            profile = None
        trusted = profile == CORE_EMA_PROFILE_VERSION
        if origin == "missing":
            status = "missing"
        elif not trusted or source_changed or local.source_count and not local.candles:
            status = "stale" if origin == "snapshot" else "missing"
        meta = payload.get("_closed_input") or {}
        displayed_close = (
            utc(meta["last_closed_at"])
            if profile
            else candle_close_at(utc(display[-1].ts_open), timeframe)
            if origin == "stored_candles"
            else None
        )
        freshest_close = (
            candle_close_at(local.candles[-1].ts_open, timeframe)
            if local.candles
            else displayed_close
        )
        bar_state = bar_close_freshness(
            timeframe, displayed_close, now=now, source=display[-1].source if display else None
        )
        freshness = (
            bar_state.freshness_state
            if displayed_close is not None
            else "missing"
            if not display
            else "unknown"
        )
        if source_changed:
            freshness = "due"
        if freshness == "due" and status == "fresh":
            status = "stale"
        mode, asset, range_state = _compute_payload_mode(
            {**payload, "instrument_id": instrument_id, "timeframe": timeframe}
        )
        if not trusted:
            mode, range_state = None, RangeClassification()
        if origin == "stored_candles":
            meta = input_metadata(instrument_id, timeframe, local, as_of=now, requested=limit)
        compatibility_meta = deepcopy(payload.get("_compatibility_context") or {})
        compatibility_values = {
            key: payload.get(key, {}) for key in ("final_decision", "contract_snapshot")
        }
        for key, value in compatibility_values.items():
            if value and key in compatibility_meta:
                try:
                    expired = utc(compatibility_meta[key]["expires_at"]) <= now
                except (KeyError, ValueError, TypeError):
                    expired = True
                if expired:
                    compatibility_values[key] = {}
                    compatibility_meta[key]["status"] = "expired"
        source_updated = utc(display[-1].ts_open) if display else None
        message = (
            "已保留上次完整分析，等待新的收盘分析发布。"
            if status == "stale"
            else bundle_status_message(status)
        )
        if meta.get("quality") == "partial" and status == "fresh":
            message = f"历史存在缺口，当前显示后续连续 {len(display)} 根已收盘K线。"
        return AnalysisBundleRead.model_validate(
            {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "view_window": view_window,
                "data_origin": origin,
                "decision_state": "ready" if trusted else "pending",
                "candles": display,
                "mark": payload.get("mark"),
                "contract_snapshot": compatibility_values["contract_snapshot"],
                "core_indicator_series": payload.get("core_indicator_series", {}),
                "secondary_indicator_series": payload.get("secondary_indicator_series", {}),
                "indicator_formula_version": DMI_FORMULA_VERSION if profile else None,
                "ema_profile_version": profile,
                "candle_contract_version": REFERENCE_INPUT_CONTRACT
                if profile or origin == "stored_candles"
                else None,
                "publication_id": payload.get("publication_id") if profile else None,
                "last_closed_at": displayed_close,
                "source_latest_close_at": freshest_close,
                "input_metadata": meta,
                "source_input_status": local.reason or local.quality,
                "final_decision": compatibility_values["final_decision"],
                "compatibility_context": compatibility_meta,
                "mode": mode,
                "asset_class": asset,
                **range_state.as_dict(),
                "status": "ready" if status == "fresh" else status,
                "cache_state": status,
                "freshness_state": freshness,
                "source_age_seconds": max(0, int((now - displayed_close).total_seconds()))
                if displayed_close
                else None,
                "snapshot_at": cache.snapshot_at if cache else None,
                "data_ts": source_updated,
                "source_updated_at": source_updated,
                "expires_at": cache.expires_at if cache else None,
                "source_version": cache.source_version if cache else CACHE_SOURCE_VERSION,
                "cost_ms": cache.cost_ms if cache else None,
                "refreshed": False,
                "status_message": message,
            }
        )

    async def _read_compatibility_context(self, instrument_id, timeframe, limit, as_of):
        """Keep legacy consumers without fetching or rebuilding unrelated inputs.

        These independently published values are not bound to, hashed with, or
        used to classify the new indicator window. Their original clocks and
        availability travel with them; an analysis refresh cannot freshen them.
        """
        context = {"mark": None, "contract_snapshot": {}, "final_decision": {}}
        metadata = {key: {"status": "missing", "independent": True} for key in context}
        if instrument_id in US_STOCK_IDS:
            # A token last trade is not a derivatives mark or an execution signal.
            return {**context, "_compatibility_context": metadata}
        for key in (
            alerts_bundle_cache_key(instrument_id, timeframe),
            analysis_publication_key(instrument_id, timeframe, limit),
        ):
            cached = await self.repository.get_page_snapshot_cache(key)
            if (
                cached is None
                or cached.instrument_id != instrument_id
                or cached.timeframe != timeframe
            ):
                continue
            if cached.snapshot_at is None or utc(cached.snapshot_at) > as_of:
                continue
            payload = cached.payload_json or {}
            if not isinstance(payload, dict):
                continue
            if (
                key == analysis_publication_key(instrument_id, timeframe, limit)
                and claims_closed(payload)
                and verified_ema_profile(payload, instrument_id, timeframe, as_of=as_of) is None
            ):
                continue
            for field in ("final_decision", "contract_snapshot"):
                value = payload.get(field)
                if context[field] or not isinstance(value, dict) or not value:
                    continue
                if (
                    value.get("instrument_id", instrument_id) != instrument_id
                    or value.get("timeframe", timeframe) != timeframe
                ):
                    continue
                old_meta = (payload.get("_compatibility_context") or {}).get(field)
                expiry = old_meta.get("expires_at") if old_meta else cached.expires_at
                try:
                    if expiry is None or utc(expiry) <= as_of:
                        continue
                except (TypeError, ValueError):
                    continue
                context[field] = deepcopy(value)
                metadata[field] = (
                    deepcopy(old_meta)
                    if old_meta
                    else {
                        "source_cache_key": key,
                        "published_at": utc(cached.snapshot_at).isoformat(),
                        "expires_at": utc(expiry).isoformat(),
                        "data_ts": utc(cached.data_ts).isoformat() if cached.data_ts else None,
                        "independent": True,
                    }
                )
                # Even with fresh indicator publication, retained context must
                # not gain a new lifetime. Consumers can inspect source clocks.
                metadata[field]["status"] = "retained"
        mark = await self.repository.latest_mark(instrument_id)
        if mark is not None:
            try:
                value = MarkPriceRead.model_validate(mark)
                if (
                    value.mark_price.is_finite()
                    and value.mark_price > 0
                    and utc(value.ts_event) <= as_of
                ):
                    context["mark"] = value.model_dump(mode="json")
                    metadata["mark"] = {
                        "status": "retained",
                        "independent": True,
                        "ts_event": utc(value.ts_event).isoformat(),
                        "source": value.source,
                    }
            except (ValueError, TypeError, ArithmeticError):
                logger.warning("analysis independent mark rejected instrument=%s", instrument_id)
        context["_compatibility_context"] = metadata
        return context

    @staticmethod
    def _newer_candles(stored, published):
        stored_ts, published_ts = utc(stored["ts_open"]), utc(published["ts_open"])
        return (
            stored_ts > published_ts
            or stored_ts == published_ts
            and any(
                Decimal(str(stored[k])) != Decimal(str(published[k]))
                for k in ("open", "high", "low", "close", "volume")
            )
        )

    async def prepare_inputs(self, instrument_id, timeframe, view_window="default"):
        """Read current identities and fetch outside the SQLite writer transaction."""
        instrument_id = normalize_instrument_id(instrument_id)
        timeframe = normalize_timeframe_for_provider(timeframe)
        required = limit_for_view_window(timeframe, view_window) + 1
        limit = bucket_limit(required)
        try:
            # The default 1h stock window uses 720 closed bars. Avoid a fourth
            # 300-row page solely to fill the shared 1000-row cache bucket.
            if instrument_id in US_STOCK_IDS and timeframe == "1h" and view_window == "default":
                return await prepare_candle_refresh(
                    self.repository, instrument_id, timeframe, limit, provider_limit=required
                )
            return await prepare_candle_refresh(self.repository, instrument_id, timeframe, limit)
        except CandleRefreshUnavailable as error:
            raise AnalysisInputUnavailable(error.code) from error

    async def _apply_prepared_inputs(self, prepared: PreparedAnalysisInputs) -> None:
        """Do not overwrite candles changed since the unlocked provider read."""
        try:
            await apply_candle_refresh(self.repository, prepared)
        except CandleRefreshUnavailable as error:
            raise AnalysisInputUnavailable(error.code) from error

    async def refresh_bundle(
        self,
        instrument_id,
        timeframe,
        view_window="default",
        *,
        sync_inputs=True,
        prepared_inputs: PreparedAnalysisInputs | None = None,
    ) -> AnalysisBundleRead:
        started = time.perf_counter()
        timeframe = "30d" if timeframe == "1M" else timeframe
        limit = limit_for_view_window(timeframe, view_window)
        if prepared_inputs is not None:
            if (
                not sync_inputs
                or prepared_inputs.instrument_id != normalize_instrument_id(instrument_id)
                or prepared_inputs.timeframe != normalize_timeframe_for_provider(timeframe)
                or prepared_inputs.limit != bucket_limit(limit + 1)
                or (
                    prepared_inputs.provider_limit is not None
                    and prepared_inputs.provider_limit != limit + 1
                )
            ):
                raise AnalysisInputUnavailable("prepared_input_scope_mismatch")
            await self._apply_prepared_inputs(prepared_inputs)
        # Acquire exactly once. Contract statistics, monitoring writes and the
        # independent legacy execution decision are not inputs to these charts.
        source_args = {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "limit": limit + 1,
            "allow_stale": not sync_inputs,
            "refresh": sync_inputs and prepared_inputs is None,
        }
        if prepared_inputs is not None:
            source_args["bypass_cache"] = True
            if prepared_inputs.provider_limit is not None:
                # This receipt confirms the indicator inputs, not the entire
                # bucket used by other clients. Publish only the chart snapshot.
                source_args["persist_cache"] = False
        source = await MarketDataBundleService(self.repository).get_bundle(**source_args)
        if sync_inputs and source.get("refresh_error"):
            # An upstream failure may return old candles for reading, but those
            # candles cannot be republished as a successful fresh acquisition.
            raise AnalysisInputUnavailable("provider_refresh_unavailable")
        as_of = datetime.now(UTC)
        window = select_closed_window(
            source.get("candles", []), timeframe, as_of=as_of, limit=limit
        )
        if not window.candles:
            logger.warning(
                "analysis closed_input_unavailable instrument=%s timeframe=%s "
                "reason=%s; preserve published LKG",
                instrument_id,
                timeframe,
                window.reason,
            )
            raise AnalysisInputUnavailable(window.reason)
        if any(
            c.instrument_id != instrument_id
            or c.timeframe not in {timeframe, "1M" if timeframe == "30d" else timeframe}
            for c in window.candles
        ):
            raise AnalysisInputUnavailable("wrong_candle_scope")
        matrix = await IndicatorMatrixService(self.repository).get_closed_matrix(
            instrument_id=instrument_id, timeframe=timeframe, candles=window.candles, as_of=as_of
        )
        core = {k: v for k, v in matrix["core"].items() if k != "_cache"}
        secondary = {k: v for k, v in matrix["secondary"].items() if k != "_cache"}
        meta = input_metadata(instrument_id, timeframe, window, as_of=as_of, requested=limit)
        compatibility = await self._read_compatibility_context(
            instrument_id, timeframe, limit, as_of
        )
        payload = {
            "candles": [c.model_dump(mode="json") for c in window.candles],
            **compatibility,
            "core_indicator_series": core,
            "secondary_indicator_series": secondary,
            "indicator_formula_version": DMI_FORMULA_VERSION,
            "_closed_input": meta,
            "_series_hash": output_hash(core, secondary),
            "publication_id": "analysis:" + uuid4().hex,
        }
        if not current_payload(payload, instrument_id, timeframe, as_of=as_of):
            raise ValueError("analysis_closed_publication_unverified")
        published_at = datetime.now(UTC)
        await self.repository.upsert_page_snapshot_cache(
            cache_key=analysis_publication_key(instrument_id, timeframe, limit),
            page_type="analysis",
            instrument_id=instrument_id,
            timeframe=timeframe,
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=published_at,
            data_ts=window.candles[-1].ts_open,
            expires_at=expires_at_for_page("analysis", published_at, timeframe=timeframe),
            source_updated_at=window.candles[-1].ts_open,
            source_version=CACHE_SOURCE_VERSION,
            cost_ms=int((time.perf_counter() - started) * 1000),
            meta_json={
                "view_window": view_window,
                "limit": limit,
                "input_contract": REFERENCE_INPUT_CONTRACT,
                "input_hash": meta["input_hash"],
            },
        )
        logger.info(
            "analysis closed snapshot ready instrument=%s timeframe=%s bars=%s "
            "last_close=%s publication=%s cost_ms=%s",
            instrument_id,
            timeframe,
            len(window.candles),
            meta["last_closed_at"],
            payload["publication_id"],
            int((time.perf_counter() - started) * 1000),
        )
        # The read adapter verifies the same persisted publication and its
        # current source status; it does not rebuild or fetch providers.
        result = await self.get_bundle(instrument_id, timeframe, view_window)
        if result.publication_id != payload["publication_id"]:
            raise ValueError("analysis_publication_readback_mismatch")
        result.refreshed = True
        result.refresh_completed_at = published_at
        return result


def _published_limit(cache, timeframe: str) -> int | None:
    meta = getattr(cache, "meta_json", None)
    if not isinstance(meta, dict):
        return None
    if isinstance(meta.get("limit"), int):
        return meta["limit"]
    if meta.get("view_window") in ("default", "short", "long"):
        return limit_for_view_window(timeframe, meta["view_window"])
    return None


def analysis_publication_key(instrument_id: str, timeframe: str, limit: int) -> str:
    # Provider buckets can be shared, but an EMA computed from 300 inputs is
    # not interchangeable with one computed from 480. Keep historical default
    # keys for dashboard readers. Disambiguate only colliding window sizes.
    key = analysis_cache_key(instrument_id, timeframe, limit)
    default = limit_for_view_window(timeframe)
    if limit != default and bucket_limit(limit) == bucket_limit(default):
        return f"{key}:bars-{limit}"
    return key


def limit_for_view_window(timeframe: str, view_window: str = "default") -> int:
    profile = WINDOW_PROFILES.get(timeframe, WINDOW_PROFILES["1d"]).get(
        view_window,
        WINDOW_PROFILES.get(timeframe, WINDOW_PROFILES["1d"])["default"],
    )
    return min(int(profile["calcBars"]), 1000)
