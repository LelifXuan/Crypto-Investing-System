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

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import CurrentUser, get_db_session, require_roles
from app.repositories.market_repository import MarketRepository
from app.schemas.trading_workspace import CONTRACT_VERSION, Instrument, Market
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
_TRADITIONAL_FIRST_BATCH = frozenset({"xqqq-usdt", "xaut-usdt"})
#: 归档里没有 quote_volume 列时的缺口码（结构链路不消费成交量，但必须如实上报）。
_QUOTE_VOLUME_NOT_ARCHIVED = "quote_volume_not_archived"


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
        return get_profile(profile_id), interval
    except ProfileContractError as exc:  # pragma: no cover — 注册表由 W1-A 固定
        raise HTTPException(status_code=500, detail=str(exc)) from exc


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
    assembly = assemble_archive_history(rows, identity=identity, now=now)
    outcome = build_workspace_from_history(
        assembly.history,
        instrument=instrument,
        profile=profile,
        source_refs=[f"{instrument.instrument_id}:{interval}"],
        assembly=assembly,
    )
    return outcome.workspace, assembly


def _adapt_published_to_contract(
    body: dict[str, Any], *, instrument: Instrument, market: str, horizon: str
) -> dict[str, Any]:
    """发布体 → 前端合同数组 DTO（R1 兼容适配）。

    发布存储格式（单 ``published_view`` 对象、无 instruments 数组）保持不变
    （已发布历史兼容）；前端 ``normalizePayload`` 消费 ``published_views[]`` /
    ``instruments[]``。GET 出口处适配，不写库、不改发布。
    """
    payload = dict(body)
    published_view = payload.get("published_view")
    if isinstance(published_view, dict) and "published_views" not in payload:
        payload["published_views"] = [published_view]
    if "instruments" not in payload:
        payload["instruments"] = [
            {
                "instrument_id": instrument.instrument_id,
                "market": instrument.market.value
                if hasattr(instrument.market, "value")
                else str(instrument.market),
                "asset": instrument.asset,
                "venue": instrument.venue,
                "product": instrument.product,
                "quote_currency": instrument.quote_currency,
                "settle_currency": instrument.settle_currency,
                "calendar_id": instrument.calendar_id,
            }
        ]
    payload["contract_version"] = payload.get("contract_version") or CONTRACT_VERSION
    payload["market"] = market
    payload["horizon"] = horizon
    payload["instrument_id"] = instrument.instrument_id
    return payload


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


def _row_field(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key, None)


def _row_ts_ms(row: Any) -> int | None:
    """已闭合 K 线开盘 epoch ms（input_sequence 时钟；缺失返回 None）。"""
    for key in ("ts_open_ms", "ts_open", "open_time_ms"):
        value = _row_field(row, key)
        if value is None:
            continue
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

    不抓源；发布由 WorkspaceRefreshService._run_job 完成。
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
            now = datetime.now(UTC)
            try:
                result = evaluate_workspace(
                    instrument=task_instrument,
                    profile=profile,
                    as_of=now,
                    candles=closed_rows_for_workspace(task_rows, bar_interval=interval, now=now),
                    source_refs=[f"{instrument_id}:{interval}"],
                )
            except (HistoryAssemblyError, ServiceInputError) as failure:
                raise HistoryAssemblyError("workspace_input_invalid", str(failure)) from failure
        return result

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


@router.get(
    "/opportunities",
    summary="读取某视图的机会列表（发布读模型）",
    description=(
        "C71 发布读模型：命中已发布快照直接返回发布体（与扫描/详情同一 snapshot_id）；"
        "冷缺失建去重刷新任务并返回任务回执（availability=refreshing + job_id），"
        "前端按回执轮询，GET 内不做同步装配/计算/写库。"
    ),
    responses={
        200: {"description": "已发布快照，或刷新任务回执（availability=refreshing）"},
        400: {"description": "horizon 非法（traditional 仅 weekly/daily）"},
        409: {"description": "身份缺失/传统未接入（instrument_identity_incomplete 等）"},
    },
)
async def read_workspace_opportunities(
    market: str = Query("crypto"),
    horizon: str = Query("daily"),
    instrument_id: str = Query("btc-usdt-perp"),
    limit: int = Query(240, ge=20, le=1200),
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """读取某视图的机会列表（与详情同 snapshot_id）。

    C71 发布读模型：GET 只读已发布快照；冷缺失建去重刷新任务并返回回执。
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
                    "（venue/product/乘数/日历）或市场不符，不能生成机会。"
                ),
            },
        )
    # C71 首批传统产品门禁：仅 XQQQ-USDT/XAUT-USDT（OKX 现货代币）开放；
    # 其他传统标的来源未接入，不得断言可交易。
    _require_traditional_onboarded(market, instrument_id, instrument.venue)

    from app.services.trading_workspace.publication import (
        RefreshScope,
        WorkspaceRefreshService,
    )

    # 同一标的同一级别同一产品共用一条发布头（product 位用 profile_id）。
    view_key = f"{instrument_id}|{horizon}|{profile.profile_id}"
    refresh = WorkspaceRefreshService()
    served = await refresh.served_view(view_key)
    # 当前最新闭合 K 线身份（读操作）：用于判断发布是否落后（R4）。
    rows = await _load_candles(session, instrument_id, interval, limit)
    if rows:
        last = rows[-1]
        last_close_ms = _row_ts_ms(last)
        input_version = (
            f"{_row_source(last)}:{len(rows)}:{last_close_ms if last_close_ms is not None else 0}"
        )
        input_sequence = last_close_ms or 0
    else:
        input_version = "cold:no_closed_candles"
        input_sequence = 0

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
        )
        payload["served_from"] = served.served_from
        payload["published_at"] = served.published_at
        payload["snapshot_id"] = served.snapshot_id
        # R4：头落后于当前已闭合 K 线 → 后台追新（不阻塞返回旧 LKG）。
        # dedupe_key 保证同一输入只建一个活动任务。
        if getattr(served, "input_version", None) != input_version:
            scope = RefreshScope(
                instrument_id=instrument_id,
                horizon=horizon,
                product=profile.profile_id,
                input_version=input_version,
                input_sequence=input_sequence,
            )
            _enqueue_refresh_in_background(
                refresh,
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
            payload["refreshing"] = True
            payload["refresh_view_key"] = view_key
        return payload

    # 冷缺失（或发布损坏）：建可跟踪去重刷新任务，后台装配 + 发布。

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
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """公开任务查询：读 tw_refresh_job，不读内存服务（R2 错接修复）。"""
    from app.services.trading_workspace.publication import WorkspaceRefreshService

    receipt = await WorkspaceRefreshService().receipt(job_id)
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
    "/versions",
    summary="口径版本 + 能力清单",
    description=(
        "前端先探测能力再请求机会视图，避免用 409 探测污染 console。能力反映实例实际可产性。"
    ),
    responses={
        200: {"description": "版本与 crypto/traditional 能力清单"},
    },
)
async def read_workspace_versions(
    instrument_id: str = Query("btc-usdt-perp"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """口径版本 + 能力清单（前端据此决定是否请求机会视图）。

    能力清单避免前端用「先请求再吃 409」的方式探测：浏览器会把 409 记成
    console error，污染页面门禁（AGENTS §六.1 要求 console 0 错误）。

    能力必须反映**当前实例的实际可产性**，而不是静态声明：
    - traditional：首批仅 XQQQ-USDT/XAUT-USDT（C71，不等 NYSE 日历），且需
      对应标的在目录 + 库里有已闭合行情；本 versions 按 instrument_id 探测，
      非首批标的恒不可用；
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
    # traditional 首批门禁（C71）：白名单 + OKX venue + 目录身份 + 库里有已闭合行情。
    traditional_reason: str | None = None
    if instrument_id.lower() not in _TRADITIONAL_FIRST_BATCH:
        traditional_reason = "traditional_instrument_not_onboarded"
    else:
        trad_instrument = await _instrument_contract(session, "traditional", instrument_id)
        if trad_instrument is None or (trad_instrument.venue or "").lower() != "okx":
            traditional_reason = "traditional_instrument_not_onboarded"
        else:
            trad_candles = await _load_candles(session, instrument_id, "1d", 1)
            if not trad_candles:
                traditional_reason = "no_closed_candles"
    traditional_ready = traditional_reason is None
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
                "weekly": traditional_ready,
                "daily": traditional_ready,
                **({} if traditional_ready else {"reason": traditional_reason}),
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
