from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dependencies import CurrentUser, require_roles
from app.core.config import settings
from app.schemas.ashare_etf_rebalance import (
    AShareEtfRebalancePlanRequest,
    AShareEtfRebalancePlanResponse,
)
from app.schemas.etf import (
    AShareEtfCatalogResponse,
    AShareEtfQuoteResponse,
    AShareEtfSourceHealthResponse,
)
from app.schemas.etf_equity_curve import (
    EtfEquityCurveRequest,
    EtfEquityCurveResponse,
)
from app.schemas.etf_simulation import (
    EtfHistorySourceRead,
    EtfSimulationRequest,
    EtfSimulationResponse,
)
from app.services.ashare_etf_costs import estimate_order
from app.services.ashare_etf_equity import build_equity_curve
from app.services.ashare_etf_history import (
    EtfHistoryService,
    history_price_basis,
    history_source_metadata,
)
from app.services.ashare_etf_live_valuation import (
    LiveEtfValuation,
    validated_live_valuation,
    valuation_session,
)
from app.services.ashare_etf_quotes import (
    AShareETFQuoteService,
    EastmoneyDirectETFClient,
    SinaETFQuoteClient,
    market_for_code,
)
from app.services.ashare_etf_rebalance import (
    CASHFLOW_SYMBOL,
    ETFPosition,
    PlanMode,
    RebalanceConfig,
    _max_affordable_buy_lots,
    normalize_etf_symbol,
    optimize_etf_rebalance,
    validate_halo_positions,
)
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    CHINA_TIME,
    NavSeries,
    _split_period_cash,
    run_simulation,
)
from app.services.cn_etf_calendar import quarterly_review_status
from app.services.etf_history_refresh import etf_history_auto_refresh, history_snapshot_id

logger = logging.getLogger(__name__)
UTC = timezone.utc

router = APIRouter(prefix="/ashare-etf", tags=["ashare-etf"])
etf_router = APIRouter(prefix="/etf", tags=["etf"])


def _build_service() -> AShareETFQuoteService:
    return AShareETFQuoteService(
        providers=[
            EastmoneyDirectETFClient(
                base_url=settings.ashare_etf_eastmoney_base_url,
                timeout_seconds=settings.ashare_etf_timeout_seconds,
            ),
            SinaETFQuoteClient(timeout_seconds=settings.ashare_etf_timeout_seconds),
        ],
        ttl_seconds=settings.ashare_etf_quote_ttl_seconds,
        stale_cache_seconds=settings.ashare_etf_stale_cache_seconds,
    )


quote_service = _build_service()


async def _catalog() -> AShareEtfCatalogResponse:
    return AShareEtfCatalogResponse.model_validate(quote_service.catalog())


async def _quotes(group: str, force: bool) -> AShareEtfQuoteResponse:
    return AShareEtfQuoteResponse.model_validate(
        await quote_service.get_quotes(group=group, force=force)
    )


async def _health() -> AShareEtfSourceHealthResponse:
    return AShareEtfSourceHealthResponse.model_validate(quote_service.sources_health())


async def _quote_price_by_symbol() -> dict[str, Decimal]:
    payload = await quote_service.get_quotes(group="all", force=False)
    prices: dict[str, Decimal] = {}
    for group in payload.get("groups", []):
        for item in group.get("items", []):
            code = str(item.get("code") or "")
            try:
                symbol = normalize_etf_symbol(code)
            except ValueError:
                continue
            for key in ("last_price", "prev_close"):
                try:
                    price = Decimal(str(item.get(key)))
                except (InvalidOperation, ValueError):
                    continue
                if price.is_finite() and price > 0:
                    prices[symbol] = price
                    break
    return prices


def _resolve_halo_inputs(
    payload: AShareEtfRebalancePlanRequest,
) -> tuple[list, list, list, Decimal]:
    """Pick the HALO position list and cash input from a request payload.

    Supports both the new ``halo_*`` fields and the legacy ``cash_to_invest``
    + ``positions`` fields.  When 159201.SZ is present in the legacy list it is
    silently dropped and a warning is appended so the front end can surface it.

    Returns ``(halo_position_dicts, source_symbols, warnings, halo_cash)``.
    """
    warnings: list[dict[str, str]] = []
    source_symbols: list[str] = []
    if payload.halo_positions is not None:
        halo_payload_positions = list(payload.halo_positions)
        halo_cash = (
            payload.halo_cash_to_invest
            if payload.halo_cash_to_invest is not None
            else payload.cash_to_invest
        )
    else:
        legacy_positions = list(payload.positions)
        cashflow_present = False
        for item in legacy_positions:
            try:
                symbol = normalize_etf_symbol(item.symbol or item.code)
            except ValueError:
                continue
            if symbol == CASHFLOW_SYMBOL:
                cashflow_present = True
                continue
            source_symbols.append(symbol)
        if cashflow_present:
            warnings.append(
                {
                    "code": "cashflow_excluded_from_halo_rotation",
                    "message": ("现金流ETF定投频率由策略决定，不参与HALO轮动/再平衡计算。"),
                }
            )
        halo_payload_positions = [
            item
            for item in legacy_positions
            if normalize_etf_symbol(item.symbol or item.code or "") != CASHFLOW_SYMBOL
        ]
        halo_cash = payload.cash_to_invest
    return halo_payload_positions, source_symbols, warnings, halo_cash or Decimal("0")


async def _rebalance_plan(
    payload: AShareEtfRebalancePlanRequest,
) -> AShareEtfRebalancePlanResponse:
    try:
        halo_payload_positions, _source_symbols, warnings, halo_cash = _resolve_halo_inputs(payload)

        need_quote_fill = any(item.current_price is None for item in halo_payload_positions)
        quote_prices = await _quote_price_by_symbol() if need_quote_fill else {}

        positions: list[ETFPosition] = []
        for item in halo_payload_positions:
            symbol = normalize_etf_symbol(item.symbol or item.code)
            current_price = item.current_price or quote_prices.get(symbol)
            if current_price is None or current_price <= 0:
                raise ValueError(f"{symbol}:current_price_required")
            positions.append(
                ETFPosition(
                    symbol=symbol,
                    shares=item.shares,
                    cost_price=item.cost_price,
                    current_price=current_price,
                )
            )

        validate_halo_positions(positions)

        contribution = None
        if payload.period_cash_to_invest is not None:
            halo_amount, cashflow_amount = _split_period_cash(
                payload.period_cash_to_invest, Decimal("6")
            )
            halo_cash = halo_amount
            cashflow_shares = 0
            cashflow_amount_spent = Decimal("0")
            cashflow_fee = Decimal("0")
            cashflow_slippage = Decimal("0")
            cashflow_total = Decimal("0")
            if payload.cashflow_price is not None:
                cashflow_config = RebalanceConfig(
                    mode=PlanMode.MONTHLY_DCA,
                    cash_to_invest=cashflow_amount,
                    lot_size=payload.lot_size,
                    fee_rate=payload.fee_rate,
                    min_fee=payload.min_fee,
                    slippage_rate=payload.slippage_rate,
                )
                lots = _max_affordable_buy_lots(
                    cashflow_amount, payload.cashflow_price, cashflow_config
                )
                if lots:
                    cashflow_shares = lots * payload.lot_size
                    cashflow_amount_spent, cashflow_fee, cashflow_slippage, cashflow_total = (
                        estimate_order(
                            cashflow_shares,
                            payload.cashflow_price,
                            payload.fee_rate,
                            payload.min_fee,
                            payload.slippage_rate,
                            side="BUY",
                        )
                    )
                    if cashflow_total <= 0:
                        cashflow_shares = 0
                        cashflow_fee = Decimal("0")
            contribution = {
                "total": payload.period_cash_to_invest,
                "halo_cash": halo_amount,
                "cashflow_cash": cashflow_amount,
                "cashflow_price": payload.cashflow_price,
                "cashflow_shares": cashflow_shares,
                "cashflow_estimated_amount": cashflow_amount_spent,
                "cashflow_fee_estimate": cashflow_fee,
                "cashflow_slippage_estimate": cashflow_slippage,
                "cashflow_estimated_total": cashflow_total,
                "cashflow_cash_left": cashflow_amount - cashflow_total,
            }

        mode = PlanMode(payload.mode)
        review_status = "not_requested"
        if mode == PlanMode.QUARTERLY_REBALANCE:
            review_status = quarterly_review_status(
                datetime.now(tz=UTC), payload.rebalance_offset_days
            )
            if review_status != "review":
                mode = PlanMode.MONTHLY_DCA
                if review_status == "calendar_unavailable":
                    warnings.append(
                        {
                            "code": "quarter_review_calendar_unavailable",
                            "message": "交易日历未核验，暂只生成定投买入计划。",
                        }
                    )
        config = RebalanceConfig(
            mode=mode,
            cash_to_invest=halo_cash,
            lot_size=payload.lot_size,
            tolerance_pct=payload.tolerance_pct,
            hard_tolerance_pct=payload.hard_tolerance_pct,
            min_trade_amount=payload.min_trade_amount,
            fee_rate=payload.fee_rate,
            min_fee=payload.min_fee,
            slippage_rate=payload.slippage_rate,
            trade_count_penalty=payload.trade_count_penalty,
            cash_deviation_penalty=payload.cash_deviation_penalty,
            avoid_loss_sell_inside_hard_band=payload.avoid_loss_sell_inside_hard_band,
        )
        plan = optimize_etf_rebalance(
            positions,
            config,
            target_weights=payload.halo_target_weights,
        )
        plan["review_status"] = review_status
        plan["contribution"] = contribution
        if warnings:
            plan["warnings"] = warnings
        return AShareEtfRebalancePlanResponse.model_validate(plan)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _build_history_service() -> EtfHistoryService:
    return EtfHistoryService()


def _cached_live_valuation(
    codes: set[str], now: datetime, requested_end: date
) -> LiveEtfValuation | None:
    if requested_end < now.astimezone(CHINA_TIME).date() or not valuation_session(now):
        return None
    reader = getattr(quote_service, "cached_quotes", None)
    if reader is None:
        return None
    quotes = reader(group="all", enqueue=settings.worker_profile.lower() != "none")
    return validated_live_valuation(quotes, codes, now)


async def _equity_curve(payload: EtfEquityCurveRequest) -> EtfEquityCurveResponse:
    """Reconstruct the historical mark-to-market curve for a portfolio.

    The endpoint never returns projection data — only honest historical
    replay. Symbols missing NAV history are reported in
    ``meta.symbols_missing`` so the UI can surface that explicitly.
    """
    from app.services.ashare_etf_equity import _normalize_positions

    history_service = _build_history_service()
    try:
        positions = _normalize_positions(payload.positions)
        now = datetime.now(tz=UTC)
        live = _cached_live_valuation(
            {position.code for position in positions if position.shares > 0},
            now,
            payload.to_date or now.astimezone(CHINA_TIME).date(),
        )
        result = await build_equity_curve(
            history_service=history_service,
            positions=positions,
            cash=payload.cash,
            from_date=payload.from_date,
            to_date=payload.to_date,
            now=now,
            live_valuation=live,
        )
        result["meta"]["intraday_quote_unavailable"] = bool(
            positions
            and any(position.shares > 0 for position in positions)
            and valuation_session(now)
            and (payload.to_date is None or payload.to_date >= now.astimezone(CHINA_TIME).date())
            and result["meta"]["valuation_kind"] != "intraday_quote"
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return EtfEquityCurveResponse.model_validate(result)


# PERF-R2: simulation 是确定性回放（相同输入 → 相同输出）。页面会先用宽窗口
# 做 discovery、再以 halos_listing_start 回放，模式切换也会重复请求；对相同
# payload 做 10 分钟 memo，重复请求直接回缓存，不再重算。
_SIM_CACHE: dict[str, tuple[float, EtfSimulationResponse]] = {}
_SIM_CACHE_TTL_SECONDS = 600.0
_SIM_CACHE_MAX = 32


def _simulation_memo(key: str) -> EtfSimulationResponse | None:
    entry = _SIM_CACHE.get(key)
    if entry is None:
        return None
    cached_at, response = entry
    if time.monotonic() - cached_at > _SIM_CACHE_TTL_SECONDS:
        _SIM_CACHE.pop(key, None)
        return None
    return response


def _simulation_memo_put(key: str, response: EtfSimulationResponse) -> None:
    while len(_SIM_CACHE) >= _SIM_CACHE_MAX:
        _SIM_CACHE.pop(next(iter(_SIM_CACHE)))
    _SIM_CACHE[key] = (time.monotonic(), response)


async def _simulation(payload: EtfSimulationRequest) -> EtfSimulationResponse:
    """Run the ETF 资金投入 strategy simulation (定稿 2026-08-06).

    Read cached NAV only while calculating. Missing or stale history can be
    acquired independently by a tracked, deduplicated background job.

    The endpoint never *predicts* the future — it replays the actual
    historical price series with the strategy's transaction rules
    layered on top. If ``to_date`` is in the past, the curve ends at
    ``to_date``; if it's in the present/future, the simulation stops at
    the latest available cached NAV.
    """
    history_service = _build_history_service()
    # Default from_month to a sensible 1-year lookback if caller passes
    # the very first day of the most-recent month.
    from_month = date(payload.from_month.year, payload.from_month.month, 1)
    now = datetime.now(tz=UTC)
    china_today = now.astimezone(CHINA_TIME).date()
    to_date = payload.to_date or china_today

    # Read NAV for every HALO symbol + the cashflow ETF from the cached
    # history database. The universe is 6 HALO ETFs + 1 cashflow ETF
    # (159201) — the cashflow ETF receives its own weekly DCA leg and is
    # never rebalanced or sold. If 159201 has no cached history (e.g. the
    # from_month window predates its listing), its leg silently rolls.
    codes = list(ALL_HALO_CODES) + [CASHFLOW_CODE]
    nav_by_code: dict[str, NavSeries] = {}
    snapshots = {}
    # Report mixed providers explicitly instead of assigning the majority
    # provider to the entire basket.
    provider_counts: dict[str, int] = {}
    for code in codes:
        try:
            snap = await history_service.get_snapshot(
                code, from_date=from_month, to_date=to_date, fetch=False
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("etf_simulation:history_fetch_failed code=%s err=%s", code, exc)
            nav_by_code[code] = NavSeries(
                code=code,
                market=market_for_code(code),
                points=[],
                name=None,
            )
            continue
        provider_counts[snap.source] = provider_counts.get(snap.source, 0) + 1
        snapshots[code] = snap
        nav_by_code[code] = NavSeries(
            code=snap.code,
            market=snap.market,
            points=[(p.trade_date, p.close) for p in snap.points],
            name=snap.name,
        )

    snapshot_id = history_snapshot_id(snapshots, tuple(codes))
    price_basis = history_price_basis(snapshots.values())
    live_valuation = (
        _cached_live_valuation(set(codes), now, to_date) if price_basis == "unadjusted" else None
    )
    # Never synthesize a portfolio curve from incompatible historical price
    # bases while the background job is replacing individual series.
    simulation_input = (
        {
            code: NavSeries(code=code, market=market_for_code(code), points=[], name=None)
            for code in codes
        }
        if price_basis == "mixed"
        else nav_by_code
    )
    # A completed week changes the replay even when history and request
    # are unchanged; do not serve Sunday's memo into Monday in China.
    live_key = live_valuation.fingerprint() if live_valuation else "no-live-quote"
    memo_key = (
        payload.model_dump_json()
        + ":"
        + snapshot_id
        + ":"
        + china_today.isoformat()
        + ":"
        + live_key
    )
    response = _simulation_memo(memo_key)
    if response is None:
        try:
            # Simulation is CPU-heavy; keep it off the request event loop.
            result = await asyncio.to_thread(
                run_simulation,
                nav_by_code=simulation_input,
                from_month=from_month,
                to_date=to_date,
                params=payload.params,
                now=now,
                live_valuation=live_valuation,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result["meta"]["data_source"] = (
            next(iter(provider_counts))
            if len(provider_counts) == 1
            else "mixed"
            if provider_counts
            else "unknown"
        )
        response = EtfSimulationResponse.model_validate(result)
        _simulation_memo_put(memo_key, response)
    response = response.model_copy(deep=True)
    response.meta.intraday_quote_unavailable = bool(
        valuation_session(now)
        and to_date >= china_today
        and response.meta.valuation_kind != "intraday_quote"
    )
    response.meta.price_basis = price_basis
    if price_basis == "mixed":
        response.meta.source_status = "unavailable"
        response.meta.symbols_with_data = sorted(code for code in codes if nav_by_code[code].points)
        response.meta.symbols_missing = sorted(
            code for code in codes if not nav_by_code[code].points
        )
        response.warnings.append("etf_history_mixed_price_basis")
    # The cashflow leg is part of the simulated portfolio. Its absence does
    # not invalidate available HALO prices, but the cash left uninvested must
    # not be reported as a complete seven-ETF history.
    if nav_by_code[CASHFLOW_CODE].points:
        if CASHFLOW_CODE not in response.meta.symbols_with_data:
            response.meta.symbols_with_data.append(CASHFLOW_CODE)
    else:
        if CASHFLOW_CODE not in response.meta.symbols_missing:
            response.meta.symbols_missing.append(CASHFLOW_CODE)
        if response.meta.source_status == "ok":
            response.meta.source_status = "partial"
        response.warnings.append("cashflow_etf_history_missing:159201")
    response.meta.history_snapshot_id = snapshot_id
    response.meta.history_sources = {
        code: EtfHistorySourceRead.model_validate(history_source_metadata(snap))
        for code, snap in snapshots.items()
    }
    clocks = [source.cache_updated_at for source in response.meta.history_sources.values()]
    response.meta.fetched_at = (
        min(clocks)
        if len(clocks) == len(codes) and all(clock is not None for clock in clocks)
        else None
    )
    request_end = min(to_date, china_today)
    needs_history = any(
        code not in snapshots
        or not snapshots[code].points
        or history_service.needs_refresh(snapshots[code], from_month, request_end)
        for code in codes
    )
    if needs_history and response.meta.source_status == "ok":
        history_truncated = any(
            code in snapshots
            and snapshots[code].checked_from_date is not None
            and snapshots[code].checked_from_date > from_month
            for code in codes
        )
        response.meta.source_status = "partial" if history_truncated else "stale"
    if (
        price_basis not in {"unadjusted", "mixed"}
        and snapshots
        and response.meta.source_status == "ok"
    ):
        response.meta.source_status = "stale"
    if needs_history and settings.worker_profile.lower() != "none" and from_month <= request_end:
        response.meta.history_refresh_job = etf_history_auto_refresh.enqueue(
            codes=tuple(codes),
            from_date=from_month,
            to_date=request_end,
            history_factory=_build_history_service,
        )
    return response


@router.post("/simulation", response_model=EtfSimulationResponse)
async def post_ashare_etf_simulation(
    payload: EtfSimulationRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> EtfSimulationResponse:
    return await _simulation(payload)


@etf_router.post("/simulation", response_model=EtfSimulationResponse)
async def post_etf_simulation(
    payload: EtfSimulationRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> EtfSimulationResponse:
    return await _simulation(payload)


@router.get("/catalog", response_model=AShareEtfCatalogResponse)
async def get_ashare_etf_catalog(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfCatalogResponse:
    return await _catalog()


@router.get("/quotes", response_model=AShareEtfQuoteResponse)
async def get_ashare_etf_quotes(
    group: Literal["all", "cashflow", "halo"] = Query(default="all"),
    force: bool = Query(default=False),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfQuoteResponse:
    return await _quotes(group, force)


@router.post("/quotes/refresh", response_model=AShareEtfQuoteResponse)
async def refresh_ashare_etf_quotes(
    group: Literal["all", "cashflow", "halo"] = Query(default="all"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> AShareEtfQuoteResponse:
    return await _quotes(group, True)


@router.get("/sources/health", response_model=AShareEtfSourceHealthResponse)
async def get_ashare_etf_sources_health(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfSourceHealthResponse:
    return await _health()


@router.post("/rebalance/plan", response_model=AShareEtfRebalancePlanResponse)
async def plan_ashare_etf_rebalance(
    payload: AShareEtfRebalancePlanRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfRebalancePlanResponse:
    return await _rebalance_plan(payload)


@router.post(
    "/equity-curve",
    response_model=EtfEquityCurveResponse,
    responses={
        400: {"description": "Invalid ETF code, mismatched symbol/market, or invalid window."}
    },
)
async def get_ashare_etf_equity_curve(
    payload: EtfEquityCurveRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> EtfEquityCurveResponse:
    return await _equity_curve(payload)


@etf_router.post(
    "/equity-curve",
    response_model=EtfEquityCurveResponse,
    responses={
        400: {"description": "Invalid ETF code, mismatched symbol/market, or invalid window."}
    },
)
async def get_etf_equity_curve(
    payload: EtfEquityCurveRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> EtfEquityCurveResponse:
    return await _equity_curve(payload)


@etf_router.get("/catalog", response_model=AShareEtfCatalogResponse)
async def get_etf_catalog(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfCatalogResponse:
    return await _catalog()


@etf_router.get("/quotes", response_model=AShareEtfQuoteResponse)
async def get_etf_quotes(
    group: Literal["all", "cashflow", "halo"] = Query(default="all"),
    force: bool = Query(default=False),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfQuoteResponse:
    return await _quotes(group, force)


@etf_router.post("/quotes/refresh", response_model=AShareEtfQuoteResponse)
async def refresh_etf_quotes(
    group: Literal["all", "cashflow", "halo"] = Query(default="all"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> AShareEtfQuoteResponse:
    return await _quotes(group, True)


@etf_router.get("/sources/health", response_model=AShareEtfSourceHealthResponse)
async def get_etf_sources_health(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfSourceHealthResponse:
    return await _health()


@etf_router.post("/rebalance/plan", response_model=AShareEtfRebalancePlanResponse)
async def plan_etf_rebalance(
    payload: AShareEtfRebalancePlanRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> AShareEtfRebalancePlanResponse:
    return await _rebalance_plan(payload)
