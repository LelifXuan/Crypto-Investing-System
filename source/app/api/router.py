from fastapi import APIRouter

from app.api.v1.endpoints import (
    analysis,
    ashare_etf,
    auth,
    bootstrap,
    btc_derivatives,
    execution,
    gold,
    health,
    indicators,
    market_context,
    market_events,
    market_prices,
    monitoring,
    precompute,
    refresh_jobs,
    research,
    strategy,
    structure,
    trading_workspace,
    volatility_research,
)
from app.core.config import settings

api_router = APIRouter()
api_router.include_router(health.router)

v1_router = APIRouter(prefix=settings.api_v1_prefix)
v1_router.include_router(auth.router)
v1_router.include_router(bootstrap.router)
v1_router.include_router(market_prices.router)
v1_router.include_router(market_prices.marketdata_router)
v1_router.include_router(analysis.router)
v1_router.include_router(ashare_etf.router)
v1_router.include_router(ashare_etf.etf_router)
v1_router.include_router(btc_derivatives.router)
v1_router.include_router(gold.router)
v1_router.include_router(indicators.router)
v1_router.include_router(monitoring.indicators_catalog_router)
v1_router.include_router(monitoring.alerts_router)
v1_router.include_router(monitoring.macro_router)
v1_router.include_router(monitoring.onchain_router)
v1_router.include_router(monitoring.router)
v1_router.include_router(market_context.router)
v1_router.include_router(market_events.router)
v1_router.include_router(market_events.marketevents_router)
v1_router.include_router(precompute.router)
v1_router.include_router(refresh_jobs.router)
v1_router.include_router(research.router)
v1_router.include_router(execution.router)
v1_router.include_router(structure.router)
v1_router.include_router(strategy.router)
# 交易工作区（P05.2）：只读机会视图，扫描与详情共用同一 snapshot_id。
v1_router.include_router(trading_workspace.router)
v1_router.include_router(volatility_research.router)

api_router.include_router(v1_router)
