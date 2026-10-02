from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timezone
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
    EtfSimulationRequest,
    EtfSimulationResponse,
)
from app.services.ashare_etf_equity import build_equity_curve
from app.services.ashare_etf_history import EtfHistoryService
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
    normalize_etf_symbol,
    optimize_etf_rebalance,
    validate_halo_positions,
)
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    NavSeries,
    run_simulation,
)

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


async def _quote_price_by_symbol() -> dict[str, float]:
    payload = await quote_service.get_quotes(group="all", force=False)
    prices: dict[str, float] = {}
    for group in payload.get("groups", []):
        for item in group.get("items", []):
            code = str(item.get("code") or "")
            try:
                symbol = normalize_etf_symbol(code)
            except ValueError:
                continue
            price = item.get("last_price") or item.get("prev_close")
            if price is not None:
                prices[symbol] = float(price)
    return prices


def _resolve_halo_inputs(
    payload: AShareEtfRebalancePlanRequest,
) -> tuple[list, list, list, float]:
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
                    "message": (
                        "现金流ETF仅用于月度定投展示，不参与HALO轮动/再平衡计算。"
                    ),
                }
            )
        halo_payload_positions = [
            item
            for item in legacy_positions
            if normalize_etf_symbol(item.symbol or item.code or "") != CASHFLOW_SYMBOL
        ]
        halo_cash = payload.cash_to_invest
    return halo_payload_positions, source_symbols, warnings, float(halo_cash or 0.0)


async def _rebalance_plan(
    payload: AShareEtfRebalancePlanRequest,
) -> AShareEtfRebalancePlanResponse:
    try:
        halo_payload_positions, _source_symbols, warnings, halo_cash = _resolve_halo_inputs(payload)

        need_quote_fill = any(
            item.current_price is None for item in halo_payload_positions
        )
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
                    current_price=float(current_price),
                )
            )

        validate_halo_positions(positions)

        config = RebalanceConfig(
            mode=PlanMode(payload.mode),
            cash_to_invest=halo_cash,
            lot_size=payload.lot_size,
            tolerance_pct=payload.tolerance_pct,
            hard_tolerance_pct=payload.hard_tolerance_pct,
            min_trade_amount=payload.min_trade_amount,
            fee_rate=payload.fee_rate,
            min_fee=payload.min_fee,
            trade_count_penalty=payload.trade_count_penalty,
            cash_deviation_penalty=payload.cash_deviation_penalty,
            avoid_loss_sell_inside_hard_band=payload.avoid_loss_sell_inside_hard_band,
        )
        plan = optimize_etf_rebalance(
            positions,
            config,
            target_weights=payload.halo_target_weights,
        )
        if warnings:
            plan["warnings"] = warnings
        return AShareEtfRebalancePlanResponse.model_validate(plan)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _build_history_service() -> EtfHistoryService:
    return EtfHistoryService()


async def _equity_curve(payload: EtfEquityCurveRequest) -> EtfEquityCurveResponse:
    """Reconstruct the historical mark-to-market curve for a portfolio.

    The endpoint never returns projection data — only honest historical
    replay. Symbols missing NAV history are reported in
    ``meta.symbols_missing`` so the UI can surface that explicitly.
    """
    from app.services.ashare_etf_equity import _normalize_positions

    history_service = _build_history_service()
    positions = _normalize_positions(payload.positions)
    try:
        result = await build_equity_curve(
            history_service=history_service,
            positions=positions,
            cash=payload.cash,
            from_date=payload.from_date,
            to_date=payload.to_date,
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


def _simulation_memo(payload: EtfSimulationRequest) -> EtfSimulationResponse | None:
    key = payload.model_dump_json()
    entry = _SIM_CACHE.get(key)
    if entry is None:
        return None
    cached_at, response = entry
    if time.monotonic() - cached_at > _SIM_CACHE_TTL_SECONDS:
        _SIM_CACHE.pop(key, None)
        return None
    return response


def _simulation_memo_put(payload: EtfSimulationRequest, response: EtfSimulationResponse) -> None:
    key = payload.model_dump_json()
    while len(_SIM_CACHE) >= _SIM_CACHE_MAX:
        _SIM_CACHE.pop(next(iter(_SIM_CACHE)))
    _SIM_CACHE[key] = (time.monotonic(), response)


async def _simulation(payload: EtfSimulationRequest) -> EtfSimulationResponse:
    memoized = _simulation_memo(payload)
    if memoized is not None:
        return memoized
    """Run the ETF 资金投入 strategy simulation (定稿 2026-08-06).

    Loads NAV for each of the 6 HALO symbols from the CACHED history
    database (``fetch=False`` — the simulation never triggers an upstream
    pull; today's new bars are appended to the cache by an explicit import
    step, e.g. ``scripts/import_etf_history_csv.py``). It then walks
    forward month-by-month from ``from_month`` applying the initial build,
    monthly DCA (only-buys) and bandwidth-triggered quarterly rebalances.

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
    to_date = payload.to_date or datetime.now(tz=UTC).date()

    # Read NAV for every HALO symbol + the cashflow ETF from the cached
    # history database. The universe is 6 HALO ETFs + 1 cashflow ETF
    # (159201) — the cashflow ETF receives its own weekly DCA leg and is
    # never rebalanced or sold. If 159201 has no cached history (e.g. the
    # from_month window predates its listing), its leg silently rolls.
    codes = list(ALL_HALO_CODES) + [CASHFLOW_CODE]
    nav_by_code: dict[str, NavSeries] = {}
    # Track the actual provider that supplied data so the response
    # ``meta.data_source`` reflects reality (e.g. "sina_kline" when
    # Eastmoney was unreachable). We pick the most-common non-default
    # provider to keep the meta stable across mixed-source responses.
    provider_counts: dict[str, int] = {}
    for code in codes:
        try:
            snap = await history_service.get_snapshot(
                code, from_date=from_month, to_date=to_date, fetch=False
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "etf_simulation:history_fetch_failed code=%s err=%s", code, exc
            )
            nav_by_code[code] = NavSeries(
                code=code,
                market=market_for_code(code),
                points=[],
                name=None,
            )
            continue
        provider_counts[snap.source] = provider_counts.get(snap.source, 0) + 1
        nav_by_code[code] = NavSeries(
            code=snap.code,
            market=snap.market,
            points=[(p.trade_date, p.close) for p in snap.points],
            name=snap.name,
        )

    try:
        # PERF-R1: 回放计算是纯 CPU 重活（实测 0.5–2s），必须让出事件循环，
        # 否则模拟期间全服务的 HTML/静态/其他 API 一起停摆。
        result = await asyncio.to_thread(
            run_simulation,
            nav_by_code=nav_by_code,
            from_month=from_month,
            to_date=to_date,
            params=payload.params,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Override the default ``eastmoney_kline`` with the actual provider
    # that served the bulk of the data (e.g. "sina_kline").
    if provider_counts:
        actual_source = max(provider_counts, key=provider_counts.get)
        if actual_source:
            result["meta"]["data_source"] = actual_source
    response = EtfSimulationResponse.model_validate(result)
    _simulation_memo_put(payload, response)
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


@router.post("/equity-curve", response_model=EtfEquityCurveResponse)
async def get_ashare_etf_equity_curve(
    payload: EtfEquityCurveRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> EtfEquityCurveResponse:
    return await _equity_curve(payload)


@etf_router.post("/equity-curve", response_model=EtfEquityCurveResponse)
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
