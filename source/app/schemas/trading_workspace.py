"""交易工作区共享合同（W1-M 冻结：trading-workspace-contract-v1）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §2「核心合同与状态」表，
由主控 M 冻结最低必要字段；执行槽 A/B/C 只消费本合同，不得自定义同名不同义字段。
字段调整须由主控发布新版本号并附迁移说明（编排方案 §5）。

硬性语义（算法合同 §2）：
- 分析标的与执行产品分开（Instrument.instrument_id vs Plan.execution_instrument_id）；
  XAUT、黄金现货、黄金期货是不同身份。
- 交易级别（primary_horizon）不是 K 线计算周期（bar_interval）。
- Observation 必须带可知时间三元组（event_time / available_at / received_at）：
  历史决策只使用当时可知的版本，缺值不能填零。
- 可用态（AvailabilityState）与市场方向分开，ready/stale/missing 等不充当多空方向。
- 机会生命周期 watching → armed → triggered → expired/invalidated/closed；
  blocked_reasons 是独立限制集合，数据中断不得改写为市场失效。
- 条件满足不等于已成交；执行参考价必须单独核验时效（候选最大年龄 60 秒，
  验收矩阵 G-D03 注记，由产品/来源合同最终确认）。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CONTRACT_VERSION = "trading-workspace-contract-v1"


class Market(str, Enum):
    CRYPTO = "crypto"
    COMMODITY = "commodity"
    EQUITY = "equity"
    # C71/P08：传统工作区市场（XQQQ/XAUT OKX 现货代币），与 URL ?market=traditional 对齐。
    TRADITIONAL = "traditional"


class Direction(str, Enum):
    LONG = "long"
    SHORT = "short"


class SetupType(str, Enum):
    """首版仅两类新规则（算法合同 §14）；旧 price_breakout 等保留历史解释，不入新默认。"""

    TREND_PULLBACK = "trend_pullback"
    BREAKOUT_RETEST = "breakout_retest"


class OpportunityState(str, Enum):
    WATCHING = "watching"
    ARMED = "armed"
    TRIGGERED = "triggered"
    EXPIRED = "expired"
    INVALIDATED = "invalidated"
    CLOSED = "closed"


class AvailabilityState(str, Enum):
    READY = "ready"
    STALE = "stale"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


class ObservationQuality(str, Enum):
    OK = "ok"
    REVISED = "revised"
    SUSPECT = "suspect"
    MISSING = "missing"


class Instrument(BaseModel):
    """标的与执行产品身份（G-D01：跨身份混用 0 次）。"""

    model_config = ConfigDict(extra="forbid")

    instrument_id: str
    market: Market
    asset: str
    venue: str
    product: str
    quote_currency: str
    settle_currency: str
    multiplier: Decimal = Field(ge=0)
    tick_size: Decimal = Field(gt=0)
    lot_size: Decimal = Field(gt=0)
    calendar_id: str
    valid_from: datetime
    valid_to: datetime | None = None
    # 空头可行性是工具能力事实：普通未借券现货不能凭空做空（算法合同 §14）。
    shortable: bool = False
    borrow_uncertain: bool = False


class Series(BaseModel):
    """行情序列身份：交易级别不是 K 线周期；正常时段与盘前盘后不能混用。"""

    model_config = ConfigDict(extra="forbid")

    series_id: str
    instrument_id: str
    bar_interval: str  # "1w" / "1d" / "4h" …
    session: str = "regular"  # "regular" / "pre_post" / "24x7"
    price_basis: str  # "trade" / "mark" / "index" …
    volume_unit: str  # "contracts" / "coins" / "shares" / "currency"
    provider: str


class Observation(BaseModel):
    """带身份与可知时间的事实（G-D03：未来事实混入 0 次）。

    可知时间语义：event_time 是事实所属时刻，available_at 是该事实在世界上
    可被获知的时刻（宏观排期类事件允许 available_at 早于 event_time——排期
    本身先于事件发生），received_at 是本系统收到的时刻，必须不早于
    available_at（不可能在可知之前收到）。历史决策只允许使用
    as_of <= available_at 的版本。
    """

    model_config = ConfigDict(extra="forbid")

    scope: str  # series_id 或合成作用域（如 "btc:onchain"）
    value: Decimal
    unit: str
    event_time: datetime
    available_at: datetime
    received_at: datetime
    source_revision: str | None = None
    quality: ObservationQuality = ObservationQuality.OK

    @model_validator(mode="after")
    def _check_knowability_clock(self) -> Observation:
        if self.received_at < self.available_at:
            raise ValueError("received_at must not be earlier than available_at")
        return self


class FeatureSet(BaseModel):
    """同输入同版本产生同业务内容（G-V01 业务哈希一致）。"""

    model_config = ConfigDict(extra="forbid")

    input_hash: str
    as_of: datetime
    formula_version: str
    profile_version: str
    features: dict[str, Decimal | None]
    availability: dict[str, AvailabilityState]


class TriggerReview(BaseModel):
    """Frozen trigger-to-publication price-path review, not a fill or PnL."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["trigger-review-v1"] = "trigger-review-v1"
    status: Literal["unverified", "verified", "terminal"] = "unverified"
    reason: str
    as_of: datetime
    checked_through: datetime | None = None
    input_bar_count: int
    bars_checked: int = 0
    terminal_kind: str | None = None
    terminal_at: datetime | None = None


class TriggerReviewAtClose(TriggerReview):
    """Last input close and elapsed bars, independent of an earlier path exit."""

    reference_close_at: datetime
    reference_close: Decimal = Field(gt=0)
    elapsed_bars: int | None = Field(ge=0)


class Opportunity(BaseModel):
    """一个机会唯一归属一个级别；重复尝试仍归同一 episode（算法合同 §2）。"""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    episode_id: str
    market: Market
    primary_horizon: str  # "weekly" / "daily" / "h4" …
    direction: Direction
    setup: SetupType
    state: OpportunityState
    trigger: dict[str, Decimal | str | None]
    invalidation: dict[str, Decimal | str | None]
    expires_at: datetime | None = None
    # 独立限制集合：数据中断/额度缺失不得写入 invalidation 冒充市场失效。
    blocked_reasons: list[str] = Field(default_factory=list)
    attempts: int = 0
    # Additive event-clock extension: never substitute publication/as_of for this
    # historical confirmation close. Older immutable publications omit it.
    triggered_at: datetime | None = None
    trigger_review: TriggerReviewAtClose | TriggerReview | None = None


class OpportunityValidity(BaseModel):
    """Read-time tracking facts for this exact publication, not a new signal."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["unverified", "verified", "terminal"] = "unverified"
    reason: str = "historical_trigger_current_validity_unverified"
    judgment_id: str | None = None
    last_checked_at: datetime | None = None
    checked_bar_open_at: datetime | None = None
    tracking_phase: str | None = None
    terminal_kind: str | None = None
    terminal_at: datetime | None = None
    checked_through: datetime | None = None
    review_published_at: datetime | None = None


class OpportunityRead(Opportunity):
    """Additive v1 read extension; never persisted into an immutable body."""

    current_validity: OpportunityValidity = Field(default_factory=OpportunityValidity)


class Plan(BaseModel):
    """条件满足不等于已成交；执行参考价单独核验时效。

    几何边界（A11）：entry_zone_low <= entry_zone_high；保护止损是独立的
    交易计划风险边界，不得落在入场区内（多空两侧都无意义）。方向关系的
    完整校验（多头止损<入场区、空头镜像）由 scan_safety 层按 opportunity
    方向执行；本层只拒绝方向无关的几何矛盾。
    """

    model_config = ConfigDict(extra="forbid")

    opportunity_version: str
    execution_instrument_id: str
    entry_zone_low: Decimal
    entry_zone_high: Decimal
    protective_stop: Decimal
    targets: list[Decimal] = Field(default_factory=list)
    deadline: datetime | None = None
    risk_policy_id: str
    # 首版机会规则标记 research_only，不是已校准交易参数（算法合同 §14）。
    research_only: bool = True

    @model_validator(mode="after")
    def _check_geometry(self) -> Plan:
        if self.entry_zone_low > self.entry_zone_high:
            raise ValueError("entry_zone_low must be <= entry_zone_high")
        if self.entry_zone_low <= self.protective_stop <= self.entry_zone_high:
            raise ValueError("protective_stop must not lie inside the entry zone")
        return self


class BudgetPolicy(BaseModel):
    """用户已确认比例与尚未确定参数分别保存；不读取账户也能研究（G-R04）。"""

    model_config = ConfigDict(extra="forbid")

    policy_version: str
    report_currency: str
    capital_basis: str
    horizon_weights: dict[str, Decimal]  # {"weekly": 0.50, "daily": 0.30, "h4": 0.10, "cash": 0.10}
    market_splits: dict[str, dict[str, Decimal]]
    risk_limits: dict[str, Decimal | None] = Field(default_factory=dict)
    leverage_policy: dict[str, Decimal | None] = Field(default_factory=dict)
    pending_params: list[str] = Field(default_factory=list)


class PublishedView(BaseModel):
    """扫描与详情引用同一结果；旧快照有身份且可回放（G-O04）。"""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    as_of: datetime
    opportunity_version: str
    source_refs: list[str] = Field(default_factory=list)
    system_availability: AvailabilityState = AvailabilityState.READY
    contract_version: str = CONTRACT_VERSION
