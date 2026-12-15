"""交易工作区服务层：真实行情 → setups 判定 → 发布投影（P05.2）。

这是**薄适配层**（编排方案 §3「薄归并层，优先调用已核验模块，禁止复制旧巨型
service」）：只做三件事——
1. 把已闭合 K 线从仓储/调用方提供的序列转成 ``setups.Bar``（Decimal、UTC、dense index）；
2. 用 ``features.atr_wilder`` 产出与 bars 对齐的 ATR14（复算而非外呼）；
3. 调用 ``setups.evaluate_setups`` 得到全部 (setup, direction) 判定，再经
   ``projection`` 输出 contract-v1 Opportunity + 同一份 PublishedView。

**不**在此层做：抓源、写库、发布快照落盘、方向合成、数量计算。这些分别属于
P01.3/P03.2/budget 层；本层只保证「给定已闭合行情与已确认结构，产出可解释的
机会视图」。

数据缺口如实上报：ATR 不足、结构未确认、K 线不足时 setups 自身会返回
``state=None`` 与 reasons，本层不补造默认值。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Iterable, Sequence

from app.schemas.trading_workspace import (
    AvailabilityState,
    Instrument,
    Opportunity,
    PublishedView,
)
from app.services.trading_workspace.features import (
    FORMULA_VERSION,
    atr_wilder,
    true_range,
)
from app.services.trading_workspace.projection import (
    build_published_view,
    project_opportunity,
)
from app.services.trading_workspace.setups import (
    SETUP_RULES_VERSION,
    Bar,
    LevelKind,
    SetupEvaluation,
    SetupInputs,
    StructureContext,
    StructureLevel,
    StructureTrend,
    evaluate_setups,
)

SERVICE_VERSION = "trading-workspace-service-v1"
ATR_PERIOD = 14


class ServiceInputError(ValueError):
    """行情/结构输入不满足与会话合同（缺字段、时间不在 UTC、坏值）。"""


@dataclass(frozen=True, slots=True)
class CandleRow:
    """调用方提供的已闭合 K 线（与仓储返回的字段同名，便于直接映射）。"""

    ts_open: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


def _to_decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool):
        raise ServiceInputError(f"{name} must not be bool")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(str(value))
        except Exception as exc:  # noqa: BLE001 — 明确转成领域错误
            raise ServiceInputError(f"{name}={value!r} is not a decimal") from exc
    else:
        raise ServiceInputError(
            f"{name} must be Decimal/int/str (float forbidden), got {type(value).__name__}"
        )
    if not result.is_finite() or result <= 0:
        raise ServiceInputError(f"{name} must be finite and > 0, got {result!r}")
    return result


def _structure_from_swing_frame(
    frame: Any, *, bars: Sequence[Bar], as_of: datetime, degree: str
) -> StructureContext:
    """P02.2 结构桥接：已确认摆动帧 → StructureContext。

    function 级 import：桥接模块依赖 research_swing 的帧类型，避免服务层
    在未接入结构链路时也被迫加载它。
    """
    from app.services.trading_workspace.structure_bridge import build_structure_context

    try:
        return build_structure_context(frame, bars=bars, as_of=as_of, degree=degree)
    except Exception as exc:  # noqa: BLE001 — 明确转成服务层错误，不静默降级
        raise ServiceInputError(f"structure bridge failed: {exc}") from exc


def _field(row: Any, name: str) -> Any:
    """同时接受 dict 与属性对象（仓储 ORM 行 / 测试 fixture）。"""
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def build_bars(rows: Iterable[Any], *, as_of: datetime) -> tuple[Bar, ...]:
    """把已闭合 K 线转成 dense-index ``Bar``；只接受 ``closed_at <= as_of`` 的前缀。

    ``closed_at`` 由 ``ts_open`` + 调用方给的周期推算不可靠（不同市场/周期不同），
    因此这里要求调用方只传**已闭合**K线，并以其 ``ts_open`` 作为闭合时点下界——
    真实消费方（P05.2 接线）应从仓储只取已收盘数据。未来数据一律拒绝而非静默裁掉。
    """
    bars: list[Bar] = []
    for position, row in enumerate(rows):
        closed_at = _field(row, "closed_at") or _field(row, "ts_open")
        if closed_at is None:
            raise ServiceInputError(f"row {position}: missing closed_at/ts_open")
        if getattr(closed_at, "tzinfo", None) is None:
            raise ServiceInputError(f"row {position}: timestamp must be UTC-aware")
        if closed_at > as_of:
            raise ServiceInputError(
                f"row {position}: closed_at {closed_at.isoformat()} is after as_of "
                f"{as_of.isoformat()} — 调用方不得传未闭合/未来 K 线"
            )
        bars.append(
            Bar(
                index=position,
                open=_to_decimal(_field(row, "open"), f"row {position}.open"),
                high=_to_decimal(_field(row, "high"), f"row {position}.high"),
                low=_to_decimal(_field(row, "low"), f"row {position}.low"),
                close=_to_decimal(_field(row, "close"), f"row {position}.close"),
                closed_at=closed_at,
            )
        )
    if not bars:
        raise ServiceInputError("at least one closed bar is required")
    return tuple(bars)


def build_atr(bars: Sequence[Bar], *, period: int = ATR_PERIOD) -> tuple[Decimal | None, ...]:
    """与 bars 逐位对齐的 ATR（Wilder）；不足以播种的前缀为 None（不造值）。

    先用 ``features.true_range`` 逐根算 TR（首根用 high-low 约定，中段缺前收断链），
    再交给 ``atr_wilder`` 平滑——不在此重复实现公式。
    """
    tr_values: list[Decimal | None] = []
    previous_close: Decimal | None = None
    for bar in bars:
        tr_values.append(true_range(bar.high, bar.low, previous_close))
        previous_close = bar.close
    series = atr_wilder(tr_values, period, seed="sma_n")
    values = tuple(point.value if point.mature else None for point in series)
    if len(values) != len(bars):
        raise ServiceInputError(
            f"ATR length {len(values)} != bars {len(bars)} — 指标与行情必须逐位对齐"
        )
    return values


def build_structure(
    *,
    trend: str,
    levels: Iterable[dict[str, Any]] = (),
) -> StructureContext:
    """由 A03 结构服务的**已确认**结论构造上下文；候选点不得传入。"""
    parsed: list[StructureLevel] = []
    for position, row in enumerate(levels):
        try:
            kind = LevelKind(row["kind"])
        except (KeyError, ValueError) as exc:
            raise ServiceInputError(
                f"level {position}: kind must be support/resistance, got {row.get('kind')!r}"
            ) from exc
        parsed.append(
            StructureLevel.of(
                kind,
                _to_decimal(row.get("price"), f"level {position}.price"),
                int(row["bar_index"]),
                int(row["confirmed_at_index"]),
                str(row.get("label", "")),
            )
        )
    try:
        parsed_trend = StructureTrend(trend)
    except ValueError as exc:
        raise ServiceInputError(f"trend must be up/down/mixed/unknown, got {trend!r}") from exc
    return StructureContext(trend=parsed_trend, levels=tuple(parsed))


def _opportunity_id(
    prefix: str, instrument_id: str, horizon: str, setup: Any, direction: Any
) -> str:
    """稳定 id：同身份同 id（重复扫描不得新建 episode/opportunity）。"""
    setup_value = getattr(setup, "value", str(setup))
    direction_value = getattr(direction, "value", str(direction))
    return f"{prefix}:{instrument_id}:{horizon}:{setup_value}:{direction_value}"


@dataclass(frozen=True, slots=True)
class WorkspaceResult:
    """一次工作区计算的完整产物：同一快照下的机会列表 + 发布视图。"""

    snapshot_id: str
    as_of: datetime
    opportunities: tuple[Opportunity, ...]
    published_view: PublishedView
    evaluations: tuple[SetupEvaluation, ...]
    availability: AvailabilityState = AvailabilityState.READY
    gaps: tuple[str, ...] = ()
    # 结构来源：swing_bridge（生产路径）/ explicit（调用方注入）/ unconfirmed（未接入）。
    # 可解释性要求用户能看出「为什么这里没有机会」是否因为结构未确认。
    structure_source: str = "unconfirmed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "as_of": self.as_of.isoformat(),
            "availability": self.availability.value,
            "gaps": list(self.gaps),
            "structure_source": self.structure_source,
            "published_view": self.published_view.model_dump(mode="json"),
            "opportunities": [item.model_dump(mode="json") for item in self.opportunities],
            "versions": {
                "service": SERVICE_VERSION,
                "setups": SETUP_RULES_VERSION,
                "features": FORMULA_VERSION,
            },
        }


def _review_anchor(evaluation: SetupEvaluation, bars, candles) -> dict[str, str] | None:
    """Preserve fixed UTC closes, never the rolling window's dense offsets."""
    anchor = getattr(evaluation, "anchor", None)
    if anchor is None or evaluation.state is None:
        return None
    point, confirmed = anchor.bar_index, anchor.confirmed_at_index
    if not 0 <= point <= confirmed < len(bars):
        return None
    if any(_field(candles[i], "closed_at") is None for i in (point, confirmed)):
        return None
    price = format(anchor.price, "f")
    if "." in price:
        price = price.rstrip("0").rstrip(".")
    return {
        "version": "structure-close-v1",
        "kind": anchor.kind.value,
        "price": price,
        "bar_close": bars[point].closed_at.astimezone(UTC).isoformat(),
        "confirmed_close": bars[confirmed].closed_at.astimezone(UTC).isoformat(),
    }


def evaluate_workspace(
    *,
    instrument: Instrument,
    profile: Any,
    as_of: datetime,
    candles: Sequence[Any],
    trend: str | None = None,
    levels: Iterable[dict[str, Any]] = (),
    episode_prefix: str = "ep",
    source_refs: Sequence[str] = (),
    swing_frame: Any = None,
    structure_degree: str = "local",
    input_bar_count: int | None = None,
) -> WorkspaceResult:
    """真实行情 → 全部机会判定 → 同一发布视图。

    ``profile`` 为 ``profiles.ViewProfile``；``candles`` 必须是已闭合、按时间升序
    的同源序列（调用方负责来源连续性；混源/缺段由 P01.3 发布层拦截）。

    结构输入二选一：
    - ``swing_frame``（P02.2 结构桥接）：传入已确认摆动帧时，由
      ``structure_bridge`` 派生结构上下文——**这是生产路径**；
    - ``trend`` + ``levels``（显式注入）：供测试与尚未接入摆动链路的视图使用。
    两者都给时以 ``swing_frame`` 为准（避免调用方同时声明两套结构）。
    都不给时按 ``mixed`` + 空结构位判定，让 setups 如实输出「结构未确认、无候选」。
    """
    if getattr(as_of, "tzinfo", None) is None:
        raise ServiceInputError("as_of must be UTC-aware")
    bars = build_bars(candles, as_of=as_of)
    atr = build_atr(bars)
    structure_source = "explicit"
    if swing_frame is not None:
        structure = _structure_from_swing_frame(
            swing_frame, bars=bars, as_of=as_of, degree=structure_degree
        )
        structure_source = "swing_bridge"
    elif trend is not None:
        structure = build_structure(trend=trend, levels=levels)
    else:
        structure = build_structure(trend="mixed", levels=())
        structure_source = "unconfirmed"
    inputs = SetupInputs(
        instrument=instrument,
        profile=profile,
        as_of=as_of,
        bars=bars,
        atr=atr,
        structure=structure,
    )
    from app.services.trading_workspace.judgment_origin import review_at_close

    evaluations = tuple(
        replace(
            evaluation,
            review_anchor=_review_anchor(evaluation, bars, candles),
            triggered_at=(
                bars[evaluation.trigger_bar_index].closed_at
                if evaluation.trigger_bar_index is not None
                and 0 <= evaluation.trigger_bar_index < len(bars)
                and _field(candles[evaluation.trigger_bar_index], "closed_at") is not None
                else None
            ),
        )
        for evaluation in evaluate_setups(inputs)
    )
    explicit_closes = all(_field(row, "closed_at") is not None for row in candles)
    evaluations = tuple(
        replace(
            evaluation,
            trigger_review=review_at_close(
                evaluation,
                bars,
                input_bar_count=input_bar_count,
                explicit_closes=explicit_closes,
            ),
        )
        for evaluation in evaluations
    )

    opportunities: list[Opportunity] = []
    view_rows: list[tuple[SetupEvaluation, str, str, str]] = []
    horizon = getattr(profile, "primary_horizon", None)
    if not horizon:
        raise ServiceInputError("profile.primary_horizon is required")
    horizon_value = getattr(horizon, "value", str(horizon))
    for evaluation in evaluations:
        setup_key = getattr(evaluation.setup, "value", str(evaluation.setup))
        direction = evaluation.direction
        view_rows.append((evaluation, instrument.instrument_id, horizon_value, setup_key))
        if evaluation.state is None:
            # 未产生候选：只进发布视图（供解释/缺口），不产出 Opportunity，
            # 避免把「没有机会」伪装成一条状态为 watching 的机会。
            continue
        opportunities.append(
            project_opportunity(
                evaluation,
                instrument_id=instrument.instrument_id,
                market=getattr(instrument.market, "value", str(instrument.market)),
                primary_horizon=horizon_value,
                episode_id=_opportunity_id(
                    episode_prefix,
                    instrument.instrument_id,
                    horizon_value,
                    evaluation.setup,
                    direction,
                ),
                opportunity_id=_opportunity_id(
                    "opp", instrument.instrument_id, horizon_value, evaluation.setup, direction
                ),
                setup=evaluation.setup,
                direction=direction,
                state=evaluation.state,
            )
        )

    published = build_published_view(
        evaluations=view_rows,
        as_of=as_of,
        source_refs=source_refs,
        system_availability=AvailabilityState.READY,
    )
    gaps: list[str] = []
    for evaluation in evaluations:
        for gap in evaluation.gaps:
            if gap not in gaps:
                gaps.append(gap)
    return WorkspaceResult(
        snapshot_id=published.snapshot_id,
        as_of=as_of,
        opportunities=tuple(opportunities),
        published_view=published,
        evaluations=evaluations,
        availability=AvailabilityState.READY,
        gaps=tuple(gaps),
        structure_source=structure_source,
    )


def content_fingerprint(result: WorkspaceResult) -> str:
    """业务内容哈希（G-V01）：同输入同版本必须一致；不含执行时间。"""
    payload = result.as_dict()
    payload.pop("as_of", None)  # as_of 是业务输入的一部分，单独参与 below
    digest = hashlib.sha256(
        (result.as_of.isoformat() + "\x1f" + repr(sorted(payload.items()))).encode("utf-8")
    ).hexdigest()
    return digest
