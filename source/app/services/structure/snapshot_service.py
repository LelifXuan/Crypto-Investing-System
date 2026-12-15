from __future__ import annotations

import asyncio
import math
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import (
    bucket_limit,
    normalize_instrument_id,
    normalize_timeframe_for_cache,
    normalize_timeframe_for_provider,
)
from app.db.models.market import PageSnapshotCache
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.schemas.structure import (
    StructureActiveItemRead,
    StructureAlertRead,
    StructureDiagnosticsRead,
    StructureEventRead,
    StructureGeometryRead,
    StructureOverallJudgementRead,
    StructureRefreshResponse,
    StructureRetiredPatternRead,
    StructureSystemJudgementRead,
    StructureTabBundleRead,
    StructureTabSnapshotRead,
)
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    cache_status,
    expires_at_for_page,
    structure_bundle_cache_key,
)
from app.services.closed_candles import chart_calendar_matches, has_okx_daily_calendars, utc
from app.services.data_freshness import bar_close_freshness
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    PreparedCandleRefresh,
    apply_candle_refresh,
)
from app.services.market_data_bundle import MarketDataBundleService
from app.services.range_regime import classify_swing_range

from .classic import ClassicScorer
from .common import LOOKBACK_BY_TIMEFRAME, STRUCTURE_DETECTOR_VERSION, ScoringConfig
from .diagnostics import bundle_status_message, empty_diagnostics
from .fusion import StructureFusionEngine
from .neckline import NECKLINE_LOWER, refine_neckline_band
from .pivots import detect_pivots, detect_pivots_adaptive
from .profile import ProfileScorer
from .profile_math import PROFILE_FORMULA_VERSION
from .reversals import reversal_observations, reversal_scenarios
from .swing import SwingScorer
from .swing_math import SWING_FORMULA_VERSION, candle_close_at
from .target_progress import retire_cached_primary, retired_pattern, target_progress
from .text_logic import resolve_structure_text

UTC = timezone.utc

REFERENCE_DETECTOR_VERSION = (
    f"{STRUCTURE_DETECTOR_VERSION}:{PROFILE_FORMULA_VERSION}:{SWING_FORMULA_VERSION}"
    ":classic-retirement-v1:mw-prefix-v2:vcp-1:mw-band-v2"
)

FRESHNESS_LIMIT_SECONDS = {
    "1h": 90 * 60,
    "4h": 5 * 60 * 60,
    "1d": 30 * 60 * 60,
    "1w": 8 * 24 * 60 * 60,
    "30d": 45 * 24 * 60 * 60,
}


def _detector_version(timeframe: str) -> str:
    if timeframe in {"30d", "1M"}:
        return REFERENCE_DETECTOR_VERSION + ":calendar-month-pivots-v1"
    return REFERENCE_DETECTOR_VERSION


def _closed_candles(candles, timeframe, *, as_of=None):
    cutoff = as_of or datetime.now(UTC)
    if cutoff.utcoffset() is None:
        raise ValueError("structure_cutoff_requires_utc_clock")
    result = []
    for candle in candles:
        opened = candle.ts_open
        opened = opened.replace(tzinfo=UTC) if opened.tzinfo is None else opened.astimezone(UTC)
        end = candle_close_at(opened, timeframe)
        if end is not None and end <= cutoff:
            result.append(candle.model_copy(update={"ts_open": opened}))
    return result


def _format_lag(seconds: int) -> str:
    if seconds < 3600:
        minutes = max(1, round(seconds / 60))
        return f"{minutes} 分钟"
    if seconds < 48 * 3600:
        hours = round(seconds / 3600, 1)
        return f"{hours:g} 小时"
    days = round(seconds / 86400, 1)
    return f"{days:g} 天"


def _finite_float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _line_value_at(lines: list[dict], roles: set[str], target_index: int) -> float | None:
    for line in lines:
        if str(line.get("role") or "") not in roles:
            continue
        points = []
        for point in line.get("points") or []:
            index = _finite_float(point.get("index", point.get("pivot_index")))
            price = _finite_float(point.get("price", point.get("value")))
            if index is not None and price is not None:
                points.append((index, price))
        points.sort(key=lambda item: item[0])
        if len(points) < 2:
            continue
        left, right = points[0], points[-1]
        if right[0] == left[0]:
            return right[1]
        ratio = (target_index - left[0]) / (right[0] - left[0])
        return left[1] + (right[1] - left[1]) * ratio
    return None


def _primary_boundary_evidence(primary: dict | None, candles: list) -> dict:
    evidence = {
        "pattern_type": None,
        "pattern_label": None,
        "upper_boundary": None,
        "lower_boundary": None,
        "boundary_as_of": None,
        "boundary_valid": False,
        "boundary_expired": False,
        "status": None,
    }
    if not isinstance(primary, dict) or primary.get("renderable") is False or not candles:
        return evidence

    latest_index = len(candles) - 1
    display_range = primary.get("display_range") or {}
    projection_end = _finite_float(display_range.get("projection_end_index"))
    boundary_ts = getattr(candles[-1], "ts_open", None)
    evidence.update(
        {
            "pattern_type": primary.get("pattern_type"),
            "pattern_label": primary.get("display_name") or primary.get("pattern_type"),
            "boundary_as_of": (
                boundary_ts.isoformat() if hasattr(boundary_ts, "isoformat") else boundary_ts
            ),
            "status": primary.get("status"),
        }
    )
    if projection_end is not None and latest_index > projection_end:
        evidence["boundary_expired"] = True
        return evidence

    levels = primary.get("levels") or {}
    lines = primary.get("lines") or []
    upper = _line_value_at(lines, {"upper_boundary", "resistance"}, latest_index)
    lower = _line_value_at(lines, {"lower_boundary", "support"}, latest_index)
    if upper is None:
        upper = _finite_float(
            levels.get("resistance")
            or levels.get("upper_boundary")
            or levels.get("resistance_line")
        )
    if lower is None:
        lower = _finite_float(
            levels.get("support") or levels.get("lower_boundary") or levels.get("support_line")
        )
    if upper is None or lower is None or lower >= upper:
        return evidence
    evidence["upper_boundary"] = round(upper, 8)
    evidence["lower_boundary"] = round(lower, 8)
    evidence["boundary_valid"] = True
    return evidence


def _compute_text_decision(fusion, classic_bundle, candles: list) -> dict | None:
    try:
        last_candle = candles[-1] if candles else None
        latest_close = (
            float(last_candle.close) if last_candle and hasattr(last_candle, "close") else None
        )

        local_state = "no_actionable_pattern"
        local_level = None
        local_label = None
        boundary_evidence = _primary_boundary_evidence(None, candles)

        if classic_bundle and hasattr(classic_bundle, "score"):
            meta = classic_bundle.score.metadata or {}
            patterns = meta.get("classic_patterns") or {}
            primary = patterns.get("primary") if isinstance(patterns, dict) else None
            if primary and isinstance(primary, dict):
                boundary_evidence = _primary_boundary_evidence(primary, candles)
                upper = boundary_evidence["upper_boundary"]
                lower = boundary_evidence["lower_boundary"]
                status = str(boundary_evidence["status"] or "")
                if status == "invalidated":
                    local_state = "invalidated"
                    local_label = "形态已失效"
                elif status == "expired" or boundary_evidence["boundary_expired"]:
                    local_state = "expired"
                    local_label = "形态边界已过期"
                elif status == "breakout_confirmed":
                    local_state = "breakout"
                    local_level = upper
                    local_label = "已突破上沿"
                elif status == "breakdown_confirmed":
                    local_state = "breakdown"
                    local_level = lower
                    local_label = "已跌破下沿"
                elif latest_close is not None and boundary_evidence["boundary_valid"]:
                    if latest_close > upper:
                        local_state = "retest"
                        local_level = upper
                        local_label = "等待上破确认"
                    elif latest_close < lower:
                        local_state = "retest"
                        local_level = lower
                        local_label = "等待下破确认"
                    elif lower <= latest_close <= upper:
                        local_state = "inside"
                        local_label = "区间运行中"
        return resolve_structure_text(
            local_state=local_state,
            local_label=local_label,
            latest_close=latest_close,
            local_level=local_level,
            overall_bias=fusion.overall_bias,
            overall_score=round(fusion.overall_score, 2),
            overall_confidence=round(fusion.overall_confidence, 2),
            conflict_state=fusion.conflict_state,
            conflict_type=fusion.conflict_type,
            contribution_breakdown=fusion.contribution_breakdown or {},
            primary_drivers=fusion.primary_drivers or [],
            opposing_factors=fusion.opposing_factors or [],
            pattern_type=boundary_evidence["pattern_type"],
            pattern_label=boundary_evidence["pattern_label"],
            upper_boundary=boundary_evidence["upper_boundary"],
            lower_boundary=boundary_evidence["lower_boundary"],
            boundary_as_of=boundary_evidence["boundary_as_of"],
            boundary_valid=boundary_evidence["boundary_valid"],
        )
    except Exception:
        return None


async def read_published_structure_cache(
    repository: MarketRepository,
    instrument_id: str,
    timeframe: str,
    *,
    include_geometry: bool = True,
    candles_limit: int | None = None,
) -> PageSnapshotCache | None:
    """Read the exact ordered publications used by the structure page; no rebuild."""
    timeframe = normalize_timeframe_for_cache(timeframe)
    requested_limit = candles_limit or LOOKBACK_BY_TIMEFRAME.get(timeframe, 180)
    cache_keys = [
        structure_bundle_cache_key(
            instrument_id,
            timeframe,
            include_geometry,
            requested_limit,
        )
    ]
    default_limit = LOOKBACK_BY_TIMEFRAME.get(timeframe, 180)
    fallback_key = structure_bundle_cache_key(
        instrument_id,
        timeframe,
        include_geometry,
        default_limit,
    )
    if fallback_key not in cache_keys:
        cache_keys.append(fallback_key)
    for cache_key in cache_keys:
        cache = await repository.get_page_snapshot_cache(cache_key)
        payload = cache.payload_json if cache is not None else None
        snapshot = payload.get("snapshot") if isinstance(payload, dict) else None
        if not isinstance(snapshot, dict) or not snapshot:
            continue
        # Legacy snapshots can omit scope fields; an explicit mismatch is never
        # a valid publication for the requested instrument / timeframe.
        if snapshot.get("instrument_id") not in (None, instrument_id):
            continue
        published_timeframe = snapshot.get("timeframe")
        if (
            published_timeframe is not None
            and normalize_timeframe_for_cache(published_timeframe) != timeframe
        ):
            continue
        return cache
    return None


class StructureSnapshotService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository
        self.market_data = MarketDataBundleService(repository)

    async def get_snapshot(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool = True,
        include_diagnostics: bool = False,
    ) -> StructureTabSnapshotRead:
        # include_geometry / include_diagnostics kept for API compatibility.
        bundle = await self.get_bundle(instrument_id, timeframe)
        if bundle.snapshot is None:
            raise ValueError("structure snapshot missing")
        return bundle.snapshot

    async def get_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool = True,
        candles_limit: int | None = None,
    ) -> StructureTabBundleRead:
        normalized = normalize_timeframe_for_cache(timeframe)
        candles = await self._load_candles(instrument_id, normalized, candles_limit)
        cache = await self._get_cached_bundle(
            instrument_id,
            normalized,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        if cache is not None and not chart_calendar_matches(
            instrument_id, normalized, cache.payload_json.get("candles"), local=candles
        ):
            # Geometry indices refer to the original daily sequence only.
            cache = None
        if not candles:
            if cache is not None:
                return self._bundle_from_cache(cache, candles=[], timeframe=normalized)
            return StructureTabBundleRead(
                snapshot=None,
                candles=[],
                events=[],
                alerts=[],
                diagnostics=empty_diagnostics(),
                cache_state="missing",
                is_stale=False,
                status_message=bundle_status_message("missing"),
                **self._freshness_fields(normalized, []),
            )
        if cache is None:
            return StructureTabBundleRead(
                snapshot=None,
                candles=candles,
                events=[],
                alerts=[],
                diagnostics=empty_diagnostics(),
                cache_state="missing",
                is_stale=False,
                status_message=bundle_status_message("missing"),
                **self._freshness_fields(normalized, candles),
            )

        # Geometry indexes and judgements belong to the published candle window.
        # Never shift them onto a newer/differently sized local series while a
        # replacement snapshot is being built.
        bundle = self._bundle_from_cache(cache, candles=[], timeframe=normalized)
        latest_candle_ts = candles[-1].ts_open if candles else None
        generated_at = bundle.snapshot.generated_at if bundle.snapshot else None
        if generated_at is not None and generated_at.tzinfo is None:
            generated_at = generated_at.replace(tzinfo=UTC)
        source_data_stale = bool(
            latest_candle_ts and generated_at and latest_candle_ts > generated_at
        )
        rules_stale = bool(
            bundle.snapshot and bundle.snapshot.detector_version != _detector_version(normalized)
        )
        if source_data_stale or rules_stale:
            bundle.cache_state = "stale"
            bundle.is_stale = True
            bundle.status_message = (
                "结构计算规则已更新，后台正在重建；当前保留上次图表。"
                if rules_stale
                else bundle_status_message("stale")
            )
        elif bundle.cache_state == "stale":
            bundle.cache_state = "ready"
            bundle.is_stale = False
            bundle.status_message = "结构快照可用，后台会按 TTL 继续维护缓存。"
        return bundle

    async def refresh_response(
        self,
        instrument_id: str,
        timeframe: str,
    ) -> StructureRefreshResponse:
        snapshot = await self.refresh_snapshot(instrument_id, timeframe)
        return StructureRefreshResponse(
            instrument_id=instrument_id,
            timeframe=timeframe,
            snapshot_version=snapshot.snapshot_version,
            generated_at=snapshot.generated_at,
            refreshed=True,
            systems=[item.system for item in snapshot.systems],
        )

    async def refresh_snapshot(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool = True,
        include_diagnostics: bool = False,
    ) -> StructureTabSnapshotRead:
        # include_diagnostics kept for API compatibility.
        normalized = normalize_timeframe_for_cache(timeframe)
        candles = await self._load_candles(
            instrument_id,
            normalized,
            None,
            force_refresh=True,
        )
        if not candles:
            raise ValueError("structure snapshot missing")
        # PERF-P0b: 结构快照构建（摆动几何/结构识别）是纯 CPU 重活，
        # 必须让出事件循环，避免后台构建把全服务请求拖入秒级停摆。
        bundle = await self._build_for_publication(
            instrument_id,
            normalized,
            candles,
            include_geometry=include_geometry,
            candles_limit=None,
        )
        await self._persist_bundle(
            instrument_id,
            normalized,
            bundle,
            include_geometry=include_geometry,
            candles_limit=None,
        )
        return bundle.snapshot

    async def list_events(self, instrument_id: str, timeframe: str, *, limit: int = 80) -> list:
        try:
            bundle = await self.get_bundle(instrument_id, timeframe)
            events = bundle.events or []
            return events[:limit]
        except SQLAlchemyError:
            raise
        except Exception:
            return list()

    async def list_alerts(self, instrument_id: str, timeframe: str, *, limit: int = 80) -> list:
        try:
            bundle = await self.get_bundle(instrument_id, timeframe)
            alerts = bundle.alerts or []
            return alerts[:limit]
        except SQLAlchemyError:
            raise
        except Exception:
            return list()

    async def get_diagnostics(self, instrument_id: str, timeframe: str) -> StructureDiagnosticsRead:
        del instrument_id, timeframe
        return empty_diagnostics()

    async def persist_bundle_cache(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool = True,
        candles_limit: int | None = None,
        prepared_inputs: PreparedCandleRefresh | None = None,
    ) -> StructureTabBundleRead:
        normalized = normalize_timeframe_for_cache(timeframe)
        persisted = None
        if prepared_inputs is not None:
            fetch_limit = candles_limit or LOOKBACK_BY_TIMEFRAME.get(normalized, 180)
            if (
                prepared_inputs.instrument_id != normalize_instrument_id(instrument_id)
                or prepared_inputs.timeframe != normalize_timeframe_for_provider(timeframe)
                or prepared_inputs.limit != bucket_limit(fetch_limit + 1)
            ):
                raise CandleRefreshUnavailable("prepared_input_scope_mismatch")
            # A forming bar cannot turn older local candles into a freshly
            # published structure snapshot. Require a current closed bar in
            # the newly acquired response itself.
            now = datetime.now(UTC)
            closed_inputs = []
            for row in prepared_inputs.candles:
                opened = (
                    row.ts_open.replace(tzinfo=UTC)
                    if row.ts_open.tzinfo is None
                    else row.ts_open.astimezone(UTC)
                )
                closed_at = candle_close_at(opened, normalized)
                if closed_at is not None and closed_at <= now:
                    closed_inputs.append(row)
            if not closed_inputs:
                raise CandleRefreshUnavailable("closed_candles_unavailable")
            latest = max(
                closed_inputs,
                key=lambda row: (
                    row.ts_open.replace(tzinfo=UTC)
                    if row.ts_open.tzinfo is None
                    else row.ts_open.astimezone(UTC)
                ),
            )
            if self._freshness_fields(normalized, [latest])["freshness_state"] != "fresh":
                raise CandleRefreshUnavailable("closed_candles_stale")
            persisted = tuple(await apply_candle_refresh(self.repository, prepared_inputs))
        load_options = {"force_refresh": True}
        if persisted is not None:
            load_options["prepared_candles"] = persisted
        candles = await self._load_candles(
            instrument_id,
            normalized,
            candles_limit,
            **load_options,
        )
        if not candles:
            if prepared_inputs is not None:
                raise CandleRefreshUnavailable("closed_candles_unavailable")
            return await self.get_bundle(
                instrument_id,
                normalized,
                include_geometry=include_geometry,
                candles_limit=candles_limit,
            )
        bundle = await self._build_for_publication(
            instrument_id,
            normalized,
            candles,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        await self._persist_bundle(
            instrument_id,
            normalized,
            bundle,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        return bundle

    async def persist_bundle_from_published(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool = True,
        candles_limit: int | None = None,
    ) -> StructureTabBundleRead | None:
        """Rebuild one parent chart from its own fresh publication, without provider I/O.

        After adjacent-timeframe history arrives, only the parent band refinement
        changes. The published anchors, outer band and confirmation clocks must
        stay on the same candle window, so reuse that window; otherwise return
        None and let the worker keep the normal provider acquisition path.
        """
        normalized = normalize_timeframe_for_cache(timeframe)
        normalized_id = normalize_instrument_id(instrument_id)
        cache = await self._get_cached_bundle(
            instrument_id,
            normalized,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        if cache is None:
            return None
        try:
            prior = self._bundle_from_cache(cache, candles=[], timeframe=normalized)
        except (TypeError, ValueError):
            return None
        if (
            prior.snapshot is None
            or not prior.candles
            or prior.cache_state != "fresh"
            or prior.is_stale
            or prior.freshness_state != "fresh"
            or prior.snapshot.detector_version != _detector_version(normalized)
            or normalize_instrument_id(prior.snapshot.instrument_id) != normalized_id
            or normalize_timeframe_for_cache(prior.snapshot.timeframe) != normalized
        ):
            return None
        candles = [
            candle.model_copy(update={"ts_open": utc(candle.ts_open)}) for candle in prior.candles
        ]
        if len(_closed_candles(candles, normalized)) != len(candles):
            return None
        if (
            any(
                normalize_instrument_id(candle.instrument_id) != normalized_id
                or normalize_timeframe_for_cache(candle.timeframe) != normalized
                for candle in candles
            )
            or len({candle.source for candle in candles}) != 1
            or not chart_calendar_matches(instrument_id, normalized, candles)
        ):
            return None
        bundle = await self._build_for_publication(
            instrument_id,
            normalized,
            candles,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        if bundle.snapshot is None or bundle.snapshot.detector_version != _detector_version(
            normalized
        ):
            return None
        await self._persist_bundle(
            instrument_id,
            normalized,
            bundle,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )
        return bundle

    async def _build_for_publication(
        self, instrument_id, timeframe, candles, *, include_geometry, candles_limit
    ):
        prior = await self._get_cached_bundle(
            instrument_id, timeframe, include_geometry=include_geometry, candles_limit=candles_limit
        )
        retirement = None
        if prior:
            previous = self._bundle_from_cache(prior, candles=[], timeframe=timeframe)
            retirement = previous.retired_pattern
            # A new candle can complete the previously published primary even
            # if a different shape now wins the full-window ranking.
            if previous.snapshot and previous.candles and previous.snapshot.classic_patterns:
                tail = [c for c in candles if c.ts_open > previous.candles[-1].ts_open]
                if tail:
                    progress = target_progress(
                        previous.snapshot, previous.candles + tail, as_of=datetime.now(UTC)
                    )
                    retirement = retired_pattern(previous.snapshot, progress) or retirement
        bundle = await asyncio.to_thread(
            self._build_bundle_from_candles,
            instrument_id,
            timeframe,
            candles,
            include_geometry=include_geometry,
            cache_state="fresh",
            retirement=retirement,
        )
        patterns = bundle.snapshot.classic_patterns if bundle.snapshot else None
        observations = (patterns or {}).get("reversal_observations")
        lower = NECKLINE_LOWER.get(timeframe)
        if lower and observations and callable(getattr(self.repository, "list_candles", None)):
            for item in observations:
                await self._refine_from_archive(item, lower)
        return bundle

    async def _refine_from_archive(self, item, lower):
        # Read only verified local closes. Neither page reads nor publication
        # may start a secondary fetch or use an unfinished lower bar.
        left, _, right = item["anchors"]
        # The original band excludes both anchor bars. Their internal order
        # relative to the two extremes is not known at parent resolution.
        start = candle_close_at(datetime.fromisoformat(left["time"]), item["timeframe"])
        end = datetime.fromisoformat(right["time"])
        cutoff = datetime.fromisoformat(item["latest_closed_at"])
        instrument = item["instrument_id"]
        filtered = getattr(self.repository, "list_candles_filtered", None)
        # At most 120 parent bars x 7 children plus the inclusive end.
        if callable(filtered):
            archived = await filtered(
                instrument,
                lower,
                limit=841,
                from_ts=start,
                to_ts=end,
                source=item["source"],
                verified_only=True,
            )
        else:
            archived = await self.repository.list_candles(
                instrument, lower, limit=841, verified_only=True
            )
        try:
            rows = _closed_candles(
                [CandleRead.model_validate(row) for row in archived or ()],
                lower,
                as_of=cutoff,
            )
        except ValueError:
            # A malformed optional archive cannot invalidate the parent chart.
            return
        band = item["neckline_band"]
        item["refinement"] = {
            "timeframe": lower,
            **refine_neckline_band(
                rows,
                instrument_id=instrument,
                source=item["source"],
                timeframe=lower,
                pattern_type=item["pattern_type"],
                left_at=start,
                right_at=end,
                as_of=cutoff,
                outer_low=band["low"],
                outer_high=band["high"],
            ),
        }

    async def _get_cached_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        include_geometry: bool,
        candles_limit: int | None,
    ):
        return await read_published_structure_cache(
            self.repository,
            instrument_id,
            timeframe,
            include_geometry=include_geometry,
            candles_limit=candles_limit,
        )

    def _bundle_from_cache(
        self,
        cache,
        *,
        candles: list[CandleRead],
        timeframe: str,
    ) -> StructureTabBundleRead:
        payload = dict(cache.payload_json or {})
        if candles:
            payload["candles"] = candles
        bundle = StructureTabBundleRead.model_validate(payload)
        # Old publications already contain the frozen levels and their paired bars.
        # Derive the same reading without rewriting the snapshot or running detectors.
        published_at = getattr(cache, "snapshot_at", None)
        if published_at is not None and (
            bundle.target_progress is None
            or not bundle.target_progress.confirmed_levels
            or bundle.target_progress.confirmation_closed_at is None
        ):
            cutoff = published_at if published_at.tzinfo else published_at.replace(tzinfo=UTC)
            bundle.target_progress = target_progress(bundle.snapshot, bundle.candles, as_of=cutoff)
        retire_cached_primary(bundle)
        state = cache_status(cache)
        bundle.cache_state = state
        bundle.is_stale = state == "stale"
        bundle.status_message = bundle_status_message(state)
        if bundle.snapshot and bundle.snapshot.detector_version != _detector_version(timeframe):
            bundle.cache_state = "stale"
            bundle.is_stale = True
            bundle.status_message = "结构计算规则已更新，后台正在重建；当前保留上次图表。"
        self._apply_freshness(bundle, timeframe, candles or bundle.candles)
        return bundle

    def _build_bundle_from_candles(
        self,
        instrument_id: str,
        timeframe: str,
        candles: list[CandleRead],
        *,
        cache_state: str,
        include_geometry: bool,
        retirement: StructureRetiredPatternRead | None = None,
    ) -> StructureTabBundleRead:
        # No current/forming candle may establish a closed-bar observation.
        candles = _closed_candles(candles, timeframe)
        if not candles:
            return StructureTabBundleRead(
                snapshot=None,
                candles=[],
                events=[],
                alerts=[],
                diagnostics=empty_diagnostics(),
                cache_state="missing",
                is_stale=False,
                status_message=bundle_status_message("missing"),
                **self._freshness_fields(timeframe, []),
            )
        # include_geometry kept for API compatibility; geometry is always included.
        as_of = datetime.now(UTC)
        while True:
            snapshot, events, alerts = self._build_snapshot(
                instrument_id,
                timeframe,
                candles,
                classic_since=retirement.ended_at if retirement else None,
            )
            progress = target_progress(snapshot, candles, as_of=as_of)
            completed = retired_pattern(snapshot, progress)
            if completed is None:
                break
            # Each completion advances the first eligible bar to the close of
            # the retired pattern; every subsequent formation has new anchors.
            retirement = completed
        # A completed channel retires only its own region. A reversal may
        # already be testing its second extreme across that retirement clock.
        active, recent = reversal_scenarios(instrument_id, timeframe, candles)
        # Empty arrays distinguish a screened window from a legacy publication.
        snapshot.classic_patterns = {
            **(snapshot.classic_patterns or {"primary": None, "candidates": []}),
            "reversals": active,
            "recent_reversals": recent,
            "reversal_observations": reversal_observations(instrument_id, timeframe, candles),
        }
        return StructureTabBundleRead(
            snapshot=snapshot,
            target_progress=progress,
            retired_pattern=retirement,
            candles=candles,
            events=events,
            alerts=alerts,
            diagnostics=snapshot.diagnostics,
            cache_state=cache_state,
            is_stale=cache_state == "stale",
            status_message=bundle_status_message(cache_state),
            **self._freshness_fields(timeframe, candles),
        )

    async def _persist_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        bundle: StructureTabBundleRead,
        *,
        include_geometry: bool,
        candles_limit: int | None,
    ) -> None:
        # Publication freshness and the market observation clock are different.
        # A daily/weekly candle must not make a newly completed job expire at once.
        snapshot_at = datetime.now(UTC)
        data_ts = bundle.candles[-1].ts_open if bundle.candles else snapshot_at
        requested_limit = candles_limit or LOOKBACK_BY_TIMEFRAME.get(timeframe, 180)
        cache_keys = {
            structure_bundle_cache_key(
                instrument_id,
                timeframe,
                include_geometry,
                requested_limit,
            ),
            structure_bundle_cache_key(
                instrument_id,
                timeframe,
                include_geometry,
                LOOKBACK_BY_TIMEFRAME.get(timeframe, 180),
            ),
        }
        payload = bundle.model_dump(mode="json")
        for cache_key in cache_keys:
            await self.repository.upsert_page_snapshot_cache(
                cache_key=cache_key,
                page_type="structure",
                payload_json=payload,
                status="ready",
                cache_state="fresh",
                instrument_id=instrument_id,
                timeframe=timeframe,
                snapshot_at=snapshot_at,
                data_ts=data_ts,
                expires_at=expires_at_for_page("structure", snapshot_at, timeframe=timeframe),
                source_updated_at=data_ts,
                source_version=CACHE_SOURCE_VERSION,
                meta_json={"include_geometry": include_geometry},
            )

    async def _load_candles(
        self,
        instrument_id: str,
        timeframe: str,
        limit: int | None,
        *,
        force_refresh: bool = False,
        prepared_candles: tuple | None = None,
    ) -> list[CandleRead]:
        fetch_limit = limit or LOOKBACK_BY_TIMEFRAME.get(timeframe, 180)
        if not force_refresh:
            # HTTP reads must not fetch providers, publish dataset caches or
            # acquire the writer gate. Even an incomplete local series is
            # useful display evidence while a tracked task prepares structure.
            # 2026-11-21（Codex 复核 T03/T02）：只读**可核验的已收盘事实**。
            # 盘中入库的半根（旧库 BTC 11/19 = 62638.7）不能被结构图当成收盘，
            # 否则「最新收盘」会显示一个从未成立过的价位。
            rows = await self.repository.list_candles(
                instrument_id, timeframe, fetch_limit + 1, verified_only=True
            )
            return _closed_candles(
                [
                    CandleRead.model_validate(row).model_copy(
                        update={
                            "ts_open": row.ts_open.replace(tzinfo=UTC)
                            if row.ts_open.tzinfo is None
                            else row.ts_open.astimezone(UTC)
                        }
                    )
                    for row in rows
                ],
                timeframe,
            )[-fetch_limit:]
        try:
            source_options = {
                "allow_stale": not force_refresh,
                "refresh": force_refresh and prepared_candles is None,
            }
            if prepared_candles is not None:
                source_options["prepared_candles"] = prepared_candles
            bundle = await self.market_data.get_bundle(
                instrument_id=instrument_id,
                timeframe=timeframe,
                limit=fetch_limit + 1,
                **source_options,
            )
            data = getattr(bundle, "data", None)
            payload = data if isinstance(data, dict) else bundle
            if has_okx_daily_calendars(instrument_id, timeframe) and payload.get("refresh_error"):
                # A failed acquisition must not republish a previous chart as fresh.
                return []
            raw_candles = payload.get("candles", [])
        except SQLAlchemyError:
            raise
        except Exception:
            if prepared_candles is not None:
                raise
            raw_candles = await self.repository.list_candles(
                instrument_id,
                timeframe,
                limit=fetch_limit + 1,
                verified_only=True,
            )
        candles: list[CandleRead] = []
        for item in raw_candles or []:
            candle = item if isinstance(item, CandleRead) else CandleRead.model_validate(item)
            candles.append(
                candle.model_copy(
                    update={
                        "ts_open": candle.ts_open.replace(tzinfo=UTC)
                        if candle.ts_open.tzinfo is None
                        else candle.ts_open.astimezone(UTC)
                    }
                )
            )
        return _closed_candles(candles, timeframe)[-fetch_limit:]

    def _apply_freshness(
        self,
        bundle: StructureTabBundleRead,
        timeframe: str,
        candles: list[CandleRead],
    ) -> None:
        fields = self._freshness_fields(timeframe, candles)
        bundle.last_candle_ts = fields["last_candle_ts"]
        bundle.freshness_lag_seconds = fields["freshness_lag_seconds"]
        bundle.freshness_state = fields["freshness_state"]
        bundle.freshness_message = fields["freshness_message"]

    @staticmethod
    def _freshness_fields(timeframe: str, candles: list[CandleRead]) -> dict:
        if not candles:
            return {
                "last_candle_ts": None,
                "freshness_lag_seconds": None,
                "freshness_state": "missing",
                "freshness_message": "暂无可用 K 线，后台会继续尝试补齐。",
            }

        last_ts = candles[-1].ts_open
        if last_ts.tzinfo is None:
            last_ts = last_ts.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        closed_at = candle_close_at(last_ts, timeframe)
        lag_seconds = max(0, int((now - (closed_at or last_ts)).total_seconds()))
        bar_state = bar_close_freshness(timeframe, closed_at, now=now, source=candles[-1].source)
        if bar_state.freshness_state == "fresh":
            return {
                "last_candle_ts": last_ts,
                "freshness_lag_seconds": lag_seconds,
                "freshness_state": "fresh",
                "freshness_message": "已基于最新收盘 K 线更新。",
            }
        if bar_state.freshness_state == "due":
            expected = (
                bar_state.expected_closed_bar_ts.isoformat()
                if bar_state.expected_closed_bar_ts
                else "最新"
            )
            return {
                "last_candle_ts": last_ts,
                "freshness_lag_seconds": lag_seconds,
                "freshness_state": "due",
                "freshness_message": f"检测到新收盘 K 线（{expected}），后台正在重建结构快照。",
            }
        threshold = FRESHNESS_LIMIT_SECONDS.get(timeframe, 30 * 60 * 60)
        if lag_seconds <= threshold:
            state = "fresh"
            message = "K 线数据时效正常。"
        elif lag_seconds <= threshold * 3:
            state = "lagging"
            message = f"K 线略有滞后，最新 K 线距离当前约 {_format_lag(lag_seconds)}。"
        else:
            state = "stale"
            message = f"K 线明显滞后，最新 K 线距离当前约 {_format_lag(lag_seconds)}。"
        return {
            "last_candle_ts": last_ts,
            "freshness_lag_seconds": lag_seconds,
            "freshness_state": state,
            "freshness_message": message,
        }

    def _build_snapshot(
        self,
        instrument_id: str,
        timeframe: str,
        candles: list[CandleRead],
        *,
        classic_since: datetime | None = None,
    ) -> StructureTabSnapshotRead:
        generated_at = candles[-1].ts_open if candles else datetime.now(timezone.utc)
        # Rebuilding within the same candle still publishes a new snapshot.
        snapshot_version = f"{timeframe}-{int(generated_at.timestamp())}-{uuid4().hex}"

        config = ScoringConfig()
        if len(candles) >= 40:
            try:
                pivots = detect_pivots_adaptive(candles, timeframe=timeframe)
            except Exception:
                pivots = detect_pivots(candles)
        else:
            pivots = []

        swing_bundle = SwingScorer(config).detect(instrument_id, timeframe, candles, pivots=pivots)
        classic_pivots = pivots
        if classic_since is not None:
            start = next(
                (i for i, bar in enumerate(candles) if bar.ts_open >= classic_since), len(candles)
            )
            # Find pivots in the new formation only; translate indices back to
            # the full chart so swing/profile and classic share one price axis.
            fresh = detect_pivots_adaptive(candles[start:], timeframe=timeframe)
            classic_pivots = [replace(pivot, index=start + pivot.index) for pivot in fresh]
        classic_bundle = ClassicScorer().detect(
            instrument_id, timeframe, candles, classic_pivots, contraction_pivots=pivots
        )
        profile_bundle = ProfileScorer().detect(instrument_id, timeframe, candles)

        score_bundles = {
            "swing": swing_bundle.score,
            "classic": classic_bundle.score,
            "profile": profile_bundle.score,
        }
        fusion = StructureFusionEngine(config).fuse(timeframe, score_bundles)
        range_classification = classify_swing_range(
            regime=fusion.regime,
            pivots=pivots,
            candles=candles,
            structure_score=fusion.overall_score,
        )

        overall = StructureOverallJudgementRead(
            overall_bias=fusion.overall_bias,
            score=round(fusion.overall_score, 2),
            confidence=round(fusion.overall_confidence, 2),
            overall_score=round(fusion.overall_score, 2),
            overall_confidence=round(fusion.overall_confidence, 2),
            regime=fusion.regime or "trend",
            **range_classification.as_dict(),
            weight_template=fusion.weight_template or "stable",
            weights=fusion.weights or {"swing": 0.4, "classic": 0.2, "profile": 0.4},
            conflict_state=fusion.conflict_state,
            conflict_type=fusion.conflict_type,
            dominant_side=fusion.dominant_side,
            opposing_side=fusion.opposing_side,
            meaning=fusion.meaning or "结构快照基于多系统融合分析生成。",
            risk=fusion.risk,
            mode=fusion.suggested_mode or "observe",
            need_confirmation=fusion.need_confirmation,
            invalidation=fusion.invalidation,
            suggested_mode=fusion.suggested_mode or "观察优先",
            suggested_action=fusion.suggested_action or "等待确认",
            contribution_breakdown=fusion.contribution_breakdown
            or {
                "swing": 0.0,
                "classic": 0.0,
                "profile": 0.0,
            },
            primary_drivers=fusion.primary_drivers or [],
            opposing_factors=fusion.opposing_factors or [],
            text_decision=_compute_text_decision(fusion, classic_bundle, candles),
            last_updated_at=generated_at,
            detection_latency_ms=0,
            timeframe=timeframe,
        )

        systems = []
        for sys_key in ("swing", "classic", "profile"):
            bundle = score_bundles[sys_key]
            systems.append(
                StructureSystemJudgementRead(
                    system=sys_key,
                    bias=bundle.direction,
                    score=round(bundle.direction_score, 2),
                    confidence=round(bundle.confidence, 2),
                    direction=bundle.direction,
                    direction_score=round(bundle.direction_score, 2),
                    quality=round(bundle.quality, 2),
                    freshness=round(bundle.freshness, 2),
                    effective_score=round(bundle.effective_score, 2),
                    evidence_count=bundle.evidence_count,
                    weight=fusion.weights.get(sys_key, 0.33),
                    weighted_contribution=round(
                        bundle.effective_score * fusion.weights.get(sys_key, 0.33), 2
                    ),
                    top_reasons=bundle.top_reasons or [],
                    conflict_flags=bundle.conflict_flags or [],
                    metadata=bundle.metadata or {},
                    status=bundle.metadata.get("status", "confirmed")
                    if bundle.metadata.get("availability", "ready") == "ready"
                    else "unavailable",
                    drivers_json=bundle.top_reasons or [],
                    opposing_factors_json=bundle.conflict_flags or [],
                    active_structures_json=[
                        f"{item.structure_type}:{item.display_name}({item.directional_bias})"
                        for item in swing_bundle.active_items
                        if item.system == sys_key
                    ]
                    + [
                        f"{item.structure_type}:{item.display_name}({item.directional_bias})"
                        for item in classic_bundle.active_items
                        if item.system == sys_key
                    ]
                    + [
                        f"{item.structure_type}:{item.display_name}({item.directional_bias})"
                        for item in profile_bundle.active_items
                        if item.system == sys_key
                    ],
                    generated_at=generated_at,
                )
            )

        geometry = swing_bundle.geometry + classic_bundle.geometry + profile_bundle.geometry
        active_items = (
            swing_bundle.active_items + classic_bundle.active_items + profile_bundle.active_items
        )
        events = swing_bundle.events + classic_bundle.events + profile_bundle.events
        alerts = swing_bundle.alerts + classic_bundle.alerts + profile_bundle.alerts

        active_items_read = [
            StructureActiveItemRead.model_validate(item, from_attributes=True)
            for item in active_items
        ]
        geometry_read = [
            StructureGeometryRead.model_validate(item, from_attributes=True) for item in geometry
        ]
        events_read = [
            StructureEventRead.model_validate(item, from_attributes=True) for item in events
        ]
        alerts_read = [
            StructureAlertRead.model_validate(item, from_attributes=True) for item in alerts
        ]
        if not events_read and active_items_read:
            events_read = self._derive_events_from_active_items(
                active_items_read,
                snapshot_version=snapshot_version,
                generated_at=generated_at,
            )
        if not alerts_read and active_items_read:
            alerts_read = self._derive_alerts_from_active_items(
                active_items_read,
                snapshot_version=snapshot_version,
                generated_at=generated_at,
            )

        diagnostics = StructureDiagnosticsRead(
            detector_version=_detector_version(timeframe),
            compute_mode="snapshot",
            candles_loaded=len(candles),
            profile_precision="ohlcv_approx",
            geometry_count=len(geometry),
            event_count=len(events_read),
            alert_count=len(alerts_read),
            latest_event_name=events_read[-1].event_name if events_read else None,
            generated_at=generated_at,
            notes=["结构页使用多系统融合检测引擎。"],
        )

        classic_patterns_payload = None
        if (
            classic_bundle
            and hasattr(classic_bundle, "score")
            and hasattr(classic_bundle.score, "metadata")
        ):
            meta = classic_bundle.score.metadata or {}
            if meta.get("classic_patterns"):
                classic_patterns_payload = meta["classic_patterns"]
            elif meta.get("candidate_types"):
                primary_geo = [
                    g
                    for g in classic_bundle.geometry
                    if g.meta_json and g.meta_json.get("role") == "pattern_region"
                ]
                classic_patterns_payload = {
                    "primary": {
                        "types": meta.get("candidate_types", [])[:1],
                        "geometry": primary_geo[:1],
                    }
                    if primary_geo
                    else None,
                    "candidates": [
                        {"types": meta.get("candidate_types", [])[1:], "geometry": primary_geo[1:]}
                        if len(primary_geo) > 1
                        else None
                    ],
                }

        return (
            StructureTabSnapshotRead(
                instrument_id=instrument_id,
                timeframe=timeframe,
                snapshot_version=snapshot_version,
                detector_version=_detector_version(timeframe),
                generated_at=generated_at,
                overall=overall,
                systems=systems,
                active_items=active_items_read,
                geometry=geometry_read,
                diagnostics=diagnostics,
                classic_patterns=classic_patterns_payload,
            ),
            events_read,
            alerts_read,
        )

    @staticmethod
    def _derive_events_from_active_items(
        active_items: list[StructureActiveItemRead],
        *,
        snapshot_version: str,
        generated_at: datetime,
    ) -> list[StructureEventRead]:
        items: list[StructureEventRead] = []
        for item in active_items[:8]:
            event_id = f"derived-{snapshot_version}-{item.structure_id}"
            items.append(
                StructureEventRead(
                    event_id=event_id,
                    system=item.system,
                    event_name=f"market.structure.{item.structure_type}",
                    structure_id=item.structure_id,
                    bias=item.directional_bias,
                    status=item.lifecycle_status,
                    confidence=float(item.confidence),
                    anchor_bar_ts=item.event_ts,
                    confirmation_bar_ts=item.confirmation_ts,
                    event_ts=item.event_ts or generated_at,
                    detection_ts=generated_at,
                    payload_json={
                        "derived": True,
                        "display_name": item.display_name,
                        "summary": item.summary,
                    },
                )
            )
        return items

    @staticmethod
    def _derive_alerts_from_active_items(
        active_items: list[StructureActiveItemRead],
        *,
        snapshot_version: str,
        generated_at: datetime,
    ) -> list[StructureAlertRead]:
        items: list[StructureAlertRead] = []
        for item in active_items[:4]:
            severity = "medium" if item.lifecycle_status == "confirmed" else "low"
            items.append(
                StructureAlertRead(
                    alert_id=f"derived-alert-{snapshot_version}-{item.structure_id}",
                    rule_key="structure.active_item",
                    alert_name="结构候选",
                    severity=severity,
                    status="open",
                    title=f"{item.display_name} · {item.directional_bias}",
                    message=item.summary or "结构模块识别到新的候选形态，请结合成交量与突破确认。",
                    triggered_at=item.event_ts or generated_at,
                    resolved_at=None,
                    event_payload_json={
                        "derived": True,
                        "structure_id": item.structure_id,
                        "structure_type": item.structure_type,
                    },
                )
            )
        return items
