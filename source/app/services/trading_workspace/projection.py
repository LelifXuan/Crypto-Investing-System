"""交易工作区发布投影（P03.3，M 主控）。

职责：把 ``setups`` 的判定结果与 ``budget`` 的数量建议**组装成 contract-v1 的
对外视图**，供扫描列表与详情共用同一份发布结果（验收矩阵 G-O04：同
``snapshot_id`` 的扫描/详情关键字段一致率 100%）。

设计约束（算法合同 §2/§14/§17）：
- 扫描与详情引用**同一个** :class:`PublishedView`；详情不得由前端重新计算价位。
- 计划的 ``complete=False``（缺目标）时**不产出可执行金额**，只保留研究信息——
  绝不反向凑目标或收益风险比。
- ``research_only`` 必须如实透传；不得在投影层把试验参数包装成已验证参数。
- 未配置的风险/杠杆参数 ⇒ ``quantity=None`` + 明确 reason（G-R04）。
- 投影是纯函数：同输入同输出，``snapshot_id`` 由内容寻址确定，不含执行时间。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Sequence

from app.schemas.trading_workspace import (
    AvailabilityState,
    Opportunity,
    OpportunityState,
    Plan,
    PublishedView,
)
from app.services.trading_workspace.setups import (
    Direction,
    SetupEvaluation,
    SetupType,
)

TRIGGER_PROJECTION_VERSION = "trading-workspace-projection-v2"
PROJECTION_VERSION = "trading-workspace-projection-v3"


class ProjectionError(ValueError):
    """投影输入自相矛盾（例如把一个不完整的几何装配成可执行计划）。"""


@dataclass(frozen=True, slots=True)
class SizingProjection:
    """budget 侧的数量建议（投影只负责如实转发，不重算）。

    ``quantity=None`` 表示缺关键风险参数或预算不足；``blocked_reasons`` 必须非空，
    消费方据此显示"为什么没有数量"，而不是显示 0 手。
    """

    quantity: Decimal | None = None
    risk_amount: Decimal | None = None
    margin_amount: Decimal | None = None
    notional: Decimal | None = None
    binding_constraint: str | None = None
    blocked_reasons: tuple[str, ...] = ()
    policy_version: str | None = None

    def __post_init__(self) -> None:
        if self.quantity is None and not self.blocked_reasons:
            raise ProjectionError(
                "sizing.quantity=None requires explicit blocked_reasons (缺参数不得静默输出空数量)"
            )
        if self.quantity is not None and self.blocked_reasons:
            raise ProjectionError("sizing.quantity set but blocked_reasons non-empty")

    def as_dict(self) -> dict[str, Any]:
        def _text(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "quantity": _text(self.quantity),
            "risk_amount": _text(self.risk_amount),
            "margin_amount": _text(self.margin_amount),
            "notional": _text(self.notional),
            "binding_constraint": self.binding_constraint,
            "blocked_reasons": list(self.blocked_reasons),
            "policy_version": self.policy_version,
        }


def _format_decimal(value: Decimal | None) -> str | None:
    """十进制字符串（不转 float，不丢位）；None 保持 None。"""
    if value is None:
        return None
    if isinstance(value, bool):  # bool 是 int 子类，必须拒绝
        raise ProjectionError(f"expected Decimal/None, got bool {value!r}")
    if not isinstance(value, Decimal):
        raise ProjectionError(f"expected Decimal/None, got {type(value).__name__}")
    if not value.is_finite():
        raise ProjectionError(f"expected finite Decimal, got {value!r}")
    return str(value)


def _content_snapshot_id(parts: Sequence[str]) -> str:
    """内容寻址：同输入同 id；排除执行时间等非确定元数据。"""
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return f"tw-{digest[:32]}"


def _trigger_payload(evaluation: SetupEvaluation) -> dict[str, str | None]:
    """触发字段：逐项取自评测几何，不做二次解释；无几何时全部 None。"""
    geometry = evaluation.geometry
    if geometry is None:
        return {
            "entry_zone_low": None,
            "entry_zone_high": None,
            "chase_limit": None,
            "target": None,
        }
    return {
        "entry_zone_low": _format_decimal(geometry.entry_zone_low),
        "entry_zone_high": _format_decimal(geometry.entry_zone_high),
        "chase_limit": _format_decimal(geometry.chase_limit),
        "target": _format_decimal(geometry.target),
    }


def _invalidation_payload(evaluation: SetupEvaluation) -> dict[str, str | None]:
    geometry = evaluation.geometry
    return {
        "protective_stop": (
            None if geometry is None else _format_decimal(geometry.protective_stop)
        ),
    }


def _blocked_reasons(evaluation: SetupEvaluation, sizing: SizingProjection | None) -> list[str]:
    """限制集合：数据/参数缺口不得写入 invalidation 冒充市场失效。"""
    reasons: list[str] = []
    geometry = evaluation.geometry
    if geometry is not None:
        for gap in geometry.gaps:
            reasons.append(f"PLAN_INCOMPLETE:{gap}")
    for gap in evaluation.gaps:
        reasons.append(f"INPUT_GAP:{gap}")
    if sizing is not None:
        reasons.extend(sizing.blocked_reasons)
    for name in evaluation.failed_conditions:
        reasons.append(f"CONDITION_NOT_MET:{name}")
    deduped: list[str] = []
    for reason in reasons:
        if reason not in deduped:
            deduped.append(reason)
    return deduped


def project_opportunity(
    evaluation: SetupEvaluation,
    *,
    instrument_id: str,
    market: str,
    primary_horizon: str,
    episode_id: str,
    opportunity_id: str,
    setup: SetupType,
    direction: Direction,
    state: OpportunityState,
    expires_at: Any = None,
    sizing: SizingProjection | None = None,
    attempts: int = 0,
) -> Opportunity:
    """把一次评测投影为 contract-v1 Opportunity。

    方向/状态/几何全部来自评测，投影层不新增交易结论。
    """
    if evaluation.state is None and state is not OpportunityState.WATCHING:
        # 评测本身没有产生候选时，不允许投影出 armed/triggered 等后置状态。
        raise ProjectionError("evaluation produced no candidate but state is post-watching")
    return Opportunity(
        opportunity_id=opportunity_id,
        episode_id=episode_id,
        market=market,
        primary_horizon=primary_horizon,
        direction=direction.value if hasattr(direction, "value") else str(direction),
        setup=setup.value if hasattr(setup, "value") else str(setup),
        state=state.value if hasattr(state, "value") else str(state),
        trigger=_trigger_payload(evaluation),
        invalidation=_invalidation_payload(evaluation),
        expires_at=expires_at,
        blocked_reasons=_blocked_reasons(evaluation, sizing),
        attempts=attempts,
        triggered_at=getattr(evaluation, "triggered_at", None),
        trigger_review=getattr(evaluation, "trigger_review", None),
    )


def project_plan(
    evaluation: SetupEvaluation,
    *,
    execution_instrument_id: str,
    risk_policy_id: str,
) -> Plan | None:
    """把几何投影为 contract-v1 Plan；几何不完整时返回 None（不凑目标）。

    ``Plan.research_only`` 恒为 True——首版两类规则都是试验参数（算法合同 §14）。
    """
    geometry = evaluation.geometry
    if geometry is None or not geometry.complete:
        return None
    if geometry.entry_zone_low is None or geometry.entry_zone_high is None:
        return None
    if geometry.protective_stop is None:
        return None
    targets: list[Decimal] = []
    if geometry.target is not None:
        targets.append(geometry.target)
    # contract-v1 的 Plan 几何校验要求止损不在入场区内；几何不满足时说明
    # 评测与合同冲突，如实报错而不是悄悄丢弃。
    return Plan(
        opportunity_version=f"{evaluation.provenance.instrument_id}@{PROJECTION_VERSION}",
        execution_instrument_id=execution_instrument_id,
        entry_zone_low=geometry.entry_zone_low,
        entry_zone_high=geometry.entry_zone_high,
        protective_stop=geometry.protective_stop,
        targets=targets,
        deadline=None,
        risk_policy_id=risk_policy_id,
        research_only=True,
    )


def build_published_view(
    *,
    evaluations: Iterable[tuple[SetupEvaluation, str, str, str]],
    as_of: Any,
    source_refs: Sequence[str] = (),
    system_availability: AvailabilityState = AvailabilityState.READY,
    projection_version: str = PROJECTION_VERSION,
) -> PublishedView:
    """为一组评测生成**同一份**发布视图（扫描与详情共用）。

    ``evaluations`` 每项为 ``(evaluation, instrument_id, horizon, setup_key)``；
    排序键固定（instrument → horizon → setup → direction），保证同输入同输出
    （验收矩阵 G-O04：稳定排序差异 0）。
    """
    rows = []
    for evaluation, instrument_id, horizon, setup_key in evaluations:
        rows.append((instrument_id, horizon, setup_key, evaluation))
    if not rows:
        raise ProjectionError("published view requires at least one evaluation")
    rows.sort(
        key=lambda item: (
            item[0],
            item[1],
            item[2],
            item[3].direction.value if hasattr(item[3].direction, "value") else "",
        )
    )
    if projection_version not in {
        "trading-workspace-projection-v1",
        TRIGGER_PROJECTION_VERSION,
        PROJECTION_VERSION,
    }:
        raise ProjectionError("unsupported projection identity version")
    parts: list[str] = [projection_version]
    for instrument_id, horizon, setup_key, evaluation in rows:
        provenance = evaluation.provenance
        geometry = evaluation.geometry
        geometry_fields = (
            geometry.as_dict()
            if geometry is not None
            else {
                "entry_zone_low": "",
                "entry_zone_high": "",
                "protective_stop": "",
                "target": "",
                "rr_screen": "",
            }
        )
        parts.extend(
            [
                instrument_id,
                horizon,
                setup_key,
                str(provenance.as_of),
                str(provenance.profile_version),
                str(provenance.rules_version),
                str(provenance.bars_used),
                geometry_fields.get("entry_zone_low") or "",
                geometry_fields.get("entry_zone_high") or "",
                geometry_fields.get("protective_stop") or "",
                geometry_fields.get("target") or "",
                geometry_fields.get("rr_screen") or "",
                str(evaluation.state) if evaluation.state else "none",
            ]
        )
        if projection_version in {TRIGGER_PROJECTION_VERSION, PROJECTION_VERSION}:
            parts.extend(
                [
                    str(getattr(evaluation, "triggered_at", None) or ""),
                    json.dumps(getattr(evaluation, "trigger_review", None), sort_keys=True),
                ]
            )
        if projection_version == PROJECTION_VERSION:
            parts.append(json.dumps(getattr(evaluation, "review_anchor", None), sort_keys=True))
    snapshot_id = _content_snapshot_id(parts)
    return PublishedView(
        snapshot_id=snapshot_id,
        as_of=as_of,
        opportunity_version=f"{projection_version}@{snapshot_id[-8:]}",
        source_refs=list(source_refs),
        system_availability=system_availability.value
        if hasattr(system_availability, "value")
        else str(system_availability),
    )
