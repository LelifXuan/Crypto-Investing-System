"""交易工作区 REST（P05.2）。

只读端点：从**已收盘**行情与已确认结构组装机会视图，不在 GET 内抓源或写库
（AGENTS §九.3：请求路径只读已发布快照；本端点读的是已落库的已闭合 K 线）。

首版只接 CRYPTO 24x7 视图：traditional 日历未接入（W0-A G-X1），端点明确返回
``traditional_calendar_not_integrated`` 而不是用假日历算周K。

结构输入尚未接线（A03 结构服务属 P02.2）：在结构未接入前明确按 ``mixed`` +
空结构位判定，让 setups 如实输出「结构未确认、无候选」，绝不用默认趋势造机会。

响应形状与 ``services/trading_workspace/service.py::WorkspaceResult.as_dict``
一致；扫描列表与详情消费同一 ``snapshot_id``（G-O04）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import CurrentUser, get_db_session, require_roles
from app.repositories.market_repository import MarketRepository
from app.schemas.trading_workspace import Instrument, Market
from app.services.trading_workspace.features import FORMULA_VERSION
from app.services.trading_workspace.profiles import (
    ProfileContractError,
    get_profile,
    map_catalog_instrument,
)
from app.services.trading_workspace.projection import PROJECTION_VERSION
from app.services.trading_workspace.service import (
    SERVICE_VERSION,
    ServiceInputError,
    evaluate_workspace,
)
from app.services.trading_workspace.setups import SETUP_RULES_VERSION

router = APIRouter(prefix="/trading-workspace", tags=["trading-workspace"])

# 首版只支持 CRYPTO 24x7；traditional 需要交易所日历（未接入）。
_CRYPTO_HORIZONS = {
    "weekly": ("crypto_weekly", "1w"),
    "daily": ("crypto_daily", "1d"),
    "h4": ("crypto_h4", "4h"),
}
_TRADITIONAL_UNSUPPORTED = "traditional_calendar_not_integrated"


def _profile_for(market: str, horizon: str):
    if market != "crypto":
        raise HTTPException(
            status_code=409,
            detail={
                "code": _TRADITIONAL_UNSUPPORTED,
                "message": "大宗／美股交易日历尚未接入，不能计算该视图的周/日K与机会。",
            },
        )
    mapping = _CRYPTO_HORIZONS.get(horizon)
    if mapping is None:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported horizon: {horizon} (expected weekly/daily/h4)",
        )
    profile_id, interval = mapping
    try:
        return get_profile(profile_id), interval
    except ProfileContractError as exc:  # pragma: no cover — 注册表由 W1-A 固定
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _structure_input() -> tuple[str, list[dict[str, Any]]]:
    """结构输入占位：明确返回 mixed + 空结构位。

    P02.2 已交付 ``structure_bridge``（摆动帧 → StructureContext），但端点侧仍需
    把已收盘 K 线装配成 ``ResearchHistory``（含 series 身份/duration/来源/received_at）
    才能调用 ``build_swing_frame``。该装配依赖 P01.3 的来源登记与 P01.4 的发布身份，
    尚未完成——因此这里**如实**返回未确认结构，让 setups 输出「结构未确认、无候选」，
    绝不用默认趋势或摆动点造机会（AGENTS §九.1：冷缓存不是市场结论）。

    接线完成时替换本函数为 ``build_swing_frame(history, ...)`` 调用并把返回值作为
    ``evaluate_workspace(swing_frame=...)`` 传入；服务层已支持该路径
    （``structure_source`` 会变为 ``swing_bridge``）。
    """
    return "mixed", []


async def _load_candles(
    session: AsyncSession | None, instrument_id: str, interval: str, limit: int
) -> list[Any]:
    if session is None:
        return []
    repository = MarketRepository(session)
    try:
        return list(await repository.list_candles(instrument_id, interval, limit=limit))
    except Exception as exc:  # noqa: BLE001 — 明确 503，不静默空成功
        raise HTTPException(
            status_code=503,
            detail={
                "code": "candles_unavailable",
                "message": f"已收盘行情读取失败：{exc}",
            },
        ) from exc


async def _instrument_contract(
    session: AsyncSession | None, market: str, instrument_id: str
) -> Instrument | None:
    """从既有 instrument 目录构造 contract-v1 Instrument（缺字段即 None）。

    目录缺 venue/product/乘数/日历时明确失败，不补默认值（G-D01：缺字段拒绝）。
    """
    if session is None:
        return None
    from app.db.models.instrument import Instrument as CatalogInstrument

    row = (
        await session.execute(
            select(CatalogInstrument).where(CatalogInstrument.instrument_id == instrument_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        mapped = map_catalog_instrument(row)
    except (TypeError, ValueError):
        return None
    instrument = mapped.instrument
    if instrument is None or not isinstance(instrument, Instrument):
        return None
    try:
        market_enum = Market(market)
    except ValueError:
        return None
    if instrument.market != market_enum:
        return None
    return instrument


@router.get("/opportunities")
async def read_workspace_opportunities(
    market: str = Query("crypto"),
    horizon: str = Query("daily"),
    instrument_id: str = Query("btc-usdt-perp"),
    limit: int = Query(240, ge=20, le=1200),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """读取某视图的机会列表（与详情同 snapshot_id）。"""
    profile, interval = _profile_for(market, horizon)
    instrument = await _instrument_contract(session, market, instrument_id)
    if instrument is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "instrument_identity_incomplete",
                "message": (
                    f"标的 {instrument_id} 缺少交易工作区合同所需身份字段"
                    "（venue/product/乘数/日历）或市场不符，不能生成机会。"
                ),
            },
        )

    rows = await _load_candles(session, instrument_id, interval, limit)
    if not rows:
        return {
            "market": market,
            "horizon": horizon,
            "instrument_id": instrument_id,
            "bar_interval": interval,
            "candles_used": 0,
            "availability": "missing",
            "gaps": ["no_closed_candles"],
            "opportunities": [],
            "snapshot_id": None,
            "versions": {
                "service": SERVICE_VERSION,
                "setups": SETUP_RULES_VERSION,
                "features": FORMULA_VERSION,
                "projection": PROJECTION_VERSION,
            },
        }

    trend, levels = _structure_input()
    try:
        result = evaluate_workspace(
            instrument=instrument,
            profile=profile,
            as_of=datetime.now(UTC),
            candles=rows,
            trend=trend,
            levels=levels,
            source_refs=[f"{instrument_id}:{interval}"],
        )
    except ServiceInputError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "workspace_input_invalid", "message": str(exc)},
        ) from exc

    payload = result.as_dict()
    payload["market"] = market
    payload["horizon"] = horizon
    payload["instrument_id"] = instrument_id
    payload["bar_interval"] = interval
    payload["candles_used"] = len(rows)
    return payload


@router.get("/versions")
async def read_workspace_versions(
    instrument_id: str = Query("btc-usdt-perp"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """口径版本 + 能力清单（前端据此决定是否请求机会视图）。

    能力清单避免前端用「先请求再吃 409」的方式探测：浏览器会把 409 记成
    console error，污染页面门禁（AGENTS §六.1 要求 console 0 错误）。

    能力必须反映**当前实例的实际可产性**，而不是静态声明：
    - traditional：交易所日历未接入（W0-A G-X1）→ 恒不可用；
    - crypto：还要求该标的在目录里有完整身份（venue/product/乘数/日历）
      且库里有已收盘行情。缺任一项即声明不可用并给出 reason，
      前端因此不会发出注定失败的请求。
    """
    instrument = await _instrument_contract(session, "crypto", instrument_id)
    crypto_reason: str | None = None
    if instrument is None:
        crypto_reason = "instrument_identity_incomplete"
    else:
        candles = await _load_candles(session, instrument_id, "1d", 1)
        if not candles:
            crypto_reason = "no_closed_candles"

    crypto_ready = crypto_reason is None
    return {
        "service": SERVICE_VERSION,
        "setups": SETUP_RULES_VERSION,
        "features": FORMULA_VERSION,
        "projection": PROJECTION_VERSION,
        "capabilities": {
            "crypto": {
                "weekly": crypto_ready,
                "daily": crypto_ready,
                "h4": crypto_ready,
                # P02.2 桥接已交付但端点尚未装配 ResearchHistory：结构恒为未确认，
                # 因此机会只能来自「结构未确认」以外的证据路径（当前无）。
                "structure_source": "unconfirmed",
                **({"reason": crypto_reason} if crypto_reason else {}),
            },
            "traditional": {
                "weekly": False,
                "daily": False,
                "reason": _TRADITIONAL_UNSUPPORTED,
            },
        },
    }
