from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.schemas.btc_derivatives import BtcDerivativesDashboardResponse
from app.schemas.btc_derivatives_sources import (
    LiveSnapshotEnvelope,
    SourceProbeResponse,
)
from app.schemas.refresh import RefreshReceipt
from app.services.btc_derivatives.cached_basis_projection import (
    LEGACY_BASIS_REASON,
    project_cached_basis,
)
from app.services.btc_derivatives.cached_clock_projection import (
    LEGACY_CLOCK_REASON,
    project_cached_clock,
)
from app.services.btc_derivatives.cached_cost_state import project_cached_cost_state
from app.services.btc_derivatives.cached_funding_projection import project_cached_funding
from app.services.btc_derivatives.cached_iv_projection import project_cached_iv
from app.services.btc_derivatives.cached_max_pain import project_cached_max_pain
from app.services.btc_derivatives.cached_oi_projection import (
    LEGACY_OI_REASON,
    project_cached_oi,
)
from app.services.btc_derivatives.cached_option_aggregates import project_cached_option_aggregates
from app.services.btc_derivatives.cached_option_currency import project_cached_option_currency
from app.services.btc_derivatives.cached_option_price import project_cached_option_price
from app.services.btc_derivatives.cached_option_quantity import project_cached_option_quantity
from app.services.btc_derivatives.cached_protection_projection import project_cached_protection
from app.services.btc_derivatives.cached_quote_projection import (
    LEGACY_QUOTE_REASON,
    project_cached_quote,
)
from app.services.btc_derivatives.cached_skew_projection import project_cached_skew
from app.services.btc_derivatives.chart_builder import (
    build_consolidated_dashboard_charts,
)
from app.services.btc_derivatives.context_inputs import basis_input_state, context_input_packet
from app.services.btc_derivatives.funding_contract import funding_signal
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.futures_read_model import (
    current_futures,
    current_futures_rows,
    futures_read_rows,
    futures_snapshots,
)
from app.services.btc_derivatives.history_read_model import project_cached_history
from app.services.btc_derivatives.option_iv import LEGACY_IV_REASON, iv_coverage
from app.services.btc_derivatives.option_price_contract import (
    LEGACY_OPTION_PRICE_REASON,
    price_coverage,
)
from app.services.btc_derivatives.option_quantity import LEGACY_QUANTITY_REASON, quantity_coverage
from app.services.btc_derivatives.overview import build_derivatives_overview
from app.services.btc_derivatives.price_oi_pairing import select_price_oi_window
from app.services.btc_derivatives.protection_contract import comparable_maturity, missing_protection
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import chart_clock, clock, option_clock
from app.services.btc_derivatives.sources.bybit_catalog import (
    CURRENCY_REFRESH_REASON,
    currency_coverage,
)
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.perpetual_retention import expire_retained_fields
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    btc_derivatives_dashboard_cache_key,
    cache_status,
    expires_at_for_page,
)
from app.services.refresh_jobs import refresh_job_service

logger = logging.getLogger(__name__)


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _merge_key_level_history(
    archived: list[dict[str, Any]],
    cached: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge durable and transient history without joining different rolls.

    ``series_key`` contains the expiry mode, maturity bucket, and source
    expiry. Keeping it in the identity prevents a contract roll from
    overwriting an older observation that happened at the same timestamp.
    """
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in [*archived, *cached]:
        if not isinstance(item, dict):
            continue
        timestamp = str(item.get("timestamp") or item.get("archive_captured_at") or "")
        series_key = str(
            item.get("series_key")
            or ":".join(
                str(item.get(key) or "")
                for key in ("expiry_mode", "maturity_bucket", "source_expiry")
            )
        )
        source_expiry = str(item.get("source_expiry") or item.get("expiry") or "")
        if not timestamp:
            continue
        merged[(timestamp, series_key, source_expiry)] = dict(item)
    return sorted(
        merged.values(),
        key=lambda item: str(item.get("timestamp") or item.get("archive_captured_at") or ""),
    )


def _empty_dashboard(
    envelope: LiveSnapshotEnvelope,
    *,
    expiry_mode: str,
    maturity_bucket: str,
    window: str | None,
    strike_range_pct: str,
) -> BtcDerivativesDashboardResponse:
    futures = futures_snapshots(envelope.perps)
    as_of = (envelope.data_timestamp or datetime.now(timezone.utc)).date()
    futures_rows, basis_points = futures_read_rows(futures, as_of=as_of)
    spot_values = [
        item.index_price or item.mark_price
        for item in current_futures(futures)
        if (item.index_price is not None or item.mark_price is not None)
        and item.quote_currency in {None, "USD"}
        and item.exchange != "binance_futures"
    ]
    spot_price = sorted(spot_values)[len(spot_values) // 2] if spot_values else None
    consolidated = build_consolidated_dashboard_charts(
        price_history=envelope.price_history,
        futures_rows=current_futures_rows(futures_rows),
        basis_points=basis_points,
        atm_iv_points=[],
        strike_rows=[],
        history=[],
        spot_price=spot_price,
        call_wall=None,
        put_wall=None,
        max_pain=None,
    )
    charts = consolidated["charts"]
    reason = (
        "真实期权主链当前不可用；期货与永续数据仍按可用公开源展示"
        if envelope.perps
        else "暂无可展示的衍生品快照；请查看数据源状态与刷新任务。"
    )
    futures_chart_ids = {
        "leverage_pressure_timeline",
        "exchange_crowding_snapshot",
        "term_structure",
    }
    for chart_id, chart in charts.items():
        if chart["status"] != "ok":
            chart["empty_reason"] = reason
        if chart_id == "leverage_pressure_timeline":
            chart["metadata"].update(quality=envelope.snapshot_state)
            continue
        providers = sorted(
            {
                item.provider
                for item in (envelope.perps if chart_id in futures_chart_ids else envelope.options)
            }
        )
        chart["metadata"] = {
            **chart.get("metadata", {}),
            "providers": providers,
            "primary_provider": providers[0] if providers else None,
            "updated_at": (
                at.isoformat()
                if (
                    at := chart_clock(
                        chart_id,
                        chart,
                        options=envelope.options,
                        perps=current_futures_rows(futures_rows),
                        history=envelope.key_level_history,
                        as_of=envelope.data_timestamp,
                    )
                )
                else None
            ),
            "quality": envelope.snapshot_state,
            "missing_reason": reason if chart["status"] != "ok" else None,
        }
    snapshot_state = (
        envelope.snapshot_state if (envelope.options or envelope.perps) else "data_insufficient"
    )
    metrics = futures_metrics(futures, price_change_pct=None)
    return BtcDerivativesDashboardResponse.model_validate(
        {
            "generated_at": _iso_now(),
            "snapshot_state": snapshot_state,
            "data_timestamp": (
                envelope.data_timestamp.isoformat() if envelope.data_timestamp else None
            ),
            "data_clock_version": envelope.data_clock_version,
            "source_status": [item.model_dump(mode="json") for item in envelope.source_status],
            "cards": [],
            "futures": {
                "rows": futures_rows,
                "price_oi": select_price_oi_window(
                    envelope.price_oi_windows, as_of=envelope.data_timestamp
                ),
                "metrics": metrics,
                "charts": {
                    key: charts[key]
                    for key in (
                        "leverage_pressure_timeline",
                        "exchange_crowding_snapshot",
                        "term_structure",
                    )
                },
            },
            "options": {
                "selected_expiry": None,
                "expiries": [],
                "chain": [],
                "metrics": {},
                "walls": {},
                "max_pain": {},
                "key_level_cards": [],
                "charts": {
                    key: charts[key]
                    for key in (
                        "strike_surface",
                        "key_levels_history",
                        "options_risk_premium_history",
                    )
                },
            },
            "chart_layout": consolidated["chart_layout"],
            "selection": {
                "expiry_mode": expiry_mode,
                "maturity_bucket": maturity_bucket,
                "selected_expiry": None,
                "window": window,
                "strike_range_pct": strike_range_pct,
            },
            "maturity_selection": {
                "maturity_bucket": maturity_bucket,
                "status": "data_insufficient",
            },
            "joint_analysis": {
                "context_inputs": context_input_packet(
                    price_oi_state=metrics["price_oi_regime"]["state"],
                    funding_state=funding_signal(metrics),
                    iv_state="data_insufficient",
                    skew_state="data_insufficient",
                    basis_state=basis_input_state(
                        [
                            row.annualized_basis_pct
                            for row in current_futures(futures)
                            if row.annualized_basis_pct is not None
                        ]
                    ),
                    hedge_cost_state="data_insufficient",
                    data_quality_status=snapshot_state,
                ),
                "overview": build_derivatives_overview({}, snapshot_state="data_insufficient"),
                "display_items": [],
                "inference_blocks": [
                    {
                        "category": category,
                        "title": title,
                        "tone": "neutral",
                        "explanation": "真实数据暂不可用，无法形成推定。",
                    }
                    for category, title in (
                        ("futures", "期货与永续"),
                        ("options", "期权"),
                        ("key_levels", "关键价位"),
                        ("hedge_cost", "保护成本"),
                    )
                ],
                "direct_command": "none_data_insufficient",
            },
            "hedge_context": {
                "spot_price": spot_price,
                "iv_state": "data_insufficient",
                "liquidity_state": "data_insufficient",
                "note": "真实数据不足，暂不生成保护方案。",
            },
            "data_quality": {
                "primary_option_provider": envelope.primary_option_provider,
                "option_currency": currency_coverage(envelope.options),
                "option_iv": iv_coverage(envelope.options),
                "option_price": price_coverage(envelope.options),
                "option_quantity": quantity_coverage(envelope.options),
                "status": "partial" if envelope.perps else "data_insufficient",
                "mode": snapshot_state,
                "providers": [item.model_dump(mode="json") for item in envelope.source_status],
                "missing_fields": envelope.missing_reasons or [reason],
                "warnings": [reason],
                "history_available": False,
            },
        }
    )


class BtcDerivativesLiveService:
    def __init__(
        self,
        *,
        collector: LiveCollector | None = None,
        dashboard_builder: BtcDerivativesService | None = None,
    ) -> None:
        self.collector = collector or LiveCollector()
        self.dashboard_builder = dashboard_builder or BtcDerivativesService()

    def source_status(self) -> list[dict[str, Any]]:
        return [item.model_dump(mode="json") for item in self.collector.statuses()]

    async def probe(self) -> SourceProbeResponse:
        return await self.collector.probe()

    async def read_published_dashboard(self) -> BtcDerivativesDashboardResponse | None:
        """Read canonical context only; never collect, rebuild, publish or queue.

        A strategy writer can await this through a shared-cache producer task.
        Calling dashboard() there would try to acquire that writer's lock on a
        cold publication and deadlock the parent waiting for this dependency.
        """
        cache_key = btc_derivatives_dashboard_cache_key(
            expiry=None,
            expiry_mode="constant_maturity",
            maturity_bucket="60D",
            window=None,
            strike_range_pct="30",
        )
        dashboard, state = await self._read_published_dashboard(cache_key)
        if dashboard is not None:
            dashboard.cache_state = state
        return dashboard

    async def dashboard(
        self,
        *,
        expiry: str | None = None,
        expiry_mode: str = "constant_maturity",
        maturity_bucket: str = "60D",
        window: str | None = None,
        strike_range_pct: str = "30",
        force: bool = False,
    ) -> BtcDerivativesDashboardResponse:
        cache_key = btc_derivatives_dashboard_cache_key(
            expiry=expiry,
            expiry_mode=expiry_mode,
            maturity_bucket=maturity_bucket,
            window=window,
            strike_range_pct=strike_range_pct,
        )
        if not force:
            # 2026-10-11（解耦批）：GET 读已发布快照优先。构建是 1.6s 级 CPU 重活，
            # 之前每次切页都在请求路径里重跑；现在 fresh 直接命中（~10ms），
            # stale 先服务 LKG 再后台重建（去重 job），missing 才落到构建 + 发布。
            published, published_state = await self._read_published_dashboard(cache_key)
            if published is not None:
                if published_state == "stale":
                    try:
                        self.enqueue_refresh(
                            expiry=expiry,
                            expiry_mode=expiry_mode,
                            maturity_bucket=maturity_bucket,
                            window=window,
                            strike_range_pct=strike_range_pct,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("btc_dashboard_refresh_enqueue_failed: %s", exc)
                published.cache_state = published_state
                return published
        envelope = await self.collector.snapshot(
            force=force,
            allow_network=force,
        )
        if any(row.retained_fields for row in envelope.perps):
            # The normalized-cache fallback is also a read view. Copy only the
            # rows being projected; do not mutate the collector's observations.
            envelope = envelope.model_copy(
                update={
                    "perps": [row.model_copy(deep=True) for row in envelope.perps],
                }
            )
            expire_retained_fields(
                envelope.perps,
                as_of=datetime.now(timezone.utc),
                max_age_seconds=settings.btc_derivatives_hard_stale_max_seconds,
            )
        if not force and {
            LEGACY_OI_REASON,
            LEGACY_QUOTE_REASON,
            LEGACY_BASIS_REASON,
            LEGACY_CLOCK_REASON,
            LEGACY_IV_REASON,
            LEGACY_OPTION_PRICE_REASON,
            LEGACY_QUANTITY_REASON,
            CURRENCY_REFRESH_REASON,
        }.intersection(envelope.missing_reasons):
            try:
                self.enqueue_refresh(
                    expiry=expiry,
                    expiry_mode=expiry_mode,
                    maturity_bucket=maturity_bucket,
                    window=window,
                    strike_range_pct=strike_range_pct,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("btc_dashboard_oi_refresh_enqueue_failed: %s", exc)
        if envelope.snapshot_state == "data_insufficient" or not envelope.options:
            return _empty_dashboard(
                envelope,
                expiry_mode=expiry_mode,
                maturity_bucket=maturity_bucket,
                window=window,
                strike_range_pct=strike_range_pct,
            )
        envelope.key_level_history = _merge_key_level_history(
            self.collector.archive.read_records(
                data_type="daily_metrics",
                underlying="BTC",
            ),
            self.collector.cache.read_history(),
        )
        try:
            # PERF-R1: 仪表盘构建是纯 CPU 重活（实测 ~1.6s 长任务的服务端对应段），
            # 必须让出事件循环，否则构建期间全服务请求一起停摆。
            dashboard = await asyncio.to_thread(
                self.dashboard_builder.build_dashboard,
                expiry=expiry,
                expiry_mode=expiry_mode,
                maturity_bucket=maturity_bucket,
                window=window,
                strike_range_pct=strike_range_pct,
                live_snapshot=envelope,
            )
        except (ValueError, KeyError):
            envelope.missing_reasons.append("主期权链缺少可计算的到期日、现价或持仓量")
            return _empty_dashboard(
                envelope,
                expiry_mode=expiry_mode,
                maturity_bucket=maturity_bucket,
                window=window,
                strike_range_pct=strike_range_pct,
            )
        if not force:
            if dashboard.snapshot_state != "data_insufficient":
                await self._publish_dashboard(dashboard, cache_key, reason="read_rebuild")
            return dashboard

        metrics = dashboard.options.metrics
        protection = dict(
            metrics.get("constant_maturity_protection_cost")
            or missing_protection("published_cost_missing")
        )
        series_key = f"{expiry_mode}:{maturity_bucket}:{dashboard.options.selected_expiry}"
        previous = next(
            (
                item
                for item in reversed(envelope.key_level_history)
                if item.get("series_key") == series_key
            ),
            {},
        )
        point_at = clock(envelope.data_timestamp)
        if point_at is None:
            return dashboard
        point = {
            "timestamp": point_at.isoformat(),
            "data_clock_version": envelope.data_clock_version,
            "option_iv_contract_version": dashboard.data_quality.option_iv.get("version"),
            "protection_cost_contract_version": protection.get("contract_version"),
            "option_price_contract_version": dashboard.data_quality.option_price.get("version"),
            "option_quantity_contract_version": dashboard.data_quality.option_quantity.get(
                "version"
            ),
            "max_pain_contract_version": dashboard.options.max_pain.get("contract_version"),
            "max_pain_status": dashboard.options.max_pain.get("status"),
            "max_pain_coverage": dashboard.options.max_pain.get("coverage"),
            "option_aggregate_contract_version": metrics.get("put_call_ratios", {}).get(
                "contract_version"
            ),
            "option_aggregate_coverage": metrics.get("put_call_ratios", {}).get("coverage"),
            "price_currency": dashboard.options.price_currency,
            "option_observed_at": (
                at.isoformat() if (at := option_clock(envelope.options, as_of=point_at)) else None
            ),
            "expiry": dashboard.options.selected_expiry,
            "source_expiry": dashboard.options.selected_expiry,
            "source_dte": dashboard.selection.effective_dte,
            "maturity_bucket": maturity_bucket,
            "expiry_mode": expiry_mode,
            "series_key": series_key,
            "constant_maturity_interpolated": (
                protection.get("interpolation_status") == "interpolated"
            ),
            "constant_maturity_comparable": comparable_maturity(protection),
            "interpolation_sources": protection.get("sources", []),
            "spot_price": dashboard.hedge_context.get("spot_price"),
            "call_wall_strike": dashboard.options.walls.get("call_wall_strike"),
            "put_wall_strike": dashboard.options.walls.get("put_wall_strike"),
            "max_pain_strike": dashboard.options.max_pain.get("strike"),
            "skew_25d": metrics.get("skew_25d", {}).get("put_call_skew"),
            "skew_25d_source": metrics.get("skew_25d", {}).get("delta_source"),
            "skew_25d_contract_version": metrics.get("skew_25d", {}).get("contract_version"),
            "skew_25d_evidence": metrics.get("skew_25d", {}).get("evidence"),
            "skew_25d_delta_band": metrics.get("skew_25d", {}).get("delta_band"),
            "put_call_oi_ratio": metrics.get("put_call_ratios", {}).get("put_call_oi_ratio"),
            "put_call_volume_ratio": metrics.get("put_call_ratios", {}).get(
                "put_call_volume_ratio"
            ),
            **protection,
            "source_provider": envelope.primary_option_provider,
            "source_provider_change": bool(
                previous.get("source_provider")
                and previous.get("source_provider") != envelope.primary_option_provider
            ),
            "rollover": bool(
                previous.get("source_expiry")
                and previous.get("source_expiry") != dashboard.options.selected_expiry
            ),
        }
        envelope.key_level_history = _merge_key_level_history(
            envelope.key_level_history,
            self.collector.cache.append_daily(point),
        )
        self.collector.archive.append(
            provider="derived",
            underlying="BTC",
            data_type="daily_metrics",
            captured_at=datetime.now(timezone.utc),
            records=[point],
        )
        rebuilt = await asyncio.to_thread(
            self.dashboard_builder.build_dashboard,
            expiry=expiry,
            expiry_mode=expiry_mode,
            maturity_bucket=maturity_bucket,
            window=window,
            strike_range_pct=strike_range_pct,
            live_snapshot=envelope,
        )
        await self._publish_dashboard(rebuilt, cache_key, reason="forced_refresh")
        return rebuilt

    async def _read_published_dashboard(
        self,
        cache_key: str,
    ) -> tuple[BtcDerivativesDashboardResponse | None, str]:
        """读取已发布的仪表盘快照；缺失/过期行/损坏行统一按 missing 处理。

        空仪表盘（data_insufficient）不发布也不作为 LKG——冷启动的
        system_availability 语义由调用方的 warming 壳承担。
        """
        try:
            async with db_manager.session() as session:
                cache = await MarketRepository(session).get_page_snapshot_cache(cache_key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("btc_dashboard_cache_read_failed: %s", exc)
            return None, "missing"
        if cache is None or not cache.payload_json:
            return None, "missing"
        status = cache_status(cache)
        if status not in {"fresh", "stale"}:
            return None, "missing"
        payload = dict(cache.payload_json)
        if payload.get("snapshot_state") == "data_insufficient":
            return None, "missing"
        try:
            payload, legacy_oi = project_cached_oi(payload)
            payload, legacy_funding = project_cached_funding(payload)
            payload, legacy_history = project_cached_history(payload)
            payload, legacy_quote = project_cached_quote(payload)
            payload, legacy_basis = project_cached_basis(payload)
            payload, legacy_clock = project_cached_clock(payload)
            payload, legacy_skew = project_cached_skew(payload)
            payload, legacy_iv = project_cached_iv(payload)
            payload, legacy_protection = project_cached_protection(payload)
            payload, legacy_currency = project_cached_option_currency(payload)
            payload, legacy_price = project_cached_option_price(payload)
            payload, legacy_quantity = project_cached_option_quantity(payload)
            payload, legacy_aggregate = project_cached_option_aggregates(payload)
            payload, legacy_max_pain = project_cached_max_pain(payload)
            if (
                legacy_oi
                or legacy_funding
                or legacy_history
                or legacy_quote
                or legacy_basis
                or legacy_clock
                or legacy_skew
                or legacy_iv
                or legacy_protection
                or legacy_currency
                or legacy_price
                or legacy_quantity
                or legacy_aggregate
                or legacy_max_pain
            ):
                status = "stale"
            # Add only the read model; malformed legacy rows still use the
            # existing poisoned-row recovery instead of raising before validation.
            payload, _ = project_cached_cost_state(payload)
            analysis = dict(payload.get("joint_analysis") or {})
            analysis["overview"] = build_derivatives_overview(
                analysis,
                snapshot_state=str(payload.get("snapshot_state") or "data_insufficient"),
            )
            payload["joint_analysis"] = analysis
            dashboard = BtcDerivativesDashboardResponse.model_validate(payload)
            if dashboard.snapshot_state == "stale":
                status = "stale"
            if expire_retained_fields(
                dashboard.futures.rows,
                as_of=datetime.now(timezone.utc),
                max_age_seconds=settings.btc_derivatives_hard_stale_max_seconds,
            ):
                status = "stale"
        except Exception as exc:  # noqa: BLE001
            logger.warning("btc_dashboard_cache_poisoned_row: %s", exc)
            return None, "missing"
        return dashboard, status

    async def _publish_dashboard(
        self,
        dashboard: BtcDerivativesDashboardResponse,
        cache_key: str,
        *,
        reason: str,
    ) -> None:
        """发布仪表盘快照（独立短 writer 会话，锁内仅一次 upsert）。失败不影响返回值。"""
        now = datetime.now(timezone.utc)
        try:
            async with db_manager.writer_session() as session:
                await MarketRepository(session).upsert_page_snapshot_cache(
                    cache_key=cache_key,
                    page_type="btc_derivatives_dashboard",
                    instrument_id="btc-usdt-perp",
                    timeframe=None,
                    payload_json=dashboard.model_dump(mode="json"),
                    status="ready",
                    cache_state="fresh" if dashboard.snapshot_state == "live" else "stale",
                    snapshot_at=now,
                    data_ts=clock(dashboard.data_timestamp),
                    expires_at=expires_at_for_page("btc_derivatives_dashboard", now),
                    source_updated_at=clock(dashboard.data_timestamp),
                    source_version=CACHE_SOURCE_VERSION,
                    meta_json={"reason": reason, "lane": "live_service"},
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("btc_dashboard_publish_failed: %s", exc)

    def enqueue_refresh(
        self,
        *,
        expiry: str | None = None,
        expiry_mode: str = "constant_maturity",
        maturity_bucket: str = "60D",
        window: str | None = None,
        strike_range_pct: str = "30",
    ) -> RefreshReceipt:
        dedupe_key = ":".join(
            [
                "btc_derivatives",
                expiry or "-",
                expiry_mode,
                maturity_bucket,
                window or "-",
                strike_range_pct,
            ]
        )

        async def operation() -> dict[str, str]:
            dashboard = await self.dashboard(
                expiry=expiry,
                expiry_mode=expiry_mode,
                maturity_bucket=maturity_bucket,
                window=window,
                strike_range_pct=strike_range_pct,
                force=True,
            )
            if dashboard.snapshot_state == "data_insufficient":
                # A completed request is not a successful publication. Expose
                # the failed refresh instead of leaving an empty page behind
                # a job that incorrectly claims success.
                raise RuntimeError("btc_derivatives_refresh_no_usable_data")
            return {"cache_key": "btc-derivatives:dashboard"}

        return refresh_job_service.enqueue(
            scope="btc_derivatives",
            dedupe_key=dedupe_key,
            operation=operation,
        )


btc_derivatives_live_service = BtcDerivativesLiveService()
