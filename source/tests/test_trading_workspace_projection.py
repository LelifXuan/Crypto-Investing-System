"""发布投影层守卫（P03.3 / G-O04，2026-11-16）。

投影层是扫描与详情共用的唯一发布出口；这些测试钉住四条合同：
1. 同输入的 snapshot_id 与字段完全一致（OCR：稳定排序差异 0）；
2. 几何不完整时不产出 Plan（不反向凑目标）；
3. 缺风险参数时 sizing 必须给 blocked_reasons，不得静默空数量；
4. 限制集合（blocked_reasons）不写进 invalidation 冒充市场失效。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import AvailabilityState, OpportunityState
from app.services.trading_workspace.projection import (
    PROJECTION_VERSION,
    ProjectionError,
    SizingProjection,
    build_published_view,
    project_opportunity,
    project_plan,
)
from app.services.trading_workspace.setups import (
    Direction,
    PlanGeometry,
    SetupProvenance,
    SetupType,
)

AS_OF = datetime(2026, 11, 16, 8, 0, tzinfo=timezone.utc)


class _Evaluation:
    """最小评测替身：只实现投影层读取的字段。"""

    def __init__(self, *, complete: bool, gaps: tuple[str, ...] = (), state=None):
        self.setup = SetupType.TREND_PULLBACK
        self.direction = Direction.LONG
        self.state = OpportunityState.ARMED if state is None else state
        self.provenance = SetupProvenance(
            as_of=AS_OF,
            market="crypto",
            instrument_id="btc-usdt-perp",
            primary_horizon="daily",
            bar_interval="1d",
            profile_version="crypto-daily-v1",
        )
        self.geometry = PlanGeometry(
            entry_zone_low=Decimal("41500.0"),
            entry_zone_high=Decimal("41750.0"),
            protective_stop=Decimal("39950.0"),
            chase_limit=Decimal("41875.0"),
            target=Decimal("43200.0"),
            net_reward=Decimal("1450.0"),
            net_risk=Decimal("1550.0"),
            net_reward_risk=Decimal("0.94"),
            complete=complete,
            gaps=gaps,
        )
        self.conditions = ()
        self.failed_conditions = ()
        self.gaps = ()


def _opportunity(evaluation: _Evaluation):
    return project_opportunity(
        evaluation,
        instrument_id="btc-usdt-perp",
        market="crypto",
        primary_horizon="daily",
        episode_id="ep-1",
        opportunity_id="opp-1",
        setup=SetupType.TREND_PULLBACK,
        direction=Direction.LONG,
        state=evaluation.state,
    )


def test_same_input_yields_identical_snapshot_and_fields():
    """同输入两次投影必须逐字段一致（扫描/详情共用同一结果）。"""
    first = _opportunity(_Evaluation(complete=True))
    second = _opportunity(_Evaluation(complete=True))
    assert first.model_dump() == second.model_dump()

    view_a = build_published_view(
        evaluations=[(_Evaluation(complete=True), "btc-usdt-perp", "daily", "trend_pullback")],
        as_of=AS_OF,
    )
    view_b = build_published_view(
        evaluations=[(_Evaluation(complete=True), "btc-usdt-perp", "daily", "trend_pullback")],
        as_of=AS_OF,
    )
    assert view_a.snapshot_id == view_b.snapshot_id
    assert view_a.snapshot_id.startswith("tw-")
    assert view_a.opportunity_version.startswith(PROJECTION_VERSION)


def test_snapshot_id_changes_when_geometry_changes():
    view_a = build_published_view(
        evaluations=[(_Evaluation(complete=True), "btc-usdt-perp", "daily", "trend_pullback")],
        as_of=AS_OF,
    )

    class _Moved(_Evaluation):
        def __init__(self) -> None:
            super().__init__(complete=True)
            self.geometry = PlanGeometry(
                entry_zone_low=Decimal("41600.0"),
                entry_zone_high=Decimal("41800.0"),
                protective_stop=Decimal("40000.0"),
                target=Decimal("43300.0"),
                complete=True,
            )

    view_b = build_published_view(
        evaluations=[(_Moved(), "btc-usdt-perp", "daily", "trend_pullback")],
        as_of=AS_OF,
    )
    assert view_a.snapshot_id != view_b.snapshot_id


def test_incomplete_geometry_never_produces_plan():
    """缺目标的几何不得产出 Plan——不允许反向凑目标或收益风险比。"""
    evaluation = _Evaluation(complete=False, gaps=("undefined_no_target",))
    assert (
        project_plan(evaluation, execution_instrument_id="btc-usdt-perp", risk_policy_id="p1")
        is None
    )
    opportunity = _opportunity(evaluation)
    assert any("PLAN_INCOMPLETE" in reason for reason in opportunity.blocked_reasons)


def test_complete_geometry_produces_research_only_plan():
    evaluation = _Evaluation(complete=True)
    plan = project_plan(
        evaluation,
        execution_instrument_id="btc-usdt-perp",
        risk_policy_id="linear-risk-reserve-v1",
    )
    assert plan is not None
    assert plan.research_only is True
    assert plan.entry_zone_low == Decimal("41500.0")
    assert plan.protective_stop == Decimal("39950.0")
    assert plan.targets == [Decimal("43200.0")]
    # 投影不得改写几何
    opportunity = _opportunity(evaluation)
    assert opportunity.trigger["entry_zone_low"] == "41500.0"


def test_sizing_requires_reason_when_quantity_missing():
    with pytest.raises(ProjectionError):
        SizingProjection(quantity=None)


def test_sizing_rejects_quantity_with_blocked_reasons():
    with pytest.raises(ProjectionError):
        SizingProjection(quantity=Decimal("1"), blocked_reasons=("RISK_LIMIT_UNCONFIGURED",))


def test_sizing_blocked_reason_flows_into_opportunity():
    sizing = SizingProjection(
        quantity=None,
        blocked_reasons=("RISK_LIMIT_UNCONFIGURED",),
        binding_constraint=None,
    )
    opportunity = project_opportunity(
        _Evaluation(complete=True),
        instrument_id="btc-usdt-perp",
        market="crypto",
        primary_horizon="daily",
        episode_id="ep-1",
        opportunity_id="opp-1",
        setup=SetupType.TREND_PULLBACK,
        direction=Direction.LONG,
        state=OpportunityState.ARMED,
        sizing=sizing,
    )
    assert "RISK_LIMIT_UNCONFIGURED" in opportunity.blocked_reasons


def test_blocked_reasons_never_land_in_invalidation():
    """限制集合与失效位必须分开：数据/参数缺口不得冒充市场失效。"""
    sizing = SizingProjection(quantity=None, blocked_reasons=("MARKET_SPLIT_UNCONFIGURED",))
    opportunity = project_opportunity(
        _Evaluation(complete=False, gaps=("undefined_no_target",)),
        instrument_id="btc-usdt-perp",
        market="crypto",
        primary_horizon="daily",
        episode_id="ep-1",
        opportunity_id="opp-1",
        setup=SetupType.TREND_PULLBACK,
        direction=Direction.LONG,
        state=OpportunityState.WATCHING,
        sizing=sizing,
    )
    invalidation_text = str(opportunity.invalidation)
    assert "UNCONFIGURED" not in invalidation_text
    assert "PLAN_INCOMPLETE" not in invalidation_text
    # 失效位本身仍是真实价位（保护止损），不因缺口被抹掉
    assert opportunity.invalidation["protective_stop"] == "39950.0"


def test_decimal_precision_preserved_no_float_roundtrip():
    class _Precise(_Evaluation):
        def __init__(self) -> None:
            super().__init__(complete=True)
            self.geometry = PlanGeometry(
                entry_zone_low=Decimal("41500.123456789012345678"),
                entry_zone_high=Decimal("41750.987654321098765432"),
                protective_stop=Decimal("39950.000000000000000001"),
                target=Decimal("43200.111111111111111111"),
                complete=True,
            )

    opportunity = _opportunity(_Precise())
    assert opportunity.trigger["entry_zone_low"] == "41500.123456789012345678"
    assert opportunity.invalidation["protective_stop"] == "39950.000000000000000001"


def test_published_view_sorting_is_stable_regardless_of_input_order():
    a = (_Evaluation(complete=True), "btc-usdt-perp", "daily", "trend_pullback")
    b = (_Evaluation(complete=True), "eth-usdt-perp", "daily", "trend_pullback")
    forward = build_published_view(evaluations=[a, b], as_of=AS_OF)
    backward = build_published_view(evaluations=[b, a], as_of=AS_OF)
    assert forward.snapshot_id == backward.snapshot_id


def test_published_view_requires_evaluations():
    with pytest.raises(ProjectionError):
        build_published_view(evaluations=[], as_of=AS_OF)


def test_published_view_carries_system_availability():
    view = build_published_view(
        evaluations=[(_Evaluation(complete=True), "btc-usdt-perp", "daily", "trend_pullback")],
        as_of=AS_OF,
        system_availability=AvailabilityState.STALE,
    )
    assert view.system_availability == "stale"
