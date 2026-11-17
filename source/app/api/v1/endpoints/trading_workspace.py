"""交易工作区 REST（P05.2）。

只读端点：从**已收盘**行情与已确认结构组装机会视图，不在 GET 内抓源或写库
（AGENTS §九.3：请求路径只读已发布快照；本端点读的是已落库的已闭合 K 线）。

首版只接 CRYPTO 24x7 视图：traditional 日历未接入（W0-A G-X1），端点明确返回
``traditional_calendar_not_integrated`` 而不是用假日历算周K。

结构输入走真实链路（P01.3 + P05.2 补完，2026-11-17）：

    已闭合归档 K 线 → ResearchHistory → build_swing_frame → structure_bridge
    → evaluate_workspace → Opportunity

装配与拒绝口径全部在 ``services/trading_workspace/history_assembly.py``：缺序列身份/
单位/来源/可核验 ``received_at`` 时明确拒绝（409 + 稳定 reason code），来源能力不足
（例如当前归档来源不是已登记的 OKX 研究序列）时**如实降级**为
``structure_source="unconfirmed"`` 并给出缺口码——绝不填默认趋势造机会，也绝不用
"现在"顶替归档接收时刻。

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
from app.services.trading_workspace import context_adapter
from app.services.trading_workspace.features import FORMULA_VERSION
from app.services.trading_workspace.history_assembly import (
    HISTORY_ASSEMBLY_VERSION,
    INTEGRITY_REASON_CODES,
    ArchiveAssembly,
    HistoryAssemblyError,
    HistorySeriesIdentity,
    assemble_archive_history,
    build_workspace_from_history,
    closed_rows_for_workspace,
    duration_ms_for_bar_interval,
    history_capability,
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

router = APIRouter(prefix="/trading-workspace", tags=["trading-workspace"])

# 首版只支持 CRYPTO 24x7；traditional 需要交易所日历（未接入）。
_CRYPTO_HORIZONS = {
    "weekly": ("crypto_weekly", "1w"),
    "daily": ("crypto_daily", "1d"),
    "h4": ("crypto_h4", "4h"),
}
_TRADITIONAL_UNSUPPORTED = "traditional_calendar_not_integrated"
#: 归档里没有 quote_volume 列时的缺口码（结构链路不消费成交量，但必须如实上报）。
_QUOTE_VOLUME_NOT_ARCHIVED = "quote_volume_not_archived"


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
    assembly = assemble_archive_history(rows, identity=identity, now=now)
    outcome = build_workspace_from_history(
        assembly.history,
        instrument=instrument,
        profile=profile,
        source_refs=[f"{instrument.instrument_id}:{interval}"],
        assembly=assembly,
    )
    return outcome.workspace, assembly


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

    versions = {
        "service": SERVICE_VERSION,
        "setups": SETUP_RULES_VERSION,
        "features": FORMULA_VERSION,
        "projection": PROJECTION_VERSION,
        "history_assembly": HISTORY_ASSEMBLY_VERSION,
    }

    rows = await _load_candles(session, instrument_id, interval, limit)
    if not rows:
        return {
            "market": market,
            "horizon": horizon,
            "instrument_id": instrument_id,
            "bar_interval": interval,
            "candles_used": 0,
            "availability": "missing",
            "structure_source": "unconfirmed",
            "gaps": ["no_closed_candles"],
            "opportunities": [],
            "snapshot_id": None,
            "versions": versions,
        }

    # 归档接收时刻是**唯一**可用墙钟：它属于这批事实，不是"现在"。
    now = datetime.now(UTC)
    try:
        result, assembly = _structure_input(
            instrument=instrument, profile=profile, interval=interval, rows=rows, now=now
        )
        gaps: tuple[str, ...] = tuple(assembly.gaps)
        structure = {
            "version": HISTORY_ASSEMBLY_VERSION,
            "source": "swing_bridge",
            "bar_interval": interval,
            "duration_ms": assembly.duration_ms,
            "received_at": assembly.received_at.isoformat(),
            "received_at_source": assembly.received_at_source,
            "archive_source": assembly.source,
            "rows_loaded": assembly.rows_loaded,
            "rows_used": assembly.candles_used,
            "rows_forming": assembly.rows_forming,
            "rows_unverifiable": assembly.rows_unverifiable,
            "rows_before_window": assembly.rows_before_window,
            "volume_basis": assembly.volume_basis,
            "quote_volume_basis": assembly.quote_volume_basis,
        }
    except HistoryAssemblyError as exc:
        if exc.code in INTEGRITY_REASON_CODES:
            # 契约违反（缺身份/单位/来源/可核验接收时刻、混源…）：409 明确拒绝。
            # message 里带上稳定 reason code，审计侧不必再解析自然语言。
            raise HTTPException(
                status_code=409,
                detail={
                    "code": exc.code,
                    "reason": exc.code,
                    "message": f"{exc.code}：{exc.detail or exc.code}",
                },
            ) from exc
        # 能力边界（来源未登记、身份超出研究序列合同）：如实降级为未确认结构，
        # 真实行情照常显示，只是不产机会——绝不用默认趋势造机会。
        now = datetime.now(UTC)
        try:
            result = evaluate_workspace(
                instrument=instrument,
                profile=profile,
                as_of=now,
                candles=closed_rows_for_workspace(rows, bar_interval=interval, now=now),
                source_refs=[f"{instrument_id}:{interval}"],
            )
        except (HistoryAssemblyError, ServiceInputError) as failure:
            raise HTTPException(
                status_code=409,
                detail={"code": "workspace_input_invalid", "message": str(failure)},
            ) from failure
        assembly = None
        gaps = (exc.code,)
        structure = {
            "version": HISTORY_ASSEMBLY_VERSION,
            "source": "unconfirmed",
            "bar_interval": interval,
            "duration_ms": duration_ms_for_bar_interval(interval),
            "received_at_source": None,
            "reason": exc.code,
            "detail": exc.detail,
        }

    payload = result.as_dict()
    # 服务层 as_dict 的 versions 只含 service/setups/features；端点补齐自己消费的
    # 投影与装配口径（前端据此判断"结构是怎么来的"）。
    payload_versions = dict(payload.get("versions") or {})
    payload_versions.setdefault("projection", PROJECTION_VERSION)
    payload_versions["history_assembly"] = HISTORY_ASSEMBLY_VERSION
    payload["versions"] = payload_versions
    payload["market"] = market
    payload["horizon"] = horizon
    payload["instrument_id"] = instrument_id
    payload["bar_interval"] = interval
    payload["candles_used"] = len(rows)
    payload["structure"] = structure
    merged = list(payload.get("gaps") or [])
    for gap in gaps:
        if gap not in merged:
            merged.append(gap)
    payload["gaps"] = merged
    if _QUOTE_VOLUME_NOT_ARCHIVED in merged:
        payload["volume_note"] = (
            "归档只持久化一列成交量，quote_volume 未归档；本视图的结构判定不消费成交量，"
            "RVOL/AVWAP 仍因乘数未登记（G-M1）不可用。"
        )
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
    - crypto 的 `weekly/daily/h4`：要求该标的在目录里有完整身份（venue/product/
      乘数/日历）且库里有已闭合行情——满足即可返回真实行情；
    - crypto 的 `structure_source`：另外要求这些归档行能被装配成研究序列（来源已
      登记、单位可显式映射、接收时刻可核验）。**结构能力不足不影响行情可用性**：
      此时 `structure_source="unconfirmed"` + `structure_reason`，前端继续渲染真实
      行情，只是不产机会——绝不用示例合同顶掉可核验的行情（AGENTS §九.1）。

    ``structure_source`` 是**真实值**（``swing_bridge`` / ``unconfirmed``），来自
    ``history_assembly.history_capability``——它只做能力探测，不装配、不计算、不写库。
    """
    instrument = await _instrument_contract(session, "crypto", instrument_id)
    crypto_reason: str | None = None
    structure_source = "unconfirmed"
    structure_reason: str | None = None
    durations: dict[str, int | None] = {}
    if instrument is None:
        crypto_reason = "instrument_identity_incomplete"
    else:
        candles = await _load_candles(session, instrument_id, "1d", 1)
        if not candles:
            crypto_reason = "no_closed_candles"
        else:
            sample = candles[0]
            source = (
                sample.get("source")
                if isinstance(sample, dict)
                else getattr(sample, "source", None)
            )
            structure_source, structure_reason = history_capability(
                _history_identity(instrument, "1d"), source=source
            )
        for horizon, (_profile_id, interval) in _CRYPTO_HORIZONS.items():
            try:
                durations[horizon] = duration_ms_for_bar_interval(interval)
            except HistoryAssemblyError:  # pragma: no cover — 常量表与 profile 表失配
                durations[horizon] = None

    crypto_ready = crypto_reason is None
    return {
        "service": SERVICE_VERSION,
        "setups": SETUP_RULES_VERSION,
        "features": FORMULA_VERSION,
        "projection": PROJECTION_VERSION,
        "history_assembly": HISTORY_ASSEMBLY_VERSION,
        "capabilities": {
            "crypto": {
                "weekly": crypto_ready,
                "daily": crypto_ready,
                "h4": crypto_ready,
                "structure_source": structure_source,
                "bar_interval_duration_ms": durations,
                **({"reason": crypto_reason} if crypto_reason else {}),
                **({"structure_reason": structure_reason} if structure_reason else {}),
            },
            "traditional": {
                "weekly": False,
                "daily": False,
                "reason": _TRADITIONAL_UNSUPPORTED,
            },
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


@router.get("/context")
async def read_workspace_context(
    market: str = Query("crypto"),
    horizon: str = Query("daily"),
    instrument_id: str = Query("btc-usdt-perp"),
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
