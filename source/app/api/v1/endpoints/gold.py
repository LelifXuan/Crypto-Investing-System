from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    get_db_writer_session,
    require_roles,
)
from app.quant.indicators import rsi_wilder_series
from app.repositories.market_repository import MarketRepository
from app.schemas.gold_allocation import (
    GoldAllocationPlanRequest,
    GoldAllocationPlanResponse,
    GoldExecutionPlanRequest,
    GoldExecutionPlanResponse,
    GoldMarketStateResponse,
)
from app.schemas.gold_policy import GoldPolicyWriteRead, GoldPolicyWriteRequest
from app.schemas.gold_workbench import GoldWorkbenchRead
from app.services.gold_allocation_engine import build_gold_allocation_plan
from app.services.gold_dca_dip import (
    GoldExecutionComposer,
    GoldExecutionState,
    GoldSettings,
    QuoteSnapshot,
    build_indicator_snapshot,
    indicator_from_mapping,
    normalize_candle,
    now_utc,
)
from app.services.gold_derivatives import GoldDerivativesService
from app.services.gold_direction import (
    build_dip_confirmation_checks,
    build_gold_market_direction,
)
from app.services.gold_macro_adapter import gold_liquidity_assessment, macro_overview_to_gold_macro
from app.services.gold_workbench import (
    GoldPolicyRepository,
    build_gold_decisions,
    decimal_string,
    policy_dict,
)
from app.services.macro.market_quotes import MacroMarketQuotes
from app.services.macro_overview import MacroOverviewService
from app.services.xaut_market_state import (
    XAUT_INSTRUMENT_ID,
    XautMarketStateService,
    build_xaut_market_state_from_candles,
    recent_contiguous_daily_candles,
)

router = APIRouter(prefix="/gold", tags=["gold"])
logger = logging.getLogger(__name__)


def _repository(session: AsyncSession | None) -> MarketRepository | None:
    return MarketRepository(session) if session is not None else None


async def _macro_payload(repo: MarketRepository | None) -> dict:
    if repo is None:
        return {}
    try:
        overview = await MacroOverviewService(repo).build_overview()
    except SQLAlchemyError:
        raise
    except Exception as exc:
        logger.warning("gold_macro_unavailable: %s", exc, exc_info=True)
        return {}
    result = macro_overview_to_gold_macro(overview)
    try:
        observations = await MacroMarketQuotes(repo).read()
        dollar = next((row for row in observations if row.indicator_key == "dxy"), None)
        result["market_dxy"] = dollar.model_dump(mode="json") if dollar is not None else None
    except SQLAlchemyError:
        raise
    except Exception as exc:
        logger.warning("gold_dxy_unavailable: %s", exc, exc_info=True)
        result["market_dxy"] = None
    return result


async def _market_state(repo: MarketRepository | None, *, force: bool = False) -> dict:
    return await XautMarketStateService(repo).build_state(force=force)


def _compute_technical_indicators(candles: list) -> dict:
    """Compute RSI(14), Bollinger %B(20,2), EMA20 distance, CCI(20) from candles.

    Returns empty dict if < 21 candles (not enough data for 20-period indicators).
    """
    if len(candles) < 21:
        return {}

    # 2026-11-22：以下指标都是**无量纲输出**（RSI / %B / EMA 距离 / CCI），
    # 按工程规范可以用 float；但 K 线价格本身是 Decimal（金额/价格禁令）。
    # 因此在入口显式转 float —— 不要让 Decimal 流进按 float 写的公式，
    # 否则 `(v - sma) ** 2` 会抛 TypeError（Decimal ** float 不支持）。
    closes = [float(c.close) for c in candles]
    highs = [float(c.high) for c in candles]
    lows = [float(c.low) for c in candles]
    typicals = [
        (high + low + close) / 3 for high, low, close in zip(highs, lows, closes, strict=True)
    ]

    # ── RSI(14) ──
    rsi = _compute_rsi(closes, 14)

    # ── Bollinger %B (20, 2) ──
    boll = _compute_bollinger_pct_b(closes, 20, 2)

    # ── EMA20 distance ──
    ema20 = _compute_ema(closes, 20)
    ema20_dist = (closes[-1] - ema20) / ema20 if ema20 and ema20 != 0 else None

    # ── CCI(20) ──
    cci = _compute_cci(typicals, closes, 20)

    return {
        "rsi_14": rsi,
        "boll_pct_b": boll,
        "ema20_distance": ema20_dist,
        "cci_20": cci,
    }


def _compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder's smoothed RSI."""
    if period <= 0 or len(closes) < period + 1:
        return None
    value = rsi_wilder_series(closes, period).current_value
    return float(value) if value is not None else None


def _compute_ema(values: list[float], period: int) -> float | None:
    """Exponential moving average."""
    if len(values) < period:
        return None
    multiplier = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = (v - ema) * multiplier + ema
    return ema


def _compute_bollinger_pct_b(
    closes: list[float], period: int = 20, num_std: float = 2.0
) -> float | None:
    """Bollinger %B = (price - lower) / (upper - lower). 0 = at lower band, 1 = at upper band."""
    if len(closes) < period:
        return None
    window = closes[-period:]
    sma = sum(window) / period
    variance = sum((v - sma) ** 2 for v in window) / period
    std = variance**0.5
    upper = sma + num_std * std
    lower = sma - num_std * std
    if upper == lower:
        return None  # The %B denominator is zero; no numeric value exists.
    return (closes[-1] - lower) / (upper - lower)


def _compute_cci(typicals: list[float], closes: list[float], period: int = 20) -> float | None:
    """Commodity Channel Index. Uses typical price for mean, close for deviation."""
    if len(typicals) < period:
        return None
    window = typicals[-period:]
    sma = sum(window) / period
    mean_dev = sum(abs(tp - sma) for tp in window) / period
    if mean_dev == 0:
        return None  # CCI is undefined when the mean deviation is zero.
    return (typicals[-1] - sma) / (0.015 * mean_dev)


def _aware(value):
    if value.tzinfo is None:
        # SQLite returns naive datetimes for UTC columns. Never reinterpret
        # a stored UTC clock using the computer's local timezone.
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _settings(payload: GoldExecutionPlanRequest) -> GoldSettings:
    values = {
        "daily_dca_amount": payload.daily_dca_amount,
        "dip_add_amount": payload.dip_add_amount,
        "cooldown_days": payload.cooldown_days,
        "quote_max_age_seconds": payload.quote_max_age_seconds,
        "available_cash": payload.available_cash,
    }
    if payload.settings is not None:
        values.update(payload.settings.model_dump(exclude_none=True))
    return GoldSettings(**values)


async def _execution_inputs(
    payload: GoldExecutionPlanRequest,
    repo: MarketRepository | None,
) -> tuple[QuoteSnapshot, object | None, dict]:
    diagnostics: dict = {"source": "request_override" if payload.quote else "xaut_daily_cache"}
    raw_candles = payload.candles or []
    normalized = [(raw, normalize_candle(raw)) for raw in raw_candles]
    valid_candles = [(raw, candle) for raw, candle in normalized if candle is not None]
    if not valid_candles and repo is not None:
        try:
            raw_candles = await repo.list_candles(XAUT_INSTRUMENT_ID, "1d", limit=260)
            normalized = [(raw, normalize_candle(raw)) for raw in raw_candles]
            valid_candles = [(raw, candle) for raw, candle in normalized if candle is not None]
        except SQLAlchemyError:
            raise
        except Exception:
            valid_candles = []
    candles = [candle for _, candle in valid_candles]
    indicators = indicator_from_mapping(payload.indicators) or build_indicator_snapshot(candles)
    if payload.quote is not None:
        quote = QuoteSnapshot(
            price=payload.quote.price,
            updated_at=_aware(payload.quote.updated_at),
        )
    elif candles:
        latest = candles[-1]
        raw_latest = valid_candles[-1][0]
        raw_close = raw_latest.get("close") if isinstance(raw_latest, dict) else raw_latest.close
        quote = QuoteSnapshot(price=Decimal(str(raw_close)), updated_at=_aware(latest.ts))
    else:
        quote = QuoteSnapshot(price=Decimal(0), updated_at=now_utc().replace(year=1970))
    diagnostics["candle_count"] = len(candles)
    diagnostics["has_indicators"] = indicators is not None
    return quote, indicators, diagnostics


@router.post("/policy", response_model=GoldPolicyWriteRead)
async def save_gold_policy(
    payload: GoldPolicyWriteRequest,
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
    session: AsyncSession = Depends(get_db_writer_session),
) -> GoldPolicyWriteRead:
    """Append the next versioned gold allocation policy for this user.

    Versions are append-only: the new row gets ``max(version) + 1`` scoped
    to tenant+user and history rows are never mutated. Callers that lose
    their data recover by POSTing a fresh policy — this is the write path
    the workbench ``setup_required`` empty state points to.
    """
    model = await GoldPolicyRepository(session).save_policy(user.tenant_id, user.user_id, payload)
    return GoldPolicyWriteRead.model_validate(policy_dict(model))


@router.post("/allocation/plan", response_model=GoldAllocationPlanResponse)
async def plan_gold_allocation(
    payload: GoldAllocationPlanRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> GoldAllocationPlanResponse:
    try:
        plan = build_gold_allocation_plan(
            payload.portfolio.model_dump(),
            macro=payload.macro or {},
            goldhub=payload.goldhub or {},
            market=payload.market or {},
            options=payload.options.model_dump(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return GoldAllocationPlanResponse.model_validate(plan.to_dict())


@router.post("/execution-plan", response_model=GoldExecutionPlanResponse)
async def plan_gold_execution(
    payload: GoldExecutionPlanRequest,
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> GoldExecutionPlanResponse:
    """Preview execution; monetary outputs use versioned decimal strings."""
    repo = _repository(session)
    now = _aware(payload.now) if payload.now else now_utc()
    quote, indicators, input_diagnostics = await _execution_inputs(payload, repo)
    plan = (
        GoldExecutionComposer()
        .compose(
            symbol=payload.symbol,
            quote=quote,
            now=now,
            settings=_settings(payload),
            state=GoldExecutionState(
                executed_today=payload.executed_today,
                last_dip_add_date=payload.last_dip_add_date,
                last_dip_cycle_id=payload.last_dip_cycle_id,
            ),
            indicators=indicators,
        )
        .to_dict()
    )
    plan["diagnostics"].update(input_diagnostics)
    return GoldExecutionPlanResponse.model_validate(plan)


@router.get("/market-state", response_model=GoldMarketStateResponse)
async def get_gold_market_state(
    force: bool = Query(default=False),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> GoldMarketStateResponse:
    state = await _market_state(_repository(session), force=force)
    return GoldMarketStateResponse.model_validate(state)


@router.get(
    "/allocation",
    status_code=409,
    deprecated=True,
    responses={409: {"description": "旧接口未提供组合输入；固定示例已停用。"}},
)
async def get_gold_allocation(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> None:
    raise HTTPException(
        status_code=409,
        detail=(
            "旧接口没有真实组合数据，已停止返回固定示例；请使用黄金工作台，"
            "或通过 POST /api/v1/gold/allocation/plan 明确提供组合数据。"
        ),
    )


@router.get(
    "/v3/allocation",
    status_code=409,
    deprecated=True,
    responses={409: {"description": "旧接口未提供组合输入；固定示例已停用。"}},
)
async def get_gold_v3_allocation(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> None:
    raise HTTPException(
        status_code=409,
        detail=(
            "旧接口没有真实组合数据，已停止返回固定示例；请使用黄金工作台，"
            "或通过 POST /api/v1/gold/allocation/plan 明确提供组合数据。"
        ),
    )


@router.get("/derivatives")
async def get_gold_derivatives(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict:
    """Bybit + OKX + Binance (PAXG + XAUT) + CFTC COT, weighted."""
    return await GoldDerivativesService().build_snapshot()


@router.post("/derivatives/refresh")
async def refresh_gold_derivatives(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
) -> dict:
    """Force a full re-fetch across all 6 perp endpoints + CFTC COT.

    The workbench reads ``/derivatives`` on a short TTL; this endpoint
    exists for callers that want to bypass any client-side cache and
    trigger a synchronous refresh (e.g. a manual "refresh" button in
    an admin debug drawer). The response body mirrors ``GET /derivatives``.
    """
    return await GoldDerivativesService().refresh_all(force=True)


# ── Workbench (V5 page aggregation) ────────────────────────────────────────
# gold_v5.js consumes one GoldWorkbenchRead payload instead of fanning out to
# /gold/v3/allocation + /gold/market-state + /gold/derivatives. The workbench
# mints a snapshot_id and caches the raw candles it computed; the chart
# endpoint returns those candles so the 5 page charts render without a second
# market computation.

# In-process snapshot cache. snapshot_id -> {candles, observed_at}.
# Single-process per the architecture (AGENTS.md §九.4); swap with Redis
# before multi-worker deployment. TTL-bounded to prevent unbounded growth.
_gold_chart_cache: dict[str, dict[str, object]] = {}
_GOLD_CHART_CACHE_TTL_SECONDS = 600
_GOLD_DECISION_WINDOW = 220
# 展示层新鲜度契约：XAUT 是日线数据源（一 bar/日），超过 24 小时未更新的
# 日线只能叫旧快照（core/freshness.js EXPIRED_AFTER_SECONDS 同口径）。
# 这是「数据源契约 TTL」，与 policy.quote_max_age_seconds（执行报价契约）分开。
_GOLD_DISPLAY_TTL_SECONDS = 86400
# Enough for EMA676, its half-period warmup and a 220-bar visible window.
_GOLD_CHART_HISTORY_LIMIT = 676 + 676 // 2 + _GOLD_DECISION_WINDOW - 1


def _gold_cache_chart(snapshot_id: str, candles: list[object]) -> str:
    _gold_chart_cache[snapshot_id] = {
        "candles": candles,
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }
    return snapshot_id


def _gold_chart_snapshot_id(candles: list[object]) -> str:
    """Content-addressed chart snapshot id.

    2026-10-11（解耦批）：此前每次 workbench GET 都铸造新的随机 snapshot_id，
    图表 URL 随之变化，客户端缓存永远打不中，每次切页都重拉一遍图表。
    改为按 K 线内容寻址：K 线未变 → 同一 id → 前端命中缓存零请求；
    新 K 线落地 → id 变化 → 自然重取一次。
    """
    try:
        rows = []
        for candle in candles:
            timestamp = getattr(candle, "ts_open", None)
            rows.append(
                {
                    "ts_open": _aware(timestamp).isoformat() if timestamp is not None else None,
                    **{
                        key: str(getattr(candle, key, None))
                        for key in ("open", "high", "low", "close", "volume", "source")
                    },
                }
            )
        fingerprint = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except Exception:  # noqa: BLE001 — candles shape unexpected; fall back to random
        return uuid4().hex
    # A new prefix prevents reuse of old identifiers that hashed only close.
    return "g2" + sha256(fingerprint.encode("utf-8")).hexdigest()[:32]


def _gold_evict_stale_cache() -> None:
    """Drop entries older than TTL. Called opportunistically on read."""
    now = datetime.now(timezone.utc)
    stale: list[str] = []
    for sid, entry in _gold_chart_cache.items():
        try:
            observed = datetime.fromisoformat(str(entry["observed_at"]))
        except (TypeError, ValueError):
            stale.append(sid)
            continue
        if (now - observed).total_seconds() > _GOLD_CHART_CACHE_TTL_SECONDS:
            stale.append(sid)
    for sid in stale:
        _gold_chart_cache.pop(sid, None)


def _quote_observed_at(market_state: dict[str, object]) -> datetime | None:
    """Parse the observation timestamp; None when missing, invalid or future."""
    updated_at = market_state.get("updated_at")
    if not updated_at:
        return None
    try:
        ts = datetime.fromisoformat(str(updated_at))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    if ts > datetime.now(timezone.utc):
        return None
    return ts


def _gold_quote_age_seconds(market_state: dict[str, object]) -> int | None:
    """Honest age of the latest XAUT observation in seconds (None = unverifiable).

    2026-11-16 时间口径修复：此前「今天/昨天的日线」被映射为 0 秒，而前端按
    同一时间戳逐秒计算新旧——同一页面同时出现「旧数据」与「建议执行」的
    矛盾组合（见 session-handoff-20261111.md 优先项 2）。本函数现在只回答
    「观测有多旧」，不再伪造新鲜度；「日线决策窗口内」（今天/昨天 UTC 日）
    由 :func:`_gold_quote_bar_current` 单独表达，执行可否由两者共同裁决。
    """
    ts = _quote_observed_at(market_state)
    if ts is None:
        return None
    return max(0, int((datetime.now(timezone.utc) - ts).total_seconds()))


def _gold_quote_bar_current(market_state: dict[str, object]) -> bool | None:
    """Whether the observed daily bar sits in today's or yesterday's UTC day.

    Daily-candle feed: the daily decision (DCA) may act on today's or
    yesterday's bar — that currency is a day-level product rule, not a
    seconds-level freshness claim, and must never be reported as an age of
    0 seconds. None = timestamp missing, invalid or future.
    """
    ts = _quote_observed_at(market_state)
    if ts is None:
        return None
    return (datetime.now(timezone.utc).date() - ts.date()).days <= 1


def _gold_confirmations_passed(market_state: dict[str, object], tech: dict[str, object]) -> int:
    """Count the same finite observations and thresholds shown in the checklist."""
    checks = build_dip_confirmation_checks(market_state=market_state, tech=tech)
    return sum(1 for check in checks if check["passed"])


def _gold_source_manifest(
    *,
    policy_present: bool,
    candles_present: bool,
    derivatives_present: bool,
    price_present: bool,
    observed_at: str | None,
    quote_age_seconds: int | None,
    quote_max_age_seconds: int,
    quote_bar_current: bool | None = None,
) -> list[dict[str, object]]:
    """Source-readiness rows consumed by renderGovernance (gold_v5.js).

    gold_v5.js looks up rows by ``source_key`` and reads ``freshness_state``
    + ``age_seconds`` for the label; ``ready`` is the boolean gate. Freshness
    states: fresh / stale / degraded / missing (see labelForFreshness).

    ``fresh`` 表示「可参与当前日线决策」：年龄在 TTL 内，或日线 bar 落在
    今天/昨天的决策窗口（quote_bar_current）。``age_seconds`` 始终是诚实
    的观测年龄（2026-11-16 起不再伪造 0 秒），供「X 小时前更新」展示。
    """
    age_within_ttl = (
        quote_age_seconds is not None and 0 <= quote_age_seconds <= quote_max_age_seconds
    )
    quote_fresh = age_within_ttl or quote_bar_current is True
    spot_exists = candles_present and price_present
    spot_state = "missing" if not spot_exists else "fresh" if quote_fresh else "stale"
    observed_state = "missing" if not observed_at else "fresh" if quote_fresh else "stale"
    return [
        {
            "source_key": "gold_policy",
            "ready": policy_present,
            "freshness_state": "fresh" if policy_present else "missing",
            "age_seconds": None,
        },
        {
            "source_key": "gold_spot_quote",
            "ready": spot_exists and quote_fresh,
            "freshness_state": spot_state,
            "age_seconds": quote_age_seconds,
        },
        {
            "source_key": "gold_derivatives",
            "ready": derivatives_present,
            "freshness_state": "degraded" if derivatives_present else "missing",
            "age_seconds": None,
        },
        {
            "source_key": "gold_observed_at",
            "ready": bool(observed_at) and quote_fresh,
            "freshness_state": observed_state,
            "age_seconds": quote_age_seconds,
        },
    ]


def _build_xaut_market_view(candles_1d: list[object]) -> tuple[dict, dict]:
    """XAUT 市场视图构建（纯 CPU：行情状态 + 技术指标）。

    PERF-R1: 该计算在真实机器上达数百毫秒，必须经 asyncio.to_thread 调用，
    禁止在 async handler 里直接执行——否则构建期间事件循环停摆，
    同进程的 HTML / 静态资源 / 其他 API 全部被拖住。
    """
    market_state_1d = build_xaut_market_state_from_candles(candles_1d)
    # The indicator calculations use normalized float values; persisted
    # Numeric(38,18) candles remain Decimal in the repository.
    normalized = [item for item in (normalize_candle(c) for c in candles_1d) if item]
    tech = _compute_technical_indicators(normalized) if normalized else {}
    return market_state_1d, tech


@router.get("/workbench", response_model=GoldWorkbenchRead)
async def get_gold_workbench(
    user: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    session: AsyncSession = Depends(get_db_session),
) -> GoldWorkbenchRead:
    """Aggregated gold workbench (V5 shape) for the gold-allocation page.

    Combines the user's policy (latest version), the XAUT market state
    (price / drawdown / MA / indicators), the macro overview (liquidity
    shock), and the derivatives snapshot. Charts are snapshot-bound:
    ``chart_series_or_chart_token.snapshot_id`` → GET /gold/workbench/charts/
    {snapshot_id} returns the candles cached for this response.

    The chart token's ``count`` is the contiguous, same-source history length;
    ``decision_window_count`` is the number of recent bars used for the
    workbench calculation and ``display_window_count`` is the chart window.
    ``history_interrupted`` reports a gap, invalid row or source change.
    """
    repo = _repository(session)
    policy_repo = GoldPolicyRepository(session) if session is not None else None
    policy = await policy_repo.latest(user.tenant_id, user.user_id) if policy_repo else None

    try:
        macro_payload = await _macro_payload(repo)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="黄金宏观数据读取失败，请稍后重试。") from exc
    # Keep the critical XAUT/policy path independent from optional derivatives.
    # A cold derivatives snapshot fans out to six venue endpoints plus CFTC and
    # can take 10-20 seconds. The aggregate endpoint therefore reads memory/disk
    # LKG only; the frontend refreshes /gold/derivatives in parallel and patches
    # that card when the enhancement arrives.
    derivatives = GoldDerivativesService().read_cached_snapshot()

    # The chart needs a longer warmup than the decision. Keep the existing
    # 220-bar decision window while binding both to one contiguous history.
    fetched_candles: list[object] = []
    if session is not None:
        try:
            fetched_candles = await asyncio.wait_for(
                MarketRepository(session).list_candles(
                    XAUT_INSTRUMENT_ID, "1d", limit=_GOLD_CHART_HISTORY_LIMIT
                ),
                timeout=5.0,
            )
        except (SQLAlchemyError, TimeoutError) as exc:
            raise HTTPException(status_code=503, detail="黄金行情读取失败，请稍后重试。") from exc
        except Exception as exc:
            logger.warning("gold_candles_unavailable: %s", exc, exc_info=True)
            fetched_candles = []

    chart_candles = recent_contiguous_daily_candles(fetched_candles)
    history_interrupted = len(chart_candles) != len(fetched_candles)
    candles_1d = chart_candles[-_GOLD_DECISION_WINDOW:]

    market_state_1d, tech = await asyncio.to_thread(_build_xaut_market_view, candles_1d)
    price = market_state_1d.get("price")
    observed_at = market_state_1d.get("updated_at")
    quote_age_seconds = _gold_quote_age_seconds(market_state_1d)
    quote_bar_current = _gold_quote_bar_current(market_state_1d)
    quote_max_age_seconds = policy.quote_max_age_seconds if policy is not None else 86400
    # 2026-11-16 时间口径：可执行性 =「TTL 内的新鲜观测」或「日线决策窗口
    # 内（今天/昨天 UTC 日）」。XAUT 只有日线来源，无带可信时间戳的实时
    # 报价；依赖决策窗口的建议一律按日线预览处理（见 build_gold_decisions）。
    age_within_ttl = (
        quote_age_seconds is not None and 0 <= quote_age_seconds <= quote_max_age_seconds
    )
    quote_usable = age_within_ttl or quote_bar_current is True

    liquidity = gold_liquidity_assessment(macro_payload or {})
    liquidity_shock = {"shock": True, "clear": False}.get(liquidity["state"])
    execution_state = (
        await policy_repo.execution_state(user.tenant_id, user.user_id)
        if policy_repo is not None
        else {}
    )

    if policy is not None:
        decisions = build_gold_decisions(
            policy,
            quote_age_seconds=quote_age_seconds,
            quote_bar_current=quote_bar_current is True,
            drawdown_60d=market_state_1d.get("drawdown_60d"),
            confirmations_passed=_gold_confirmations_passed(market_state_1d, tech),
            liquidity_shock=liquidity_shock,
            executed_today=bool(execution_state.get("executed_today")),
            last_dip_add_date=execution_state.get("last_dip_add_date"),
        )
    else:
        decisions = {
            "portfolio": {},
            "strategic_allocation": {},
            "base_dca": {"status": "NO_POLICY"},
            "dip_add": {"status": "NO_POLICY"},
        }
    # 加仓 5 项确认展开为「当前值 vs 阈值」清单（市场级输入，与 policy 无关）：
    # WAIT_DRAWDOWN / SETUP_FORMING 不再是死胡同状态，前端据此渲染差距展示。
    # 两个合成都是轻量字典运算，无需 to_thread。
    decisions.setdefault("dip_add", {})["confirmation_checks"] = build_dip_confirmation_checks(
        market_state=market_state_1d if quote_usable else {},
        tech=tech if quote_usable else {},
    )
    # 市场方向（多空）合成：市场级结论，不依赖 policy——setup_required
    # 状态下也应当给出。
    market_direction = build_gold_market_direction(
        market_state=market_state_1d if quote_usable else {},
        tech=tech if quote_usable else {},
        derivatives=derivatives if quote_usable else {},
        liquidity_shock=liquidity_shock is True,
    )
    if not quote_usable:
        market_direction["reason_codes"].append("DAILY_QUOTE_STALE_OR_INVALID")
        market_direction["notes"].append("日线报价过期或时间无效；原始观察仅供历史查看。")

    # Mint a chart snapshot_id and cache the candles for the chart endpoint.
    # Content-addressed (解耦批 2026-10-11): unchanged candles keep the same id
    # so the frontend chart URL is stable and repeat switches hit the cache.
    _gold_evict_stale_cache()
    snapshot_id = _gold_chart_snapshot_id(chart_candles)
    _gold_cache_chart(snapshot_id, chart_candles)

    payload: dict[str, object] = {
        "schema_version": "2.0.0",
        "snapshot": {
            "status": "ok" if policy is not None else "setup_required",
            "observed_at": observed_at,
            # 2026-11-11 可用性透传（用户可用性优化 批次2）：前端据此决定
            # 「图表画得是否像实时」。quote_age_seconds 是可核验的观测年龄
            # （None = 无法核验）；quote_max_age_seconds 是该 policy 契约的 TTL。
            # 两者都不参与交易结论，只供展示层降级——不可用时的空
            # market_state/tech 已在上方由 quote_usable 保证。
            # 2026-11-16 时间口径修复：quote_age_seconds 改为诚实年龄（不再把
            # 今天/昨天的日线伪造成 0 秒）；quote_bar_current 是日线决策窗口
            # （今天/昨天 UTC 日）；quote_freshness_basis 标记执行参考价来源
            # （当前恒为 daily_bar——XAUT 无带可信时间戳的实时报价）；
            # quote_display_ttl_seconds 是展示层新鲜度契约（日线数据源一
            # bar/日 = 86400），与 policy 的执行报价 TTL 不是同一件事。
            "quote_age_seconds": quote_age_seconds,
            "quote_max_age_seconds": quote_max_age_seconds,
            "quote_usable": quote_usable,
            "quote_bar_current": quote_bar_current,
            "quote_freshness_basis": "daily_bar",
            "quote_display_ttl_seconds": _GOLD_DISPLAY_TTL_SECONDS,
        },
        "policy": policy_dict(policy) if policy is not None else None,
        "total_recommended_amount": decisions.get("total_recommended_amount"),
        # 2026-11-16：执行参考价口径透传（live_quote / daily_bar_preview / None），
        # 前端「建议执行」据此渲染「执行前核对实时报价」限定。
        "execution_price_basis": decisions.get("execution_price_basis"),
        "portfolio": decisions.get("portfolio", {}),
        "strategic_allocation": decisions.get("strategic_allocation", {}),
        "base_dca": decisions.get("base_dca", {}),
        "dip_add": decisions.get("dip_add", {}),
        "market_scenarios": {
            "active_scenarios": ["LIQUIDITY_SHOCK"] if liquidity_shock is True else [],
            "active_scenario": "LIQUIDITY_SHOCK" if liquidity_shock is True else None,
            "liquidity_state": liquidity["state"],
            "liquidity_assessment": liquidity,
        },
        "market_direction": market_direction,
        "technical_summary": {
            "ma50": market_state_1d.get("sma_50"),
            "sma200": market_state_1d.get("sma_200"),
            "drawdown_60d": market_state_1d.get("drawdown_60d"),
            "natr": market_state_1d.get("natr_14"),
            "volume_zscore": market_state_1d.get("volume_zscore"),
            "ema20_distance": tech.get("ema20_distance"),
            "rsi14": tech.get("rsi_14"),
            "bollinger_pctb": tech.get("boll_pct_b"),
            "price": price,
            "updated_at": observed_at,
        },
        "derivatives": {
            "oi_change_4w": derivatives.get("oi_change_4w"),
            "funding_rate": derivatives.get("funding_rate"),
            "cot_net_spec_percentile": derivatives.get("cot_net_spec_percentile"),
            "open_interest": derivatives.get("open_interest"),
        },
        "chart_series_or_chart_token": {
            "snapshot_id": snapshot_id,
            "path": f"/api/v1/gold/workbench/charts/{snapshot_id}",
            "count": len(chart_candles),
            "decision_window_count": len(candles_1d),
            "display_window_count": min(len(chart_candles), _GOLD_DECISION_WINDOW),
            "history_interrupted": history_interrupted,
        },
        "source_manifest": _gold_source_manifest(
            policy_present=policy is not None,
            candles_present=bool(candles_1d),
            derivatives_present=bool(derivatives),
            price_present=price is not None,
            observed_at=observed_at,
            quote_age_seconds=quote_age_seconds,
            quote_max_age_seconds=quote_max_age_seconds,
            quote_bar_current=quote_bar_current,
        ),
        "refresh_state": "ok" if policy is not None else "setup_required",
    }
    return GoldWorkbenchRead.model_validate(payload)


@router.get("/workbench/charts/{snapshot_id}")
async def get_gold_workbench_charts(
    snapshot_id: str,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, object]:
    """Return the cached candles bound to a workbench snapshot_id.

    The workbench endpoint mints a snapshot_id and caches the candles it
    computed for that response; this endpoint returns the same series so the
    frontend can render charts without recomputing. Single-process in-memory
    cache with a 10-minute TTL.
    """
    _gold_evict_stale_cache()
    entry = _gold_chart_cache.get(snapshot_id)
    if entry is None:
        raise HTTPException(
            status_code=404, detail=f"snapshot_id not found or expired: {snapshot_id}"
        )

    def candle_to_dict(candle: object) -> dict[str, object]:
        # Preserve exact original monetary values in the API. The browser may
        # convert them to numbers at the chart-only presentation boundary.
        def price_field(key: str) -> str | None:
            value = getattr(candle, key, None)
            return decimal_string(Decimal(str(value))) if value is not None else None

        return {
            "ts_open": (
                _aware(candle.ts_open).isoformat()
                if getattr(candle, "ts_open", None) is not None
                else None
            ),
            "open": price_field("open"),
            "high": price_field("high"),
            "low": price_field("low"),
            "close": price_field("close"),
            "volume": price_field("volume"),
            "source": getattr(candle, "source", None),
        }

    return {
        "snapshot_id": snapshot_id,
        "observed_at": entry["observed_at"],
        "candles": [candle_to_dict(c) for c in entry["candles"]],
    }
