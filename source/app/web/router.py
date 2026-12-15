from __future__ import annotations

import os
import time
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.paths import app_paths

templates = Jinja2Templates(directory=str(app_paths.templates_dir))
web_router = APIRouter(include_in_schema=False)

ASSET_VERSION_TTL_SECONDS = 2.0


@dataclass
class AssetVersionCache:
    value: str = "0"
    checked_at: float = 0.0


_asset_version_cache = AssetVersionCache()


PAGE_TITLES = {
    "research-workbench": "市场研究",
    "macro-calendar": "宏观日历",
    "market-events": "市场事件",
    "monitoring-overview": "监控总览",
    "market-structure": "形态结构",
    "market-analysis": "技术指标",
    "stock-analysis": "美股 · 技术指标",
    "stock-structure": "美股 · 形态结构",
    "traditional-analysis": "指数与黄金 · 技术指标",
    "traditional-structure": "指数与黄金 · 形态结构",
    "knowledge-base": "知识百科",
    "ashare-etf": "A股ETF",
    "btc-derivatives": "BTC 衍生品市场",
    "ai-strategy": "机会扫描",
    # P06：环境与事件合并页（监控总览/宏观日历/市场事件引用相关摘要）。
    "market-context": "环境与事件",
}


def static_asset_version() -> str:
    env_version = os.getenv("APP_ASSET_VERSION")
    if env_version:
        return env_version

    now = time.monotonic()
    if now - _asset_version_cache.checked_at < ASSET_VERSION_TTL_SECONDS:
        return _asset_version_cache.value

    roots = (app_paths.static_dir, app_paths.templates_dir)
    mtimes = [
        int(path.stat().st_mtime)
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and path.suffix in {".js", ".css", ".html"}
    ]
    _asset_version_cache.value = str(max(mtimes) if mtimes else 0)
    _asset_version_cache.checked_at = now
    return _asset_version_cache.value


def render_page(request: Request, title: str, page_id: str):
    return templates.TemplateResponse(
        request=request,
        name="page.html",
        context={"title": title, "page_id": page_id, "asset_version": static_asset_version()},
    )


def _legacy_reference_page(request: Request, kind: str):
    # Previous workspaces linked both OKX products to the Crypto reference
    # URLs. Preserve instrument, timeframe and inspection state on old links.
    instrument = request.query_params.get("instrument")
    if instrument in {"xqqq-usdt", "xaut-usdt"}:
        path = "indicators" if kind == "analysis" else "structure"
        return RedirectResponse(url=f"/traditional/{path}?{request.url.query}", status_code=307)
    page_id = f"market-{kind}"
    return render_page(request, PAGE_TITLES[page_id], page_id)


@web_router.get("/macro-calendar-page")
async def macro_calendar_page(request: Request):
    # P10 退役：宏观日历并入 /context 时间线。旧链接显式重定向，不渲染旧页。
    return RedirectResponse(url="/context", status_code=307)


@web_router.get("/research-page")
async def research_page(request: Request):
    # P10 退役：研究工作台由 /crypto 工作区主体替代。
    return RedirectResponse(url="/crypto", status_code=307)


@web_router.get("/market-events-page")
async def market_events_page(request: Request):
    # P10 退役：市场事件并入 /context 时间线。
    return RedirectResponse(url="/context", status_code=307)


@web_router.get("/monitoring-page")
async def monitoring_page(request: Request):
    # P10 退役：监控总览由 /context 环境摘要替代。
    return RedirectResponse(url="/context", status_code=307)


@web_router.get("/dashboard")
async def dashboard_page(request: Request):
    # P10 退役：旧 dashboard 别名同监控总览一并重定向。
    return RedirectResponse(url="/context", status_code=307)


@web_router.get("/structure-page")
async def structure_page(request: Request):
    return _legacy_reference_page(request, "structure")


@web_router.get("/indicators-page")
async def indicators_page(request: Request):
    return _legacy_reference_page(request, "analysis")


@web_router.get("/stocks/indicators")
async def stock_indicators_page(request: Request):
    return render_page(request, PAGE_TITLES["stock-analysis"], "stock-analysis")


@web_router.get("/stocks/structure")
async def stock_structure_page(request: Request):
    return render_page(request, PAGE_TITLES["stock-structure"], "stock-structure")


@web_router.get("/traditional/indicators")
async def traditional_indicators_page(request: Request):
    return render_page(request, PAGE_TITLES["traditional-analysis"], "traditional-analysis")


@web_router.get("/traditional/structure")
async def traditional_structure_page(request: Request):
    return render_page(request, PAGE_TITLES["traditional-structure"], "traditional-structure")


@web_router.get("/alerts-page")
async def alerts_page(request: Request):
    # UI3-NAV-001: alert-center 独立页面已在 V2.3 退役（信号/风险/决策并入 AI 策略页）。
    # 旧链接显式重定向到替代面，而不是在同一 URL 下渲染一个身份不符的页面。
    return RedirectResponse(url="/strategy-page", status_code=307)


@web_router.get("/knowledge-page")
async def knowledge_page(request: Request):
    return render_page(request, PAGE_TITLES["knowledge-base"], "knowledge-base")


@web_router.get("/ashare-etf-page")
async def ashare_etf_page(request: Request):
    # P10 退役：A股 ETF 独立页退役（不迁入工作区）。旧链接重定向到工作区，
    # 不渲染已下线的定投/HALO 流程。
    return RedirectResponse(url="/crypto", status_code=307)


@web_router.get("/etf-page")
async def etf_page(request: Request):
    # P10 退役：旧 ETF 别名同步退役。
    return RedirectResponse(url="/crypto", status_code=307)


@web_router.get("/gold-allocation-page")
async def gold_allocation_page(request: Request):
    # P10 退役：黄金配置独立页退役（黄金走传统 XAUT 现货）。旧链接重定向。
    return RedirectResponse(url="/traditional", status_code=307)


@web_router.get("/btc-derivatives-page")
async def btc_derivatives_page(request: Request):
    return render_page(
        request,
        PAGE_TITLES["btc-derivatives"],
        "btc-derivatives",
    )


@web_router.get("/strategy-page")
async def strategy_page(request: Request):
    # P10 退役：机会扫描并入 /crypto 机会列表（扫描/详情同一发布）。
    return RedirectResponse(url="/crypto", status_code=307)


# 交易工作区（P05.1，2026-11-16）：五个交易级别视图共用同一页面模块，
# 市场由路径区分（/crypto、/traditional），级别/标的/产品走查询参数
# （horizon/instrument/product，见 pages/trading_workspace/view.js）。
# 与旧页并存至 P10 退役批次。
@web_router.get("/crypto")
async def crypto_workspace_page(request: Request):
    return render_page(request, "交易工作区", "trading-workspace")


@web_router.get("/traditional")
async def traditional_workspace_page(request: Request):
    return render_page(request, "指数与黄金", "trading-workspace-traditional")


# P06：环境与事件合并页（监控总览/宏观日历/市场事件引用相关摘要，工作区引用）。
@web_router.get("/context")
async def market_context_page(request: Request):
    return render_page(
        request,
        PAGE_TITLES["market-context"],
        "market-context",
    )
