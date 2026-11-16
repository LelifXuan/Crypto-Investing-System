"""规则等级与晋级协议（P09.4，M 主控）。

验收矩阵 G-V04 要求「工程可用与优势声明分级；统计依据不足时获利概率/已验证优势
声明为 0」。本模块把分级**变成代码可校验的事实**，而不是文档里的口头约定：

- ``RuleGrade``：RESEARCH_ONLY（工程可用、未证优势）/ ENGINEERING_READY（工程
  与数据链路通过，仍未证优势）/ EVIDENCE_SUPPORTED（保留集统计通过）。
- ``PromotionEvidence``：晋级所需的样本与统计证据；缺任一项即 ``insufficient_sample``，
  不得输出概率或优势声明。
- ``resolve_grade``：**只降不升**——缺证据时无论调用方声称什么，都返回 RESEARCH_ONLY。

设计约束（验收矩阵 §8 候选晋级协议）：
1. 至少 3 段按时间推进的评估区间；开发/验证/最终保留集边界在选参前登记。
2. 每个策略族×级别×市场候选最低 100 个独立 episode（还须报告聚类调整后的有效样本）。
3. R = episode 净模拟收益 / episode 事前冻结的总风险预算；基线/候选同分母。
4. 声明「费用后正期望获支持」需最终保留集平均 R 的 95% 区间下界 > 0，
   且 2 倍成本压力下点估计仍为正。
5. 组合预算/价格路径/现金流不完整时不输出组合年化或最大回撤作为有效结果。

本模块**不计算**这些统计（那属于回放与消融实验，需要真实样本）；它定义
「什么算证据」与「证据不足时允许说什么」，供回放层与前端消费。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

GRADE_POLICY_VERSION = "trading-workspace-rule-grades-v1"

# 晋级最低样本（验收矩阵 §8 第 2 条）。这是**最低**要求，不是充分条件。
MIN_INDEPENDENT_EPISODES = 100
MIN_EVALUATION_WINDOWS = 3


class RuleGrade(str, Enum):
    """规则晋级等级。数值越大越强；``resolve_grade`` 只会向下取。"""

    RESEARCH_ONLY = "research_only"
    ENGINEERING_READY = "engineering_ready"
    EVIDENCE_SUPPORTED = "evidence_supported"

    @property
    def rank(self) -> int:
        return {
            RuleGrade.RESEARCH_ONLY: 0,
            RuleGrade.ENGINEERING_READY: 1,
            RuleGrade.EVIDENCE_SUPPORTED: 2,
        }[self]


class EvidenceStatus(str, Enum):
    """晋级证据的判定结果。除 SUFFICIENT 外一律不得声明优势。"""

    SUFFICIENT = "sufficient"
    INSUFFICIENT_SAMPLE = "insufficient_sample"
    INSUFFICIENT_WINDOWS = "insufficient_windows"
    NO_HOLDOUT = "no_holdout"
    NOT_COST_STRESSED = "not_cost_stressed"
    CI_NOT_POSITIVE = "ci_not_positive"
    ZERO_RISK_BUDGET = "zero_risk_budget"
    UNREGISTERED_PARAMS = "unregistered_params"


@dataclass(frozen=True, slots=True)
class PromotionEvidence:
    """一次晋级评估的输入证据（由回放/消融层产出，本类只判定）。

    所有计数必须来自**独立 episode**（不是 K 线数、不是重复触发的次数）。
    """

    independent_episodes: int = 0
    evaluation_windows: int = 0
    holdout_untouched: bool = False
    all_parameter_attempts_registered: bool = False
    cost_stress_2x_point_estimate: Decimal | None = None
    holdout_mean_r_ci_low: Decimal | None = None
    risk_budget_positive: bool = True

    def __post_init__(self) -> None:
        for name in ("independent_episodes", "evaluation_windows"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int")
            if value < 0:
                raise ValueError(f"{name} must be >= 0")


def evaluate_promotion_evidence(evidence: PromotionEvidence) -> EvidenceStatus:
    """按验收矩阵 §8 顺序判定证据是否足以支撑优势声明。

    顺序故意把「样本/区间/保留集」放在统计量之前：样本不足时讨论置信区间没有意义。
    """
    if not evidence.risk_budget_positive:
        return EvidenceStatus.ZERO_RISK_BUDGET
    if evidence.independent_episodes < MIN_INDEPENDENT_EPISODES:
        return EvidenceStatus.INSUFFICIENT_SAMPLE
    if evidence.evaluation_windows < MIN_EVALUATION_WINDOWS:
        return EvidenceStatus.INSUFFICIENT_WINDOWS
    if not evidence.holdout_untouched:
        return EvidenceStatus.NO_HOLDOUT
    if not evidence.all_parameter_attempts_registered:
        return EvidenceStatus.UNREGISTERED_PARAMS
    if evidence.holdout_mean_r_ci_low is None or evidence.holdout_mean_r_ci_low <= 0:
        return EvidenceStatus.CI_NOT_POSITIVE
    if (
        evidence.cost_stress_2x_point_estimate is None
        or evidence.cost_stress_2x_point_estimate <= 0
    ):
        return EvidenceStatus.NOT_COST_STRESSED
    return EvidenceStatus.SUFFICIENT


def resolve_grade(
    *,
    engineering_ready: bool,
    evidence: PromotionEvidence | None = None,
    claimed: RuleGrade | None = None,
) -> tuple[RuleGrade, EvidenceStatus | None]:
    """解析规则的**可声明等级**：只降不升。

    ``claimed`` 为 ``None`` 表示调用方不作额外声明，函数只按证据封顶；
    显式传入时再与证据上限取较低者（不替调用方抬级，也不无故压级）。

    - ``engineering_ready=False`` ⇒ 恒为 RESEARCH_ONLY（连工程链路都没通过）。
    - ``engineering_ready=True`` 但证据不足 ⇒ 最高到 ENGINEERING_READY。
    - 证据充足 ⇒ 可为 EVIDENCE_SUPPORTED。
    """
    if not engineering_ready:
        return RuleGrade.RESEARCH_ONLY, None
    if evidence is None:
        ceiling = RuleGrade.ENGINEERING_READY
        status: EvidenceStatus | None = None
    else:
        status = evaluate_promotion_evidence(evidence)
        ceiling = (
            RuleGrade.EVIDENCE_SUPPORTED
            if status is EvidenceStatus.SUFFICIENT
            else RuleGrade.ENGINEERING_READY
        )
    if claimed is None:
        return ceiling, status
    return _min(claimed, ceiling), status


def _min(a: RuleGrade, b: RuleGrade) -> RuleGrade:
    return a if a.rank <= b.rank else b


@dataclass(frozen=True, slots=True)
class GradeDisclosure:
    """面向用户/前端的等级声明（G-V04：证据不足时优势声明为 0）。"""

    grade: RuleGrade
    evidence_status: EvidenceStatus | None
    policy_version: str = GRADE_POLICY_VERSION

    @property
    def may_claim_win_probability(self) -> bool:
        """只有 EVIDENCE_SUPPORTED 才允许谈概率/已验证优势。"""
        return self.grade is RuleGrade.EVIDENCE_SUPPORTED

    @property
    def may_show_composite_equity_curve(self) -> bool:
        """组合年化/最大回撤只在完整情景账本下才有效（§8 第 5 条）。

        本字段独立于 grade：即使规则已晋级，缺完整组合预算/现金流时仍不得展示。
        """
        return False

    def as_dict(self) -> dict[str, object]:
        return {
            "grade": self.grade.value,
            "evidence_status": self.evidence_status.value if self.evidence_status else None,
            "policy_version": self.policy_version,
            "may_claim_win_probability": self.may_claim_win_probability,
            "may_show_composite_equity_curve": self.may_show_composite_equity_curve,
        }


def disclosure_for(
    *,
    engineering_ready: bool,
    evidence: PromotionEvidence | None = None,
    claimed: RuleGrade | None = None,
) -> GradeDisclosure:
    grade, status = resolve_grade(
        engineering_ready=engineering_ready, evidence=evidence, claimed=claimed
    )
    return GradeDisclosure(grade=grade, evidence_status=status)
