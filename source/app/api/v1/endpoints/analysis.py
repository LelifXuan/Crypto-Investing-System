from __future__ import annotations

from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    require_roles,
)
from app.core.db import db_manager
from app.core.timeframes import normalize_timeframe_for_cache
from app.integrations.equity_flow import STOCKS
from app.repositories.market_repository import MarketRepository
from app.schemas.equity_flow import (
    EquityFlowFrame,
    EquityFlowRead,
    MarketFlowRead,
    SessionGapFrame,
    SessionGapRead,
)
from app.schemas.market import (
    AnalysisBundleRead,
    AnalysisInputUnavailableRead,
    PrecomputeHintRequest,
)
from app.schemas.order_flow import OrderFlowFrame, OrderFlowRead
from app.services.analysis_bundle import AnalysisBundleService
from app.services.analysis_reference_contract import AnalysisInputUnavailable
from app.services.equity_flow import equity_flows, market_flows, stream_equity_flows
from app.services.equity_sessions import needs_hourly_close, read_session_gaps, stream_session_gaps
from app.services.order_flow_reader import read_order_flow, stream_order_flow
from app.services.precompute import precompute_service

router = APIRouter(prefix="/analysis", tags=["analysis"])


_NDJSON = "application/x-ndjson"


def _flow_frame_schema(model):
    # The JSON response registers each snapshot type and its dependencies.
    schema = model.model_json_schema(
        mode="serialization", ref_template="#/components/schemas/{model}"
    )
    schema.pop("$defs", None)
    return schema


async def _flow_lines(instrument_id, force):
    async with aclosing(stream_equity_flows(instrument_id, force)) as frames:
        async for frame in frames:
            yield frame.model_dump_json() + "\n"


@router.get(
    "/equity-flows",
    response_model=EquityFlowRead,
    summary="美股原股资金分档、卖空成交与空头持仓",
    responses={200: {"content": {_NDJSON: {"schema": _flow_frame_schema(EquityFlowFrame)}}}},
)
async def get_equity_flows(
    archive_only: bool = Query(
        default=False,
        description="只读本机已留档记录，按服务器当前 UTC 截止，不能同时回放或强制刷新。",
    ),
    as_of: AwareDatetime | None = Query(
        default=None, description="回放截止时刻，须含时区。仅使用当时已读取的归档，不能强制刷新。"
    ),
    instrument_id: str = Query(min_length=1, max_length=48),
    force: bool = Query(default=False),
    stream: Annotated[bool, Query(description="最新模式按来源分批返回，每行一份累计读数")] = False,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """按美股交易日或持仓结算日查看。各来源独立校验与降级，金额及股数保持十进制精度。"""
    if stream:
        if archive_only or as_of is not None:
            raise HTTPException(status_code=422, detail="分批返回仅支持最新数据")
        return StreamingResponse(
            _flow_lines(instrument_id, force),
            media_type=_NDJSON,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    if archive_only:
        if force or as_of is not None:
            raise HTTPException(status_code=422, detail="仅查归档时不能刷新或指定回放时点")
        as_of = datetime.now(UTC)
    if as_of is not None and (force or as_of > datetime.now(UTC)):
        raise HTTPException(status_code=422, detail="回放不能刷新或指定未来时间")
    return await equity_flows(instrument_id, force, as_of=as_of)


@router.get(
    "/equity-flows/market", response_model=MarketFlowRead, summary="同日美股标的和 ETF 成交资金对照"
)
async def get_equity_market_flows(
    instrument_id: str | None = Query(
        default=None,
        min_length=1,
        max_length=48,
        description="选择美股原股时追加与三只 ETF 在共同交易日的资金比较",
    ),
    as_of: AwareDatetime | None = Query(
        default=None, description="回放截止时刻，须含时区。只读当时已取得的归档。"
    ),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """不加总重叠标的或 ETF。只比较同日方向，不回填缺失日期。"""
    if instrument_id is not None and instrument_id not in STOCKS:
        raise HTTPException(status_code=422, detail="请选择已支持的美股原股")
    if as_of is not None and as_of > datetime.now(UTC):
        raise HTTPException(status_code=422, detail="回放不能指定未来时间")
    return await market_flows(instrument_id=instrument_id, as_of=as_of)


async def _order_lines(instrument_id, timeframe, force):
    async with aclosing(stream_order_flow(instrument_id, timeframe, force=force)) as frames:
        async for frame in frames:
            # Preserve the original warm-preview and terminal wire format.
            omit = None if frame.primary_only else {"primary_only"}
            yield frame.model_dump_json(exclude=omit) + "\n"


@router.get(
    "/order-flow",
    response_model=OrderFlowRead,
    responses={200: {"content": {_NDJSON: {"schema": _flow_frame_schema(OrderFlowFrame)}}}},
    summary="独立 OKX 永续订单流与闭合周期背离研究",
)
async def get_order_flow(
    instrument_id: str = Query(min_length=1, max_length=48),
    timeframe: str = Query(default="1w", max_length=8),
    stream: Annotated[
        bool, Query(description="先返回已核验的主周期数据，再补充子周期估算、形态和复盘或周内预览")
    ] = False,
    force: bool = Query(default=False),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """只读研究。价格、成交额、CVD 与形态使用同一永续合约，不参与交易授权。"""
    if stream:
        return StreamingResponse(
            _order_lines(instrument_id, timeframe, force),
            media_type=_NDJSON,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    return await read_order_flow(instrument_id, timeframe, force=force)


@router.get("/bundle", response_model=AnalysisBundleRead)
async def get_analysis_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    view_window: str = Query(default="default"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await _read_analysis(instrument_id, timeframe, view_window, session)


@router.get(
    "/equity-flows/sessions",
    response_model=SessionGapRead,
    responses={200: {"content": {_NDJSON: {"schema": _flow_frame_schema(SessionGapFrame)}}}},
    summary="美股核心时段外的代币走势与原股次日开盘跳空",
)
async def get_equity_sessions(
    instrument_id: str = Query(min_length=1, max_length=48),
    as_of: AwareDatetime | None = Query(
        default=None, description="仅支持最新数据，不能指定回放时刻"
    ),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    stream: Annotated[
        bool, Query(description="先返回已核验的代币区间，原股日线就绪后补全")
    ] = False,
):
    """仅查登记的美股现货代币。小时线由技术指标页共用的预计算任务补齐。"""
    if instrument_id not in STOCKS or as_of is not None:
        raise HTTPException(status_code=422, detail="仅支持美股代币的最新时段对照")
    bundle = await _read_analysis(instrument_id, "1h", "default", session)
    # Never hold a database read transaction across a remote price refresh.
    await session.rollback()
    if stream:
        return StreamingResponse(
            _session_lines(instrument_id, bundle),
            media_type=_NDJSON,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    result = await read_session_gaps(instrument_id, bundle)
    return await _track_session_close(instrument_id, bundle, result)


async def _session_lines(instrument_id, bundle):
    async with aclosing(stream_session_gaps(instrument_id, bundle)) as frames:
        async for frame in frames:
            if frame.complete:
                await _track_session_close(instrument_id, bundle, frame.snapshot)
            yield frame.model_dump_json() + "\n"


async def _track_session_close(instrument_id, bundle, result):
    # A snapshot can cross the hour during the independent price read. Even
    # inside the chart's normal close grace, this comparison needs the new bar.
    if result.status == "unavailable" and needs_hourly_close(bundle, result):
        await _queue_analysis(bundle, instrument_id, "1h", "default")
        if bundle.refresh_task_key:
            result.status = "warming"
            result.refresh_task_key = bundle.refresh_task_key
    return result


async def _read_analysis(instrument_id, timeframe, view_window, session):
    normalized_timeframe = normalize_timeframe_for_cache(timeframe)
    bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(
        instrument_id, normalized_timeframe, view_window
    )
    if bundle.cache_state in {"missing", "stale", "error", "updating"} or (
        bundle.freshness_state in {"due", "expired", "missing"}
    ):
        await _queue_analysis(bundle, instrument_id, normalized_timeframe, view_window)
    return bundle


async def _queue_analysis(bundle, instrument_id, normalized_timeframe, view_window):
    queued = await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="analysis",
            instrument_id=instrument_id,
            timeframe=normalized_timeframe,
            view_window=view_window,
            reason="analysis_bundle_read_refresh",
            visible=True,
            candidates=["analysis"],
            priority=3,
        )
    )
    bundle.refresh_enqueued = queued.accepted > 0 or queued.deduped > 0
    bundle.refresh_task_key = queued.queued_keys[0] if queued.queued_keys else None


@router.post(
    "/refresh",
    response_model=AnalysisBundleRead,
    responses={
        503: {
            "model": AnalysisInputUnavailableRead,
            "description": "No verified closed input; published LKG is retained.",
        }
    },
)
async def refresh_analysis_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    view_window: str = Query(default="default"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    normalized_timeframe = normalize_timeframe_for_cache(timeframe)
    try:
        prepared = await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
            instrument_id, normalized_timeframe, view_window
        )
        # Release the read transaction before entering a new writer transaction.
        await session.rollback()
        async with db_manager.writer_session() as writer:
            return await AnalysisBundleService(MarketRepository(writer)).refresh_bundle(
                instrument_id,
                normalized_timeframe,
                view_window,
                sync_inputs=True,
                prepared_inputs=prepared,
            )
    except AnalysisInputUnavailable as error:
        return JSONResponse(
            status_code=503,
            content=AnalysisInputUnavailableRead(
                code=error.code, message="尚无可核验的已收盘K线，保留上次分析。"
            ).model_dump(),
        )
