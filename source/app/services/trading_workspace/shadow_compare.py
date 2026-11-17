"""新旧结果影子对照（P03.4 / G-V01：trading-workspace-shadow-report-v1）。

路线图 §8 P03.4 要求「新旧结果影子对照，保存差异原因；区分修正、策略变化、来源
差异与未解释冲突；**未解释关键字段差异为 0 后才切换**」。本模块把这条要求做成
**可执行的判定器**，而不是文档里的口头约定：

- 新侧：本模块自己调用 :func:`setups.evaluate_setups`（只读复用），因此新侧结果永远
  来自当前 ``SETUP_RULES_VERSION``，不存在「拿旧回放冒充新规则业绩」的空间；
- 旧侧：**不导入**任何旧 strategy 管线。调用方注入 ``legacy_runner`` 回调，把旧管线
  结果归一化成 :class:`LegacyResultSet`。这样本模块不依赖 ``strategy_unified`` /
  ``strategy_signal`` 的内部形态，旧链退役后对照器仍然可用（可用于历史回放复核）。

四类差异（互斥，每条结论都带机器可读的判定依据 ``basis``）
----------------------------------------------------------
- ``correction``（修正）：**旧结果本身有错**。由冻结的几何不变量客观判定（入场区
  上下沿颠倒/非正、保护止损落进入场区、目标不在盈利一侧、追价上限不可达、
  净风险<=0、收益风险比与自报净收益/净风险不符）。新侧不变量通过是前提，
  因此「修正」不掩盖新规则自身的错误。
- ``strategy_change``（策略变化）：**规则定义不同**导致的差异。只接受两种显式依据：
  旧记录声明该字段 ``not_produced``（旧规则族本就不产出该字段），或调用方登记了
  覆盖该 (setup, direction, field) 的 :class:`StrategyDelta`（附必填原因）。
  旧规则族根本没有对应规则（``absent_keys``）同样记为策略变化——这正是
  「新规则不是旧规则的改名」的事实记录。
- ``source_diff``（来源差异）：两侧数据来源/身份不同。按路线图要求**不产出字段
  差异**，整条样本标记为不可比（``INCOMPARABLE`` + ``reason=source_identity``），
  但仍单列计数，供报告区分「不可比」与「已对照一致」。
- ``unexplained``（未解释冲突）：既没有客观错误证据、也没有登记解释的字段差异。
  每条都带字段路径与双方值（:class:`FieldDifference`）。``unexplained>0`` 时
  切换门禁必然为 False。

不可比判定（比「差异」更重要的诚实性）
--------------------------------------
同一冻结输入才允许逐字段对照。判定顺序固定为「身份先于参数版本，参数版本先于内容
哈希」——内容不同若由身份不同导致，归因到身份才是正确解释：

1. ``source_id`` 不同 → ``source_identity``（即 source_diff）
2. ``instrument_id`` 不同 → ``instrument``
3. ``primary_horizon`` / ``bar_interval`` 不同 → ``horizon``
4. ``profile_version`` 不同 → ``profile_version``
5. ``as_of`` 不同 → ``as_of``
6. 旧侧 ``rules_version`` 与登记的期望版本不同 → ``param_version``
7. 旧侧 ``input_hash`` 与本模块内容寻址的 ``frozen_input_hash()`` 不同 → ``input_hash``

不可比样本**不产生任何字段差异**（``differences == ()``），也不计入 ``compared``。

切换门禁
--------
:func:`can_switch_to_new` 仅在下列三条同时成立时返回 True：

- ``unexplained_count == 0``（未解释关键字段差异为 0）
- ``incomparable_count == 0``（没有不可比样本，含 source_diff）
- ``field_compared_count >= min_compared_units``（真实逐字段样本覆盖达到阈值）

阈值为参数，默认 ``DEFAULT_MIN_COMPARED_UNITS = 100``：验收矩阵 §8 第 2 条把 100
个独立 episode 定为最低样本要求，本模块沿用同一数量级作为覆盖下限，并允许调用方
显式下调（下调值会写入报告，不会被隐藏）。``field_compared_count`` 而不是
``compared_count``：把「旧规则族没有对应规则」也算作覆盖，等于用未迁移的规则凑样本。

报告内混了多个旧规则版本时，门禁同样关闭（``mixed_legacy_versions`` 阻断项）：
不同参数版本的样本不能合成一个「已对照」结论。报告本身仍然有效可存档。

接入状态（诚实声明）
--------------------
本模块**尚未接入真实旧管线**：新侧完全由本文件现算，旧侧必须由调用方注入
``legacy_runner``。在调用方完成 P00 清单 7 的旧链对接（读取
``strategy_decision`` / ``strategy_signal`` 历史事实并映射为 :class:`LegacyRecord`）
之前，任何「新旧结果已对照」的结论都不成立。因此本模块只提供判定器与门禁，
不声称 P03.4 的真实验证已完成；G-V01 的最终证据仍需 P09 回放报告层产出。

本模块不做的事（属其他任务卡）：episode 身份（lifecycle.py）、发布投影
（projection.py）、回放成交与统计晋级（P09）、读取旧库（P00 只读历史）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Protocol

from app.schemas.trading_workspace import Direction
from app.services.trading_workspace.setups import (
    SETUP_RULES,
    SETUP_RULES_VERSION,
    SetupEvaluation,
    SetupInputs,
    evaluate_setups,
)

SHADOW_REPORT_VERSION = "trading-workspace-shadow-report-v1"

#: 切换门禁的默认覆盖下限（验收矩阵 §8 第 2 条的最低独立样本数量级）。
DEFAULT_MIN_COMPARED_UNITS = 100

_INPUT_HASH_VERSION = "shadow-input-v1"
_BUSINESS_HASH_VERSION = "shadow-business-v1"
_RR_TOLERANCE = Fraction(1, 10**9)


class ShadowCompareError(ValueError):
    """影子对照的输入自相矛盾（重复样本、float 价格、空解释等）。"""


# ---------------------------------------------------------------------------
# 归类与判定依据（机器可读常量；报告里的 basis 只允许取这些值）
# ---------------------------------------------------------------------------


class ShadowVerdict(str, Enum):
    """一条对照单位的唯一结论（互斥；``INCOMPARABLE`` 不是差异，是不可比）。"""

    MATCH = "match"
    CORRECTION = "correction"
    STRATEGY_CHANGE = "strategy_change"
    UNEXPLAINED = "unexplained"
    INCOMPARABLE = "incomparable"


class IncomparableReason(str, Enum):
    """不可比的具体原因；``SOURCE_IDENTITY`` 即路线图里的 source_diff。"""

    SOURCE_IDENTITY = "source_identity"
    INSTRUMENT = "instrument"
    HORIZON = "horizon"
    PROFILE_VERSION = "profile_version"
    AS_OF = "as_of"
    PARAM_VERSION = "param_version"
    INPUT_HASH = "input_hash"


BASIS_FIELDS_IDENTICAL = "fields_identical"
BASIS_LEGACY_INVARIANT = "legacy_invariant_violated"
BASIS_NEW_INVARIANT = "new_side_invariant_violated"
BASIS_DECLARED_DELTA = "declared_strategy_delta"
BASIS_NOT_PRODUCED = "legacy_rule_does_not_produce_field"
BASIS_LEGACY_RULE_ABSENT = "legacy_rule_absent"
BASIS_NEW_RULE_ABSENT = "new_rule_absent"
BASIS_NO_EXPLANATION = "no_declared_explanation"
BASIS_MISSING_LEGACY = "missing_legacy_result"

#: 逐字段对照的关键字段（顺序稳定，便于报告与哈希）。
COMPARED_FIELDS: tuple[str, ...] = (
    "state",
    "entry_zone_low",
    "entry_zone_high",
    "protective_stop",
    "target",
    "chase_limit",
    "rr_screen",
)

#: 几何不变量 id（correction 的判定依据）。
INVARIANT_ZONE_ORDER = "zone_low_le_high"
INVARIANT_ZONE_POSITIVE = "zone_bounds_positive"
INVARIANT_PROTECTIVE_OUTSIDE_ZONE = "protective_outside_entry_zone"
INVARIANT_TARGET_BEYOND_ZONE = "target_beyond_entry_zone"
INVARIANT_CHASE_LIMIT_REACHABLE = "chase_limit_reachable"
INVARIANT_RISK_POSITIVE = "net_risk_positive"
INVARIANT_RR_CONSISTENT = "reward_risk_consistent"


# ---------------------------------------------------------------------------
# 规范化工具（Decimal 不落 float；字符串稳定，供哈希与序列化）
# ---------------------------------------------------------------------------


def _canonical_decimal(value: Decimal) -> str:
    """Decimal → 无指数、去尾零的定点字符串（同值同串，供内容寻址）。

    不用 ``Decimal.normalize()``：它会按当前上下文精度舍入，长位数结果会被截断，
    哈希就不再是内容的函数。
    """
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ShadowCompareError(f"expected finite Decimal, got {value!r}")
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0", "+0"):
        return "0"
    return text


def _canonical_value(value: Decimal | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return _canonical_decimal(value)
    return str(value)


def _iso(value: datetime) -> str:
    if not isinstance(value, datetime):
        raise ShadowCompareError(f"expected datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        raise ShadowCompareError("timestamps must be UTC-aware (naive time is rejected)")
    return value.astimezone(timezone.utc).isoformat()


def _require_text(name: str, value: str) -> str:
    if not isinstance(value, str):
        raise ShadowCompareError(f"{name} must be str, got {type(value).__name__}")
    if not value.strip():
        raise ShadowCompareError(f"{name} must not be empty")
    return value


def _opt_decimal(value: Decimal | int | str | None, name: str) -> Decimal | None:
    """旧侧价格归一化：接受 Decimal/int/str，float/bool 一律拒绝（金额禁 float）。"""
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise ShadowCompareError(
            f"{name} must be Decimal/int/str (float is forbidden), got {type(value).__name__}"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    else:
        try:
            result = Decimal(value.strip())
        except ArithmeticError:
            raise ShadowCompareError(f"{name} is not a valid decimal: {value!r}") from None
    if not result.is_finite():
        raise ShadowCompareError(f"{name} must be finite, got {value!r}")
    return result


def _same(left: Decimal | str | None, right: Decimal | str | None) -> bool:
    """字段相等：Decimal 比数值（``100`` ≡ ``100.0``），其余按字符串。"""
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, Decimal) and isinstance(right, Decimal):
        return left == right
    if isinstance(left, Decimal) or isinstance(right, Decimal):
        return False
    return str(left) == str(right)


def _digest(parts: Sequence[str]) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 冻结输入
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShadowInputs:
    """一次对照的冻结输入：``setups.SetupInputs`` + 数据来源身份。

    ``source_id`` 不进 ``frozen_input_hash``：来源是**身份**，内容是**事实**，
    两者正交。来源不同但内容相同仍需判不可比，因此由 :class:`IncomparableReason`
    单独检查来源，而不是混进内容哈希里让原因变得不可区分。
    """

    inputs: SetupInputs
    source_id: str
    label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.inputs, SetupInputs):
            raise ShadowCompareError("inputs must be setups.SetupInputs")
        object.__setattr__(self, "source_id", _require_text("source_id", self.source_id))
        if not isinstance(self.label, str):
            raise ShadowCompareError("label must be str")

    @property
    def instrument_id(self) -> str:
        return self.inputs.instrument.instrument_id

    @property
    def as_of(self) -> datetime:
        return self.inputs.as_of

    def sample_id(self) -> str:
        """样本身份：调用方标签优先，否则 ``instrument@as_of``（不含执行时间）。"""
        if self.label:
            return self.label
        return f"{self.instrument_id}@{_iso(self.as_of)}"

    def frozen_input_hash(self) -> str:
        """内容寻址的冻结输入哈希（G-V01；不含规则版本、不含来源身份）。"""
        inputs = self.inputs
        instrument = inputs.instrument
        profile = inputs.profile
        parts: list[str] = [
            _INPUT_HASH_VERSION,
            instrument.instrument_id,
            instrument.market.value,
            instrument.venue,
            instrument.product,
            instrument.quote_currency,
            instrument.settle_currency,
            _canonical_decimal(instrument.multiplier),
            _canonical_decimal(instrument.tick_size),
            _canonical_decimal(instrument.lot_size),
            instrument.calendar_id,
            _iso(instrument.valid_from),
            "" if instrument.valid_to is None else _iso(instrument.valid_to),
            "shortable" if instrument.shortable else "long_only",
            "borrow_uncertain" if instrument.borrow_uncertain else "borrow_certain",
            profile.profile_id,
            profile.profile_version,
            profile.primary_horizon,
            profile.bar_interval,
            "|".join(market.value for market in profile.markets),
            _iso(inputs.as_of),
            str(len(inputs.bars)),
        ]
        for bar in inputs.bars:
            parts.extend(
                [
                    str(bar.index),
                    _canonical_decimal(bar.open),
                    _canonical_decimal(bar.high),
                    _canonical_decimal(bar.low),
                    _canonical_decimal(bar.close),
                    _iso(bar.closed_at),
                ]
            )
        for value in inputs.atr:
            parts.append("null" if value is None else _canonical_decimal(value))
        parts.append(inputs.structure.trend.value)
        for level in inputs.structure.levels:
            parts.extend(
                [
                    level.kind.value,
                    _canonical_decimal(level.price),
                    str(level.bar_index),
                    str(level.confirmed_at_index),
                    level.label,
                ]
            )
        return _digest(parts)


# ---------------------------------------------------------------------------
# 旧管线结果（调用方注入；本模块不 import 旧 service）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LegacyProvenance:
    """旧管线自报的身份：它究竟在什么输入、什么参数、什么来源上跑出来的。"""

    pipeline_version: str
    rules_version: str
    source_id: str
    input_hash: str
    instrument_id: str
    primary_horizon: str
    bar_interval: str
    profile_version: str
    as_of: datetime

    def __post_init__(self) -> None:
        for name in (
            "pipeline_version",
            "rules_version",
            "source_id",
            "input_hash",
            "instrument_id",
            "primary_horizon",
            "bar_interval",
            "profile_version",
        ):
            _require_text(name, getattr(self, name))
        if self.as_of.tzinfo is None:
            raise ShadowCompareError("legacy provenance as_of must be UTC-aware")
        object.__setattr__(self, "as_of", self.as_of.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class LegacyRecord:
    """旧管线一条结论的归一化形态（价格可传 Decimal/int/str，float 拒绝）。

    ``not_produced`` 是**声明**：这些字段旧规则族本就不产出。它是 strategy_change
    的依据来源之一，因此字段名必须落在 :data:`COMPARED_FIELDS` 内——不允许用
    随意字段名把真实差异洗成「旧规则没这个概念」。
    """

    setup_key: str
    direction: Direction | str
    rule_family: str
    state: str | None = None
    entry_zone_low: Decimal | int | str | None = None
    entry_zone_high: Decimal | int | str | None = None
    protective_stop: Decimal | int | str | None = None
    target: Decimal | int | str | None = None
    chase_limit: Decimal | int | str | None = None
    rr_screen: str | None = None
    not_produced: tuple[str, ...] = ()
    # 可选自证算术字段：旧管线若自报了净收益/净风险，才检查风险为正与比率一致。
    net_reward: Decimal | int | str | None = None
    net_risk: Decimal | int | str | None = None
    net_reward_risk: Decimal | int | str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "setup_key", _require_text("setup_key", self.setup_key))
        object.__setattr__(self, "rule_family", _require_text("rule_family", self.rule_family))
        direction = self.direction
        if isinstance(direction, str):
            try:
                direction = Direction(direction)
            except ValueError:
                raise ShadowCompareError(
                    f"direction must be long/short, got {direction!r}"
                ) from None
        if not isinstance(direction, Direction):
            raise ShadowCompareError(f"direction must be Direction, got {type(direction).__name__}")
        object.__setattr__(self, "direction", direction)
        if self.state is not None and not isinstance(self.state, str):
            raise ShadowCompareError("state must be str or None")
        if self.rr_screen is not None and not isinstance(self.rr_screen, str):
            raise ShadowCompareError("rr_screen must be str or None")
        for name in (
            "entry_zone_low",
            "entry_zone_high",
            "protective_stop",
            "target",
            "chase_limit",
            "net_reward",
            "net_risk",
            "net_reward_risk",
        ):
            object.__setattr__(self, name, _opt_decimal(getattr(self, name), name))
        not_produced = tuple(dict.fromkeys(self.not_produced))
        for field in not_produced:
            if field not in COMPARED_FIELDS:
                raise ShadowCompareError(
                    f"not_produced field {field!r} is not a compared field {COMPARED_FIELDS}"
                )
            if self.business_fields().get(field) is not None:
                # 声明「不产出」却同时给了值：这条记录自相矛盾，无法判断该采信哪边。
                raise ShadowCompareError(
                    f"field {field!r} is declared not_produced but also carries a value"
                )
        object.__setattr__(self, "not_produced", not_produced)

    def business_fields(self) -> dict[str, Decimal | str | None]:
        """参与对照的业务字段（不含 rule_family/not_produced 等规则元数据）。"""
        return {
            "state": self.state,
            "entry_zone_low": self.entry_zone_low,
            "entry_zone_high": self.entry_zone_high,
            "protective_stop": self.protective_stop,
            "target": self.target,
            "chase_limit": self.chase_limit,
            "rr_screen": self.rr_screen,
        }

    def key(self) -> ComparisonKey:
        return ComparisonKey(self.setup_key, self.direction)


@dataclass(frozen=True, slots=True)
class LegacyResultSet:
    """旧管线在一个冻结输入上的全部结论。

    ``absent_keys`` 必须显式声明「旧规则族没有对应规则」的键；没提供记录也没声明
    缺席的键会被判 ``unexplained(missing_legacy_result)``——缺证据不等于可解释。
    """

    provenance: LegacyProvenance
    records: tuple[LegacyRecord, ...] = ()
    absent_keys: tuple[ComparisonKey, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.provenance, LegacyProvenance):
            raise ShadowCompareError("legacy result set requires LegacyProvenance")
        records = tuple(self.records)
        for position, record in enumerate(records):
            if not isinstance(record, LegacyRecord):
                raise ShadowCompareError(f"records[{position}] must be LegacyRecord")
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "absent_keys", tuple(self.absent_keys))
        seen: set[ComparisonKey] = set()
        for record in records:
            key = record.key()
            if key in seen:
                raise ShadowCompareError(f"duplicate legacy record for {key.as_text()}")
            seen.add(key)
        for key in self.absent_keys:
            if not isinstance(key, ComparisonKey):
                raise ShadowCompareError("absent_keys items must be ComparisonKey")
            if key in seen:
                raise ShadowCompareError(f"{key.as_text()} is both provided and declared absent")

    def records_by_key(self) -> dict[ComparisonKey, LegacyRecord]:
        return {record.key(): record for record in self.records}


class LegacyRunner(Protocol):
    """旧管线执行器：调用方注入（本模块不依赖旧 service，避免耦合）。"""

    def __call__(self, sample: ShadowInputs) -> LegacyResultSet: ...


# ---------------------------------------------------------------------------
# 已登记的规则差异
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StrategyDelta:
    """一条已登记的规则定义差异，用于把字段差异解释为 strategy_change。

    ``reason`` 必填：没有原因的「已解释」就是没解释。``setup_key`` / ``direction``
    为 None 表示覆盖全部；给出时只覆盖对应范围，防止一条宽泛声明洗掉所有差异。
    """

    field: str
    reason: str
    setup_key: str | None = None
    direction: Direction | str | None = None

    def __post_init__(self) -> None:
        if self.field not in COMPARED_FIELDS:
            raise ShadowCompareError(
                f"strategy delta field {self.field!r} is not a compared field {COMPARED_FIELDS}"
            )
        object.__setattr__(self, "reason", _require_text("strategy delta reason", self.reason))
        if self.setup_key is not None:
            object.__setattr__(
                self, "setup_key", _require_text("strategy delta setup_key", self.setup_key)
            )
        direction = self.direction
        if direction is not None:
            if isinstance(direction, str):
                try:
                    direction = Direction(direction)
                except ValueError:
                    raise ShadowCompareError(
                        f"strategy delta direction must be long/short, got {direction!r}"
                    ) from None
            if not isinstance(direction, Direction):
                raise ShadowCompareError("strategy delta direction must be Direction or None")
            object.__setattr__(self, "direction", direction)

    def covers(self, setup_key: str, direction: Direction, field: str) -> bool:
        if self.field != field:
            return False
        if self.setup_key is not None and self.setup_key != setup_key:
            return False
        if self.direction is not None and self.direction is not direction:
            return False
        return True

    def as_dict(self) -> dict[str, str | None]:
        direction = self.direction
        return {
            "field": self.field,
            "reason": self.reason,
            "setup_key": self.setup_key,
            "direction": None if direction is None else str(getattr(direction, "value", direction)),
        }


# ---------------------------------------------------------------------------
# 对照键与新侧归一化记录
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ComparisonKey:
    """对照单位身份：新侧 setup 名 + 方向。旧侧用同名键声明是否提供或缺席。"""

    setup_key: str
    direction: Direction

    def as_text(self) -> str:
        return f"{self.setup_key}:{self.direction.value}"

    def sort_key(self) -> tuple[str, str]:
        return (self.setup_key, self.direction.value)


@dataclass(frozen=True, slots=True)
class NewSideRecord:
    """新侧一条判定的业务字段快照（归一化，便于比较与哈希）。"""

    setup_key: str
    direction: Direction
    state: str | None
    entry_zone_low: Decimal | None = None
    entry_zone_high: Decimal | None = None
    protective_stop: Decimal | None = None
    target: Decimal | None = None
    chase_limit: Decimal | None = None
    rr_screen: str | None = None

    @classmethod
    def from_evaluation(cls, evaluation: SetupEvaluation) -> NewSideRecord:
        geometry = evaluation.geometry
        return cls(
            setup_key=evaluation.setup.value,
            direction=evaluation.direction,
            state=None if evaluation.state is None else evaluation.state.value,
            entry_zone_low=None if geometry is None else geometry.entry_zone_low,
            entry_zone_high=None if geometry is None else geometry.entry_zone_high,
            protective_stop=None if geometry is None else geometry.protective_stop,
            target=None if geometry is None else geometry.target,
            chase_limit=None if geometry is None else geometry.chase_limit,
            rr_screen=None if geometry is None else geometry.rr_screen.value,
        )

    def business_fields(self) -> dict[str, Decimal | str | None]:
        return {
            "state": self.state,
            "entry_zone_low": self.entry_zone_low,
            "entry_zone_high": self.entry_zone_high,
            "protective_stop": self.protective_stop,
            "target": self.target,
            "chase_limit": self.chase_limit,
            "rr_screen": self.rr_screen,
        }

    def key(self) -> ComparisonKey:
        return ComparisonKey(self.setup_key, self.direction)


# ---------------------------------------------------------------------------
# 几何不变量（correction 的客观判定依据）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvariantViolation:
    """一条被违反的几何不变量（字段组 + 可读说明）。"""

    invariant: str
    detail: str
    fields: tuple[str, ...]


def check_geometry_invariants(
    *,
    direction: Direction,
    entry_zone_low: Decimal | None = None,
    entry_zone_high: Decimal | None = None,
    protective_stop: Decimal | None = None,
    target: Decimal | None = None,
    chase_limit: Decimal | None = None,
    net_reward: Decimal | None = None,
    net_risk: Decimal | None = None,
    net_reward_risk: Decimal | None = None,
) -> tuple[InvariantViolation, ...]:
    """按方向检查几何/算术自洽性；缺失字段跳过（缺失是缺口，不是错误）。

    只放**方向无关或按方向镜像后必然成立**的事实：入场区有序且为正、保护止损严格
    在入场区之外、目标在盈利一侧、追价上限可达、净风险为正、自报比率与自报
    净收益/净风险一致。任何一条被违反，旧结果即「本身有错」，不是「策略不同」。
    """
    if not isinstance(direction, Direction):
        raise ShadowCompareError("direction must be Direction")
    violations: list[InvariantViolation] = []
    is_long = direction is Direction.LONG

    if entry_zone_low is not None and entry_zone_high is not None:
        if entry_zone_low > entry_zone_high:
            violations.append(
                InvariantViolation(
                    INVARIANT_ZONE_ORDER,
                    f"entry zone low {entry_zone_low} > high {entry_zone_high}",
                    ("entry_zone_low", "entry_zone_high"),
                )
            )
    for name, value in (("entry_zone_low", entry_zone_low), ("entry_zone_high", entry_zone_high)):
        if value is not None and value <= 0:
            violations.append(
                InvariantViolation(
                    INVARIANT_ZONE_POSITIVE,
                    f"{name} {value} must be > 0",
                    (name,),
                )
            )

    if entry_zone_low is not None and entry_zone_high is not None and protective_stop is not None:
        inside = entry_zone_low <= protective_stop <= entry_zone_high
        wrong_side = (is_long and protective_stop >= entry_zone_low) or (
            not is_long and protective_stop <= entry_zone_high
        )
        if inside or wrong_side:
            violations.append(
                InvariantViolation(
                    INVARIANT_PROTECTIVE_OUTSIDE_ZONE,
                    f"{direction.value} protective stop {protective_stop} must sit strictly "
                    f"outside entry zone [{entry_zone_low}, {entry_zone_high}]",
                    ("entry_zone_low", "entry_zone_high", "protective_stop"),
                )
            )

    if entry_zone_low is not None and entry_zone_high is not None and target is not None:
        wrong_target = target <= entry_zone_high if is_long else target >= entry_zone_low
        if wrong_target:
            violations.append(
                InvariantViolation(
                    INVARIANT_TARGET_BEYOND_ZONE,
                    f"{direction.value} target {target} is not beyond the entry zone "
                    f"[{entry_zone_low}, {entry_zone_high}]",
                    ("entry_zone_low", "entry_zone_high", "target"),
                )
            )

    if entry_zone_low is not None and entry_zone_high is not None and chase_limit is not None:
        unreachable = chase_limit < entry_zone_high if is_long else chase_limit > entry_zone_low
        if unreachable:
            violations.append(
                InvariantViolation(
                    INVARIANT_CHASE_LIMIT_REACHABLE,
                    f"{direction.value} chase limit {chase_limit} makes the entry zone "
                    f"[{entry_zone_low}, {entry_zone_high}] unreachable",
                    ("entry_zone_low", "entry_zone_high", "chase_limit"),
                )
            )

    if net_risk is not None and net_risk <= 0:
        violations.append(
            InvariantViolation(
                INVARIANT_RISK_POSITIVE,
                f"net risk {net_risk} must be > 0 (a non-positive risk cannot be a denominator)",
                ("net_risk",),
            )
        )

    if (
        net_reward is not None
        and net_risk is not None
        and net_reward_risk is not None
        and net_risk > 0
    ):
        expected = Fraction(net_reward) / Fraction(net_risk)
        actual = Fraction(net_reward_risk)
        tolerance = _RR_TOLERANCE * max(Fraction(1), abs(expected))
        if abs(actual - expected) > tolerance:
            violations.append(
                InvariantViolation(
                    INVARIANT_RR_CONSISTENT,
                    f"reward/risk {net_reward_risk} disagrees with net_reward/net_risk "
                    f"({net_reward}/{net_risk})",
                    ("net_reward", "net_risk", "net_reward_risk"),
                )
            )

    return tuple(violations)


def _new_side_violations(record: NewSideRecord) -> tuple[InvariantViolation, ...]:
    return check_geometry_invariants(
        direction=record.direction,
        entry_zone_low=record.entry_zone_low,
        entry_zone_high=record.entry_zone_high,
        protective_stop=record.protective_stop,
        target=record.target,
        chase_limit=record.chase_limit,
    )


def _legacy_violations(record: LegacyRecord) -> tuple[InvariantViolation, ...]:
    return check_geometry_invariants(
        direction=record.direction,
        entry_zone_low=record.entry_zone_low,
        entry_zone_high=record.entry_zone_high,
        protective_stop=record.protective_stop,
        target=record.target,
        chase_limit=record.chase_limit,
        net_reward=record.net_reward,
        net_risk=record.net_risk,
        net_reward_risk=record.net_reward_risk,
    )


def _legacy_evidence_fields(record: LegacyRecord) -> dict[str, Decimal | str | None]:
    """证据取值域：业务字段 + 旧侧自报的算术字段（供不变量证据显示双方值）。"""
    fields: dict[str, Decimal | str | None] = dict(record.business_fields())
    fields["net_reward"] = record.net_reward
    fields["net_risk"] = record.net_risk
    fields["net_reward_risk"] = record.net_reward_risk
    return fields


# ---------------------------------------------------------------------------
# 对照单位结论
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FieldDifference:
    """一处字段级差异证据：字段路径 + 双方值 + 判定依据/解释。

    ``path`` 允许是字段组（例如 ``entry_zone_low..entry_zone_high``），用于几何
    不变量这类跨字段事实；单字段差异一律直接写字段名。
    """

    path: str
    legacy_value: str | None
    new_value: str | None
    basis: str
    explanation: str | None = None


@dataclass(frozen=True, slots=True)
class UnitComparison:
    """一条对照单位的结论（同一 key 一条，互斥结论 + 判定依据）。

    ``field_compared`` 表示这条单位是否真的做了逐字段比对：规则缺席/旧结果缺失的
    单位虽然在 ``strategy_change``/``unexplained`` 里，但不算真实样本覆盖。
    """

    key: ComparisonKey
    verdict: ShadowVerdict
    basis: str
    explanation: str = ""
    differences: tuple[FieldDifference, ...] = ()
    incomparable_reason: IncomparableReason | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.verdict, ShadowVerdict):
            raise ShadowCompareError("verdict must be ShadowVerdict")
        _require_text("basis", self.basis)
        if self.verdict is ShadowVerdict.INCOMPARABLE:
            if not isinstance(self.incomparable_reason, IncomparableReason):
                raise ShadowCompareError("incomparable unit requires IncomparableReason")
            if self.differences:
                raise ShadowCompareError(
                    "incomparable unit must not emit field differences (不可比输入不得产出差异)"
                )
        elif self.incomparable_reason is not None:
            raise ShadowCompareError("incomparable_reason is only valid for incomparable units")
        if self.verdict is ShadowVerdict.STRATEGY_CHANGE and not self.explanation.strip():
            raise ShadowCompareError(
                "strategy_change requires a non-empty explanation (无原因即未解释)"
            )
        if self.verdict is ShadowVerdict.UNEXPLAINED:
            if self.basis not in (BASIS_MISSING_LEGACY, BASIS_NEW_INVARIANT) and not (
                self.differences
            ):
                raise ShadowCompareError("unexplained unit requires field-level evidence")
            for difference in self.differences:
                if difference.explanation is not None:
                    raise ShadowCompareError(
                        "unexplained unit must not carry a resolved explanation for a "
                        "conflicting field"
                    )

    @property
    def field_compared(self) -> bool:
        """这条单位是否真的逐字段比对过（不可比、规则缺席、旧结果缺失都不算）。"""
        if self.verdict is ShadowVerdict.INCOMPARABLE:
            return False
        return self.basis not in (
            BASIS_LEGACY_RULE_ABSENT,
            BASIS_NEW_RULE_ABSENT,
            BASIS_MISSING_LEGACY,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key.as_text(),
            "verdict": self.verdict.value,
            "basis": self.basis,
            "explanation": self.explanation,
            "incomparable_reason": (
                None if self.incomparable_reason is None else self.incomparable_reason.value
            ),
            "field_compared": self.field_compared,
            "differences": [
                {
                    "path": difference.path,
                    "legacy_value": difference.legacy_value,
                    "new_value": difference.new_value,
                    "basis": difference.basis,
                    "explanation": difference.explanation,
                }
                for difference in self.differences
            ],
        }


def _violation_differences(
    new: NewSideRecord,
    legacy_fields: Mapping[str, Decimal | str | None],
    violations: Sequence[InvariantViolation],
    basis: str,
    *,
    with_detail: bool,
) -> tuple[FieldDifference, ...]:
    """把不变量违反转成字段级证据（``with_detail=False`` 时不带解释）。

    证据必须让读者看到**确有差异的值**：优先取违反字段组里双方值不同的那个字段；
    若组内每个字段两侧都相等（差异体现在跨字段关系上，例如「止损落进本应相同的
    入场区」），则把整组字段及其值一起列在同一条证据里，不挑一个值相等的字段充数。
    未解释冲突的每条证据**不得**携带已解决解释（:class:`UnitComparison` 的结构
    约束）；修正类差异可以带不变量名与说明，因为原因已经客观确定。
    """
    differences: list[FieldDifference] = []
    new_fields = new.business_fields()
    for violation in violations:
        differing = [
            field
            for field in violation.fields
            if not _same(new_fields.get(field), legacy_fields.get(field))
        ]
        if differing:
            path = differing[0]
            legacy_value = _canonical_value(legacy_fields.get(path))
            new_value = _canonical_value(new_fields.get(path))
        else:
            path = "..".join(violation.fields)
            legacy_value = ";".join(
                f"{field}={_canonical_value(legacy_fields.get(field))}"
                for field in violation.fields
            )
            new_value = ";".join(
                f"{field}={_canonical_value(new_fields.get(field))}" for field in violation.fields
            )
        differences.append(
            FieldDifference(
                path=path,
                legacy_value=legacy_value,
                new_value=new_value,
                basis=basis,
                explanation=(f"{violation.invariant}: {violation.detail}" if with_detail else None),
            )
        )
    return tuple(differences)


def _matching_delta(
    deltas: Sequence[StrategyDelta], setup_key: str, direction: Direction, field: str
) -> StrategyDelta | None:
    for delta in deltas:
        if delta.covers(setup_key, direction, field):
            return delta
    return None


def _explain_differences(
    new: NewSideRecord,
    legacy: LegacyRecord,
    deltas: Sequence[StrategyDelta],
) -> tuple[FieldDifference, ...]:
    """逐字段对照：返回**未解释**的差异（已解释的不进 unexplained 证据）。"""
    new_fields = new.business_fields()
    legacy_fields = legacy.business_fields()
    unresolved: list[FieldDifference] = []
    for field in COMPARED_FIELDS:
        new_value = new_fields.get(field)
        legacy_value = legacy_fields.get(field)
        if _same(new_value, legacy_value):
            continue
        if field in legacy.not_produced:
            # 旧规则族不产出该字段：规则定义差异，已声明。
            continue
        delta = _matching_delta(deltas, new.setup_key, new.direction, field)
        if delta is not None:
            continue
        unresolved.append(
            FieldDifference(
                path=field,
                legacy_value=_canonical_value(legacy_value),
                new_value=_canonical_value(new_value),
                basis=BASIS_NO_EXPLANATION,
                explanation=None,
            )
        )
    return tuple(unresolved)


def _all_field_differences(
    new: NewSideRecord,
    legacy: LegacyRecord,
    deltas: Sequence[StrategyDelta],
) -> tuple[FieldDifference, ...]:
    """完整字段差异清单（含已解释项，供 strategy_change 存档原因）。"""
    new_fields = new.business_fields()
    legacy_fields = legacy.business_fields()
    resolved: list[FieldDifference] = []
    for field in COMPARED_FIELDS:
        new_value = new_fields.get(field)
        legacy_value = legacy_fields.get(field)
        if _same(new_value, legacy_value):
            continue
        if field in legacy.not_produced:
            resolved.append(
                FieldDifference(
                    path=field,
                    legacy_value=_canonical_value(legacy_value),
                    new_value=_canonical_value(new_value),
                    basis=BASIS_NOT_PRODUCED,
                    explanation=(
                        f"legacy rule family {legacy.rule_family} does not produce {field}"
                    ),
                )
            )
            continue
        delta = _matching_delta(deltas, new.setup_key, new.direction, field)
        if delta is not None:
            resolved.append(
                FieldDifference(
                    path=field,
                    legacy_value=_canonical_value(legacy_value),
                    new_value=_canonical_value(new_value),
                    basis=BASIS_DECLARED_DELTA,
                    explanation=delta.reason,
                )
            )
            continue
        resolved.append(
            FieldDifference(
                path=field,
                legacy_value=_canonical_value(legacy_value),
                new_value=_canonical_value(new_value),
                basis=BASIS_NO_EXPLANATION,
                explanation=None,
            )
        )
    return tuple(resolved)


def classify_unit(
    new: NewSideRecord,
    legacy: LegacyRecord,
    *,
    deltas: Sequence[StrategyDelta] = (),
) -> UnitComparison:
    """对一条 ``(setup, direction)`` 单位做互斥归类（纯函数，可单独测试）。

    判定顺序固定，且**修正优先于策略变化**：旧结果本身违反对称不变量时，字段差异
    不再需要规则解释——先把错的结果标出来，避免用「规则不同」掩盖旧数据错误。
    新侧不变量违反排在最前：新规则自身出错绝不能被记成「修正旧结果」。
    """
    key = new.key()
    if new.key() != legacy.key():
        raise ShadowCompareError(
            f"cannot classify mismatched units: new {new.key().as_text()} vs "
            f"legacy {legacy.key().as_text()}"
        )

    new_violations = _new_side_violations(new)
    if new_violations:
        return UnitComparison(
            key=key,
            verdict=ShadowVerdict.UNEXPLAINED,
            basis=BASIS_NEW_INVARIANT,
            explanation=(
                "new-side evaluation violates its own geometry invariants "
                f"({', '.join(item.invariant for item in new_violations)}); "
                "this is a defect of the new rule, not a legacy correction"
            ),
            differences=_violation_differences(
                new,
                legacy.business_fields(),
                new_violations,
                BASIS_NEW_INVARIANT,
                with_detail=False,
            ),
        )

    legacy_violations = _legacy_violations(legacy)
    if legacy_violations:
        return UnitComparison(
            key=key,
            verdict=ShadowVerdict.CORRECTION,
            basis=BASIS_LEGACY_INVARIANT,
            explanation=(
                "legacy result violates frozen geometry invariant(s) "
                f"({', '.join(item.invariant for item in legacy_violations)}); "
                "new result satisfies them"
            ),
            differences=_violation_differences(
                new,
                _legacy_evidence_fields(legacy),
                legacy_violations,
                BASIS_LEGACY_INVARIANT,
                with_detail=True,
            ),
        )

    unresolved = _explain_differences(new, legacy, deltas)
    if not unresolved:
        all_differences = _all_field_differences(new, legacy, deltas)
        if not all_differences:
            return UnitComparison(
                key=key,
                verdict=ShadowVerdict.MATCH,
                basis=BASIS_FIELDS_IDENTICAL,
                explanation="all compared fields are identical",
            )
        return UnitComparison(
            key=key,
            verdict=ShadowVerdict.STRATEGY_CHANGE,
            basis=BASIS_DECLARED_DELTA,
            explanation=(
                f"rule definition differs from legacy family {legacy.rule_family}: "
                + "; ".join(
                    f"{item.path} -> {item.basis}"
                    + ("" if item.explanation is None else f" ({item.explanation})")
                    for item in all_differences
                )
            ),
            differences=all_differences,
        )

    return UnitComparison(
        key=key,
        verdict=ShadowVerdict.UNEXPLAINED,
        basis=BASIS_NO_EXPLANATION,
        explanation=(
            f"{len(unresolved)} field(s) differ from legacy family {legacy.rule_family} "
            "without an objective defect or a registered rule-difference explanation"
        ),
        differences=unresolved,
    )


# ---------------------------------------------------------------------------
# 业务结果哈希（G-V01）
# ---------------------------------------------------------------------------


def _business_rows(
    rows: Sequence[tuple[ComparisonKey, Mapping[str, Decimal | str | None]]],
) -> list[str]:
    """业务字段的稳定序列化。

    ``None`` 与空串必须区分（``\x00`` / ``\x00e`` 前缀标记），否则「目标缺失」会被
    编码成与「目标为空字符串」相同的字节，哈希就不再是内容的单射。
    """
    parts: list[str] = [_BUSINESS_HASH_VERSION, str(len(rows))]
    for key, fields in sorted(rows, key=lambda item: item[0].sort_key()):
        parts.append(key.as_text())
        for field in COMPARED_FIELDS:
            value = _canonical_value(fields.get(field))
            parts.extend([field, "\x00" if value is None else f"v{value}"])
    return parts


def new_side_business_hash(records: Sequence[NewSideRecord]) -> str:
    """新侧业务内容哈希：同输入同版本必须一致（G-V01 100%）。"""
    return _digest(_business_rows([(record.key(), record.business_fields()) for record in records]))


def legacy_business_hash(records: Sequence[LegacyRecord]) -> str:
    """旧侧业务内容哈希：与 :func:`new_side_business_hash` 同口径，两侧可比。"""
    return _digest(_business_rows([(record.key(), record.business_fields()) for record in records]))


# ---------------------------------------------------------------------------
# 样本与报告
# ---------------------------------------------------------------------------


def _incomparable_reason(
    sample: ShadowInputs,
    provenance: LegacyProvenance,
    expected_legacy_rules_version: str | None,
) -> IncomparableReason | None:
    """按固定顺序判定不可比原因（身份 → 时点 → 参数版本 → 内容哈希）。"""
    inputs = sample.inputs
    if provenance.source_id != sample.source_id:
        return IncomparableReason.SOURCE_IDENTITY
    if provenance.instrument_id != inputs.instrument.instrument_id:
        return IncomparableReason.INSTRUMENT
    if provenance.primary_horizon != inputs.profile.primary_horizon:
        return IncomparableReason.HORIZON
    if provenance.bar_interval != inputs.profile.bar_interval:
        return IncomparableReason.HORIZON
    if provenance.profile_version != inputs.profile.profile_version:
        return IncomparableReason.PROFILE_VERSION
    if _iso(provenance.as_of) != _iso(inputs.as_of):
        return IncomparableReason.AS_OF
    if (
        expected_legacy_rules_version is not None
        and provenance.rules_version != expected_legacy_rules_version
    ):
        return IncomparableReason.PARAM_VERSION
    if provenance.input_hash != sample.frozen_input_hash():
        return IncomparableReason.INPUT_HASH
    return None


@dataclass(frozen=True, slots=True)
class SampleComparison:
    """一个冻结输入上的对照切片（含该样本的哈希与旧侧身份）。"""

    sample_id: str
    instrument_id: str
    primary_horizon: str
    profile_version: str
    as_of: datetime
    source_id: str
    input_hash: str
    new_business_hash: str
    units: tuple[UnitComparison, ...]
    legacy_pipeline_version: str | None = None
    legacy_rules_version: str | None = None
    legacy_source_id: str | None = None
    legacy_input_hash: str | None = None
    legacy_business_hash: str | None = None
    business_hash_consistent: bool | None = None
    incomparable_reason: IncomparableReason | None = None

    def __post_init__(self) -> None:
        for name in ("sample_id", "instrument_id", "primary_horizon", "profile_version"):
            _require_text(name, getattr(self, name))
        for name in ("source_id", "input_hash", "new_business_hash"):
            _require_text(name, getattr(self, name))
        if self.as_of.tzinfo is None:
            raise ShadowCompareError("sample as_of must be UTC-aware")
        units = tuple(self.units)
        if not units:
            raise ShadowCompareError("a sample comparison requires at least one unit")
        keys = [unit.key.as_text() for unit in units]
        if len(set(keys)) != len(keys):
            raise ShadowCompareError(f"duplicate unit keys in sample {self.sample_id}")
        object.__setattr__(self, "units", units)
        reasons = {unit.incomparable_reason for unit in units}
        if self.incomparable_reason is not None:
            if reasons != {self.incomparable_reason}:
                raise ShadowCompareError(
                    "sample incomparable_reason must match every unit's reason"
                )
        elif any(unit.verdict is ShadowVerdict.INCOMPARABLE for unit in units):
            raise ShadowCompareError("sample has incomparable units but no reason recorded")

    def as_dict(self) -> dict[str, object]:
        return {
            "sample_id": self.sample_id,
            "instrument_id": self.instrument_id,
            "primary_horizon": self.primary_horizon,
            "profile_version": self.profile_version,
            "as_of": _iso(self.as_of),
            "source_id": self.source_id,
            "input_hash": self.input_hash,
            "legacy_pipeline_version": self.legacy_pipeline_version,
            "legacy_rules_version": self.legacy_rules_version,
            "legacy_source_id": self.legacy_source_id,
            "legacy_input_hash": self.legacy_input_hash,
            "new_business_hash": self.new_business_hash,
            "legacy_business_hash": self.legacy_business_hash,
            "business_hash_consistent": self.business_hash_consistent,
            "incomparable_reason": (
                None if self.incomparable_reason is None else self.incomparable_reason.value
            ),
            "units": [unit.as_dict() for unit in self.units],
        }


@dataclass(frozen=True, slots=True)
class ShadowReport:
    """影子对照报告（P03.4 的存档物：差异原因、不可比单列、切换门禁证据）。

    计数全部由 ``samples`` 派生，因此「数字自洽」是结构保证而不是事后修补：

    - ``total = compared_count + incomparable_count``
    - ``compared_count = matched + correction + strategy_change + unexplained``
    - ``field_compared_count <= compared_count``（规则缺席/旧结果缺失不算真实样本）
    - ``source_diff_count <= incomparable_count``（来源差异是不可比的子集）
    """

    samples: tuple[SampleComparison, ...]
    new_rules_version: str = SETUP_RULES_VERSION
    new_research_only: bool = True
    registered_deltas: tuple[StrategyDelta, ...] = ()
    min_compared_units: int = DEFAULT_MIN_COMPARED_UNITS
    report_version: str = SHADOW_REPORT_VERSION

    def __post_init__(self) -> None:
        samples = tuple(self.samples)
        if not samples:
            raise ShadowCompareError("shadow report requires at least one sample")
        for position, sample in enumerate(samples):
            if not isinstance(sample, SampleComparison):
                raise ShadowCompareError(f"samples[{position}] must be SampleComparison")
        ids = [sample.sample_id for sample in samples]
        if len(set(ids)) != len(ids):
            raise ShadowCompareError("sample ids must be unique (duplicate samples double count)")
        object.__setattr__(self, "samples", samples)
        object.__setattr__(self, "registered_deltas", tuple(self.registered_deltas))
        _require_text("new_rules_version", self.new_rules_version)
        _require_text("report_version", self.report_version)
        if isinstance(self.min_compared_units, bool) or not isinstance(
            self.min_compared_units, int
        ):
            raise ShadowCompareError("min_compared_units must be int")
        if self.min_compared_units < 0:
            raise ShadowCompareError("min_compared_units must be >= 0")
        for delta in self.registered_deltas:
            if not isinstance(delta, StrategyDelta):
                raise ShadowCompareError("registered_deltas items must be StrategyDelta")

    # -- 单位与计数 --------------------------------------------------------

    @property
    def legacy_rules_versions(self) -> tuple[str, ...]:
        """本报告涉及的全部旧规则版本（稳定排序）。"""
        return tuple(
            sorted(
                {
                    sample.legacy_rules_version
                    for sample in self.samples
                    if sample.legacy_rules_version
                }
            )
        )

    @property
    def mixed_legacy_rules_versions(self) -> bool:
        """一个报告里混了多个旧规则版本 ⇒ 对照口径不统一，不得据此切换。

        不在此处 ``raise``：报告仍是有效存档（每样本已记录各自版本），只是切换门禁
        必须关闭。直接抛错会让调用方为了存档而丢弃数据，反而更不透明。
        """
        return len(self.legacy_rules_versions) > 1

    @property
    def units(self) -> tuple[UnitComparison, ...]:
        return tuple(unit for sample in self.samples for unit in sample.units)

    def _count(self, verdict: ShadowVerdict) -> int:
        return sum(1 for unit in self.units if unit.verdict is verdict)

    @property
    def total(self) -> int:
        return len(self.units)

    @property
    def matched_count(self) -> int:
        return self._count(ShadowVerdict.MATCH)

    @property
    def correction_count(self) -> int:
        return self._count(ShadowVerdict.CORRECTION)

    @property
    def strategy_change_count(self) -> int:
        return self._count(ShadowVerdict.STRATEGY_CHANGE)

    @property
    def unexplained_count(self) -> int:
        return self._count(ShadowVerdict.UNEXPLAINED)

    @property
    def incomparable_count(self) -> int:
        return self._count(ShadowVerdict.INCOMPARABLE)

    @property
    def source_diff_count(self) -> int:
        """不可比中「来源/身份不同」的条数（路线图的 source_diff 类）。"""
        return sum(
            1
            for unit in self.units
            if unit.verdict is ShadowVerdict.INCOMPARABLE
            and unit.incomparable_reason is IncomparableReason.SOURCE_IDENTITY
        )

    @property
    def compared_count(self) -> int:
        """已给出对照结论的单位数（= total − incomparable）。"""
        return self.total - self.incomparable_count

    @property
    def field_compared_count(self) -> int:
        """真正发生逐字段比对的单位数（切换门禁的样本覆盖口径）。"""
        return sum(1 for unit in self.units if unit.field_compared)

    @property
    def coverage_ratio(self) -> Decimal:
        if not self.total:
            return Decimal(0)
        return Decimal(self.field_compared_count) / Decimal(self.total)

    @property
    def legacy_rules_version(self) -> str | None:
        versions = self.legacy_rules_versions
        return versions[0] if len(versions) == 1 else None

    @property
    def business_hash_consistent_samples(self) -> int:
        return sum(1 for sample in self.samples if sample.business_hash_consistent is True)

    @property
    def business_hash_checked_samples(self) -> int:
        return sum(1 for sample in self.samples if sample.business_hash_consistent is not None)

    @property
    def unexplained_units(self) -> tuple[UnitComparison, ...]:
        return tuple(unit for unit in self.units if unit.verdict is ShadowVerdict.UNEXPLAINED)

    @property
    def partition_sums_to_total(self) -> bool:
        return (
            self.matched_count
            + self.correction_count
            + self.strategy_change_count
            + self.unexplained_count
            + self.incomparable_count
            == self.total
        )

    def as_dict(self) -> dict[str, object]:
        """JSON 可序列化的存档形态（Decimal 已字符串化，时间用 ISO 8601）。"""
        return {
            "report_version": self.report_version,
            "new_rules_version": self.new_rules_version,
            "new_research_only": self.new_research_only,
            "legacy_rules_version": self.legacy_rules_version,
            "legacy_rules_versions": list(self.legacy_rules_versions),
            "mixed_legacy_rules_versions": self.mixed_legacy_rules_versions,
            "min_compared_units": self.min_compared_units,
            "registered_deltas": [delta.as_dict() for delta in self.registered_deltas],
            "counts": {
                "total": self.total,
                "compared": self.compared_count,
                "matched": self.matched_count,
                "correction": self.correction_count,
                "strategy_change": self.strategy_change_count,
                "source_diff": self.source_diff_count,
                "unexplained": self.unexplained_count,
                "incomparable": self.incomparable_count,
                "field_compared": self.field_compared_count,
                "coverage_ratio": str(self.coverage_ratio),
            },
            "hash_consistency": {
                "checked_samples": self.business_hash_checked_samples,
                "consistent_samples": self.business_hash_consistent_samples,
            },
            "samples": [sample.as_dict() for sample in self.samples],
        }


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def _validate_samples(samples: Sequence[ShadowInputs]) -> tuple[ShadowInputs, ...]:
    prepared = tuple(samples)
    if not prepared:
        raise ShadowCompareError("at least one frozen sample is required")
    ids: list[str] = []
    for position, sample in enumerate(prepared):
        if not isinstance(sample, ShadowInputs):
            raise ShadowCompareError(f"samples[{position}] must be ShadowInputs")
        ids.append(sample.sample_id())
    if len(set(ids)) != len(ids):
        raise ShadowCompareError("sample ids must be unique; duplicate samples would double count")
    return prepared


def _validate_expected_version(expected_new_rules_version: str) -> None:
    if expected_new_rules_version != SETUP_RULES_VERSION:
        raise ShadowCompareError(
            f"this build implements {SETUP_RULES_VERSION!r}, cannot produce a comparison "
            f"registered as {expected_new_rules_version!r}"
        )


def _compare_sample(
    sample: ShadowInputs,
    legacy: LegacyResultSet,
    *,
    expected_legacy_rules_version: str | None,
    deltas: Sequence[StrategyDelta],
) -> SampleComparison:
    """单个冻结输入上的对照（不可比时不产出任何字段差异）。"""
    evaluations = evaluate_setups(sample.inputs)
    new_records = tuple(NewSideRecord.from_evaluation(item) for item in evaluations)
    legacy_records = legacy.records_by_key()
    reason = _incomparable_reason(sample, legacy.provenance, expected_legacy_rules_version)

    units: list[UnitComparison] = []
    if reason is not None:
        keys = {record.key() for record in new_records} | set(legacy_records)
        for key in sorted(keys, key=ComparisonKey.sort_key):
            units.append(
                UnitComparison(
                    key=key,
                    verdict=ShadowVerdict.INCOMPARABLE,
                    basis=reason.value,
                    explanation=(
                        "inputs are not comparable; no field difference is emitted - "
                        f"reason {reason.value} (source={legacy.provenance.source_id!r}, "
                        f"instrument={legacy.provenance.instrument_id!r}, "
                        f"as_of={_iso(legacy.provenance.as_of)}); cannot switch on this sample"
                    ),
                    incomparable_reason=reason,
                )
            )
    else:
        for record in new_records:
            key = record.key()
            legacy_record = legacy_records.get(key)
            if legacy_record is not None:
                units.append(classify_unit(record, legacy_record, deltas=deltas))
                continue
            if key in legacy.absent_keys:
                units.append(
                    UnitComparison(
                        key=key,
                        verdict=ShadowVerdict.STRATEGY_CHANGE,
                        basis=BASIS_LEGACY_RULE_ABSENT,
                        explanation=(
                            "legacy rule set declares no counterpart rule for "
                            f"{key.as_text()}; the new rule is not a rename of an old one "
                            "(declared absent, nothing to compare field by field)"
                        ),
                    )
                )
                continue
            units.append(
                UnitComparison(
                    key=key,
                    verdict=ShadowVerdict.UNEXPLAINED,
                    basis=BASIS_MISSING_LEGACY,
                    explanation=(
                        "legacy result set neither provides a record nor declares "
                        f"{key.as_text()} absent; missing evidence is not an explanation"
                    ),
                )
            )
        new_keys = {record.key() for record in new_records}
        for key in sorted(set(legacy_records) - new_keys, key=ComparisonKey.sort_key):
            units.append(
                UnitComparison(
                    key=key,
                    verdict=ShadowVerdict.STRATEGY_CHANGE,
                    basis=BASIS_NEW_RULE_ABSENT,
                    explanation=(
                        f"legacy rule {legacy_records[key].rule_family!r} has no counterpart in "
                        "the new two-rule set; its historical results stay historically "
                        "attributed and are never relabelled as new-rule performance"
                    ),
                )
            )

    units.sort(key=lambda unit: unit.key.sort_key())
    new_hash = new_side_business_hash(new_records)
    legacy_hash = legacy_business_hash(legacy.records) if legacy.records else None
    consistent: bool | None = None
    # 不可比样本不得比较业务哈希：跨输入比哈希会把「内容不同」误报成「结果不一致」。
    if reason is None and legacy_hash is not None:
        if {record.key() for record in legacy.records} == {record.key() for record in new_records}:
            consistent = legacy_hash == new_hash
    return SampleComparison(
        sample_id=sample.sample_id(),
        instrument_id=sample.instrument_id,
        primary_horizon=sample.inputs.profile.primary_horizon,
        profile_version=sample.inputs.profile.profile_version,
        as_of=sample.inputs.as_of,
        source_id=sample.source_id,
        input_hash=sample.frozen_input_hash(),
        legacy_pipeline_version=legacy.provenance.pipeline_version,
        legacy_rules_version=legacy.provenance.rules_version,
        legacy_source_id=legacy.provenance.source_id,
        legacy_input_hash=legacy.provenance.input_hash,
        new_business_hash=new_hash,
        legacy_business_hash=legacy_hash,
        business_hash_consistent=consistent,
        incomparable_reason=reason,
        units=tuple(units),
    )


def compare_shadow(
    samples: Sequence[ShadowInputs],
    legacy_runner: LegacyRunner,
    *,
    strategy_deltas: Sequence[StrategyDelta] = (),
    expected_legacy_rules_version: str | None = None,
    expected_new_rules_version: str = SETUP_RULES_VERSION,
    min_compared_units: int = DEFAULT_MIN_COMPARED_UNITS,
) -> ShadowReport:
    """对一组冻结输入跑新规则并与调用方注入的旧管线结果逐字段对照。

    - 新侧由 :func:`setups.evaluate_setups` 现算（``SETUP_RULES_VERSION``）；
    - 旧侧由 ``legacy_runner(sample) -> LegacyResultSet`` 提供，本模块不导入旧 service；
    - ``expected_legacy_rules_version`` 是**登记**的旧规则版本，与旧侧自报不一致时
      该样本判不可比（``param_version``）——参数版本漂移的对照不能用来切换；
    - ``strategy_deltas`` 是已登记的规则定义差异（字段级 + 必填原因）。

    本函数不做 I/O、不写库、不读旧表：存档由调用方决定（P09 报告层）。
    """
    if not callable(legacy_runner):
        raise ShadowCompareError("legacy_runner must be callable")
    _validate_expected_version(expected_new_rules_version)
    prepared = _validate_samples(samples)
    deltas = tuple(strategy_deltas)
    for delta in deltas:
        if not isinstance(delta, StrategyDelta):
            raise ShadowCompareError("strategy_deltas items must be StrategyDelta")
    if isinstance(min_compared_units, bool) or not isinstance(min_compared_units, int):
        raise ShadowCompareError("min_compared_units must be int")
    if min_compared_units < 0:
        raise ShadowCompareError("min_compared_units must be >= 0")
    if expected_legacy_rules_version is not None:
        _require_text("expected_legacy_rules_version", expected_legacy_rules_version)

    prepared_samples: list[SampleComparison] = []
    for sample in prepared:
        legacy = legacy_runner(sample)
        if not isinstance(legacy, LegacyResultSet):
            raise ShadowCompareError(
                f"legacy_runner must return LegacyResultSet, got {type(legacy).__name__}"
            )
        prepared_samples.append(
            _compare_sample(
                sample,
                legacy,
                expected_legacy_rules_version=expected_legacy_rules_version,
                deltas=deltas,
            )
        )
    return ShadowReport(
        samples=tuple(prepared_samples),
        new_rules_version=SETUP_RULES_VERSION,
        new_research_only=SETUP_RULES.research_only,
        registered_deltas=deltas,
        min_compared_units=min_compared_units,
    )


def switch_blockers(
    report: ShadowReport,
    *,
    min_compared_units: int | None = None,
) -> tuple[str, ...]:
    """切换前的阻断项（为空才允许切换；供报告与前端显示「为什么还不能切」）。"""
    if not isinstance(report, ShadowReport):
        raise ShadowCompareError("switch_blockers requires ShadowReport")
    threshold = report.min_compared_units if min_compared_units is None else min_compared_units
    if isinstance(threshold, bool) or not isinstance(threshold, int):
        raise ShadowCompareError("min_compared_units must be int")
    if threshold < 0:
        raise ShadowCompareError("min_compared_units must be >= 0")
    blockers: list[str] = []
    if report.unexplained_count:
        blockers.append(f"unexplained={report.unexplained_count}")
    if report.incomparable_count:
        blockers.append(
            f"incomparable={report.incomparable_count}(source_diff={report.source_diff_count})"
        )
    if report.field_compared_count < threshold:
        blockers.append(f"insufficient_coverage={report.field_compared_count}/{threshold}")
    if report.mixed_legacy_rules_versions:
        blockers.append(f"mixed_legacy_versions={','.join(report.legacy_rules_versions)}")
    if not report.partition_sums_to_total:
        blockers.append("report_counts_inconsistent")
    return tuple(blockers)


def can_switch_to_new(
    report: ShadowReport,
    *,
    min_compared_units: int | None = None,
) -> bool:
    """切换门禁：未解释=0、不可比=0、真实逐字段样本覆盖达标，三者同时成立。"""
    return not switch_blockers(report, min_compared_units=min_compared_units)


__all__ = [
    "BASIS_DECLARED_DELTA",
    "BASIS_FIELDS_IDENTICAL",
    "BASIS_LEGACY_INVARIANT",
    "BASIS_LEGACY_RULE_ABSENT",
    "BASIS_MISSING_LEGACY",
    "BASIS_NEW_INVARIANT",
    "BASIS_NEW_RULE_ABSENT",
    "BASIS_NOT_PRODUCED",
    "BASIS_NO_EXPLANATION",
    "COMPARED_FIELDS",
    "DEFAULT_MIN_COMPARED_UNITS",
    "INVARIANT_CHASE_LIMIT_REACHABLE",
    "INVARIANT_PROTECTIVE_OUTSIDE_ZONE",
    "INVARIANT_RISK_POSITIVE",
    "INVARIANT_RR_CONSISTENT",
    "INVARIANT_TARGET_BEYOND_ZONE",
    "INVARIANT_ZONE_ORDER",
    "INVARIANT_ZONE_POSITIVE",
    "SHADOW_REPORT_VERSION",
    "ComparisonKey",
    "FieldDifference",
    "IncomparableReason",
    "InvariantViolation",
    "LegacyProvenance",
    "LegacyRecord",
    "LegacyResultSet",
    "LegacyRunner",
    "NewSideRecord",
    "SampleComparison",
    "ShadowCompareError",
    "ShadowInputs",
    "ShadowReport",
    "ShadowVerdict",
    "StrategyDelta",
    "UnitComparison",
    "can_switch_to_new",
    "check_geometry_invariants",
    "classify_unit",
    "compare_shadow",
    "legacy_business_hash",
    "new_side_business_hash",
    "switch_blockers",
]
