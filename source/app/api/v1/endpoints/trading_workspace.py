"""交易工作区 REST（P05.2；C71 发布读模型）。

只读端点：机会 GET 只读**已发布快照**（``WorkspaceRefreshService.served_view``），
不在 GET 内同步装配/计算/发布（C71 阻断③）。

- 命中已发布头 → 直接返回发布体（与扫描/详情同一 ``snapshot_id``，G-O04）。
- 冷缺失 → 建可跟踪去重刷新任务并返回任务回执（202），前端按 AGENTS §九.2
  轮询；后台任务读库装配 + 发布，GET 本身不写库。
- 有同身份真实 LKG（旧发布头）→ 返回 LKG + ``served_from="lkg"`` 标记，
  后台跟踪刷新；不把缺失渲染成无机会（AGENTS §九.1）。

首版接 CRYPTO 24x7 视图 + 传统首批（C71：XQQQ-USDT/XAUT-USDT 为 OKX 现货代币，
7x24 可交易，不依赖 NYSE 日历；传统只有周/日两视图，无 4h）。非首批传统标的
仍明确返回 ``traditional_instrument_not_onboarded``，其他传统市场（交易所日历
未接入）返回 ``traditional_calendar_not_integrated``，都不用假日历算周K。

结构输入走真实链路（P01.3 + P05.2 补完，2026-11-17），装配逻辑在
``services/trading_workspace/history_assembly.py``；后台任务复用同一装配，
GET 不再直调。缺序列身份/单位/来源/可核验 ``received_at`` 时任务失败回执带
稳定 reason code，端点透出 409；来源能力不足时任务产出 ``unconfirmed`` 视图。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import CurrentUser, get_db_session, require_roles
from app.core.config import settings
from app.db.models.instrument import Instrument as CatalogInstrument
from app.repositories.market_repository import MarketRepository
from app.schemas.judgment_history import HistoryPhase, JudgmentPage, JudgmentReview
from app.schemas.research import bar_open_phase_is_valid
from app.schemas.trading_workspace import CONTRACT_VERSION, Instrument, Market
from app.services.trading_workspace import context_adapter
from app.services.trading_workspace.features import FORMULA_VERSION
from app.services.trading_workspace.gate_perpetuals import GATE_PERPETUALS
from app.services.trading_workspace.history_assembly import (
    HISTORY_ASSEMBLY_VERSION,
    INTEGRITY_REASON_CODES,
    ArchiveAssembly,
    HistoryAssemblyError,
    HistorySeriesIdentity,
    archive_window_known_by,
    assemble_archive_history,
    build_workspace_from_history,
    closed_rows_for_workspace,
    duration_ms_for_bar_interval,
    first_close_evidence,
    history_capability,
    verified_closed_row,
)
from app.services.trading_workspace.instrument_universe import (
    ACTIVE_REGISTRATIONS,
    RETIRED_CRYPTO_INSTRUMENT_IDS,
)
from app.services.trading_workspace.judgment_changes import read_comparison
from app.services.trading_workspace.judgment_history import (
    InvalidHistoryCursor,
    judgment_observation,
    read_judgment_page,
)
from app.services.trading_workspace.judgment_history import (
    judgment_lifecycle as _judgment_lifecycle,
)
from app.services.trading_workspace.judgment_origin import read_origins
from app.services.trading_workspace.opportunity_read import (
    annotate_opportunity_reads,
    verified_trigger_for_plan,
)
from app.services.trading_workspace.profiles import (
    ProfileContractError,
    get_profile,
    map_catalog_instrument,
)
from app.services.trading_workspace.projection import PROJECTION_VERSION
from app.services.trading_workspace.service import (
    SERVICE_VERSION,
    ServiceInputError,
    WorkspaceResult,
    evaluate_workspace,
)
from app.services.trading_workspace.setups import SETUP_RULES_VERSION
from app.services.trading_workspace.traditional_spot import TRADITIONAL_SPOT, verified_spot_listing
from app.services.us_stock_references import US_STOCK_IDS

router = APIRouter(prefix="/trading-workspace", tags=["trading-workspace"])

# 测试注入点（生产为 None 即用默认 db_manager；测试可替换为独立库 service）。
_refresh_service_override: Any | None = None


def _refresh_service(request: Request | None = None) -> Any:
    """WorkspaceRefreshService 工厂（测试可注入独立库实例）。"""
    if _refresh_service_override is not None:
        return _refresh_service_override
    if request is not None and hasattr(request.app.state, "workspace_refresh"):
        return request.app.state.workspace_refresh
    from app.services.trading_workspace.publication import WorkspaceRefreshService

    return WorkspaceRefreshService()


# 首版 CRYPTO 24x7 + 传统首批（C71：XQQQ-USDT/XAUT-USDT 为 OKX 现货代币，
# 7x24 可交易，不依赖 NYSE 日历；传统只有周/日两视图，无 4h）。
_CRYPTO_HORIZONS = {
    "weekly": ("crypto_weekly", "1w"),
    "daily": ("crypto_daily", "1d"),
    "h4": ("crypto_h4", "4h"),
}
_TRADITIONAL_HORIZONS = {
    "weekly": ("traditional_weekly", "1w"),
    "daily": ("traditional_daily", "1d"),
}
_TRADITIONAL_UNSUPPORTED = "traditional_calendar_not_integrated"
#: C71 首批传统产品（OKX USDT 现货代币）：QQQ=XQQQ-USDT，黄金=XAUT-USDT。
#: 不等 NYSE 日历/换月；非白名单传统标的仍 409（缺来源不断言可交易）。
_TRADITIONAL_FIRST_BATCH = frozenset(TRADITIONAL_SPOT)
#: 各市场的默认标的：省略 ``instrument_id`` 时按**市场**取默认值。
#: 此前 /versions 与 /opportunities 共用一个 ``btc-usdt-perp`` 默认值，导致
#: /traditional 页在没有查询参数时用 crypto 标的探测能力 → 恒判「传统未接入」
#: → 四区全空（2026-11-18 用户截图）。默认值必须跟随市场，且保持为显式登记表，
#: 不按目录顺序猜。
_DEFAULT_INSTRUMENT_BY_MARKET: dict[str, str] = {
    "crypto": "btc-usdt-perp",
    "traditional": "xaut-usdt",
}
#: 归档里没有 quote_volume 列时的缺口码（结构链路不消费成交量，但必须如实上报）。
_QUOTE_VOLUME_NOT_ARCHIVED = "quote_volume_not_archived"

#: 归档覆盖过期时进 ``gaps`` 的稳定缺口码（页面据此显示「覆盖已过期」）。
GAP_CANDLE_STALE = "candle_stale"
#: 归档里只有收盘前入库的根（盘中半根），没有任何可核验的已收盘事实。
GAP_CANDLE_PROVISIONAL = "candle_provisional_only"
FRESHNESS_FRESH = "fresh"
FRESHNESS_STALE = "stale"
FRESHNESS_UNKNOWN = "unknown"
#: 每个周期的覆盖容忍时限（毫秒）。必须按周期给，不能用同一个常数：
#: 各周期最多一个周期加 120 秒来源发布余量；4h 不再容忍两天的断更。
#: age 从最后已闭合收盘计算，当前形成中的 K 线不能使历史变新。
FRESHNESS_MAX_AGE_MS: dict[str, int] = {
    "4h": 14_400_000 + 120_000,
    "1d": 86_400_000 + 120_000,
    "1w": 604_800_000 + 120_000,
}


def _profile_for(market: str, horizon: str):
    # C71：traditional 首批 XQQQ/XAUT 只开放周/日（无 4h 假入口，G-U01）；
    # 其他传统市场仍 409（交易所日历/来源未接入）。
    mapping = (
        _TRADITIONAL_HORIZONS.get(horizon)
        if market == "traditional"
        else _CRYPTO_HORIZONS.get(horizon)
        if market == "crypto"
        else None
    )
    if market not in ("crypto", "traditional") or mapping is None:
        if market == "traditional" and horizon not in _TRADITIONAL_HORIZONS:
            raise HTTPException(
                status_code=400,
                detail=f"unsupported horizon: {horizon} (traditional only supports weekly/daily)",
            )
        if market != "crypto":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": _TRADITIONAL_UNSUPPORTED,
                    "message": "大宗／美股交易日历尚未接入，不能计算该视图的周/日K与机会。",
                },
            )
        raise HTTPException(
            status_code=400,
            detail=f"unsupported horizon: {horizon} (expected weekly/daily/h4)",
        )
    profile_id, interval = mapping
    try:
        profile = get_profile(profile_id)
    except ProfileContractError as exc:  # pragma: no cover — 注册表由 W1-A 固定
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _with_market_coverage(profile, market), interval


def _with_market_coverage(profile: Any, market: str) -> Any:
    """让传统 profile 覆盖它实际要服务的 ``Market.TRADITIONAL`` 标的。

    ``traditional_weekly`` / ``traditional_daily`` 的 ``markets`` 只登记了
    ``(COMMODITY, EQUITY)``——那是 NYSE/COMEX 现货资产的资产市场。C71 首批把
    XQQQ-USDT / XAUT-USDT 登记为 OKX 现货代币，其 ``Instrument.market`` 是
    ``Market.TRADITIONAL``（见 ``tests/test_trading_workspace_instrument_universe.py``
    断言 ``registration.market.value == "traditional"``）。

    ``setups._gate`` 的首个门禁就是 ``instrument.market in profile.markets``，于是
    这两个 profile 对首批标的一律返回 ``profile_not_applicable`` →
    ``profile_market_not_applicable`` 缺口 → **四个传统视图全部 0 条机会**
    （2026-11-18 实测：日线结构已到 ``swing_bridge``、缺口只有这一条）。

    这里在**端点侧**补齐覆盖，而不是改写 ``profiles.py`` 的冻结 profile：

    - profile 是冻结版本（``profile_version`` 参与快照/特征集身份），改注册表会影响
      已发布历史与回放；``dataclasses.replace`` 只派生一份读时视图，不落库、不注册；
    - 覆盖范围严格限定在 ``market == "traditional"`` 的调用，且该市场在端点里已被
      ``_TRADITIONAL_FIRST_BATCH`` 白名单收口——不会让 crypto 标的借道传统 profile。

    长期正确做法是把 ``Market.TRADITIONAL`` 写进这两个 profile 的 ``markets``（或按
    标的 ``calendar_id`` 拆分传统 profile 版本）；那属于 ``profiles.py`` 的版本发布，
    不在本端点改动范围内。
    """
    if market != "traditional":
        return profile
    markets = tuple(getattr(profile, "markets", ()) or ())
    if Market.TRADITIONAL in markets:
        return profile
    return replace(profile, markets=(*markets, Market.TRADITIONAL))


def _require_traditional_onboarded(market: str, instrument_id: str, venue: str | None) -> None:
    """C71 首批传统产品门禁：仅 XQQQ-USDT/XAUT-USDT（OKX 现货代币）开放。"""
    if market == "traditional" and (
        instrument_id.lower() not in _TRADITIONAL_FIRST_BATCH or (venue or "").lower() != "okx"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "traditional_instrument_not_onboarded",
                "message": (
                    f"传统标的 {instrument_id} 尚未接入（首批仅 XQQQ-USDT/XAUT-USDT "
                    "OKX 现货代币），不能生成工作区内容。"
                ),
            },
        )


def _history_identity(instrument: Instrument, interval: str) -> HistorySeriesIdentity:
    """目录身份 + 端点周期 → 装配层需要的序列身份（原样传，不做别名猜测）。"""
    return HistorySeriesIdentity(
        instrument_id=instrument.instrument_id,
        bar_interval=interval,
        asset=instrument.asset,
        product=instrument.product,
        quote_currency=instrument.quote_currency,
        venue=instrument.venue,
    )


def _structure_input(
    *,
    instrument: Instrument,
    profile: Any,
    interval: str,
    rows: list[Any],
    now: datetime,
) -> tuple[WorkspaceResult, ArchiveAssembly]:
    """真实装配：已闭合归档 K 线 → ResearchHistory → 摆动帧 → 结构桥 → 机会。

    **不抓源、不写库、不取墙钟**：``received_at`` 只能来自归档行
    （``market_candles.created_at``），``as_of`` 取该时刻（因为那是这批归档
    "最晚可知"的时刻，比 ``datetime.now()`` 更适合作为 PIT 边界）。

    失败一律抛 ``HistoryAssemblyError`` 且带稳定 code；调用方据
    ``INTEGRITY_REASON_CODES`` / ``CAPABILITY_REASON_CODES`` 决定 409 还是降级。
    """
    identity = _history_identity(instrument, interval)
    # Native OKX daily bars are valid market observations at 16:00 UTC.
    # They must not enter ResearchSeries' distinct UTC-day swing identity.
    if interval == "1d" and rows and _row_source(rows[-1]) == "okx:history-candles":
        opened = _row_ts_ms(rows[-1])
        if opened is not None and opened % 86_400_000 == 57_600_000:
            raise HistoryAssemblyError(
                "series_bar_calendar_not_supported", "原生日线与研究日线的收盘日历不同"
            )
    assembly = assemble_archive_history(rows, identity=identity, now=now)
    outcome = build_workspace_from_history(
        assembly.history,
        instrument=instrument,
        profile=profile,
        source_refs=[f"{instrument.instrument_id}:{interval}"],
        assembly=assembly,
        input_bar_count=len(rows),
    )
    return outcome.workspace, assembly


def _adapt_published_to_contract(
    body: dict[str, Any],
    *,
    instrument: Instrument,
    market: str,
    horizon: str,
    interval: str | None = None,
    closed_rows: list[Any] | None = None,
) -> dict[str, Any]:
    """发布体 → 前端合同数组 DTO（R1 兼容适配）。

    发布存储格式（单 ``published_view`` 对象、无 instruments 数组）保持不变
    （已发布历史兼容）；前端 ``normalizePayload`` 消费 ``published_views[]`` /
    ``instruments[]``。GET 出口处适配，不写库、不改发布。

    2026-11-18：补 ``series[]`` + ``observations[]``。此前适配只补了
    ``instruments[]``，前端 ``normalizePayload`` 拿到的 ``series`` 恒为空数组，
    于是主图永远显示「序列身份：未登记行情序列」并拒绝绘制——即使用户已有真实
    已闭合 K 线。这两个数组是**只读投影**：值直接取自归档行，不重算、不补零，
    也不改变发布体的机会/结构结论。
    """
    now = datetime.now(UTC)
    # Only observations known at this publication may accompany its judgment.
    # A stale snapshot can be served while new inputs are being published.
    as_of = _coerce_utc(body.get("as_of"))
    cutoff = min(now, as_of) if as_of else now
    after_analysis = False
    provisional_dropped = 0
    phase_mismatched_dropped = 0
    if interval and closed_rows:
        # A provider response includes the forming candle. Keep original rows
        # for provenance, but never label that open bar as an archived close.
        # 2026-11-20：同时剔除"收盘前入库"的根——那种行的收盘价从未成立，
        # 展示它等于给出一个不存在的价位（见 verified_closed_row）。
        cutoff_ms = _epoch_ms(now)
        duration = duration_ms_for_bar_interval(interval)
        kept: list[Any] = []
        for row in closed_rows:
            stamp = _row_ts_ms(row)
            if stamp is None or stamp + duration > cutoff_ms:
                continue
            if not verified_closed_row(row, bar_interval=interval, cutoff=cutoff):
                if cutoff < now and verified_closed_row(row, bar_interval=interval, cutoff=now):
                    after_analysis = True
                else:
                    provisional_dropped += 1
                continue
            # 2026-11-29（B3 追新批读侧半边）：日线归档若混入原生 1D（16:00 UTC）
            # 根，不得投影进 1Dutc 序列——两个观察区间的收盘混排会冒充一条序列。
            # 与写侧降级守卫同一原则：不成立的根不能当作已收盘行情展示。
            # 范围刻意收窄在 interval == "1d"（合同相位唯一取 00:00）：
            # 周线归档同时存在原生 1W（16:00 UTC，B1 相位表已登记两相位）与既存
            # fixture 的周四相位，超出本卡证据范围，不在读侧过滤（留裁决 #4）。
            if interval == "1d" and not bar_open_phase_is_valid(stamp, interval):
                phase_mismatched_dropped += 1
                continue
            kept.append(row)
        closed_rows = kept
    payload = dict(body)
    if after_analysis:
        payload["gaps"] = list(
            dict.fromkeys([*(payload.get("gaps") or []), "candle_after_analysis"])
        )
    published_view = payload.get("published_view")
    if isinstance(published_view, dict) and "published_views" not in payload:
        payload["published_views"] = [published_view]
    if "instruments" not in payload:
        # 合同里的 instrument.market 是**资产市场**（crypto / commodity / equity），
        # 不是页面的*视图分组*（crypto / traditional）。前端用
        # ``instrumentMatchesMarket`` 按前者过滤；这里若直接写 "traditional"，
        # 传统标的会被判为不匹配 → 选择解析拿不到标的 → series/observations
        # 全被过滤掉 → 四区显示"数据准备中"、图表空白。
        contract_market = (
            instrument.market.value
            if hasattr(instrument.market, "value")
            else str(instrument.market)
        )
        payload["instruments"] = [
            {
                "instrument_id": instrument.instrument_id,
                "market": contract_market,
                "asset": instrument.asset,
                "venue": instrument.venue,
                "product": instrument.product,
                "quote_currency": instrument.quote_currency,
                "settle_currency": instrument.settle_currency,
                "calendar_id": instrument.calendar_id,
            }
        ]
    if interval and closed_rows:
        from app.services.trading_workspace.price_reference import price_reference

        payload["price_reference"] = price_reference(closed_rows, interval=interval, now=now)
        series_id = f"{instrument.instrument_id}:{interval}:trade:{instrument.venue}"
        if "series" not in payload:
            payload["series"] = [
                {
                    "series_id": series_id,
                    "instrument_id": instrument.instrument_id,
                    "bar_interval": interval,
                    "session": "regular",
                    "price_basis": "trade",
                    # 归档只持久化一列成交量；口径未知时如实标注，不声称是基础币数量。
                    "volume_unit": "unverified",
                    "provider": str(instrument.venue or "").lower() or "unknown",
                }
            ]
        if "observations" not in payload:
            payload["observations"] = _candle_observations(
                closed_rows, series_id=series_id, interval=interval
            )
        payload["freshness"] = _freshness(closed_rows, interval=interval, now=now)
        if payload["freshness"]["state"] == FRESHNESS_STALE:
            # 过期不能静默：缺口码进 gaps，前端据此标注「覆盖已过期」而不是当成当前行情。
            gaps = list(payload.get("gaps") or [])
            if GAP_CANDLE_STALE not in gaps:
                gaps.append(GAP_CANDLE_STALE)
            payload["gaps"] = gaps
        # 结构能力边界（周线不在 ResearchSeries 合同内等）必须给理由，否则页面只剩
        # 「暂无机会」这一句无法解释的结论（AGENTS §九.1 不能把不可用读成无风险）。
        if payload.get("structure_source") == "unconfirmed":
            payload["structure_reason"] = _structure_reason(
                instrument=instrument, interval=interval, closed_rows=closed_rows
            )
    elif interval and closed_rows is not None:
        # A published judgment can outlive the local candle archive. Never
        # inherit its old freshness or treat an entirely forming tail as ready.
        payload["freshness"] = _freshness([], interval=interval, now=now)
        payload["price_reference"] = {"levels": [], "reason": "no_verified_closed_tail"}
        gaps = list(payload.get("gaps") or [])
        if not after_analysis:
            reason = GAP_CANDLE_PROVISIONAL if provisional_dropped else "no_closed_candles"
            if reason not in gaps:
                gaps.append(reason)
        payload["gaps"] = gaps
    payload["contract_version"] = payload.get("contract_version") or CONTRACT_VERSION
    payload["market"] = market
    payload["horizon"] = horizon
    payload["instrument_id"] = instrument.instrument_id
    return payload


def _structure_reason(*, instrument: Instrument, interval: str, closed_rows: list[Any]) -> str:
    """为何该视图没有摆动结构：用装配层的能力探针给稳定 reason code。

    ``history_capability`` 只做身份/来源解析，不装配、不计算、不写库，可以在 GET 里
    安全调用；它返回的 ``reason`` 就是 ``series_timeframe_not_supported`` 这类能力边界码。
    """
    source = _row_source(closed_rows[-1]) if closed_rows else None
    if interval == "1d" and source == "okx:history-candles":
        opened = _row_ts_ms(closed_rows[-1])
        if opened is not None and opened % 86_400_000 == 57_600_000:
            return "series_bar_calendar_not_supported"
    try:
        _source, reason = history_capability(_history_identity(instrument, interval), source=source)
    except (HistoryAssemblyError, AttributeError, TypeError, ValueError):
        return "structure_capability_unavailable"
    return reason or "structure_capability_unavailable"


def _freshness(rows: list[Any], *, interval: str, now: datetime) -> dict[str, Any]:
    """归档覆盖 vs 当前时刻：``state`` / 最后一根已闭合 K 线 / 是否超过时限。

    为什么必须在 GET 出口算：``as_of`` 是**本次发布**的时刻（后台任务时间），它永远
    "看起来新鲜"，与归档真正覆盖到哪一天无关。用户把 ``as_of=今天`` 读成"行情到今天"，
    就会用 6 个月前的周线做当前决策（2026-11-18 实测：XAUT 周线最后一根
    ``ts_open=2026-05-10``，而日线到了 ``2026-11-17``）。

    时限按**周期本身**给：日线允许 2 天（覆盖一个收盘 + 一个时区日），周线允许 2 周
    （覆盖一个完整周 + 一个补数窗口）。超时限即 ``stale``，不讨论"可能只是没更新"。
    """
    try:
        duration = duration_ms_for_bar_interval(interval)
    except HistoryAssemblyError:
        return {
            "bar_interval": interval,
            "state": FRESHNESS_UNKNOWN,
            "last_bar_open": None,
            "last_bar_close": None,
            "age_seconds": None,
            "max_age_seconds": None,
        }
    now_ms = _epoch_ms(now)
    last_close_ms: int | None = None
    last_open_ms: int | None = None
    for row in rows:
        ts_open_ms = _row_ts_ms(row)
        if ts_open_ms is None:
            continue
        close_ms = ts_open_ms + duration
        if close_ms > now_ms:  # 形成中的根不是已闭合事实
            continue
        # 收盘前入库的根同样不是已闭合事实（盘中半根 OHLC）。与展示过滤
        # (``_adapt_published_to_contract``) 和装配链的 created_at 规则保持一致，
        # 否则「最新已闭合 K 线」会算到一根尚未成立收盘价的根上，刷新守卫失效。
        if not verified_closed_row(row, bar_interval=interval, cutoff=now):
            continue
        if last_close_ms is None or close_ms > last_close_ms:
            last_close_ms = close_ms
            last_open_ms = ts_open_ms
    max_age_seconds = FRESHNESS_MAX_AGE_MS.get(interval, duration * 2) // 1000
    if last_close_ms is None:
        return {
            "bar_interval": interval,
            "state": FRESHNESS_UNKNOWN,
            "last_bar_open": None,
            "last_bar_close": None,
            "age_seconds": None,
            "max_age_seconds": max_age_seconds,
        }
    age_ms = max(0, now_ms - last_close_ms)
    return {
        "bar_interval": interval,
        "state": FRESHNESS_STALE if age_ms > max_age_seconds * 1000 else FRESHNESS_FRESH,
        "last_bar_open": datetime.fromtimestamp(last_open_ms / 1000, tz=UTC).isoformat(),
        "last_bar_close": datetime.fromtimestamp(last_close_ms / 1000, tz=UTC).isoformat(),
        "age_seconds": age_ms // 1000,
        "max_age_seconds": max_age_seconds,
    }


def _candle_observations(
    rows: list[Any], *, series_id: str, interval: str | None = None
) -> list[dict[str, Any]]:
    """归档已闭合 K 线 → 合同 ``observations[]``（只读投影，不补零）。

    **``available_at`` 是"这份收盘值何时可知"，不是"何时入库"**（2026-11-21
    Codex 复核 T03）。盘中入库的半根在 01:00 就有了行，但那不是收盘事实；把 01:00
    当 ``available_at`` 会让任何按可知时刻回放的消费者看到一个当时还不存在的收盘价。
    因此：

    - 取 ``created_at`` 与 ``closed_confirmed_at`` 中**不早于该根收盘时刻**的最早者；
    - 两者都不可用（都在收盘前）→ ``available_at`` 留空，不编造时刻；
    - ``received_at`` 仍保留原始入库时刻（它是"我们什么时候拿到这份字节版本"的
      独立事实，与可知时刻不是一回事）。

    所有时间列都经 ``_as_utc`` 归一化：SQLite 读回的 naive 列是 UTC，不是本机时区。
    """
    out: list[dict[str, Any]] = []
    duration = duration_ms_for_bar_interval(interval) if interval else _row_interval_ms(rows)
    for row in rows:
        close = _row_field(row, "close")
        ts_open = _row_ts_ms(row)
        if close is None or ts_open is None:
            continue
        created = _as_utc(_row_field(row, "created_at"))
        confirmed = _as_utc(_row_field(row, "closed_confirmed_at"))
        received_iso = created.isoformat() if created is not None else None
        opened = _EPOCH + timedelta(milliseconds=ts_open)
        known = (
            first_close_evidence(opened + timedelta(milliseconds=duration), created, confirmed)
            if duration
            else None
        )
        out.append(
            {
                "scope": series_id,
                "value": str(close),
                # 报价币种单位（归档只存价格数值；币种由标的身份给出）。
                "unit": "quote",
                "event_time": opened.isoformat(),
                "available_at": known.isoformat() if known is not None else None,
                "received_at": received_iso,
                "source_revision": str(_row_field(row, "source") or ""),
                "quality": "ok",
            }
        )
    return out


def _row_interval_ms(rows: list[Any]) -> int:
    """从行的 ``timeframe`` 推出该批 K 线的周期毫秒；未知返回 0（不猜）。"""
    for row in rows:
        timeframe = str(_row_field(row, "timeframe") or "").strip()
        try:
            return duration_ms_for_bar_interval(timeframe)
        except HistoryAssemblyError:
            continue
    return 0


async def _load_candles(
    session: AsyncSession | None, instrument_id: str, interval: str, limit: int
) -> list[Any]:
    if session is None:
        return []
    repository = MarketRepository(session)
    try:
        if instrument_id in _TRADITIONAL_FIRST_BATCH and interval == "1d":
            # Workspace daily profiles consume UTC days. Keep native 16:00 bars
            # available to their original consumers under their original identities.
            return await repository.list_candles_filtered(
                instrument_id, interval, limit, source="okx:history-candles", open_hour_utc=0
            )
        return list(await repository.list_candles(instrument_id, interval, limit=limit))
    except Exception as exc:  # noqa: BLE001 — 明确 503，不静默空成功
        raise HTTPException(
            status_code=503,
            detail={
                "code": "candles_unavailable",
                "message": f"已收盘行情读取失败：{exc}",
            },
        ) from exc


def _row_field(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key, None)


def _as_utc(value: Any) -> datetime | None:
    """归档行时间列 → UTC-aware（**naive 一律按 UTC 解释**）。

    SQLite 的 ``DateTime(timezone=True)`` 不保存 tzinfo，读回来必然是 naive，而写库
    路径（archive adapter / ``server_default=func.now()``）一律写 UTC。直接对 naive
    调用 ``.timestamp()`` / ``.astimezone(UTC)`` 会按**本机时区**解释，在 UTC+8 的
    开发机上会把每根 K 线的时间戳整体前移 8 小时（2026-11-18 实测：DB 里
    ``ts_open=2026-11-17 00:00`` 的日线，接口 ``event_time`` 输出
    ``2026-11-16T16:00:00Z``，主图 x 轴因此整体错位）。时长与时区都必须显式。
    """
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    try:
        return value.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _epoch_ms(stamp: datetime) -> int:
    return (stamp - _EPOCH) // timedelta(milliseconds=1)


def _row_ts_ms(row: Any) -> int | None:
    """已闭合 K 线开盘 epoch ms（input_sequence 时钟；缺失返回 None）。"""
    for key in ("ts_open_ms", "ts_open", "open_time_ms"):
        value = _row_field(row, key)
        if value is None:
            continue
        if isinstance(value, datetime):
            normalized = _as_utc(value)
            if normalized is None:
                continue
            return _epoch_ms(normalized)
        if hasattr(value, "timestamp"):
            try:
                return int(value.timestamp() * 1000)
            except (TypeError, ValueError, OverflowError):
                continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _row_source(row: Any) -> str:
    value = _row_field(row, "source")
    return str(value) if value else "unknown"


def _as_decimal(value: Any) -> Decimal | None:
    """演变计算的价格解码：Decimal，缺失/非法返回 None（不冒充 0）。"""
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except Exception:
        return None
    return parsed if parsed.is_finite() else None


def _coerce_utc(value: Any) -> datetime | None:
    """K 线时刻 → UTC-aware：接受 datetime / epoch ms / ISO 字符串三种形态。

    与追踪 worker 同一口径（``raw SQL`` 在 SQLite 上把时间列读成字符串），
    否则"真实归档路径能算、替身/原始 SQL 路径算不出"，会出现两套结论。
    """
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            return _as_utc(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        except ValueError:
            pass
        try:
            return datetime.fromtimestamp(int(raw) / 1000, tz=UTC)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        try:
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        except (ValueError, OverflowError, OSError):
            return None
    return None


async def _judgment_evolution(
    session: AsyncSession | None,
    *,
    instrument_id: str,
    horizon: str,
    judgments: list[dict[str, Any]],
) -> dict[str, Any]:
    """基于当前已闭合 K 线派生每条留存的触发/失效/目标状态（纯读）。

    与后台追踪器**共用同一个纯函数** ``evaluate_judgment_bar``（C67 不变量）：
    GET 的派生结论必须与已落库事实同口径，否则用户会看到"页面说目标到了、
    后台事实说路径歧义"这类互相矛盾的两套结论。

    读取的价位来自冻结列：``trigger_json`` / ``invalidation_json`` /
    ``targets_json``（老行没有 targets_json ⇒ 目标 unknown，不判 target_hit）。

    仍是**纯读**：不写事件、不推进游标、不建表。
    """
    from app.services.trading_workspace.publication import (
        JUDGMENT_PHASE_TRIGGERED,
        JUDGMENT_PHASE_WATCHING,
        JudgmentBar,
        evaluate_judgment_bar,
        judgment_bar_duration_ms,
        judgment_bar_interval,
        judgment_conditions_from_row,
    )

    def unavailable(status):
        return {"status": status, "bars_checked": 0, "states": [], "derived_only": True}

    if not judgments:
        return unavailable("no_judgments")
    latest = judgments[0]
    conditions = judgment_conditions_from_row(latest)
    interval = judgment_bar_interval(horizon)
    if not interval:
        return unavailable("unknown_bar_interval")
    duration = timedelta(milliseconds=judgment_bar_duration_ms(interval))
    as_of = _coerce_utc(latest.get("as_of"))
    if as_of is None:
        return unavailable("unknown_clock")
    rows = await _load_candles(session, instrument_id, interval, 500)
    now = datetime.now(UTC)
    states: list[dict[str, Any]] = []
    phase = JUDGMENT_PHASE_WATCHING
    bars_since_publish = 0
    status = "evolving"
    prior_close = source = None
    for row in rows:
        if phase == "terminal":
            break
        stamp = _row_field(row, "ts_open")
        open_at = _coerce_utc(stamp if stamp is not None else _row_field(row, "ts_open_ms"))
        if open_at is None:
            status = "unknown_clock"
            break
        close_at = open_at + duration
        if close_at <= as_of:
            continue
        if close_at > now:
            break
        # Never start mid-window after the 500-bar cutoff, bridge a missing
        # bar, or guess what happened during an unverified session closure.
        if (prior_close is None and open_at > as_of) or (
            prior_close is not None and open_at != prior_close
        ):
            status = "coverage_gap"
            break
        receipts = {}
        for key in ("created_at", "closed_confirmed_at"):
            clock = _coerce_utc(_row_field(row, key))
            if clock is not None and clock <= now:
                receipts[key] = clock
        if not receipts or not verified_closed_row(
            {"ts_open": open_at, **receipts}, bar_interval=interval
        ):
            status = "unconfirmed_bar"
            break
        current_source = _row_field(row, "source")
        if not current_source or (source is not None and current_source != source):
            status = "source_mismatch"
            break
        source = current_source
        high, low, close = (
            _as_decimal(_row_field(row, field)) for field in ("high", "low", "close")
        )
        if high is None or low is None or close is None or not low <= close <= high:
            status = "invalid_bar"
            break
        prior_close = close_at
        bars_since_publish += 1
        outcome = evaluate_judgment_bar(
            conditions,
            JudgmentBar(
                open_ms=int(open_at.timestamp() * 1000),
                open_at=open_at,
                close_at=close_at,
                high=high,
                low=low,
                close=close,
                source=source,
            ),
            phase=phase,
            bars_since_publish=bars_since_publish,
        )
        states.append(
            {
                "ts": open_at.isoformat(),
                "kind": outcome.kind,
                "phase": outcome.phase,
                "detail": outcome.detail,
            }
        )
        if outcome.terminal:
            phase = "terminal"
        elif outcome.kind is None:
            phase = outcome.phase
        else:
            phase = JUDGMENT_PHASE_TRIGGERED
    checked = len(states)
    if not states:
        return unavailable("unknown_no_bars" if status == "evolving" else status)
    kinds = [state["kind"] for state in states if state["kind"]]
    return {
        "status": status,
        "bars_checked": checked,
        "kinds": kinds,
        "ever_triggered": "triggered" in kinds,
        "ever_invalidated": "invalidated" in kinds,
        "ever_target_reached": "target_hit" in kinds,
        "path_ambiguous": "path_ambiguous" in kinds,
        "expired_no_trigger": "expired_no_trigger" in kinds,
        "latest": states[-1],
        # 只读重算的结论必须与后台事实分开看：前端优先展示 tracked（已落库）。
        "derived_only": True,
    }


async def _published_head_exists(view_key: str) -> bool:
    """既有发布头是否存在（降级保护用）：tw_publish_head 有行即视为有头。

    只读 tw_publish_head 指针，不读发布体——健康与否由"旧头存在"这一事实承载：
    旧头在其发布时刻通过了装配守卫，至少不劣于当前日历冲突的降级结果。
    """
    from app.core.db import db_manager

    async with db_manager.session() as session:
        try:
            row = (
                await session.execute(
                    text("SELECT pub_id FROM tw_publish_head WHERE view_key = :vk"),
                    {"vk": view_key},
                )
            ).first()
        except Exception as exc:  # noqa: BLE001 — tw_* 表未建即视为无头（首次发布）
            if "no such table" not in str(exc).lower():
                raise
            return False
    return row is not None


def _publication_covers_inputs(body, rows, interval):
    # Legacy adapters without a top-level analysis clock have no such claim.
    # Actual publications have a mandatory, digest-verified as_of.
    if "as_of" not in body:
        return True
    as_of = _coerce_utc(body["as_of"])
    now = datetime.now(UTC)
    return (
        as_of is not None
        and as_of <= now
        and archive_window_known_by(rows, bar_interval=interval, as_of=as_of, now=now)
    )


def _workspace_input_identity(rows):
    if not rows:
        return "cold:no_closed_candles", 0
    latest = rows[-1]
    interval = _row_field(latest, "timeframe")
    gate_window = (
        _row_field(latest, "instrument_id") in GATE_PERPETUALS
        and _row_source(latest) == "gateio:futures.candlesticks"
        and interval in {"4h", "1d", "1w"}
    )
    if gate_window and not verified_closed_row(latest, bar_interval=interval):
        # Gate includes the forming tail. A chart may add it just after a cold
        # workspace fetch. It cannot affect the closed snapshot until confirmed.
        rows = rows[:-1]
        if not rows:
            return "cold:no_closed_candles", 0
        latest = rows[-1]
    sequence = _row_ts_ms(latest) or 0
    if gate_window and sequence:
        # The closed bar's end equals the next bar's open. This keeps the
        # watermark stable with or without a live tail and avoids regressing
        # behind older heads that used the forming bar's opening timestamp.
        sequence += duration_ms_for_bar_interval(interval)

    # The watermark orders bars, but cannot identify corrections to an existing
    # bar. Hash the entire bounded input window, including its availability clocks.
    # Decimal tuples avoid both binary floats and context-dependent normalize().
    def numeric_identity(value):
        if value is None:
            return None
        if isinstance(value, (str, int, Decimal)) and not isinstance(value, bool):
            try:
                number = Decimal(value)
                if number.is_finite():
                    if number.is_zero():
                        return [0, "0", 0]
                    sign, digits, exponent = number.as_tuple()
                    digits = list(digits)
                    while digits[-1] == 0:
                        digits.pop()
                        exponent += 1
                    return [sign, "".join(map(str, digits)), exponent]
            except InvalidOperation:
                pass
        # Invalid input stays distinguishable; assembly remains responsible for
        # rejecting it. Never turn a missing/non-finite observation into zero.
        return ["invalid", type(value).__name__, str(value)]

    inputs = []
    for row in rows:
        clocks = []
        for field in ("created_at", "closed_confirmed_at"):
            value = _row_field(row, field)
            normalized = _coerce_utc(value)
            clocks.append(normalized.isoformat() if normalized else str(value))
        inputs.append(
            [
                _row_source(row),
                _row_ts_ms(row),
                *[
                    numeric_identity(_row_field(row, key))
                    for key in ("open", "high", "low", "close", "volume")
                ],
                *clocks,
            ]
        )
    digest = hashlib.sha256(
        json.dumps(inputs, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"workspace-candles-v2:{digest}", sequence


def _compute_closure(
    *,
    instrument_id: str,
    market: str,
    horizon: str,
    interval: str,
    limit: int,
    profile: Any,
):
    """后台装配闭包工厂（R4/冷缺失共用）：读库 → 装配 → WorkspaceResult。

    行情缺失/过期先在 writer 外抓源，再以独立 writer 事务更新；
    发布由 WorkspaceRefreshService._run_job 完成，失败保留旧发布。
    """

    async def _compute() -> Any:
        from app.core.db import db_manager

        async with db_manager.session() as read_session:
            task_rows = await _load_candles(read_session, instrument_id, interval, limit)
            task_instrument = await _instrument_contract(read_session, market, instrument_id)
        if task_instrument is None:
            raise HistoryAssemblyError(
                "instrument_identity_incomplete",
                f"标的 {instrument_id} 在后台任务中失去身份字段",
            )
        from app.services.market_candle_refresh import CandleRefreshUnavailable
        from app.services.trading_workspace.input_refresh import refresh_workspace_candles

        if (
            _freshness(task_rows, interval=interval, now=datetime.now(UTC))["state"]
            != FRESHNESS_FRESH
        ):
            try:
                await refresh_workspace_candles(
                    db_manager, task_instrument, interval=interval, limit=limit
                )
            except CandleRefreshUnavailable as exc:
                if exc.code != "candles_changed_during_refresh":
                    raise
                # A simultaneous reference refresh won the writer. Only its
                # verified, fresh archive can satisfy the check below.
            async with db_manager.session() as read_session:
                task_rows = await _load_candles(read_session, instrument_id, interval, limit)
            if (
                _freshness(task_rows, interval=interval, now=datetime.now(UTC))["state"]
                != FRESHNESS_FRESH
            ):
                raise HistoryAssemblyError("candle_stale", "来源未返回最新已闭合 K 线，保留旧快照")
        if not task_rows:
            raise HistoryAssemblyError("no_closed_candles", "后台任务仍无已闭合 K 线")
        now = datetime.now(UTC)
        try:
            result, _assembly = _structure_input(
                instrument=task_instrument,
                profile=profile,
                interval=interval,
                rows=task_rows,
                now=now,
            )
        except HistoryAssemblyError as exc:
            if exc.code in INTEGRITY_REASON_CODES:
                raise
            if exc.code == "series_bar_calendar_not_supported":
                # B3 追新批（2026-11-28）：日历冲突（如 OKX 原生日线混入 1Dutc 系列）
                # 的降级序列含两套日界混排的行情，不得替换既有发布头——否则混相
                # 行情会顶掉用户可核对的末根收盘（实测：健康头被降级快照覆盖）。
                # 保留旧头，任务按失败登记；无头时（首次发布）维持降级发布。
                view_key = f"{instrument_id}|{horizon}|{profile.profile_id}"
                if await _published_head_exists(view_key):
                    raise HistoryAssemblyError(
                        "degraded_result_preserves_previous_publication",
                        "日历冲突的降级结果不替换既有发布头（保留旧快照）",
                    ) from exc
            now = datetime.now(UTC)
            try:
                result = evaluate_workspace(
                    instrument=task_instrument,
                    profile=profile,
                    as_of=now,
                    candles=closed_rows_for_workspace(task_rows, bar_interval=interval, now=now),
                    source_refs=[f"{instrument_id}:{interval}"],
                    input_bar_count=len(task_rows),
                )
            except (HistoryAssemblyError, ServiceInputError) as failure:
                raise HistoryAssemblyError("workspace_input_invalid", str(failure)) from failure
        from app.services.trading_workspace.publication import ComputedWorkspace, StalePublication

        identity = _workspace_input_identity(task_rows)

        async def validate_inputs(session):
            # Re-read under the SAME writer transaction that switches the head.
            # A check before taking that lock would allow a late same-bar revision
            # to overwrite a newer result with the identical time watermark.
            current = await _load_candles(session, instrument_id, interval, limit)
            instrument = await _instrument_contract(session, market, instrument_id)
            if _workspace_input_identity(current) != identity or instrument != task_instrument:
                raise StalePublication("workspace inputs changed during computation")

        return ComputedWorkspace(result, *identity, validate_inputs=validate_inputs)

    return _compute


def _enqueue_refresh_in_background(refresh: Any, scope: Any, compute: Any) -> None:
    """R4：GET 内不等待的后台追新。dedupe 保证同一输入只建一个活动任务。

    fire-and-forget：异常由任务回执落库（_fail_quietly），不抛回 GET。
    """
    import asyncio
    import logging

    async def _run() -> None:
        try:
            await refresh.request(scope, compute)
        except Exception:  # noqa: BLE001 — 回执落库已在 _run_job 内完成
            logging.getLogger(__name__).exception("background workspace refresh failed")

    asyncio.create_task(_run())


async def _instrument_contract(
    session: AsyncSession | None, market: str, instrument_id: str
) -> Instrument | None:
    """从既有 instrument 目录构造 contract-v1 Instrument（缺字段即 None）。

    目录缺 venue/product/乘数/日历时明确失败，不补默认值（G-D01：缺字段拒绝）。
    """
    if session is None or instrument_id.strip().lower() in US_STOCK_IDS:
        return None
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


async def _workspace_refresh_if_due(
    refresh, session, instrument_id, market, horizon, interval, limit, profile
):
    """Share the input identity, freshness check and tracked publication with startup."""
    from app.services.trading_workspace.publication import (
        RefreshScope,
    )

    # 同一标的同一级别同一产品共用一条发布头（product 位用 profile_id）。
    view_key = f"{instrument_id}|{horizon}|{profile.profile_id}"
    served = await refresh.served_view(view_key)
    # 当前最新闭合 K 线身份（读操作）：用于判断发布是否落后（R4）。
    rows = await _load_candles(session, instrument_id, interval, limit)
    input_version, input_sequence = _workspace_input_identity(rows)
    needs_trigger_review = served.market is not None and any(
        item.get("state") == "triggered" and not item.get("trigger_review")
        for item in served.market.get("opportunities", [])
    )

    # A local correction can be published offline. Missing or stale candles
    # require an external refresh, so retain any available head without queuing
    # a job which can only fail with external_reads_disabled.
    fresh = (
        served.market is not None
        and _freshness(rows, interval=interval, now=datetime.now(UTC))["state"] == FRESHNESS_FRESH
    )
    if served.market is not None and not fresh and not settings.research_external_reads_enabled:
        return served, rows, view_key, None
    if (
        fresh
        and not needs_trigger_review
        and getattr(served, "input_version", None) == input_version
        and _publication_covers_inputs(served.market, rows, interval)
    ):
        return served, rows, view_key, None
    scope = RefreshScope(
        instrument_id=instrument_id,
        horizon=horizon,
        product=profile.profile_id,
        input_version=input_version,
        input_sequence=input_sequence,
    )

    receipt = await refresh.request(
        scope,
        _compute_closure(
            instrument_id=instrument_id,
            market=market,
            horizon=horizon,
            interval=interval,
            limit=limit,
            profile=profile,
        ),
    )
    return served, rows, view_key, receipt


async def warm_workspace_views(refresh, database):
    """Publish registered workspace views before first navigation, at most three at once."""
    import asyncio
    import logging

    logger = logging.getLogger("uvicorn.error")
    capacity = asyncio.Semaphore(3)

    async def warm(registration, horizon):
        market = registration.market.value
        instrument_id = registration.instrument_id
        async with capacity:
            try:
                profile, interval = _profile_for(market, horizon)
                async with database.session() as session:
                    _, _, _, receipt = await _workspace_refresh_if_due(
                        refresh, session, instrument_id, market, horizon, interval, 240, profile
                    )
                if receipt is not None:
                    joined = receipt.joined
                    while not receipt.is_terminal:
                        # A foreground request may already own this job in another service instance.
                        if joined:
                            await asyncio.sleep(0.5)
                        receipt = await refresh.await_job(receipt.job_id)
                    logger.info(
                        "workspace startup %s %s status=%s error=%s",
                        instrument_id,
                        horizon,
                        receipt.status,
                        receipt.error_code,
                    )
            except Exception:
                logger.exception("workspace startup failed for %s %s", instrument_id, horizon)

    async with asyncio.TaskGroup() as group:
        for horizon in ("daily", "weekly", "h4"):
            for registration in ACTIVE_REGISTRATIONS:
                if f"{registration.market.value}_{horizon}" in registration.profile_ids:
                    group.create_task(warm(registration, horizon))


@router.get(
    "/opportunities",
    summary="读取某视图的机会列表（发布读模型）",
    description=(
        "Crypto 已移除的标的返回 409 instrument_retired，不创建刷新任务。"
        "C71 发布读模型：命中已发布快照直接返回发布体（与扫描/详情同一 snapshot_id）；"
        "冷缺失建去重刷新任务并返回任务回执（availability=refreshing + job_id），"
        "前端按回执轮询，GET 内不做同步装配/计算/写库。"
        "行情缺失或超过周期时限时，后台任务先按目录映射抓取 Gate 行情；"
        "失败保留旧发布。响应 price_reference 为独立于研究计划的已收盘区间参考，"
        "包含 levels(label/price)、source、last_bar_close、bar_count、basis；价格为十进制字符串。"
        "有旧发布时 refresh_job 返回 job_id/status/phase/progress/error_code 供自动跟踪。"
        "机会 triggered_at 是历史确认K线真实收盘UTC，旧快照未知为null，不能用as_of替代。"
        "trigger_review是发布时复用既有冻结条件逐根复核的独立证据，不改历史方向/状态/价位。"
        "读取扩展 current_validity 只关联同snapshot/view的判断，"
        "包含status(unverified/verified/terminal)、"
        "last_checked_at(后台跟踪实际复核)、review_published_at(路径核验发布)、"
        "checked_through、checked_bar_open_at、tracking_phase及terminal_kind/terminal_at；"
        "verified要求完整触发后路径及当前输入指纹/时效均匹配；旧发布自动后台补核，期间保留原事实。"
        "发布后跟踪本身不证明历史触发至发布前的有效性，triggered不代表当前可建计划。"
    ),
    responses={
        200: {"description": "已发布快照，或刷新任务回执（availability=refreshing）"},
        400: {"description": "horizon 非法（traditional 仅 weekly/daily）"},
        409: {"description": "身份缺失、传统未接入或仅供图表参考（reference_only_instrument）"},
    },
)
async def read_workspace_opportunities(
    market: str = Query("crypto"),
    horizon: str = Query("daily"),
    instrument_id: str | None = Query(
        None,
        description=(
            "标的 id；省略时按 market 取默认值（crypto=btc-usdt-perp，"
            "traditional=xaut-usdt），不能全站共用 crypto 默认值。"
        ),
    ),
    limit: int = Query(240, ge=20, le=1200),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
    request: Request = None,
) -> dict[str, Any]:
    """读取某视图的机会列表（与详情同 snapshot_id）。

    C71 发布读模型：GET 只读已发布快照；冷缺失建去重刷新任务并返回回执。
    """
    profile, interval = _profile_for(market, horizon)
    instrument_id = (instrument_id or "").strip() or _DEFAULT_INSTRUMENT_BY_MARKET.get(
        market, _DEFAULT_INSTRUMENT_BY_MARKET["crypto"]
    )
    if market == "crypto" and instrument_id.lower() in RETIRED_CRYPTO_INSTRUMENT_IDS:
        raise HTTPException(
            status_code=409,
            detail={"code": "instrument_retired", "message": "该标的已从 Crypto 工作区移除。"},
        )
    if instrument_id.lower() in US_STOCK_IDS:
        raise HTTPException(
            status_code=409,
            detail={"code": "reference_only_instrument", "message": "该标的仅供指标与结构分析。"},
        )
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
    # C71 首批传统产品门禁：仅 XQQQ-USDT/XAUT-USDT（OKX 现货代币）开放；
    # 其他传统标的来源未接入，不得断言可交易。
    _require_traditional_onboarded(market, instrument_id, instrument.venue)

    served, rows, view_key, receipt = await _workspace_refresh_if_due(
        _refresh_service(request), session, instrument_id, market, horizon, interval, limit, profile
    )
    if served.market is not None:
        # R2 修正：命中条件是 market 非空（已发布 LKG）。is_success 语义是
        # "本次任务成功"，无任务上下文的命中不算 success，不能用作命中条件。
        # 命中已发布快照：发布体（单 published_view）→ 前端合同（数组 DTO）适配
        # （R1：published_view/instruments 缺失导致前端空标的/空视图）。
        # 存储格式不动（已发布历史兼容），只在 GET 出口适配。
        payload = _adapt_published_to_contract(
            dict(served.market),
            instrument=instrument,
            market=market,
            horizon=horizon,
            interval=interval,
            closed_rows=rows,
        )
        payload["served_from"] = served.served_from
        payload["published_at"] = served.published_at
        payload["snapshot_id"] = served.snapshot_id
        await annotate_opportunity_reads(
            session,
            payload,
            snapshot_id=served.snapshot_id,
            view_key=view_key,
            inputs_current=receipt is None and payload.get("freshness", {}).get("state") == "fresh",
        )
        # R4：头落后于当前已闭合 K 线 → 后台追新（不阻塞返回旧 LKG）。
        # dedupe_key 保证同一输入只建一个活动任务。
        if receipt is not None:
            payload["refresh_job"] = {
                "job_id": receipt.job_id,
                "status": receipt.status,
                "phase": receipt.phase,
                "progress": receipt.progress,
                "error_code": receipt.error_code,
            }
            payload["refreshing"] = True
            payload["refresh_view_key"] = view_key
        return payload

    # 冷缺失（或发布损坏）：建可跟踪去重刷新任务，后台装配 + 发布。

    return {
        "market": market,
        "horizon": horizon,
        "instrument_id": instrument_id,
        "bar_interval": interval,
        "availability": "refreshing",
        "gaps": ["publication_cold_start"] if served.market is None else ["publication_refreshing"],
        "opportunities": [],
        "snapshot_id": None,
        "job_id": receipt.job_id,
        "job_status": receipt.status,
        "job_phase": receipt.phase,
        "job_progress": receipt.progress,
        "dedupe_key": receipt.dedupe_key,
        "view_key": receipt.view_key,
        "served_from": "refresh_receipt",
        "published_at": None,
        # R2：前端按此回执轮询同一 GET（dedupe 复用任务），成功后重读发布；
        # 回执本身不是 LKG，不得写入 sessionLastGood。
        "poll_hint": {
            "retry_after_seconds": 3,
            "max_attempts": 20,
            "terminal_url": f"/api/v1/trading-workspace/opportunities"
            f"?market={market}&horizon={horizon}&instrument_id={instrument_id}",
        },
        "versions": {
            "service": SERVICE_VERSION,
            "setups": SETUP_RULES_VERSION,
            "features": FORMULA_VERSION,
            "projection": PROJECTION_VERSION,
            "history_assembly": HISTORY_ASSEMBLY_VERSION,
        },
    }


@router.get(
    "/opportunities/refresh/{job_id}",
    summary="查询发布刷新任务终态（公开任务查询）",
    description=(
        "R2：tw_refresh_job 的公开读接口。前端按机会回执的 job_id 轮询此端点；"
        "终态 success 后重读 opportunities（绕过页面缓存核新 snapshot）；"
        "failed 读 error_code/error，不覆盖 LKG。离页取消轮询。"
    ),
    responses={
        200: {"description": "任务回执（含终态 snapshot_id/error）"},
        404: {"description": "未知 job_id"},
    },
)
async def read_workspace_refresh_job(
    job_id: str,
    request: Request = None,
    wait_ms: Annotated[
        int, Query(ge=0, le=1500, description="单用户本地任务最长等待毫秒数。其他任务即时查库。")
    ] = 0,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """公开任务查询：读 tw_refresh_job，不读内存服务（R2 错接修复）。"""

    service = _refresh_service(request)
    if wait_ms and settings.single_user_mode:
        receipt = await service.receipt(job_id, wait_ms=wait_ms)
    else:
        receipt = await service.receipt(job_id)
    if receipt is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "refresh_job_not_found", "message": f"未知刷新任务 {job_id}"},
        )
    return {
        "job_id": receipt.job_id,
        "status": receipt.status,
        "phase": receipt.phase,
        "progress": receipt.progress,
        "dedupe_key": receipt.dedupe_key,
        "view_key": receipt.view_key,
        "input_version": receipt.input_version,
        "input_sequence": receipt.input_sequence,
        "snapshot_id": receipt.snapshot_id,
        "error_code": receipt.error_code,
        "error": receipt.error,
        "is_terminal": receipt.is_terminal,
    }


@router.get(
    "/judgments",
    response_model=JudgmentPage,
    summary="按标的和级别找回历史判断",
    description=(
        "按发布时刻倒序，含未保存计划的旧版本。"
        "through 为 UTC 发布日期上界，phase 取当前已留存追踪进度。只读，不重算。"
        "grouped 按可核验结构返回各组最新版，structure_id 查看该组所有版本。两者互斥。"
        "只统计最早可核实版本仍在等待的结构。原形态已触发时，后续触价单列在 prior_tracking。"
    ),
)
async def list_workspace_judgments(
    instrument_id: str = Query(..., min_length=1, max_length=128),
    horizon: Literal["daily", "weekly", "h4"] = Query(...),
    through: date | None = Query(None),
    phase: HistoryPhase | None = Query(None),
    grouped: bool = Query(False),
    structure_id: str | None = Query(None, pattern="^[0-9a-f]{64}$"),
    cursor: str | None = Query(None, min_length=1, max_length=1024),
    limit: int = Query(10, ge=1, le=50),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> JudgmentPage:
    if grouped and structure_id:
        raise HTTPException(status_code=422, detail="结构汇总和单组版本不能同时选择")
    try:
        return await read_judgment_page(
            _refresh_service().store.database,
            instrument_id=instrument_id,
            horizon=horizon,
            through=through,
            grouped=grouped,
            structure_id=structure_id,
            phase=phase,
            cursor=cursor,
            limit=limit,
        )
    except InvalidHistoryCursor as exc:
        raise HTTPException(status_code=422, detail="无法定位所选标的和级别的历史游标") from exc


@router.get(
    "/opportunities/{opportunity_id}/judgments",
    response_model=JudgmentReview,
    summary="判断留存与后续演变（J1/C67：零手填复盘）",
    description=(
        "发布时自动留存的冻结判断（原条件/触发/失效/目标/时钟/规则版本/费用假设/"
        "证据/新鲜度），按机会查修订链；`tracked` 是后台 worker 已落库的结果事实"
        "（触发/过期/失效/目标/止损/路径歧义），`evolution` 是基于当前已闭合 K 线"
        "的**只读**重算（不推进状态、不写任何行）。"
        "`observation` 核对首条判断的发布时间与事件 K 线，不推断模拟或真实成交。"
        "`comparison` 对照首条判断与其明确关联的前版冻结条件，不混入前版追踪。"
    ),
    responses={
        200: {"description": "留存记录 + 已落库追踪事实 + 只读演变重算"},
        404: {"description": "无该机会的留存"},
    },
)
async def read_workspace_judgments(
    opportunity_id: str,
    instrument_id: str = Query(...),
    horizon: str = Query("daily"),
    limit: int = Query(20, ge=1, le=100),
    snapshot_id: str | None = Query(None, min_length=1, description="按快照查询原判断和追踪事实"),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """J1 演变查询：留存 + 已落库追踪事实 + 只读演变重算。

    **只读**（C67 / AGENTS §九.3）：本端点不做 DDL、不写游标、不追加事实。
    表不存在（从未发布过）按 404 返回，不在这里建表——建表是发布/worker 的职责。
    旧库列未升级（``no such column``）时退化为只读旧列集合，并在响应里显式标
    ``schema_upgrade_pending=true``；不猜缺失字段、更不在 GET 里 ALTER TABLE。
    """
    from sqlalchemy import text as _text
    from sqlalchemy.exc import OperationalError

    store = _refresh_service().store
    new_columns = (
        "targets_json, expires_at, expiry_bars, expiry_rule, "
        "rules_version, timeline_version, projection_version, "
        "cost_assumptions_json, data_freshness_json, "
        "supporting_json, opposing_json, sizing_json, "
        "prior_judgment_id, revision_kind, content_sha256"
    )
    base_columns = (
        "judgment_id, snapshot_id, view_key, instrument_id, horizon, opportunity_id, "
        "episode_id, direction, setup, state, trigger_json, invalidation_json, "
        "as_of, published_at"
    )
    sql_kwargs = {
        "oid": opportunity_id,
        "iid": instrument_id,
        "hz": horizon,
        "limit": limit,
    }

    snapshot_filter = ""
    if snapshot_id is not None:
        snapshot_filter = "AND snapshot_id = :snapshot_id "
        sql_kwargs["snapshot_id"] = snapshot_id

    async def _select(columns: str) -> list[dict[str, Any]]:
        async with store.database.session() as read_session:
            result = (
                await read_session.execute(
                    _text(
                        f"SELECT {columns} FROM tw_judgment WHERE opportunity_id = :oid "
                        "AND instrument_id = :iid AND horizon = :hz "
                        f"{snapshot_filter}ORDER BY published_at DESC, rowid DESC LIMIT :limit"
                    ),
                    sql_kwargs,
                )
            ).mappings()
            return [dict(row) for row in result.all()]

    schema_upgrade_pending = False
    try:
        judgments = await _select(f"{base_columns}, {new_columns}")
    except OperationalError as exc:
        message = str(exc).lower()
        if "no such table" in message:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "judgment_not_found",
                    "message": f"无机会 {opportunity_id} 的留存判断",
                },
            ) from exc
        if "no such column" not in message:
            raise
        # 旧库（J1 加列前）：只读旧列，缺失字段由调用方按 unknown 解释。
        schema_upgrade_pending = True
        try:
            judgments = await _select(base_columns)
        except OperationalError as retry_exc:
            if "no such table" in str(retry_exc).lower():
                raise HTTPException(
                    status_code=404,
                    detail={
                        "code": "judgment_not_found",
                        "message": f"无机会 {opportunity_id} 的留存判断",
                    },
                ) from retry_exc
            raise
    if not judgments:
        raise HTTPException(
            status_code=404,
            detail={"code": "judgment_not_found", "message": f"无机会 {opportunity_id} 的留存判断"},
        )
    tracked = await _read_tracked_facts(
        store,
        judgments=judgments,
        opportunity_id=opportunity_id,
        instrument_id=instrument_id,
        horizon=horizon,
    )
    # 演变：基于当前已闭合 K 线派生（读操作，不写 ledger、不推进状态）。
    evolution = await _judgment_evolution(
        session, instrument_id=instrument_id, horizon=horizon, judgments=judgments
    )
    return {
        "opportunity_id": opportunity_id,
        "instrument_id": instrument_id,
        "horizon": horizon,
        "judgments": judgments,
        # 修订链：由「同机会 + 快照时间」派生，不改写历史（最新在前）。
        "chain": _judgment_chain(judgments),
        "comparison": await read_comparison(store.database, judgments[0]),
        # 后台 worker 已落库的结果事实（权威）；evolution 只是只读重算。
        "tracked": tracked,
        "evolution": evolution,
        # 对外唯一生命周期：把「发布时冻结的 state」与「发布后的追踪事实」合成一个
        # 不再自相矛盾的字段。前端标题区只读这一处，不必自己拼三个来源。
        "lifecycle": _judgment_lifecycle(judgments[0], tracked),
        "observation": judgment_observation(judgments[0], tracked),
        "origins": await read_origins(store.database, judgments),
        # 旧库尚未被发布/worker 升级到 J1 列集合：缺失字段是 unknown，不是 0。
        "schema_upgrade_pending": schema_upgrade_pending,
    }


async def _read_tracked_facts(
    store: Any,
    *,
    judgments: list[dict[str, Any]],
    opportunity_id: str,
    instrument_id: str,
    horizon: str,
) -> dict[str, Any]:
    """读追踪游标 + 已落库结果事实（纯读；任何读失败不冒充"没有事实"）。

    失败时返回 ``availability='unavailable'`` + 原因，绝不返回空列表让调用方
    以为"确实没有触发过"（unknown ≠ 否）。
    """
    from sqlalchemy import text as _text

    # The ordinary timeline spans revisions. A plan replay must not mix in
    # events or a tracking cursor from another publication of the same setup.
    params = {"oid": opportunity_id, "iid": instrument_id, "hz": horizon}
    # Both event counts and the backlog must refer to the same returned versions.
    ids = {f"jid{i}": row["judgment_id"] for i, row in enumerate(judgments)}
    params.update(ids)
    judgment_filter = " AND judgment_id IN (" + ",".join(f":{key}" for key in ids) + ")"

    tracking: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    try:
        async with store.database.session() as read_session:
            tracking_rows = (
                (
                    await read_session.execute(
                        _text(
                            "SELECT judgment_id, status, phase, terminal_kind, terminal_at, "
                            "outcome_kind, cursor_bar_open_ms, cursor_bar_open_at, "
                            "bars_processed, bar_interval, price_source, expiry_bars, "
                            "expiry_rule, expires_at, last_checked_at "
                            "FROM tw_judgment_tracking WHERE opportunity_id = :oid "
                            f"AND instrument_id = :iid AND horizon = :hz{judgment_filter}"
                        ),
                        params,
                    )
                )
                .mappings()
                .all()
            )
            tracking = {str(row["judgment_id"]): dict(row) for row in tracking_rows}
            event_rows = (
                (
                    await read_session.execute(
                        _text(
                            "SELECT event_id, judgment_id, kind, bar_open_at, bar_open_ms, "
                            "bar_close_at, bar_high_text, bar_low_text, bar_close_text, "
                            "price_source, detail_json, rule_version, observed_at "
                            "FROM tw_judgment_event WHERE opportunity_id = :oid "
                            f"AND instrument_id = :iid AND horizon = :hz{judgment_filter} "
                            "ORDER BY COALESCE(bar_open_ms, 0), observed_at"
                        ),
                        params,
                    )
                )
                .mappings()
                .all()
            )
            events = [dict(row) for row in event_rows]
    except Exception as exc:  # noqa: BLE001 —— 读失败必须显式标注，不冒充空事实
        return {
            "availability": "unavailable",
            "error": str(exc),
            "tracking": tracking,
            "events": [],
            "terminal_kinds": [],
            "backlog": {"unchecked_judgments": len(judgments)},
        }
    terminal_kinds = sorted({str(item["kind"]) for item in events if item.get("kind")})
    unchecked = [
        str(row.get("judgment_id"))
        for row in judgments
        if (tracking.get(str(row.get("judgment_id"))) or {}).get("status") not in {"terminal"}
    ]
    return {
        "availability": "ready",
        "error": None,
        "tracking": tracking,
        "events": events,
        "terminal_kinds": terminal_kinds,
        # 还有多少条判断尚未到终态（前端可据此显示"仍在跟踪"，不是"没结论"）。
        "backlog": {"unchecked_judgments": len(unchecked)},
    }


def _judgment_chain(judgments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """修订链视图：每条判断的版本序 + 指向前版的链接 + 变更性质。

    只从**已留存的行**派生（不重算、不合并）：``revision_kind='substantive'``
    的行可通过 ``prior_judgment_id`` 追到上一版条件；``republished`` 表示条件
    未变、只是新快照。
    """
    chain: list[dict[str, Any]] = []
    total = len(judgments)
    for index, row in enumerate(judgments):
        chain.append(
            {
                "judgment_id": row.get("judgment_id"),
                "snapshot_id": row.get("snapshot_id"),
                "published_at": row.get("published_at"),
                "as_of": row.get("as_of"),
                "state": row.get("state"),
                "direction": row.get("direction"),
                "setup": row.get("setup"),
                # 1 = 最早留存的版本（列表是倒序，所以最早的在末尾）。
                "version": total - index,
                "revision_kind": row.get("revision_kind"),
                "prior_judgment_id": row.get("prior_judgment_id"),
                "content_sha256": row.get("content_sha256"),
            }
        )
    return chain


# ---------------------------------------------------------------------------
# U2 研究计划闭环：保存 → 读回 → 预留 → 释放
# ---------------------------------------------------------------------------
#
# 硬约束（这些是合同，不是可选优化）：
#
# 1. **研究计划不是实账订单**：响应固定带 ``research_only=true`` 与
#    ``execution_authority="none"``，绝不出现成交/持仓盈亏字段。
# 2. **幂等**：同 ``idempotency_key`` + 同 payload → 重放原回执（不新建行、无副作用）；
#    同 key + 不同 payload → 409，零副作用。
# 3. **冻结条件可读回**：入场区/保护止损/目标/费用口径保存时落库，读回逐字段一致；
#    否则用户无法复核"当初为什么这样算"。
# 4. **几何非法必须显式拒绝**：不静默调整价位（下调止损、上移目标都是在伪造条件）。
# 5. **预算版本冲突零副作用**：期望口径与当前不符时，不写计划、不写预算事实。
# 6. 金额/价格/数量全部 ``Decimal``，时间全部 UTC。

#: 计划几何拒因（稳定机器码；前端按码渲染，不翻译成市场方向）。
_PLAN_GEOMETRY_REASONS: dict[str, str] = {
    "plan_geometry_required": "入场区上下沿与保护止损必填（研究计划必须冻结完整条件）。",
    "plan_geometry_entry_zone_inverted": "入场区下沿必须 <= 上沿。",
    "plan_geometry_stop_inside_entry_zone": "保护止损必须落在入场区之外（多头在下、空头在上）。",
    "plan_geometry_long_stop_not_below_entry": "多头计划的保护止损必须低于入场区下沿。",
    "plan_geometry_short_stop_not_above_entry": "空头计划的保护止损必须高于入场区上沿。",
    "plan_geometry_target_not_beyond_entry": "目标价必须落在入场方向的有利一侧。",
    "plan_geometry_targets_unordered": "目标价必须由近到远排列（多头升序、空头降序）。",
    "plan_direction_required": "direction 必须是 long 或 short。",
}


def _plan_decimal(value: Any, *, field: str) -> Decimal:
    """把请求里的价格/金额解析为精确 Decimal；float/bool/非有限值一律 400。

    单独一个函数的理由：同一套拒绝语义被 amount / 入场区 / 止损 / 目标 / 费用
    共用，散落成 5 份会让其中一份悄悄接受 float。
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_amount_invalid",
                "message": f"{field} 必须是十进制字符串；不允许 float（精度不可核验）。",
                "field": field,
            },
        )
    if isinstance(value, Decimal):
        parsed = value
    else:
        try:
            parsed = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "plan_amount_invalid",
                    "message": f"{field} 不是合法十进制数：{value!r}。",
                    "field": field,
                },
            ) from None
    if not parsed.is_finite():
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_amount_invalid",
                "message": f"{field} 必须是有限数。",
                "field": field,
            },
        )
    return parsed


def _plan_required_decimal(payload: dict[str, Any], name: str) -> Decimal:
    raw = payload.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_geometry_required",
                "message": _PLAN_GEOMETRY_REASONS["plan_geometry_required"],
                "field": name,
            },
        )
    return _plan_decimal(raw, field=name)


def _plan_targets(payload: dict[str, Any]) -> list[Decimal]:
    raw = payload.get("targets")
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_amount_invalid",
                "message": "targets 必须是十进制字符串数组。",
                "field": "targets",
            },
        )
    return [_plan_decimal(item, field=f"targets[{index}]") for index, item in enumerate(raw)]


def _validate_plan_geometry(
    *,
    direction: str,
    entry_low: Decimal,
    entry_high: Decimal,
    stop: Decimal,
    targets: list[Decimal],
) -> None:
    """校验计划价格几何；非法即抛 400 + 稳定原因码，**绝不静默调整**。

    多头：``stop < entry_low <= entry_high < target₁ < target₂ ...``；空头镜像。
    这些条件保证：

    - 止损真的在风险侧（否则"风险"为负，数量求解会得出无意义的放大）；
    - 目标真的在有利侧（否则收益风险比是负数）；
    - 目标有序（否则"第一目标"取决于数组顺序，不可回放）。
    """
    if direction not in ("long", "short"):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_direction_required",
                "message": _PLAN_GEOMETRY_REASONS["plan_direction_required"],
            },
        )
    if entry_low > entry_high:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_geometry_entry_zone_inverted",
                "message": _PLAN_GEOMETRY_REASONS["plan_geometry_entry_zone_inverted"],
                "entry_zone_low": str(entry_low),
                "entry_zone_high": str(entry_high),
            },
        )
    if entry_low <= stop <= entry_high:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_geometry_stop_inside_entry_zone",
                "message": _PLAN_GEOMETRY_REASONS["plan_geometry_stop_inside_entry_zone"],
                "protective_stop": str(stop),
            },
        )
    if direction == "long":
        if stop >= entry_low:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "plan_geometry_long_stop_not_below_entry",
                    "message": _PLAN_GEOMETRY_REASONS["plan_geometry_long_stop_not_below_entry"],
                    "protective_stop": str(stop),
                    "entry_zone_low": str(entry_low),
                },
            )
        beyond = [value for value in targets if value <= entry_high]
        ordered = all(left < right for left, right in zip(targets, targets[1:], strict=False))
    else:
        if stop <= entry_high:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "plan_geometry_short_stop_not_above_entry",
                    "message": _PLAN_GEOMETRY_REASONS["plan_geometry_short_stop_not_above_entry"],
                    "protective_stop": str(stop),
                    "entry_zone_high": str(entry_high),
                },
            )
        beyond = [value for value in targets if value >= entry_low]
        ordered = all(left > right for left, right in zip(targets, targets[1:], strict=False))
    if beyond:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_geometry_target_not_beyond_entry",
                "message": _PLAN_GEOMETRY_REASONS["plan_geometry_target_not_beyond_entry"],
                "targets": [str(value) for value in beyond],
            },
        )
    if not ordered:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_geometry_targets_unordered",
                "message": _PLAN_GEOMETRY_REASONS["plan_geometry_targets_unordered"],
                "targets": [str(value) for value in targets],
            },
        )


def _plan_costs(payload: dict[str, Any]) -> dict[str, str]:
    """解析费用口径（字段名与 ``budget.CostModel`` 一致）。

    未提供 → 空 dict（= 零成本模型，符合"显式零成本允许"）。提供时未知键 400：
    静默忽略会让用户以为"我设了滑点"，实际按 0 计算。
    """
    from app.services.trading_workspace.budget import CostModel

    raw = payload.get("costs")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_amount_invalid",
                "message": "costs 必须是对象。",
                "field": "costs",
            },
        )
    known = set(CostModel.__dataclass_fields__)
    unknown = sorted(set(raw) - known)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_costs_unknown_field",
                "message": f"costs 含未知字段 {unknown}；支持 {sorted(known)}。",
                "unknown_fields": unknown,
            },
        )
    parsed: dict[str, str] = {}
    for key in sorted(raw):
        value = _plan_decimal(raw[key], field=f"costs.{key}")
        if value < 0:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "plan_amount_invalid",
                    "message": f"costs.{key} 不能为负。",
                    "field": f"costs.{key}",
                },
            )
        parsed[key] = str(value)
    # 构造一次 CostModel：让 budget 层自己的校验成为唯一真源，不在这里重写一遍。
    CostModel(**{key: Decimal(value) for key, value in parsed.items()})
    return parsed


def _plan_geometry_basis(
    *,
    direction: str,
    entry_low: Decimal,
    entry_high: Decimal,
    stop: Decimal,
    targets: list[Decimal],
    published_trigger: dict[str, Any],
    published_invalidation: dict[str, Any],
    published_targets: list[Any],
) -> dict[str, str]:
    """逐字段说明提交的几何**来自哪里**：``published`` / ``user_assumption`` / ``unknown``。

    为什么需要它（2026-11-22 审计）：

    ``geometry_frozen`` 只回答"这些值是否已落库、能否原样读回"，不回答"它们是否
    来自已发布判断"。两者混为一谈时，客户端自己算出来的目标会被呈现成和发布体里
    的入场区、止损同等权威的冻结条件——页面上就出现"已保存计划的目标 80444…"与
    "没有已确认的结构目标位，不能建立"并存的矛盾画面。

    契约 C56/G14 禁止把目标人为挂到入场价外侧来凑出可核算计划。本函数不做价值
    判断（用户当然可以做研究假设），只把**来源如实标注**，让 UI 能说清哪一项是
    发布事实、哪一项是用户假设。
    """

    def _match(submitted: Decimal, published: Any) -> str:
        if published is None:
            return "user_assumption"
        try:
            return "published" if Decimal(str(published)) == submitted else "user_assumption"
        except (InvalidOperation, ValueError):
            # 发布体里的值不可解析：不猜，标 unknown。
            return "unknown"

    basis = {
        "entry_zone_low": _match(entry_low, published_trigger.get("entry_zone_low")),
        "entry_zone_high": _match(entry_high, published_trigger.get("entry_zone_high")),
        "protective_stop": _match(stop, published_invalidation.get("protective_stop")),
    }
    # 目标：发布体可能给出 0 个、1 个或多个。整体比序列（顺序也算冻结条件）。
    published_order: list[Decimal] = []
    for value in published_targets:
        try:
            published_order.append(Decimal(str(value)))
        except (InvalidOperation, ValueError):
            published_order = []
            break
    if not published_order:
        basis["targets"] = "user_assumption" if targets else "unknown"
    elif published_order == list(targets):
        basis["targets"] = "published"
    else:
        basis["targets"] = "user_assumption"
    basis["direction"] = (
        "published"
        if str(published_trigger.get("direction") or "").lower() == direction
        else "user_assumption"
    )
    return basis


def _plan_budget_payload(state: Any) -> dict[str, Any] | None:
    """预算现状 → 对外载荷（Decimal 字符串；未声明返回 None，不填 0）。"""
    if state is None:
        return None
    return {
        "scope_key": state.scope_key,
        "horizon": state.horizon,
        "market": state.market,
        "total": str(state.total),
        "reserved_risk": str(state.reserved_risk),
        "reserved_margin": str(state.reserved_margin),
        "available_risk": str(state.available_risk),
        "available_margin": str(state.available_margin),
        "budget_version": state.budget_version,
        "declared_at": state.declared_at,
    }


@router.post(
    "/plans/budget",
    summary="声明研究预算总额（U2：预留的前置条件）",
    description=(
        "声明某个 (horizon, market) 作用域的研究假设资金总额；预留必须先有声明，"
        "绝不猜一个默认总额。总额与口径变化时覆盖声明（预算声明不是交易事实），"
        "已发生的预留/释放事实保留不变。"
    ),
    responses={
        200: {"description": "预算现状（含已占用与可用）"},
        400: {"description": "级别未知/总额非法"},
        409: {"description": "预算口径不符"},
    },
)
async def declare_workspace_plan_budget(
    payload: dict[str, Any],
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """U2 预算声明：让"可用预算"有可核验来源，而不是凭空一个数字。"""
    from app.services.trading_workspace.budget import BUDGET_VERSION
    from app.services.trading_workspace.publication import PlanConflict, PlanStore

    horizon = str(payload.get("horizon") or "").strip()
    market = str(payload.get("market") or "crypto").strip().lower()
    if payload.get("total") is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "plan_budget_invalid", "message": "total 必填（十进制字符串）。"},
        )
    total = _plan_decimal(payload.get("total"), field="total")
    expected_version = payload.get("budget_version")
    if expected_version is not None and str(expected_version) != BUDGET_VERSION:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "plan_budget_version_mismatch",
                "message": f"预算口径已更新（当前 {BUDGET_VERSION}），请按新口径重试。",
                "current_budget_version": BUDGET_VERSION,
            },
        )
    plan_store = PlanStore(_refresh_service().store)
    await plan_store.ensure_schema()
    try:
        state = await plan_store.declare_budget(
            horizon=horizon, market=market, total=total, budget_version=BUDGET_VERSION
        )
    except PlanConflict as exc:
        raise HTTPException(
            status_code=400, detail={"code": exc.code, "message": exc.message, **exc.extra}
        ) from None
    return _plan_budget_payload(state) or {}


async def _verify_trigger_for_plan(
    write_session,
    *,
    instrument_id: str,
    interval: str,
    expected_view: str,
    snapshot_id: str,
    opportunity_id: str,
) -> None:
    """Recheck the published path against the bounded archive before saving or reserving."""
    from sqlalchemy import text as _text

    from app.services.trading_workspace.publication import PlanConflict

    # The read DTO is not authority for writes. Recheck the current head and
    # full bounded archive identity inside the same writer txn as the plan change.
    published = (
        (
            await write_session.execute(
                _text(
                    "SELECT p.body_json, p.body_sha256, h.view_key, h.input_version "
                    "FROM tw_publish_head h "
                    "JOIN tw_publication p ON p.pub_id=h.pub_id "
                    "WHERE p.snapshot_id=:snapshot_id AND h.view_key=:view_key "
                    "AND p.view_key=h.view_key AND p.input_version=h.input_version"
                ),
                {"snapshot_id": snapshot_id, "view_key": expected_view},
            )
        )
        .mappings()
        .first()
    )
    opportunity = verified_trigger_for_plan(
        published, snapshot_id=snapshot_id, opportunity_id=opportunity_id, view_key=expected_view
    )
    if opportunity is not None:
        count = opportunity["trigger_review"]["input_bar_count"]
        current = await _load_candles(write_session, instrument_id, interval, count)
        inputs_current = (
            _workspace_input_identity(current)[0] == published["input_version"]
            and _publication_covers_inputs(opportunity["trigger_review"], current, interval)
            and _freshness(current, interval=interval, now=datetime.now(UTC))["state"]
            == FRESHNESS_FRESH
        )
        checked = {"opportunities": [opportunity], "as_of": opportunity["trigger_review"]["as_of"]}
        await annotate_opportunity_reads(
            write_session,
            checked,
            snapshot_id=snapshot_id,
            view_key=published["view_key"],
            inputs_current=inputs_current,
        )
        if checked["opportunities"][0]["current_validity"]["status"] == "verified":
            return
    raise PlanConflict(
        "plan_current_validity_unverified",
        "该条件曾触发，但当前有效性未核验或已经终止，不能新建计划或预留预算。",
    )


@router.post(
    "/plans",
    summary="保存研究计划（U2：几何冻结 + 幂等 + 预算口径校验）",
    description=(
        "保存研究假设计划（非实账，`execution_authority=none`）。"
        "资格预检：instrument 身份 + 机会留存存在 + 金额为正 + 价格几何合法 + 预算版本显式。"
        "幂等：同 idempotency_key 同 payload 重放原回执；不同 payload 409（零副作用）。"
        "几何非法（入场区倒置/止损在入场区内/多头止损不在下方/目标不在有利侧）"
        "一律 400 + 稳定原因码，不静默调整价位。"
        "历史triggered的新计划须在同一writer事务内复核当前头、完整行情输入及触发路径证明；"
        "无证明/来源过期/输入变化/后续终止返回409 plan_current_validity_unverified。"
        "新计划与原判断的市场、标的、周期或所传 episode_id 不一致返回409 plan_scope_mismatch。"
        "省略 episode_id 时使用原判断的记录。"
        "已结束的非 triggered 判断返回409 plan_opportunity_terminal。"
        "相同幂等键的既有合法计划仍重放，不改写历史事实。"
    ),
    responses={
        200: {"description": "计划回执（含 plan_id / 冻结条件 / 重放标记）"},
        400: {"description": "缺参/金额非法/几何非法/费用字段未知"},
        409: {"description": "身份缺失/归属不符/机会不存在或已结束/未核验/幂等键冲突/预算口径不符"},
    },
)
async def create_workspace_plan(
    payload: dict[str, Any],
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """U2 保存：几何校验 + 幂等键 + 资格预检 + 单行写。"""
    from sqlalchemy import text as _text

    from app.services.trading_workspace.budget import BUDGET_VERSION
    from app.services.trading_workspace.publication import PlanConflict, PlanStore
    from app.services.trading_workspace.publication import _canonical_json as _canon
    from app.services.trading_workspace.publication import plan_decimal_text as _dec_text
    from app.services.trading_workspace.publication import plan_payload_digest as _digest

    instrument_id = str(payload.get("instrument_id") or "").strip()
    horizon = str(payload.get("horizon") or "daily").strip()
    opportunity_id = str(payload.get("opportunity_id") or "").strip()
    snapshot_id = str(payload.get("snapshot_id") or "").strip()
    idempotency_key = str(payload.get("idempotency_key") or "").strip()
    market = str(payload.get("market") or "crypto").strip().lower()
    direction = str(payload.get("direction") or "").strip().lower()
    expected_budget_version = payload.get("expected_budget_version")

    if not instrument_id or not opportunity_id or not snapshot_id or not idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_fields_required",
                "message": "instrument_id/opportunity_id/snapshot_id/idempotency_key 必填。",
            },
        )
    if direction not in ("long", "short"):
        # 几何校验按方向分支，方向缺失时不能默认按多头解释。
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_direction_required",
                "message": _PLAN_GEOMETRY_REASONS["plan_direction_required"],
            },
        )
    amount = _plan_decimal(payload.get("amount"), field="amount")
    if amount <= 0:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "plan_amount_invalid",
                "message": "amount 必须为正数（十进制字符串）。",
                "field": "amount",
            },
        )
    entry_low = _plan_required_decimal(payload, "entry_zone_low")
    entry_high = _plan_required_decimal(payload, "entry_zone_high")
    stop = _plan_required_decimal(payload, "protective_stop")
    targets = _plan_targets(payload)
    _validate_plan_geometry(
        direction=direction,
        entry_low=entry_low,
        entry_high=entry_high,
        stop=stop,
        targets=targets,
    )
    costs = _plan_costs(payload)
    # 预算口径：显式给出且不等于当前口径 → 在写任何行之前拒绝（CE4 零副作用）。
    if expected_budget_version is not None and str(expected_budget_version) != BUDGET_VERSION:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "plan_budget_version_mismatch",
                "message": f"预算口径已更新（当前 {BUDGET_VERSION}），请按新口径重算后重试。",
                "current_budget_version": BUDGET_VERSION,
            },
        )

    # 幂等摘要覆盖全部冻结条件（不只是金额）：改止损但金额不变必须判为不同 payload。
    # 金额统一走 plan_decimal_text：同值不同写法（"1000" / "1000.0"）必须哈希相同。
    digest = _digest(
        {
            "instrument_id": instrument_id,
            "market": market,
            "horizon": horizon,
            "opportunity_id": opportunity_id,
            "snapshot_id": snapshot_id,
            "direction": direction,
            "amount": _dec_text(amount),
            "entry_zone_low": _dec_text(entry_low),
            "entry_zone_high": _dec_text(entry_high),
            "protective_stop": _dec_text(stop),
            "targets": [_dec_text(value) for value in targets],
            "costs": costs,
            "expected_budget_version": str(expected_budget_version or ""),
        }
    )

    # 资格预检：instrument 身份 + 机会留存存在（读操作，不写库）。
    instrument = await _instrument_contract(session, market, instrument_id)
    if instrument is None and market in {"crypto", "traditional"}:
        # Distinguish an existing instrument in the wrong market from a missing
        # identity. Only the original market can authorize a new plan.
        other_market = "traditional" if market == "crypto" else "crypto"
        instrument = await _instrument_contract(session, other_market, instrument_id)
    if instrument is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "instrument_identity_incomplete",
                "message": "标的身份缺失，不能建计划。",
            },
        )
    store = _refresh_service().store
    plan_store = PlanStore(store)
    await plan_store.ensure_schema()
    async with store.database.session() as read_session:
        judged = (
            (
                await read_session.execute(
                    _text(
                        "SELECT trigger_json, invalidation_json, targets_json, direction, state "
                        "FROM tw_judgment WHERE opportunity_id = :oid "
                        "AND snapshot_id = :snap LIMIT 1"
                    ),
                    {"oid": opportunity_id, "snap": snapshot_id},
                )
            )
            .mappings()
            .first()
        )
    if judged is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "plan_opportunity_not_published",
                "message": "机会无已发布留存，不能建计划（先等发布成功）。",
            },
        )

    # 几何来源如实标注（见 ``_plan_geometry_basis``）：发布体给的价位记
    # ``published``，客户端自己填的记 ``user_assumption``。这一步不拒绝请求，
    # 只让"这条计划的目标是我自己算的"这件事可审计、可在页面上说清楚。
    def _frozen_json(raw: Any) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            parsed = json.loads(str(raw))
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    published_trigger = _frozen_json(judged.get("trigger_json"))
    published_invalidation = _frozen_json(judged.get("invalidation_json"))
    published_targets_raw = judged.get("targets_json")
    try:
        published_targets = json.loads(str(published_targets_raw)) if published_targets_raw else []
    except (TypeError, ValueError):
        published_targets = []
    if not isinstance(published_targets, list):
        published_targets = []
    if not published_targets:
        single = published_trigger.get("target")
        published_targets = [single] if single is not None else []
    published_trigger = {**published_trigger, "direction": judged.get("direction")}
    geometry_basis = _plan_geometry_basis(
        direction=direction,
        entry_low=entry_low,
        entry_high=entry_high,
        stop=stop,
        targets=targets,
        published_trigger=published_trigger,
        published_invalidation=published_invalidation,
        published_targets=published_targets,
    )

    profile, interval = _profile_for(market, horizon)
    expected_view = f"{instrument_id}|{horizon}|{profile.profile_id}"

    async def validate_new_plan(write_session, state):
        if instrument.market.value != market:
            raise PlanConflict("plan_scope_mismatch", "所选市场与标的目录不一致。")
        if state == "triggered":
            await _verify_trigger_for_plan(
                write_session,
                instrument_id=instrument_id,
                interval=interval,
                expected_view=expected_view,
                snapshot_id=snapshot_id,
                opportunity_id=opportunity_id,
            )

    try:
        row, replayed = await plan_store.save_plan(
            idempotency_key=idempotency_key,
            payload_digest=digest,
            validate_new_plan=validate_new_plan,
            fields={
                "oid": opportunity_id,
                "snap": snapshot_id,
                "iid": instrument_id,
                "market": market,
                "view_key": expected_view,
                "episode": str(payload.get("episode_id") or "").strip(),
                "hz": horizon,
                "direction": direction,
                "amount": _dec_text(amount),
                "entry_low": _dec_text(entry_low),
                "entry_high": _dec_text(entry_high),
                "stop": _dec_text(stop),
                "basis": _canon(geometry_basis),
                # 目标/费用按规范化 Decimal 文本存：读回的字符串与保存时一致，
                # 且不会因为 SQLite 亲和变成 float。
                "targets": _canon([_dec_text(value) for value in targets]) if targets else None,
                "costs": _canon(
                    {key: _dec_text(value, field=f"costs.{key}") for key, value in costs.items()}
                )
                if costs
                else None,
                "expected": str(expected_budget_version or ""),
                "budget": BUDGET_VERSION,
            },
        )
    except PlanConflict as exc:
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": exc.message, **exc.extra}
        ) from None
    return {**row, "replayed": replayed}


@router.get(
    "/plans",
    summary="列出研究计划（U2：页面重载后重新发现已保存计划）",
    description=(
        "**只读**：不保存、不预留/释放、不建表、不加列、不写任何行。"
        "按作用域列出研究计划摘要，最新在前（`created_at DESC, plan_id DESC`）。"
        "作用域由 `instrument_id` + `horizon` 必选，`market` / `opportunity_id` / `status` "
        "可选等值过滤——绝不跨标的、跨级别或（显式给出 `market` 时）跨市场返回。"
        "表不存在或从未保存过计划时返回 `plans=[]` + `total=0`（不是 500）："
        "前端据此渲染诚实的空态。旧库缺 U2 列时退化为旧列集合，老行带 "
        "`geometry_frozen=false`（升级前保存、未冻结几何），绝不补 0 或猜价位。"
    ),
    responses={
        200: {"description": "计划摘要列表 + 作用域内匹配总数 + 实际生效的 scope"},
    },
)
async def list_workspace_plans(
    instrument_id: str = Query(..., description="标的 id（必填；未知标的返回空列表）"),
    horizon: str = Query(..., description="交易级别（必填；weekly/daily/h4）"),
    opportunity_id: str | None = Query(None, description="可选：只列该机会下的计划"),
    status: Literal["draft", "reserved", "released"] | None = Query(
        None, description="可选：只列该状态的计划"
    ),
    market: str | None = Query(
        None,
        description=(
            "可选：crypto / traditional。省略时不按市场过滤（同一 instrument_id 理论上"
            "只属于一个市场；显式给出才做市场隔离）。"
        ),
    ),
    limit: int = Query(20, ge=1, le=100, description="最多返回条数（1–100，默认 20）"),
    offset: int = Query(0, ge=0, le=2147483647, description="跳过排在前面的计划数"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """U2 列表：让页面重载后能发现"本会话之外"已保存的计划。

    语义要点（都是"不伪造"的硬约束）：

    - **只读**：不调用 ``ensure_schema()``——建表/加列是保存路径的职责（AGENTS
      §九.3 的同类约束）。表不存在 = 确实没有计划 = 空列表，不是 500。
    - **作用域严格**：``instrument_id`` 与 ``horizon`` 是精确等值过滤；``total``
      是**作用域内匹配总数**（不受 ``limit`` 截断），调用方据此判断是否被截断。
    - **摘要字段来自单条 GET 的同一投影**（``PlanStore.plan_summary`` 包
      ``plan_row_to_dict``）：同名字段逐字段相同，金额保持 Decimal 文本原文。
    - **排序确定**：``created_at DESC, plan_id DESC``（``plan_id`` 是主键，全序），
      重复调用结果稳定。
    """
    from app.services.trading_workspace.publication import PlanStore

    plan_store = PlanStore(_refresh_service().store)
    result = await plan_store.list_plans(
        instrument_id=instrument_id,
        horizon=horizon,
        market=market,
        opportunity_id=opportunity_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {
        "plans": result["plans"],
        "total": result["total"],
        # 实际生效的过滤条件（回显规范化后的值，便于调用方核对作用域）。
        "scope": {
            "instrument_id": str(instrument_id or "").strip(),
            "horizon": str(horizon or "").strip(),
            "market": str(market or "").strip().lower() or None,
            "opportunity_id": str(opportunity_id or "").strip() or None,
            "status": str(status or "").strip().lower() or None,
            "limit": limit,
            "offset": offset,
        },
    }


@router.get(
    "/plans/{plan_id}",
    summary="读回研究计划（冻结条件原样返回）",
    responses={
        200: {"description": "计划原文：入场区/保护止损/目标/费用/预算口径"},
        404: {"description": "计划不存在"},
    },
)
async def read_workspace_plan(
    plan_id: str,
    include_budget_entries: bool = Query(False, description="包含原始预留与释放记录"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """U2 读回：冻结条件与规则版本不变（不是重新计算出来的近似值）。"""
    from app.services.trading_workspace.publication import PlanStore

    plan_store = PlanStore(_refresh_service().store)
    row = await plan_store.read_plan(plan_id, include_budget_entries=include_budget_entries)
    if row is None:
        raise HTTPException(
            status_code=404, detail={"code": "plan_not_found", "message": f"无计划 {plan_id}"}
        )
    return row


@router.post(
    "/plans/{plan_id}/reserve",
    summary="预留计划预算（U2：版本并发校验 + 幂等）",
    description=(
        "draft → reserved，并追加一条 append-only 预留事实（风险额/保证金各自 Decimal）。"
        "首次预留在写入时复核原判断。判断已结束、触发证明失效、版本不符或额度不足均拒绝。"
        "重复预留重放原行，不双扣。已释放的额度不计入当前占用。"
        "可选 body: {expected_budget_version, risk_amount, margin_amount}；"
        "缺省时风险额与保证金均取计划金额（研究口径，响应里 budget_after 可核验）。"
    ),
    responses={
        200: {"description": "预留成功或幂等重放（含 budget_after）"},
        400: {"description": "风险或保证金金额格式无效"},
        404: {"description": "计划不存在"},
        409: {"description": "原判断或当前有效性未核验、版本不匹配、状态冲突、预算未声明或不足"},
    },
)
async def reserve_workspace_plan(
    plan_id: str,
    payload: dict[str, Any] | None = None,
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """U2 预留：预算版本并发校验 + 状态机推进 + 预算事实追加。"""
    from app.services.trading_workspace.publication import (
        PlanBudgetExhausted,
        PlanConflict,
        PlanStore,
    )

    body = payload if isinstance(payload, dict) else {}
    plan_store = PlanStore(_refresh_service().store)
    await plan_store.ensure_schema()

    row = await plan_store.read_plan(plan_id)
    if row is None:
        raise HTTPException(
            status_code=404, detail={"code": "plan_not_found", "message": f"无计划 {plan_id}"}
        )
    # 预留额度：显式入参优先；缺省按计划金额（研究口径，账面可核验）。
    risk_amount = body.get("risk_amount")
    margin_amount = body.get("margin_amount")
    if risk_amount is None:
        risk_amount = row.get("amount")
    if margin_amount is None:
        margin_amount = row.get("amount")
    profile, interval = _profile_for(row["market"], row["horizon"])
    expected_view = f"{row['instrument_id']}|{row['horizon']}|{profile.profile_id}"

    async def validate_reservation(write_session, state):
        if state == "triggered":
            await _verify_trigger_for_plan(
                write_session,
                instrument_id=row["instrument_id"],
                interval=interval,
                expected_view=expected_view,
                snapshot_id=row["snapshot_id"],
                opportunity_id=row["opportunity_id"],
            )

    try:
        result = await plan_store.reserve_plan(
            plan_id=plan_id,
            view_key=expected_view,
            validate_current=validate_reservation,
            expected_budget_version=body.get("expected_budget_version"),
            risk_amount=_plan_decimal(risk_amount, field="risk_amount"),
            margin_amount=_plan_decimal(margin_amount, field="margin_amount"),
        )
    except PlanBudgetExhausted as exc:
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": exc.message, **exc.extra}
        ) from None
    except PlanConflict as exc:
        status_code = 404 if exc.code == "plan_not_found" else 409
        raise HTTPException(
            status_code=status_code, detail={"code": exc.code, "message": exc.message, **exc.extra}
        ) from None
    budget = await plan_store.read_budget(
        horizon=str(result["horizon"]), market=str(result.get("market") or "crypto")
    )
    return {**result, "budget_after": _plan_budget_payload(budget)}


@router.post(
    "/plans/{plan_id}/release",
    summary="释放计划预留（U2：幂等 + 精确退还）",
    description=(
        "reserved → released，并追加一条 append-only 释放事实；退还金额精确等于该计划"
        "已记的预留事实（不是重新计算、不取入参）。重复释放 → 重放原行，不双退。"
        "draft（从未预留）→ 409，不产生无来源的退还。"
    ),
    responses={
        200: {"description": "释放成功或已释放（幂等，含 budget_after）"},
        404: {"description": "计划不存在"},
        409: {"description": "未预留不能释放/状态不一致"},
    },
)
async def release_workspace_plan(
    plan_id: str,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """U2 释放：幂等（已 released 返回原行），不虚构成交盈亏。"""
    from app.services.trading_workspace.publication import PlanConflict, PlanStore

    plan_store = PlanStore(_refresh_service().store)
    await plan_store.ensure_schema()
    try:
        result = await plan_store.release_plan(plan_id=plan_id)
    except PlanConflict as exc:
        status_code = 404 if exc.code == "plan_not_found" else 409
        raise HTTPException(
            status_code=status_code, detail={"code": exc.code, "message": exc.message, **exc.extra}
        ) from None
    budget = await plan_store.read_budget(
        horizon=str(result["horizon"]), market=str(result.get("market") or "crypto")
    )
    return {**result, "budget_after": _plan_budget_payload(budget)}


async def _local_periods(session, instrument, horizons) -> dict[str, Any]:
    """Probe each period without starting jobs, fetching a feed or building analysis."""
    now = datetime.now(UTC)
    result = {}
    details = {}
    for horizon, (profile_id, interval) in horizons.items():
        # Each freshness limit is one interval + 120s. Allow for a forming
        # tail and the previous close during the provider publication grace.
        rows = await _load_candles(session, instrument.instrument_id, interval, 3)
        closed = [
            row
            for row in rows
            if _row_ts_ms(row) is not None
            and (
                _row_field(row, "created_at") is not None
                or _row_field(row, "closed_confirmed_at") is not None
            )
            and verified_closed_row(row, bar_interval=interval, cutoff=now)
        ]
        sample = closed[-1] if closed else None
        source, structure_reason = history_capability(
            _history_identity(instrument, interval),
            source=_row_source(sample) if sample is not None else None,
        )
        freshness = _freshness(closed, interval=interval, now=now)
        if freshness["state"] == FRESHNESS_FRESH:
            path, reason = "archive", None
        else:
            reason = (
                GAP_CANDLE_STALE
                if closed
                else (GAP_CANDLE_PROVISIONAL if rows else "no_closed_candles")
            )
            key = f"{instrument.instrument_id}|{horizon}|{profile_id}"
            published = session is not None and await _published_head_exists(key)
            path = "published" if published else "unavailable"
        result[horizon] = path != "unavailable"
        details[horizon] = {
            "path": path,
            "structure_source": source,
            **({"reason": reason} if reason else {}),
            **({"structure_reason": structure_reason} if structure_reason else {}),
        }
    if not all(result.values()):
        result["reason"] = "no_closed_candles"
    result["local_periods"] = details
    return result


async def _traditional_capabilities(session, instrument_id: str) -> dict[str, Any]:
    """A usable archive, published head or verified refresh path permits a GET.

    A capability authorizes reading the view only. The ordinary tracked job
    must still verify each candle and publish before there is a market result.
    """
    unavailable = {"weekly": False, "daily": False}
    if instrument_id not in _TRADITIONAL_FIRST_BATCH or session is None:
        return {**unavailable, "reason": "traditional_instrument_not_onboarded"}
    instrument = await _instrument_contract(session, "traditional", instrument_id)
    if not instrument or instrument.venue.lower() != "okx" or instrument.product != "spot":
        return {**unavailable, "reason": "traditional_instrument_not_onboarded"}

    if settings.research_external_reads_enabled:
        catalog = await session.get(CatalogInstrument, instrument_id)
        if catalog is not None and verified_spot_listing(catalog):
            return {"weekly": True, "daily": True}

    return await _local_periods(session, instrument, _TRADITIONAL_HORIZONS)


@router.get(
    "/versions",
    summary="口径版本 + 能力清单",
    description=(
        "前端先探测能力再请求机会视图，避免用 409 探测污染 console。能力反映实例实际可产性。"
        "无外部采集路径时，local_periods 逐周期标明可用本地收盘、仅有已发布版本或不可用。"
        "可采集的 Gate 合约和 OKX 现货空库可发起"
        "跟踪任务，周期可读不表示已经发布或具备交易条件。"
        "已移除的 Crypto 标的各周期均不可用，原因码为 instrument_retired。"
    ),
    responses={
        200: {"description": "版本与 crypto/traditional 能力清单"},
    },
)
async def read_workspace_versions(
    market: str = Query("crypto", description="crypto / traditional"),
    instrument_id: str | None = Query(
        None,
        description=(
            "标的 id；省略时按 market 取默认值（crypto=btc-usdt-perp，"
            "traditional=xaut-usdt）。不能全站共用 crypto 默认值。"
        ),
    ),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """口径版本 + 能力清单（前端据此决定是否请求机会视图）。

    能力清单避免前端用「先请求再吃 409」的方式探测：浏览器会把 409 记成
    console error，污染页面门禁（AGENTS §六.1 要求 console 0 错误）。

    能力必须反映**当前实例的实际可产性**，而不是静态声明：
    - traditional：首批仅 XQQQ-USDT/XAUT-USDT（C71，不等 NYSE 日历），且需
      具备目录身份及当前周期的本地读数或可核验的 OKX 采集路径；
    - crypto 的 `weekly/daily/h4`：需完整身份。允许外部读取的 Gate 合约可从空库开始。
      本地模式分周期核验收盘覆盖和已发布版本。structure_source 沿用日线口径。
      instruments.crypto 只表示工作区导航范围，不能据此判断行情是否就绪。
    - crypto 的 `structure_source`：另外要求这些归档行能被装配成研究序列（来源已
      登记、单位可显式映射、接收时刻可核验）。**结构能力不足不影响行情可用性**：
      此时 `structure_source="unconfirmed"` + `structure_reason`，前端继续渲染真实
      行情，只是不产机会——绝不用示例合同顶掉可核验的行情（AGENTS §九.1）。

    ``structure_source`` 是**真实值**（``swing_bridge`` / ``unconfirmed``），来自
    ``history_assembly.history_capability``——它只做能力探测，不装配、不计算、不写库。
    """
    market_key = (market or "crypto").strip().lower()
    if market_key not in _DEFAULT_INSTRUMENT_BY_MARKET:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "market_unsupported",
                "message": f"market 必须是 crypto 或 traditional，收到 {market!r}。",
            },
        )
    resolved_instrument = (instrument_id or "").strip() or _DEFAULT_INSTRUMENT_BY_MARKET[market_key]

    retired = resolved_instrument.lower() in RETIRED_CRYPTO_INSTRUMENT_IDS
    instrument = (
        None if retired else await _instrument_contract(session, "crypto", resolved_instrument)
    )
    crypto_reason: str | None = None
    structure_source = "unconfirmed"
    structure_reason: str | None = None
    durations: dict[str, int | None] = {}
    local: dict[str, Any] = {}
    if instrument is None:
        crypto_reason = "instrument_retired" if retired else "instrument_identity_incomplete"
        if resolved_instrument.lower() in US_STOCK_IDS:
            crypto_reason = "reference_only_instrument"
    else:
        can_refresh = (
            settings.research_external_reads_enabled
            and resolved_instrument in GATE_PERPETUALS
            and instrument.venue.lower() in {"gateio", "gate", "gateiofutures"}
        )
        if can_refresh:
            candles = await _load_candles(session, resolved_instrument, "1d", 3)
            now = datetime.now(UTC)
            sample = next(
                (
                    row
                    for row in reversed(candles)
                    if verified_closed_row(row, bar_interval="1d", cutoff=now)
                ),
                None,
            )
            structure_source, structure_reason = history_capability(
                _history_identity(instrument, "1d"),
                source=_row_source(sample) if sample is not None else None,
            )
        else:
            local = await _local_periods(session, instrument, _CRYPTO_HORIZONS)
            daily = local["local_periods"]["daily"]
            structure_source = daily["structure_source"]
            structure_reason = daily.get("structure_reason")
        for horizon, (_profile_id, interval) in _CRYPTO_HORIZONS.items():
            try:
                durations[horizon] = duration_ms_for_bar_interval(interval)
            except HistoryAssemblyError:  # pragma: no cover — 常量表与 profile 表失配
                durations[horizon] = None

    crypto_ready = crypto_reason is None
    traditional = await _traditional_capabilities(session, resolved_instrument)
    return {
        "service": SERVICE_VERSION,
        "setups": SETUP_RULES_VERSION,
        "features": FORMULA_VERSION,
        "projection": PROJECTION_VERSION,
        "history_assembly": HISTORY_ASSEMBLY_VERSION,
        "market": market_key,
        "instrument_id": resolved_instrument,
        # 前端在选择前就能列出该市场可选标的，不必先吃 409 才知道有哪些。
        "instruments": {
            "crypto": list(GATE_PERPETUALS),
            "traditional": sorted(_TRADITIONAL_FIRST_BATCH),
        },
        "capabilities": {
            "crypto": {
                "weekly": crypto_ready,
                "daily": crypto_ready,
                "h4": crypto_ready,
                **local,
                "structure_source": structure_source,
                "bar_interval_duration_ms": durations,
                **({"reason": crypto_reason} if crypto_reason else {}),
                **({"structure_reason": structure_reason} if structure_reason else {}),
            },
            "traditional": traditional,
        },
    }


# ---------------------------------------------------------------------------
# 环境摘要 + 事件（P11 阻断项 #2 接线：market_context / events 的首个生产消费者）
# ---------------------------------------------------------------------------

#: ``as_of`` 的两种来源：显式参数（可回放）或请求墙钟（实时视图）。
_AS_OF_QUERY = "query_parameter"
_AS_OF_WALL_CLOCK = "request_wall_clock"


def _parse_as_of(raw: str | None) -> tuple[datetime, str]:
    """解析 ``as_of``：naive 一律拒绝（不静默按 UTC 猜），缺省用请求墙钟并如实标注。"""
    if raw is None or not raw.strip():
        return datetime.now(UTC), _AS_OF_WALL_CLOCK
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "as_of_unparsable", "message": f"as_of 不是 ISO8601 时间：{raw!r}"},
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "as_of_timezone_required",
                "message": "as_of 必须带时区（如 2026-11-17T09:00:00Z），不按本地时区猜测。",
            },
        )
    return parsed.astimezone(UTC), _AS_OF_QUERY


async def _load_context_inputs(
    session: AsyncSession | None,
    *,
    instrument: Instrument,
    as_of: datetime,
    include_full_timeline: bool,
) -> context_adapter.ContextInputs:
    """装配三个只读批次（宏观观测 / 日历事件 / 媒体参考）。

    **不抓源、不写库**：三个 loader 都只读既有表；缺数据就返回空批次而不是补默认值。
    单独成函数以便测试注入构造记录（真实库在测试里不出现）。

    会话缺失时明确 503：环境上下文**不能**像可选证据那样降级成空（用户会把
    "没有环境"读成"环境无风险"），所以宁可报错。
    """
    if session is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "context_session_unavailable", "message": "数据库会话不可用。"},
        )
    news_limit = (
        context_adapter.EXPANDED_NEWS_LIMIT
        if include_full_timeline
        else context_adapter.DEFAULT_NEWS_LIMIT
    )
    readings = await context_adapter.load_macro_readings(session, as_of=as_of)
    events = await context_adapter.load_calendar_events(session, as_of=as_of)
    news = await context_adapter.load_news_references(
        session,
        instrument_id=instrument.instrument_id,
        asset=instrument.asset,
        as_of=as_of,
        limit=news_limit,
    )
    return context_adapter.ContextInputs(readings=readings, events=events, news=news)


@router.get(
    "/context",
    summary="工作区环境上下文（三组摘要 + 相关事件）",
    description=(
        "三组环境摘要（每组 ≤3 核心值）+ 相关工作区事件（≤3 条）。发布时钟不可核验不标 ready；"
        "as_of 之后可知的一律排除；无数据返回 availability=missing。"
    ),
    responses={
        200: {"description": "环境摘要 + 事件时间线"},
        400: {"description": "as_of 非法/缺时区"},
        409: {"description": "身份缺失/传统未接入"},
    },
)
async def read_workspace_context(
    market: str = Query("crypto"),
    horizon: str = Query("daily"),
    instrument_id: str | None = Query(
        None,
        description=(
            "标的 id；省略时按 market 取默认值（crypto=btc-usdt-perp，traditional=xaut-usdt）。"
        ),
    ),
    as_of: str | None = Query(None, description="ISO8601（带时区）；省略则用请求墙钟"),
    include_full_timeline: bool = Query(
        False, description="True 时下发窗口内全部事件与更多媒体参考（摘要仍 ≤3）"
    ),
    include_folded_values: bool = Query(False, description="True 时展开每组折叠项（原值+来源）"),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """工作区环境上下文：三组环境摘要（每组 ≤3 核心值）+ 相关工作区事件（≤3 条）。

    与 ``/opportunities`` 的分工：机会端点回答"现在能做什么"，本端点回答"环境如何、
    有哪些事件"。两者**不互相替代**，因此没有把 context 塞进机会响应（避免每次机会
    扫描都额外做一轮宏观/事件读库，也避免两个不同新鲜度的块共用一个 ``snapshot_id``）。

    诚实性合同（这些是硬约束，不是可选优化）：

    1. **发布时钟不可核验 ⇒ 不标 ready**：``available_at`` 只来自显式声明字段；
       生产库 ``indicator_observations`` 只有 ``observation_ts`` / ``inserted_at``，
       所以当全部读数都缺发布时钟时，块级 ``availability="missing"``，
       每个默认核心值 ``missing_reason="publication_clock_unverifiable"``、``value=None``
       ——**不填零、不冒充实时宏观**。
    2. **``as_of`` 之后可知的一律排除**（G-D03）：读数用 ``received_at``/``event_time``
       双重拒绝，事件用 ``version_at(as_of)`` 回放，新闻按 ``ts_event``/``ts_ingest`` 双过滤。
    3. **按 instrument 过滤**：媒体参考只来自 ``market_event_instruments`` 的已见证链接；
       时间线按 ``asset``（BTC 不收到股票专属结论）与显式 ``AssetImpactRule`` 收窄。
    4. **无数据 ⇒ ``availability="missing"`` + 原因**，不返回空成功也不返回 0。
    """
    profile, interval = _profile_for(market, horizon)
    instrument_id = (instrument_id or "").strip() or _DEFAULT_INSTRUMENT_BY_MARKET.get(
        market, _DEFAULT_INSTRUMENT_BY_MARKET["crypto"]
    )
    instrument = await _instrument_contract(session, market, instrument_id)
    if instrument is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "instrument_identity_incomplete",
                "message": (
                    f"标的 {instrument_id} 缺少交易工作区合同所需身份字段"
                    "（venue/product/乘数/日历）或市场不符，不能生成环境上下文。"
                ),
            },
        )
    _require_traditional_onboarded(market, instrument_id, instrument.venue)
    resolved_as_of, as_of_source = _parse_as_of(as_of)
    try:
        inputs = await _load_context_inputs(
            session,
            instrument=instrument,
            as_of=resolved_as_of,
            include_full_timeline=include_full_timeline,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — 明确 503，不静默空成功
        raise HTTPException(
            status_code=503,
            detail={
                "code": "context_inputs_unavailable",
                "message": f"环境上下文读取失败：{exc}",
            },
        ) from exc

    payload = context_adapter.build_context_payload(
        asset=instrument.asset,
        horizon=horizon,
        as_of=resolved_as_of,
        readings=inputs.readings,
        events=inputs.events,
        news=inputs.news,
        instrument_id=instrument.instrument_id,
        include_folded_values=include_folded_values,
        include_full_timeline=include_full_timeline,
    )
    payload["market"] = market
    payload["horizon"] = horizon
    payload["instrument_id"] = instrument.instrument_id
    payload["bar_interval"] = interval
    payload["profile_id"] = profile.profile_id
    payload["as_of_source"] = as_of_source
    payload["requested_as_of"] = as_of
    payload["summary_budget"] = {
        "core_values_per_group": context_adapter.CORE_VALUES_PER_GROUP,
        "events": context_adapter.EVENT_SUMMARY_LIMIT,
        "news_references": inputs.news.limit,
        "full_timeline_requested": include_full_timeline,
    }
    return payload
