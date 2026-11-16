"""规则等级与晋级协议守卫（P09.4 / G-V04，2026-11-17）。

核心不变量：**证据不足时优势声明必须为 0**，且等级只降不升。
这些断言保护的是「系统不许吹牛」这条产品级约束，不是可选优化。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.trading_workspace.rule_grades import (
    GRADE_POLICY_VERSION,
    MIN_EVALUATION_WINDOWS,
    MIN_INDEPENDENT_EPISODES,
    EvidenceStatus,
    PromotionEvidence,
    RuleGrade,
    disclosure_for,
    evaluate_promotion_evidence,
    resolve_grade,
)


def _sufficient(**overrides) -> PromotionEvidence:
    base = dict(
        independent_episodes=MIN_INDEPENDENT_EPISODES,
        evaluation_windows=MIN_EVALUATION_WINDOWS,
        holdout_untouched=True,
        all_parameter_attempts_registered=True,
        cost_stress_2x_point_estimate=Decimal("0.05"),
        holdout_mean_r_ci_low=Decimal("0.01"),
        risk_budget_positive=True,
    )
    base.update(overrides)
    return PromotionEvidence(**base)


def test_policy_version_is_stamped():
    assert GRADE_POLICY_VERSION.startswith("trading-workspace-rule-grades")


@pytest.mark.parametrize(
    "overrides,status",
    [
        ({}, EvidenceStatus.SUFFICIENT),
        ({"risk_budget_positive": False}, EvidenceStatus.ZERO_RISK_BUDGET),
        (
            {"independent_episodes": MIN_INDEPENDENT_EPISODES - 1},
            EvidenceStatus.INSUFFICIENT_SAMPLE,
        ),
        ({"evaluation_windows": MIN_EVALUATION_WINDOWS - 1}, EvidenceStatus.INSUFFICIENT_WINDOWS),
        ({"holdout_untouched": False}, EvidenceStatus.NO_HOLDOUT),
        ({"all_parameter_attempts_registered": False}, EvidenceStatus.UNREGISTERED_PARAMS),
        ({"holdout_mean_r_ci_low": Decimal("0")}, EvidenceStatus.CI_NOT_POSITIVE),
        ({"holdout_mean_r_ci_low": None}, EvidenceStatus.CI_NOT_POSITIVE),
        ({"cost_stress_2x_point_estimate": Decimal("-0.01")}, EvidenceStatus.NOT_COST_STRESSED),
        ({"cost_stress_2x_point_estimate": None}, EvidenceStatus.NOT_COST_STRESSED),
    ],
)
def test_evidence_gate_order(overrides, status):
    assert evaluate_promotion_evidence(_sufficient(**overrides)) is status


def test_not_engineering_ready_caps_at_research_only():
    grade, status = resolve_grade(engineering_ready=False, evidence=_sufficient())
    assert grade is RuleGrade.RESEARCH_ONLY
    assert status is None


def test_engineering_ready_without_evidence_caps_at_engineering():
    grade, status = resolve_grade(engineering_ready=True, evidence=None)
    assert grade is RuleGrade.ENGINEERING_READY
    assert status is None


def test_insufficient_evidence_cannot_claim_evidence_supported():
    """缺样本时即便调用方声称 EVIDENCE_SUPPORTED，也最多到 ENGINEERING_READY。"""
    grade, status = resolve_grade(
        engineering_ready=True,
        evidence=_sufficient(independent_episodes=10),
        claimed=RuleGrade.EVIDENCE_SUPPORTED,
    )
    assert grade is RuleGrade.ENGINEERING_READY
    assert status is EvidenceStatus.INSUFFICIENT_SAMPLE


def test_sufficient_evidence_allows_promotion():
    grade, status = resolve_grade(
        engineering_ready=True,
        evidence=_sufficient(),
        claimed=RuleGrade.EVIDENCE_SUPPORTED,
    )
    assert grade is RuleGrade.EVIDENCE_SUPPORTED
    assert status is EvidenceStatus.SUFFICIENT


def test_grade_never_exceeds_claimed():
    """证据充足也不能替调用方抬级。"""
    grade, _ = resolve_grade(
        engineering_ready=True,
        evidence=_sufficient(),
        claimed=RuleGrade.RESEARCH_ONLY,
    )
    assert grade is RuleGrade.RESEARCH_ONLY


def test_disclosure_forbids_win_probability_below_evidence_supported():
    disclosure = disclosure_for(
        engineering_ready=True,
        evidence=_sufficient(independent_episodes=0),
        claimed=RuleGrade.EVIDENCE_SUPPORTED,
    )
    assert disclosure.grade is RuleGrade.ENGINEERING_READY
    assert disclosure.may_claim_win_probability is False
    assert disclosure.as_dict()["may_claim_win_probability"] is False


def test_disclosure_forbids_composite_equity_curve_always():
    """组合年化/最大回撤需要完整情景账本，本层永不声明可展示。"""
    disclosure = disclosure_for(
        engineering_ready=True, evidence=_sufficient(), claimed=RuleGrade.EVIDENCE_SUPPORTED
    )
    assert disclosure.may_show_composite_equity_curve is False
    assert disclosure.as_dict()["may_show_composite_equity_curve"] is False


def test_evidence_rejects_negative_counts():
    with pytest.raises(ValueError):
        PromotionEvidence(independent_episodes=-1)
    with pytest.raises(ValueError):
        PromotionEvidence(evaluation_windows=-1)


def test_evidence_rejects_bool_as_count():
    with pytest.raises(TypeError):
        PromotionEvidence(independent_episodes=True)
