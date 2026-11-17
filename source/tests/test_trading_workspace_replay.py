"""P09.1—P09.3 回放、消融与成本压力守卫（G-V01—G-V04，2026-11-17）。

覆盖任务卡 P09.1—P09.3 的硬性诚实约束：

1. **同输入同哈希**：冻结计划、登记簿、回放报告的业务哈希必须稳定（G-V01）；
   不含执行时刻；换参数/换样本/换成本模型必须换哈希。
2. **purge / embargo**：标签重叠按**最长观察期**剔除，分割点后 embargo 根数剔除，
   相邻 K 线不跨集（不随机打散）；边界在开发区起点之前登记（否则拒绝）。
3. **试验登记 100%**：失败的、未运行的尝试同样登记；同参数先失败后成功是两条记录，
   失败不被静默覆盖；选参尝试触碰保留集被如实留证且卡住晋级。
4. **消融三组齐全**：每个模块都有 基线 / 基线+模块 / 完整模型-模块 三条登记比较，
   且配对严格同 episode（时钟不一致直接拒绝）。
5. **2 倍成本压力**：逐 episode 重算净额；毛利正、费用翻倍后转负的个体必须体现。
6. **重叠不伪造净值**：重叠 episode 的累计 R 为 None；组合回放只汇总被授予额度的
   计划，且拒绝输出年化/最大回撤。
7. **样本不足 = insufficient_sample**：胜率为 None、概率评估 not_calibrated、
   edge 声明 none；对接 ``rule_grades`` 后等级停在地板。

本模块是**工程化回放框架**的守卫，不验证任何收益有效性——那需要真实历史样本积累。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.schemas.trading_workspace import (
    AvailabilityState,
    BudgetPolicy,
    Direction,
    Market,
    PublishedView,
)
from app.services.trading_workspace import budget as budget_module
from app.services.trading_workspace.replay import (
    ABLATION_MODULES,
    ARM_ROLE_BASELINE,
    ARM_ROLE_FULL_MINUS_MODULE,
    ARM_ROLE_PLUS_MODULE,
    ASSIGNMENT_ELIGIBLE,
    ASSIGNMENT_OUTSIDE,
    ASSIGNMENT_PURGED_EMBARGO,
    ASSIGNMENT_PURGED_LABEL,
    BASELINE_ARM,
    COST_STRESS_MULTIPLIER,
    FULL_MODEL_ARM,
    PORTFOLIO_CURVE_UNAVAILABLE,
    REPLAY_VERSION,
    SPLIT_DEVELOPMENT,
    SPLIT_HOLDOUT,
    SPLIT_VALIDATION,
    STATISTICS_INSUFFICIENT,
    STATISTICS_SUFFICIENT,
    AttemptPurpose,
    EpisodeOutcome,
    ExperimentRegistry,
    ExperimentScope,
    FrozenSamplePlan,
    PlanRequest,
    ReplayContractError,
    SplitWindow,
    StatisticsPolicy,
    assign_episodes,
    assignment_counts,
    descriptive_curve,
    evidence_independence,
    minus_arm,
    plus_arm,
    replay_ablation,
    replay_portfolio,
)
from app.services.trading_workspace.rule_grades import (
    MIN_EVALUATION_WINDOWS,
    MIN_INDEPENDENT_EPISODES,
    EvidenceStatus,
    RuleGrade,
)
from app.services.trading_workspace.service import (
    WorkspaceResult,
    content_fingerprint,
)

D = Decimal

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------


def scope(**overrides: Any) -> ExperimentScope:
    kwargs: dict[str, Any] = {
        "instrument_id": "btc-usdt-perp",
        "primary_horizon": "daily",
        "setup": "trend_pullback",
        "direction": Direction.LONG,
        "market": Market.CRYPTO,
    }
    kwargs.update(overrides)
    return ExperimentScope(**kwargs)


def make_plan(
    *,
    development_days: int = 100,
    validation_days: int = 40,
    holdout_days: int = 40,
    label_horizon_bars: int = 10,
    embargo_bars: int = 2,
    frozen_at: datetime | None = None,
    required_arms: tuple[str, ...] = (),
    cost_model_version: str = "cost-model-v1",
    source_refs: tuple[str, ...] = ("okx:candles:1d",),
) -> FrozenSamplePlan:
    dev_start = T0
    dev_end = dev_start + DAY * development_days
    val_end = dev_end + DAY * validation_days
    holdout_end = val_end + DAY * holdout_days
    return FrozenSamplePlan(
        scope=scope(),
        split_version="split-v1",
        rule_version="setup-rules-v1",
        simulation_version="simulation-v1",
        cost_model_version=cost_model_version,
        source_refs=source_refs,
        bar_duration=DAY,
        label_horizon_bars=label_horizon_bars,
        embargo_bars=embargo_bars,
        windows=(
            SplitWindow(SPLIT_DEVELOPMENT, dev_start, dev_end),
            SplitWindow(SPLIT_VALIDATION, dev_end, val_end),
            SplitWindow(SPLIT_HOLDOUT, val_end, holdout_end),
        ),
        frozen_at=frozen_at if frozen_at is not None else dev_start - DAY * 3,
        required_arms=required_arms,
    )


def outcome(
    episode_id: str,
    *,
    arm: str = FULL_MODEL_ARM,
    decision_at: datetime,
    label_bars: int = 10,
    gross: str = "20",
    cost: str = "5",
    risk: str = "10",
    status: str = "completed",
    mae: str | None = "0.4",
    mfe: str | None = "1.2",
    source_result: WorkspaceResult | None = None,
) -> EpisodeOutcome:
    return EpisodeOutcome(
        episode_id=episode_id,
        arm=arm,
        decision_at=decision_at,
        label_end_at=decision_at + DAY * label_bars,
        gross_pnl=D(gross),
        total_cost=D(cost),
        risk_budget=D(risk),
        status=status,
        mae_r=None if mae is None else D(mae),
        mfe_r=None if mfe is None else D(mfe),
        source_result=source_result,
    )


def register_all_arms(
    registry: ExperimentRegistry,
    *,
    plan: FrozenSamplePlan,
    purpose: AttemptPurpose = AttemptPurpose.PARAMETER_SELECTION,
    outcome_value: str = "completed",
) -> None:
    """把消融所需的全部 arm 都登记一次（三组齐全）。"""
    arms = [BASELINE_ARM, FULL_MODEL_ARM]
    for module in ABLATION_MODULES:
        arms.extend((plus_arm(module), minus_arm(module)))
    for arm in arms:
        registry.register(
            arm=arm,
            version=plan.rule_version,
            parameters={"stop_atr": D("2"), "confirmation_closes": 2},
            sample_start=plan.development.start,
            sample_end=plan.development.end,
            split=SPLIT_DEVELOPMENT,
            purpose=purpose,
            outcome=outcome_value,
        )


def linear_episodes(
    plan: FrozenSamplePlan,
    *,
    count: int,
    arms: tuple[str, ...],
    spacing_bars: int | None = None,
    label_bars: int = 10,
    gross: str = "20",
    cost: str = "5",
    risk: str = "10",
    start_bar: int = 5,
) -> list[EpisodeOutcome]:
    """在开发区生成不重叠的 episode 序列（每个 arm 一份同 episode）。"""
    spacing = spacing_bars if spacing_bars is not None else label_bars + 1
    rows: list[EpisodeOutcome] = []
    for index in range(count):
        decision_at = plan.development.start + DAY * (start_bar + index * spacing)
        for arm in arms:
            rows.append(
                outcome(
                    f"ep-{index:04d}",
                    arm=arm,
                    decision_at=decision_at,
                    label_bars=label_bars,
                    gross=gross,
                    cost=cost,
                    risk=risk,
                )
            )
    return rows


def budget_inputs(
    *,
    per_plan: str = "10",
    global_cap: str = "1000",
    horizon_cap: str = "1000",
    market_cap: str = "1000",
) -> tuple[budget_module.CapitalPools, budget_module.RiskLimits]:
    policy = BudgetPolicy(
        policy_version="global-budget-v1",
        report_currency="USD",
        capital_basis="planned_total",
        horizon_weights={
            "weekly": D("0.50"),
            "daily": D("0.30"),
            "h4": D("0.10"),
            "cash": D("0.10"),
        },
        market_splits={"daily": {"crypto": D("1")}},
        risk_limits={
            "per_plan": D(per_plan),
            "global": D(global_cap),
            "horizon.daily": D(horizon_cap),
            "market.crypto": D(market_cap),
        },
        leverage_policy={"default": "1"},
        pending_params=[],
    )
    pools = budget_module.build_capital_pools(policy, D("100000"))
    limits = budget_module.parse_risk_limits(policy)
    return pools, limits


def workspace_result(snapshot_id: str = "snap-1") -> WorkspaceResult:
    as_of = T0 + DAY
    view = PublishedView(
        snapshot_id=snapshot_id,
        as_of=as_of,
        opportunity_version="contract-v1",
        system_availability=AvailabilityState.READY,
    )
    return WorkspaceResult(
        snapshot_id=snapshot_id,
        as_of=as_of,
        opportunities=(),
        published_view=view,
        evaluations=(),
    )


# ---------------------------------------------------------------------------
# 0. 冻结计划本身的门禁
# ---------------------------------------------------------------------------


def test_replay_version_is_stamped():
    assert REPLAY_VERSION == "trading-workspace-replay-v1"
    assert COST_STRESS_MULTIPLIER == D("2")


def test_plan_fingerprint_is_stable_and_sensitive():
    plan = make_plan()
    twin = make_plan()
    assert plan.fingerprint == twin.fingerprint
    # 换成本模型版本必须换哈希（成本是冻结输入的一部分）。
    assert make_plan(cost_model_version="cost-model-v2").fingerprint != plan.fingerprint
    # 换 embargo 必须换哈希。
    assert make_plan(embargo_bars=5).fingerprint != plan.fingerprint
    # 换来源必须换哈希。
    assert make_plan(source_refs=("binance:candles:1d",)).fingerprint != plan.fingerprint
    # 换来源顺序也必须换哈希（来源清单是输入，不做集合化）。
    assert (
        make_plan(source_refs=("a:candles", "b:candles")).fingerprint
        != make_plan(source_refs=("b:candles", "a:candles")).fingerprint
    )


def test_plan_rejects_boundaries_registered_after_development_starts():
    """选参前必须登记边界；事后补登记等于用未来信息划样本。"""
    plan = make_plan()
    with pytest.raises(ReplayContractError, match="registered before development starts"):
        make_plan(frozen_at=plan.development.start + DAY)


def test_plan_rejects_windows_that_do_not_advance():
    dev_end = T0 + DAY * 100
    with pytest.raises(ReplayContractError, match="must advance in time"):
        FrozenSamplePlan(
            scope=scope(),
            split_version="split-v1",
            rule_version="rules-v1",
            simulation_version="sim-v1",
            cost_model_version="cost-v1",
            source_refs=("okx:candles:1d",),
            bar_duration=DAY,
            label_horizon_bars=10,
            embargo_bars=0,
            windows=(
                SplitWindow(SPLIT_DEVELOPMENT, T0, dev_end),
                SplitWindow(SPLIT_VALIDATION, dev_end - DAY, dev_end + DAY * 10),
                SplitWindow(SPLIT_HOLDOUT, dev_end + DAY * 10, dev_end + DAY * 20),
            ),
            frozen_at=T0 - DAY,
        )


def test_plan_requires_exactly_three_windows_in_order():
    plan = make_plan()
    with pytest.raises(ReplayContractError, match="exactly 3 split windows"):
        FrozenSamplePlan(
            scope=scope(),
            split_version="split-v1",
            rule_version="rules-v1",
            simulation_version="sim-v1",
            cost_model_version="cost-v1",
            source_refs=("okx:candles:1d",),
            bar_duration=DAY,
            label_horizon_bars=10,
            embargo_bars=0,
            windows=(plan.development, plan.holdout),
            frozen_at=T0 - DAY,
        )


def test_plan_rejects_empty_sources():
    with pytest.raises(ReplayContractError, match="source_refs must not be empty"):
        make_plan(source_refs=())


def test_plan_rejects_naive_frozen_at():
    with pytest.raises(ReplayContractError, match="timezone-aware"):
        make_plan(frozen_at=datetime(2025, 12, 20))


# ---------------------------------------------------------------------------
# 1. purge / embargo（G-V02：重叠样本泄漏 0）
# ---------------------------------------------------------------------------


def test_episode_far_from_boundaries_is_eligible():
    plan = make_plan()
    rows = [outcome("ep-ok", decision_at=plan.development.start + DAY * 20)]
    assignments = assign_episodes(plan, rows)
    assert len(assignments) == 1
    assert assignments[0].split == SPLIT_DEVELOPMENT
    assert assignments[0].outcome == ASSIGNMENT_ELIGIBLE


def test_label_overlap_with_next_split_is_purged():
    """观察期伸进下一段 ⇒ 剔除；判据用最长观察期而不是实际退出时刻。"""
    plan = make_plan(development_days=100, label_horizon_bars=10)
    boundary = plan.development.end
    rows = [
        outcome("ep-overlap", decision_at=boundary - DAY * 3, label_bars=10),
        outcome("ep-safe", decision_at=boundary - DAY * 20, label_bars=10),
    ]
    by_id = {item.episode_id: item for item in assign_episodes(plan, rows)}
    assert by_id["ep-overlap"].outcome == ASSIGNMENT_PURGED_LABEL
    assert by_id["ep-overlap"].split == SPLIT_DEVELOPMENT
    assert by_id["ep-safe"].outcome == ASSIGNMENT_ELIGIBLE


def test_embargo_zone_after_split_start_is_purged():
    plan = make_plan(embargo_bars=3)
    holdout_start = plan.holdout.start
    rows = [
        outcome("ep-in-embargo", decision_at=holdout_start + DAY * 1),
        # 恰好 3 根后：decision_at == start + 3 * bar，允许（半开区间）。
        outcome("ep-at-edge", decision_at=holdout_start + DAY * 3),
    ]
    by_id = {item.episode_id: item for item in assign_episodes(plan, rows)}
    assert by_id["ep-in-embargo"].outcome == ASSIGNMENT_PURGED_EMBARGO
    assert by_id["ep-at-edge"].outcome == ASSIGNMENT_ELIGIBLE


def test_adjacent_bars_never_straddle_splits():
    """G-V02：相邻 K 线不能跨集。分割点两侧的相邻决策必须分属不同段或被剔除。"""
    plan = make_plan(embargo_bars=0)
    inside = plan.development.end - DAY
    rows = [
        outcome("ep-last-dev", decision_at=inside, label_bars=1),
        outcome("ep-first-val", decision_at=plan.validation.start, label_bars=1),
    ]
    by_id = {item.episode_id: item for item in assign_episodes(plan, rows)}
    assert by_id["ep-last-dev"].split == SPLIT_DEVELOPMENT
    assert by_id["ep-first-val"].split == SPLIT_VALIDATION
    assert by_id["ep-last-dev"].outcome == ASSIGNMENT_ELIGIBLE
    assert by_id["ep-first-val"].outcome == ASSIGNMENT_ELIGIBLE
    # 但两者绝不同段：这是「不随机打散相邻 K 线」的直接推论。
    assert by_id["ep-last-dev"].split != by_id["ep-first-val"].split


def test_episode_outside_all_splits_is_reported_not_dropped():
    plan = make_plan()
    rows = [outcome("ep-before", decision_at=plan.development.start - DAY * 30)]
    assignments = assign_episodes(plan, rows)
    assert assignments[0].outcome == ASSIGNMENT_OUTSIDE
    assert assignments[0].split is None


def test_assignment_counts_sum_to_episode_count():
    plan = make_plan()
    rows = [
        outcome("ep-a", decision_at=plan.development.start + DAY * 20),
        outcome("ep-b", decision_at=plan.development.end - DAY * 2),
        outcome("ep-c", decision_at=plan.validation.start + DAY * 1),
        outcome("ep-d", decision_at=plan.holdout.start + DAY * 30),
    ]
    assignments = assign_episodes(plan, rows)
    counts = assignment_counts(assignments)
    assert counts[ASSIGNMENT_ELIGIBLE] == 2
    assert counts[ASSIGNMENT_PURGED_LABEL] == 1
    assert counts[ASSIGNMENT_PURGED_EMBARGO] == 1
    assert sum(counts.values()) == len(rows)


def test_label_beyond_frozen_maximum_window_is_rejected():
    plan = make_plan(label_horizon_bars=10)
    rows = [outcome("ep-long", decision_at=plan.development.start + DAY * 20, label_bars=11)]
    with pytest.raises(ReplayContractError, match="exceeds the frozen maximum observation"):
        assign_episodes(plan, rows)


def test_assignment_is_deterministic_for_same_input():
    plan = make_plan()
    rows = [
        outcome(f"ep-{index}", decision_at=plan.development.start + DAY * (10 + index * 11))
        for index in range(5)
    ]
    first = assign_episodes(plan, rows)
    second = assign_episodes(plan, rows)
    assert first == second


# ---------------------------------------------------------------------------
# 2. 试验登记（G-V01：覆盖所有尝试，不只保留获利试验）
# ---------------------------------------------------------------------------


def test_registry_registers_failed_and_not_run_attempts():
    plan = make_plan()
    registry = ExperimentRegistry()
    registry.register(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2")},
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="failed",
    )
    registry.register(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2")},
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="not_run",
    )
    summary = registry.summary()
    assert summary["total"] == 2
    assert summary["by_outcome"]["failed"] == 1
    assert summary["by_outcome"]["not_run"] == 1
    assert summary["failed_or_not_run"] == 2


def test_failure_then_success_are_two_records_not_one_overwrite():
    """失败试验不能被后续成功覆盖（G-V01「不得只保留获利试验」）。"""
    plan = make_plan()
    registry = ExperimentRegistry()
    common = dict(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2")},
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
    )
    failed = registry.register(outcome="failed", detail="insufficient_coverage", **common)
    completed = registry.register(outcome="completed", **common)
    assert failed.attempt_id != completed.attempt_id
    assert registry.summary()["total"] == 2
    outcomes = {item.outcome for item in registry.attempts}
    assert outcomes == {"failed", "completed"}


def test_identical_registration_is_idempotent():
    plan = make_plan()
    registry = ExperimentRegistry()
    common = dict(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2")},
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="completed",
    )
    registry.register(**common)
    registry.register(**common)
    assert registry.summary()["total"] == 1
    assert registry.duplicate_registrations == 1


def test_registry_parameter_order_does_not_change_identity():
    plan = make_plan()
    registry = ExperimentRegistry()
    base = dict(
        arm=BASELINE_ARM,
        version="v1",
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="completed",
    )
    first = registry.register(parameters={"a": 1, "b": D("2.5")}, **base)
    second = registry.register(parameters={"b": D("2.50"), "a": 1}, **base)
    assert first.attempt_id == second.attempt_id
    assert registry.summary()["total"] == 1


def test_registry_rejects_float_parameters():
    plan = make_plan()
    registry = ExperimentRegistry()
    with pytest.raises(TypeError, match="must not use float"):
        registry.register(
            arm=BASELINE_ARM,
            version="v1",
            parameters={"stop_atr": 2.0},
            sample_start=plan.development.start,
            sample_end=plan.development.end,
            split=SPLIT_DEVELOPMENT,
            purpose=AttemptPurpose.PARAMETER_SELECTION,
            outcome="completed",
        )


def test_registry_fingerprint_changes_with_attempt_content():
    plan = make_plan()
    first = ExperimentRegistry()
    register_all_arms(first, plan=plan)
    second = ExperimentRegistry()
    register_all_arms(second, plan=plan)
    assert first.fingerprint == second.fingerprint
    second.register(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("3")},
        sample_start=plan.development.start,
        sample_end=plan.development.end,
        split=SPLIT_DEVELOPMENT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="completed",
    )
    assert first.fingerprint != second.fingerprint


def test_coverage_reports_missing_arms():
    plan = make_plan()
    registry = ExperimentRegistry()
    coverage = registry.covers((BASELINE_ARM, plus_arm("avwap")))
    assert coverage.required == 2
    assert coverage.covered == 0
    assert set(coverage.missing) == {BASELINE_ARM, plus_arm("avwap")}
    assert coverage.complete is False
    register_all_arms(registry, plan=plan)
    assert registry.covers((BASELINE_ARM, plus_arm("avwap"))).complete is True


def test_holdout_violation_is_recorded_not_raised():
    """选参尝试写进保留集 ⇒ 如实留证（并因此卡住晋级），不抛异常掩盖。"""
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    assert registry.holdout_untouched(plan) is True
    registry.register(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2.5")},
        sample_start=plan.holdout.start,
        sample_end=plan.holdout.end,
        split=SPLIT_HOLDOUT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="completed",
    )
    violations = registry.holdout_violations(plan)
    assert len(violations) == 1
    assert violations[0].split == SPLIT_HOLDOUT
    assert registry.holdout_untouched(plan) is False


def test_final_evaluation_touching_holdout_is_not_a_violation():
    """最终评估本就要跑保留集；只有**选参**触碰保留集才算污染。"""
    plan = make_plan()
    registry = ExperimentRegistry()
    registry.register(
        arm=FULL_MODEL_ARM,
        version="v1",
        parameters={"stop_atr": D("2")},
        sample_start=plan.holdout.start,
        sample_end=plan.holdout.end,
        split=SPLIT_HOLDOUT,
        purpose=AttemptPurpose.FINAL_EVALUATION,
        outcome="completed",
    )
    assert registry.holdout_violations(plan) == ()


# ---------------------------------------------------------------------------
# 3. 业务结果哈希（G-V01：同输入同版本一致）
# ---------------------------------------------------------------------------


def test_episode_decision_fingerprint_reuses_service_content_fingerprint():
    result = workspace_result("snap-abc")
    row = outcome("ep-1", decision_at=T0, source_result=result)
    assert row.decision_fingerprint == content_fingerprint(result)
    # 换快照 ⇒ 换业务哈希。
    other = outcome("ep-1", decision_at=T0, source_result=workspace_result("snap-xyz"))
    assert other.decision_fingerprint != row.decision_fingerprint


def test_episode_without_source_result_has_no_fake_fingerprint():
    row = outcome("ep-1", decision_at=T0)
    assert row.decision_fingerprint is None


def test_replay_report_hash_is_stable_for_same_inputs():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *(plus_arm(m) for m in ABLATION_MODULES))
    arms += tuple(minus_arm(module) for module in ABLATION_MODULES)
    rows = linear_episodes(plan, count=12, arms=arms)
    first = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    second = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert first.business_hash == second.business_hash
    assert first.as_dict()["business_hash"] == second.as_dict()["business_hash"]
    assert first.candidate_statistics.as_dict() == second.candidate_statistics.as_dict()


def test_replay_report_hash_changes_when_costs_change():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    base = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=8, arms=arms), registry=registry
    )
    costlier = replay_ablation(
        plan=plan,
        outcomes=linear_episodes(plan, count=8, arms=arms, cost="9"),
        registry=registry,
    )
    assert base.business_hash != costlier.business_hash


def test_decision_fingerprints_are_listed_in_report():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    rows = linear_episodes(plan, count=3, arms=arms)
    rows[0] = outcome(
        rows[0].episode_id,
        arm=rows[0].arm,
        decision_at=rows[0].decision_at,
        source_result=workspace_result("snap-1"),
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert report.decision_fingerprints
    assert all(len(item) == 3 for item in report.decision_fingerprints)


# ---------------------------------------------------------------------------
# 4. 消融三组（G-V03）
# ---------------------------------------------------------------------------


def test_every_module_has_three_registered_comparisons():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    arms += tuple(minus_arm(module) for module in ABLATION_MODULES)
    report = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=10, arms=arms), registry=registry
    )
    assert [item.module for item in report.ablation] == list(ABLATION_MODULES)
    for item in report.ablation:
        roles = [comparison.role for comparison in item.comparisons]
        assert roles == [ARM_ROLE_BASELINE, ARM_ROLE_PLUS_MODULE, ARM_ROLE_FULL_MINUS_MODULE]
        assert [comparison.arm for comparison in item.comparisons] == [
            BASELINE_ARM,
            plus_arm(item.module),
            minus_arm(item.module),
        ]
        # 三条登记都必须有 attempt id（登记不能只写一条）。
        assert all(comparison.attempt_ids for comparison in item.comparisons)
        assert item.registered is True


def test_ablation_without_data_is_marked_by_empty_samples():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    # 只跑 flow 模块的数据；其余模块只有登记、没有结果 ⇒ 加/减两组空样本。
    arms = (BASELINE_ARM, FULL_MODEL_ARM, plus_arm("flow"), minus_arm("flow"))
    report = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=6, arms=arms), registry=registry
    )
    flow = next(item for item in report.ablation if item.module == "flow")
    assert flow.registered is True  # 该 arm 已登记
    assert flow.add_effect.n_pairs == 6
    options = next(item for item in report.ablation if item.module == "options")
    # options 的 arm 在登记簿里有记录，但没有数据 ⇒ 加/减两组空样本、0 配对。
    by_role = {item.role: item for item in options.comparisons}
    assert by_role[ARM_ROLE_PLUS_MODULE].statistics.sample_size == 0
    assert by_role[ARM_ROLE_FULL_MINUS_MODULE].statistics.sample_size == 0
    # 基线是该模块比较的共用参照，所以仍有样本。
    assert by_role[ARM_ROLE_BASELINE].statistics.sample_size == 6
    assert options.add_effect.n_pairs == 0
    assert options.add_effect.status == STATISTICS_INSUFFICIENT


def test_ablation_pairs_require_identical_episode_clock():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    rows = [
        outcome("ep-1", arm=BASELINE_ARM, decision_at=plan.development.start + DAY * 20),
        # 同 episode 但时钟不同：配对不上，必须拒绝而不是硬凑。
        outcome(
            "ep-1",
            arm=plus_arm("avwap"),
            decision_at=plan.development.start + DAY * 21,
        ),
    ]
    with pytest.raises(ReplayContractError, match="paired_episode_clock_mismatch"):
        replay_ablation(plan=plan, outcomes=rows, registry=registry)


def test_paired_effect_counts_only_shared_episodes():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    rows = [
        outcome("ep-1", arm=BASELINE_ARM, decision_at=plan.development.start + DAY * 20),
        outcome("ep-2", arm=BASELINE_ARM, decision_at=plan.development.start + DAY * 31),
        outcome("ep-1", arm=plus_arm("avwap"), decision_at=plan.development.start + DAY * 20),
    ]
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    avwap = next(item for item in report.ablation if item.module == "avwap")
    assert avwap.add_effect.n_pairs == 1
    assert avwap.add_effect.status == STATISTICS_INSUFFICIENT


def test_repeated_episode_in_same_arm_is_rejected():
    """样本单位是独立 episode：重试/重复触发不能当成多个样本。"""
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    rows = [
        outcome("ep-1", decision_at=plan.development.start + DAY * 20),
        outcome("ep-1", decision_at=plan.development.start + DAY * 21),
    ]
    with pytest.raises(ReplayContractError, match="duplicate outcome"):
        replay_ablation(plan=plan, outcomes=rows, registry=registry)


def test_overlapping_episodes_reduce_independent_sample_but_keep_rows():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    # 连续 6 个 episode 全部互相重叠（label 10 根、间隔 1 根）⇒ 1 个独立簇。
    rows = linear_episodes(
        plan,
        count=6,
        arms=(BASELINE_ARM, FULL_MODEL_ARM),
        spacing_bars=1,
        label_bars=10,
        start_bar=20,
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    stats = report.candidate_statistics
    assert stats.sample_size == 6
    assert stats.independent_episodes == 1
    assert stats.overlap_pairs > 0
    assert stats.status == STATISTICS_INSUFFICIENT


# ---------------------------------------------------------------------------
# 5. 证据独立性：不堆确认数量
# ---------------------------------------------------------------------------


def test_same_family_indicators_do_not_increase_independent_evidence():
    evidence = evidence_independence(("avwap", "vwap", "flow", "funding", "oi"))
    assert evidence.stacked_count == 5
    assert evidence.independent_count == 2  # volume_weighted_cost + derivatives_flow
    assert evidence.inflated is True
    assert set(evidence.duplicate_keys) == {"vwap", "funding", "oi"}


def test_unknown_keys_each_count_as_their_own_family():
    evidence = evidence_independence(("avwap", "custom_signal_a", "custom_signal_b"))
    assert evidence.independent_count == 3
    assert evidence.inflated is False


def test_ablation_modules_are_four_distinct_evidence_families():
    evidence = evidence_independence(ABLATION_MODULES)
    assert evidence.stacked_count == 4
    assert evidence.independent_count == 4
    assert evidence.inflated is False


# ---------------------------------------------------------------------------
# 6. 统计输出（G-V04：样本量 + 不确定性）
# ---------------------------------------------------------------------------


def test_insufficient_sample_withholds_probability_and_edge_claim():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    report = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=5, arms=arms), registry=registry
    )
    stats = report.candidate_statistics
    assert stats.status == STATISTICS_INSUFFICIENT
    assert stats.sample_size == 5
    assert stats.win_rate is None
    assert stats.win_rate_interval is None
    assert stats.probability_evaluation == "not_calibrated"
    assert stats.edge_claim == "none"
    # 描述性统计仍然给出，但必须带区间与样本量。
    assert stats.mean_r is not None
    assert stats.mean_interval is not None
    assert stats.mean_interval.iterations == StatisticsPolicy().bootstrap_iterations
    assert stats.tail_mean_r is not None
    assert report.probability_evaluation == "not_calibrated"
    assert report.edge_claim == "none"


def test_statistics_carry_sample_size_and_uncertainty_everywhere():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    report = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=9, arms=arms), registry=registry
    )
    payload = report.candidate_statistics.as_dict()
    for key in (
        "sample_size",
        "unknown_count",
        "independent_episodes",
        "overlap_pairs",
        "mean_r",
        "mean_interval",
        "tail_mean_r",
        "tail_interval",
        "mae_sample_size",
        "mean_mae_r",
        "mae_stderr",
        "mfe_sample_size",
        "mean_mfe_r",
        "mfe_stderr",
    ):
        assert key in payload, key
    # 逐 episode 的 MAE/MFE 覆盖率与 R 样本量一致（最后一个 episode 因标签越界被 purge）。
    assert payload["mae_sample_size"] == payload["sample_size"]
    assert payload["mfe_sample_size"] == payload["sample_size"]
    assert payload["mae_stderr"] is not None


def test_independent_episodes_meeting_threshold_unlocks_probability():
    """达到 rule_grades 最低样本后，胜率才允许出现（仍不等于优势声明）。"""
    plan = make_plan(development_days=1500)
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    rows = linear_episodes(
        plan,
        count=MIN_INDEPENDENT_EPISODES + 4,
        arms=arms,
        start_bar=20,
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry, engineering_ready=True)
    stats = report.candidate_statistics
    assert stats.independent_episodes >= MIN_INDEPENDENT_EPISODES
    assert stats.status == STATISTICS_SUFFICIENT
    assert stats.win_rate is not None
    assert stats.win_rate_interval is not None
    # 即便样本足够，也没有保留集正下界证据 ⇒ 等级停在工程可用，不晋级。
    assert report.grade is RuleGrade.ENGINEERING_READY
    assert report.evidence_status is not EvidenceStatus.SUFFICIENT


def test_zero_risk_budget_episode_is_not_silently_counted():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    rows = [
        outcome(
            "ep-1", arm=FULL_MODEL_ARM, decision_at=plan.development.start + DAY * 20, risk="0"
        ),
        outcome("ep-2", arm=FULL_MODEL_ARM, decision_at=plan.development.start + DAY * 40),
    ]
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert report.candidate_statistics.zero_risk_budget_count == 1
    assert report.candidate_statistics.sample_size == 1
    assert report.promotion_evidence.risk_budget_positive is False
    assert report.evidence_status is EvidenceStatus.ZERO_RISK_BUDGET


def test_unknown_status_is_counted_separately_from_sample():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    rows = [
        outcome("ep-1", arm=FULL_MODEL_ARM, decision_at=plan.development.start + DAY * 20),
        outcome(
            "ep-2",
            arm=FULL_MODEL_ARM,
            decision_at=plan.development.start + DAY * 40,
            status="open",
        ),
    ]
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert report.candidate_statistics.sample_size == 1
    assert report.candidate_statistics.unknown_count == 1


def test_statistics_are_deterministic_across_calls():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM)
    rows = linear_episodes(plan, count=15, arms=arms)
    first = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    second = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert first.candidate_statistics.as_dict() == second.candidate_statistics.as_dict()
    assert first.cost_stress.as_dict() == second.cost_stress.as_dict()


# ---------------------------------------------------------------------------
# 7. 2 倍成本压力（G-V02）
# ---------------------------------------------------------------------------


def test_two_times_cost_stress_runs_and_lowers_mean_r():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    report = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=12, arms=arms), registry=registry
    )
    stress = report.cost_stress
    assert stress.multiplier == D("2")
    assert stress.status == STATISTICS_INSUFFICIENT
    assert stress.base_mean_r is not None
    assert stress.stressed_mean_r is not None
    assert stress.stressed_mean_r < stress.base_mean_r
    assert stress.stressed_interval is not None
    assert stress.positive_point_estimate is True


def test_cost_stress_can_flip_positive_gross_to_negative_net():
    """毛利正、费用翻倍后转负必须如实体现（不能只把均值乘个系数）。"""
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    # gross 6 / cost 5 / risk 10 ⇒ base R = 0.1；2 倍成本 ⇒ R = -0.4。
    rows = linear_episodes(
        plan,
        count=6,
        arms=(BASELINE_ARM, FULL_MODEL_ARM),
        gross="6",
        cost="5",
        risk="10",
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry)
    assert report.cost_stress.base_mean_r == D("0.1")
    assert report.cost_stress.stressed_mean_r == D("-0.4")
    assert report.cost_stress.positive_point_estimate is False


def test_cost_stress_multiplier_must_be_at_least_one():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    with pytest.raises(ReplayContractError, match="cost stress multiplier must be >= 1"):
        replay_ablation(
            plan=plan,
            outcomes=linear_episodes(plan, count=2, arms=(FULL_MODEL_ARM,)),
            registry=registry,
            cost_stress_multiplier=D("0.5"),
        )


def test_negative_costs_are_rejected():
    with pytest.raises(ReplayContractError, match="total_cost must be >= 0"):
        outcome("ep-1", decision_at=T0, cost="-1")


# ---------------------------------------------------------------------------
# 8. 重叠不伪造净值
# ---------------------------------------------------------------------------


def test_overlapping_curve_refuses_cumulative_value():
    rows = [
        outcome("ep-1", decision_at=T0, label_bars=10),
        outcome("ep-2", decision_at=T0 + DAY * 3, label_bars=10),
    ]
    curve = descriptive_curve(rows)
    assert curve.status == "blocked_overlapping_episodes"
    assert curve.cumulative_r is None
    assert curve.points == ()
    assert curve.overlapping_pairs == 1
    assert curve.is_account_equity_curve is False


def test_sequential_curve_is_labelled_descriptive_only():
    rows = [
        outcome("ep-1", decision_at=T0, label_bars=10),
        outcome("ep-2", decision_at=T0 + DAY * 10, label_bars=10),
    ]
    curve = descriptive_curve(rows)
    assert curve.status == "descriptive_only_not_account_return"
    assert curve.cumulative_r == D("3")  # (20-5)/10 = 1.5 × 2
    assert curve.may_report_annualized is False
    assert curve.is_account_equity_curve is False


def test_curve_rejects_incomplete_outcomes():
    rows = [
        outcome("ep-1", decision_at=T0, status="open"),
        outcome("ep-2", decision_at=T0 + DAY * 20),
    ]
    curve = descriptive_curve(rows)
    assert curve.status == "blocked_incomplete_outcomes"
    assert curve.cumulative_r is None


def test_curve_rejects_duplicate_episode_ids():
    rows = [outcome("ep-1", decision_at=T0), outcome("ep-1", decision_at=T0 + DAY * 20)]
    with pytest.raises(ReplayContractError, match="duplicate episode"):
        descriptive_curve(rows)


# ---------------------------------------------------------------------------
# 9. 组合回放：预算竞争
# ---------------------------------------------------------------------------


def test_portfolio_competition_rejects_plans_over_budget():
    pools, limits = budget_inputs(per_plan="10", global_cap="15", horizon_cap="15", market_cap="15")
    plans = [
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10),
        PlanRequest("p2", "ep-2", "daily", Market.CRYPTO, D("10"), T0 + DAY * 20, T0 + DAY * 30),
    ]
    outcomes = [
        outcome("ep-1", decision_at=T0),
        outcome("ep-2", decision_at=T0 + DAY * 20),
    ]
    report = replay_portfolio(plans, pools=pools, limits=limits, outcomes=outcomes)
    assert report.granted_plan_ids == ("p1",)
    assert report.rejected_plan_ids == ("p2",)
    assert report.rejected_reason_counts
    assert report.budget_competition_applied is True
    assert report.conservation_ok is True
    # 只汇总被授予的计划：p2 的收益不进任何合计。
    assert report.funded_sum_r == D("1.5")


def test_portfolio_without_competition_is_not_summed():
    """预算不够时不被授予的计划不能进收益合计（禁止单策略收益简单相加）。"""
    pools, limits = budget_inputs(per_plan="10", global_cap="10", horizon_cap="10", market_cap="10")
    plans = [
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10),
        PlanRequest("p2", "ep-2", "daily", Market.CRYPTO, D("10"), T0 + DAY * 20, T0 + DAY * 30),
    ]
    outcomes = [
        outcome("ep-1", decision_at=T0, gross="20"),
        outcome("ep-2", decision_at=T0 + DAY * 20, gross="200"),
    ]
    report = replay_portfolio(plans, pools=pools, limits=limits, outcomes=outcomes)
    assert report.granted_plan_ids == ("p1",)
    # 如果错误地把 p2 也加进来，这里会是 1.5 + 19.5 = 21。
    assert report.funded_sum_r == D("1.5")


def test_portfolio_overlapping_grants_do_not_produce_net_value():
    pools, limits = budget_inputs()
    plans = [
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10),
        PlanRequest("p2", "ep-2", "daily", Market.CRYPTO, D("10"), T0 + DAY * 3, T0 + DAY * 13),
    ]
    outcomes = [
        outcome("ep-1", decision_at=T0, label_bars=10),
        outcome("ep-2", decision_at=T0 + DAY * 3, label_bars=10),
    ]
    report = replay_portfolio(plans, pools=pools, limits=limits, outcomes=outcomes)
    assert report.granted_plan_ids == ("p1", "p2")
    assert report.funded_sum_r is None
    assert report.funded_sum_reason == "overlapping_granted_episodes_must_not_be_summed"
    assert report.curve.status == "blocked_overlapping_episodes"
    assert report.overlapping_granted_pairs == 1


def test_portfolio_never_reports_account_curve_or_annualized():
    pools, limits = budget_inputs()
    plans = [PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10)]
    report = replay_portfolio(
        plans, pools=pools, limits=limits, outcomes=[outcome("ep-1", decision_at=T0)]
    )
    assert report.composite_equity_curve == PORTFOLIO_CURVE_UNAVAILABLE
    assert report.annualized_return is None
    assert report.max_drawdown is None
    assert report.authority == "none"
    payload = report.as_dict()
    assert payload["annualized_return"] is None
    assert payload["max_drawdown"] is None
    assert payload["composite_equity_curve"] == PORTFOLIO_CURVE_UNAVAILABLE


def test_portfolio_reports_base_cost_statistics_and_separate_stress():
    """组合统计用基准成本；2 倍成本单列，避免「合计一种成本、区间另一种成本」。"""
    pools, limits = budget_inputs()
    plans = [
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10),
        PlanRequest("p2", "ep-2", "daily", Market.CRYPTO, D("10"), T0 + DAY * 20, T0 + DAY * 30),
    ]
    outcomes = [
        outcome("ep-1", decision_at=T0, gross="6", cost="5", risk="10"),
        outcome("ep-2", decision_at=T0 + DAY * 20, gross="6", cost="5", risk="10"),
    ]
    report = replay_portfolio(
        plans, pools=pools, limits=limits, outcomes=outcomes, cost_stress_multiplier=D("2")
    )
    assert report.statistics.mean_r == D("0.1")
    assert report.cost_stress.multiplier == D("2")
    assert report.cost_stress.base_mean_r == D("0.1")
    assert report.cost_stress.stressed_mean_r == D("-0.4")
    assert report.cost_stress.positive_point_estimate is False
    # 描述性累计也用基准成本（0.1 + 0.1 = 0.2），不是压力后的负数。
    assert report.curve.cumulative_r == D("0.2")
    assert report.funded_sum_r == D("0.2")


def test_portfolio_requires_matching_risk_denominator():
    pools, limits = budget_inputs()
    plans = [PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10)]
    # 结果里的风险预算与计划申请额不一致 ⇒ R 分母口径不同，直接拒绝。
    outcomes = [outcome("ep-1", decision_at=T0, risk="25")]
    with pytest.raises(ReplayContractError, match="R denominators must be identical"):
        replay_portfolio(plans, pools=pools, limits=limits, outcomes=outcomes)


def test_portfolio_rejects_duplicate_plan_ids():
    pools, limits = budget_inputs()
    plans = [
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10),
        PlanRequest("p1", "ep-2", "daily", Market.CRYPTO, D("10"), T0 + DAY * 20, T0 + DAY * 30),
    ]
    with pytest.raises(ReplayContractError, match="duplicate plan_id"):
        replay_portfolio(plans, pools=pools, limits=limits, outcomes=[])


def test_portfolio_marks_granted_plans_without_known_outcome():
    pools, limits = budget_inputs()
    plans = [PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10)]
    report = replay_portfolio(plans, pools=pools, limits=limits, outcomes=[])
    assert report.unresolved_plan_ids == ("p1",)
    assert report.funded_sum_r is None
    assert report.funded_sum_reason == "granted_plans_without_known_outcome"


def test_portfolio_uses_deterministic_priority_order():
    pools, limits = budget_inputs(per_plan="10", global_cap="10", horizon_cap="10", market_cap="10")
    plans = [
        PlanRequest(
            "p-low", "ep-1", "daily", Market.CRYPTO, D("10"), T0, T0 + DAY * 10, priority=0
        ),
        PlanRequest(
            "p-high",
            "ep-2",
            "daily",
            Market.CRYPTO,
            D("10"),
            T0 + DAY * 20,
            T0 + DAY * 30,
            priority=5,
        ),
    ]
    outcomes = [
        outcome("ep-1", decision_at=T0),
        outcome("ep-2", decision_at=T0 + DAY * 20),
    ]
    report = replay_portfolio(plans, pools=pools, limits=limits, outcomes=outcomes)
    assert report.granted_plan_ids == ("p-high",)


# ---------------------------------------------------------------------------
# 10. 与 rule_grades 对接（G-V04：证据不足不晋级）
# ---------------------------------------------------------------------------


def test_insufficient_evidence_keeps_grade_on_floor():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    report = replay_ablation(
        plan=plan,
        outcomes=linear_episodes(plan, count=5, arms=arms),
        registry=registry,
        engineering_ready=True,
    )
    # 工程链路通过 + 证据不足 ⇒ 停在 ENGINEERING_READY，不晋级。
    assert report.grade is RuleGrade.ENGINEERING_READY
    assert report.evidence_status is EvidenceStatus.INSUFFICIENT_SAMPLE
    assert report.may_claim_win_probability is False
    assert report.disclosure.may_claim_win_probability is False


def test_engineering_not_ready_forces_research_only():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    report = replay_ablation(
        plan=plan,
        outcomes=linear_episodes(plan, count=5, arms=(FULL_MODEL_ARM,)),
        registry=registry,
        engineering_ready=False,
    )
    assert report.grade is RuleGrade.RESEARCH_ONLY


def test_holdout_violation_blocks_holdout_evidence():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    rows = linear_episodes(plan, count=8, arms=arms)
    # 选参尝试污染保留集 ⇒ promotion_evidence.holdout_untouched=False。
    registry.register(
        arm=BASELINE_ARM,
        version="v1",
        parameters={"stop_atr": D("2.5")},
        sample_start=plan.holdout.start,
        sample_end=plan.holdout.end,
        split=SPLIT_HOLDOUT,
        purpose=AttemptPurpose.PARAMETER_SELECTION,
        outcome="completed",
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry, engineering_ready=True)
    assert report.promotion_evidence.holdout_untouched is False
    assert report.holdout_violation_attempt_ids
    assert report.grade is not RuleGrade.EVIDENCE_SUPPORTED


def test_missing_registration_blocks_promotion_evidence():
    plan = make_plan()
    registry = ExperimentRegistry()
    # 一个都不登记 ⇒ coverage 不完整 ⇒ all_parameter_attempts_registered=False。
    report = replay_ablation(
        plan=plan,
        outcomes=linear_episodes(plan, count=4, arms=(FULL_MODEL_ARM,)),
        registry=registry,
        engineering_ready=True,
    )
    assert report.coverage.complete is False
    assert report.promotion_evidence.all_parameter_attempts_registered is False
    assert report.grade is not RuleGrade.EVIDENCE_SUPPORTED


def test_promotion_evidence_counts_only_three_windows_with_samples():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    rows = linear_episodes(plan, count=6, arms=arms)
    rows.extend(
        outcome(
            f"ho-{index}",
            arm=FULL_MODEL_ARM,
            decision_at=plan.holdout.start + DAY * (10 + index * 12),
        )
        for index in range(6)
    )
    rows.extend(
        outcome(
            f"va-{index}",
            arm=FULL_MODEL_ARM,
            decision_at=plan.validation.start + DAY * (10 + index * 12),
        )
        for index in range(4)
    )
    report = replay_ablation(plan=plan, outcomes=rows, registry=registry, engineering_ready=True)
    assert report.promotion_evidence.evaluation_windows == MIN_EVALUATION_WINDOWS
    # 晋级样本量取最终保留集（不是全样本池）；保留集只有 6 个 ⇒ 仍不晋级。
    assert report.promotion_evidence.independent_episodes == (
        report.holdout_statistics.independent_episodes
    )
    assert report.promotion_evidence.independent_episodes < MIN_INDEPENDENT_EPISODES
    assert report.candidate_statistics.independent_episodes > (
        report.promotion_evidence.independent_episodes
    )
    assert report.grade is RuleGrade.ENGINEERING_READY


def test_report_discloses_that_composite_curve_is_unavailable():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    report = replay_ablation(
        plan=plan,
        outcomes=linear_episodes(plan, count=4, arms=(FULL_MODEL_ARM,)),
        registry=registry,
    )
    assert report.may_show_composite_equity_curve is False
    assert report.as_dict()["may_show_composite_equity_curve"] is False


# ---------------------------------------------------------------------------
# 11. 输入校验（禁止 float / naive / 负成本）
# ---------------------------------------------------------------------------


def test_episode_rejects_float_amounts():
    with pytest.raises(TypeError, match="must be Decimal"):
        EpisodeOutcome(
            episode_id="ep-1",
            arm=FULL_MODEL_ARM,
            decision_at=T0,
            label_end_at=T0 + DAY * 5,
            gross_pnl=20.0,
            total_cost=D("5"),
            risk_budget=D("10"),
        )


def test_episode_rejects_naive_timestamps():
    with pytest.raises(ReplayContractError, match="timezone-aware"):
        EpisodeOutcome(
            episode_id="ep-1",
            arm=FULL_MODEL_ARM,
            decision_at=datetime(2026, 1, 1),
            label_end_at=T0 + DAY * 5,
            gross_pnl=D("20"),
            total_cost=D("5"),
            risk_budget=D("10"),
        )


def test_episode_rejects_exit_outside_observation_window():
    with pytest.raises(ReplayContractError, match="exit_at"):
        EpisodeOutcome(
            episode_id="ep-1",
            arm=FULL_MODEL_ARM,
            decision_at=T0,
            label_end_at=T0 + DAY * 5,
            gross_pnl=D("20"),
            total_cost=D("5"),
            risk_budget=D("10"),
            exit_at=T0 + DAY * 6,
        )


def test_plan_request_rejects_zero_risk():
    with pytest.raises(ReplayContractError, match="risk_amount must be > 0"):
        PlanRequest("p1", "ep-1", "daily", Market.CRYPTO, D("0"), T0, T0 + DAY)


def test_plan_request_rejects_unknown_horizon():
    with pytest.raises(ReplayContractError, match="unknown horizon"):
        PlanRequest("p1", "ep-1", "monthly", Market.CRYPTO, D("10"), T0, T0 + DAY)


def test_scope_rejects_unknown_market():
    with pytest.raises(ReplayContractError, match="invalid scope enum"):
        ExperimentScope("btc-usdt-perp", "daily", "trend_pullback", Direction.LONG, "fx")


# ---------------------------------------------------------------------------
# 12. 诚实性静态守卫：报告不得出现概率/优势/净值语言
# ---------------------------------------------------------------------------


def test_report_payload_never_claims_probability_or_edge():
    plan = make_plan()
    registry = ExperimentRegistry()
    register_all_arms(registry, plan=plan)
    arms = (BASELINE_ARM, FULL_MODEL_ARM, *[plus_arm(m) for m in ABLATION_MODULES])
    payload = replay_ablation(
        plan=plan, outcomes=linear_episodes(plan, count=6, arms=arms), registry=registry
    ).as_dict()
    assert payload["probability_evaluation"] == "not_calibrated"
    assert payload["edge_claim"] == "none"
    assert payload["may_claim_win_probability"] is False
    assert payload["may_show_composite_equity_curve"] is False
    for split in payload["splits"]:
        assert split["statistics"]["probability_evaluation"] == "not_calibrated"
        assert split["statistics"]["edge_claim"] == "none"
        # 样本不足时胜率必须为 None（不是 0，也不是某个"看起来还行"的数）。
        if split["statistics"]["status"] == STATISTICS_INSUFFICIENT:
            assert split["statistics"]["win_rate"] is None


def test_module_docstring_states_engineering_only_scope():
    from app.services.trading_workspace import replay as module

    doc = module.__doc__ or ""
    assert "工程化回放框架" in doc
    assert "不产出任何优势声明" in doc
    assert "insufficient_sample" in doc


def test_module_exports_are_declared_in_dunder_all():
    from app.services.trading_workspace import replay as module

    for name in (
        "FrozenSamplePlan",
        "ExperimentRegistry",
        "EpisodeOutcome",
        "replay_ablation",
        "replay_portfolio",
    ):
        assert name in module.__all__, name
