"""交易工作区基础指标纯计算（W1-B / P02.1：SMA/EMA/TR+ATR/RVOL + 趋势四维）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §5（A02）与任务卡
W1-B-p02.1-core-math。本模块是**独立实现**，不修改、不复用 app/quant/（T3 在改）：
新口径与旧 quant 口径并行存在、互不覆盖，旧 EMA 不被悄悄改变（算法合同 §5）。

公式身份（全部 Decimal 口径；种子/预热/容差见 FORMULA_VERSION / FORMULA_NOTES）：

- ``SMA_n(t) = sum(v[t-n+1 .. t]) / n``，只接受完整连续窗口：不足 n 或窗口含
  缺段（None）时该点未定义，不算部分均值。
- ``EMA_t = alpha*v_t + (1-alpha)*EMA_(t-1)``，``alpha = 2/(n+1)``；种子显式
  三选一（见 FORMULA_NOTES["seed"]），递归从种子锚点之后开始；预热期输出标
  未成熟（mature=False）。
- ``TR = max(high-low, |high-prev_close|, |low-prev_close|)``；ATR 用显式种子
  的 Wilder 平滑 ``ATR_t = ((n-1)*ATR_(t-1) + TR_t) / n``（默认 n=14）。
  ATR=0 或缺失时不反推（不生成斜率/不推仓位，消费方禁止以其为分母）。
- ``RVOL_t = v_t / mean(v[t-n .. t-1])``，基线不含当前根；分母为 0 时未定义。
- 趋势四维（trend_state）：排列 / 斜率 / 价格位置 / 成熟度四个独立字段，
  **不压成多空分数**、不生成方向票（算法合同 §5）。

边界条件（tests/test_trading_workspace_features.py 逐条锚定）：全平盘、零分母、
缺段、199/200/201 根 SMA 成熟边界、EMA 种子敏感度、RVOL 基线不含当前根、
长小数精度保持、float/int/str 输入拒绝（金额禁 float）。

显示窗口与工作区级别（horizon）不是本模块输入：同输入换显示窗口/级别，
指标值变化 0 次（G-A02）。周线视图引用的日线 SMA50/200 键名保持 sma50_daily
后缀（「周机会仍标日MA」），键名口径与 app/schemas/trading_workspace.py 的
FeatureSet.features、profiles.py 的 IndicatorSpec.key 对齐。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from enum import Enum
from typing import Literal, Sequence

# ---------------------------------------------------------------------------
# 公式版本与口径说明（种子/预热/容差显式版本化；调参须发新 formula_version）
# ---------------------------------------------------------------------------

FORMULA_VERSION = "trading-workspace-features-v1"

# 计算环境：50 位有效数字、ROUND_HALF_EVEN。终止小数（/2、/4、alpha=0.5 等）
# 在此精度内精确；非终止结果（如 /3、ATR14 的 /14）按 Decimal 环境四舍五入到
# 工作精度，验收对比容差见 FORMULA_NOTES["tolerance"]。
WORKING_PRECISION = 50

FORMULA_NOTES: dict[str, str] = {
    "seed": (
        "ema/atr_wilder 种子显式三选一，禁止隐式默认："
        "'sma_n' = 前 n 个值的均值作锚点（锚点索引 n-1，消耗 values[0..n-1]）；"
        "'first' = values[0] 作锚点（索引 0，等价 seed=values[0]）；"
        "Decimal = 该值作索引 0 锚点（values[0] 不再消耗，显式种子优先）。"
        "递归从锚点+1 开始；播种失败（数据不足/缺段）时整条输出保持未定义，"
        "不静默降级、不猜种子。"
    ),
    "warmup": (
        "预热完成定义 v1：ema/atr_wilder 在索引 t 满足 t+1 >= n 时 mature=True"
        "（从序列起点累计 n 个位置，种子权重已衰减到约 (1-alpha)^n ≈ 13.5%）；"
        "sma/rvol 在输出被定义（完整窗口/完整基线）时 mature=True。"
        "预热期输出标 mature=False：有值可参与递归，但不得当成熟值消费。"
    ),
    "tolerance": (
        "核心计算在 localcontext(prec=50, ROUND_HALF_EVEN) 内进行，输出不显式量化"
        "（长小数精度保持）；排列相等判定容差为 0（精确相等；容差带需发新版本）；"
        "验收对比容差沿用 G-A01：独立高精度参考误差 <= 1e-8*max(1, abs(ref))。"
    ),
    "gap_policy": (
        "缺段用 None 表示（缺值不能填零）。sma/rvol 的窗口含 None 即未定义，"
        "离开缺口 n 根后恢复；ema/atr_wilder 是递归平滑，缺口即断链，其后全部"
        "未定义（不跨缺口接线、不重播种）。true_range 中段前收缺失不得用 None"
        "冒充首根（见函数注释）。"
    ),
    "zero_denominator": (
        "rvol 基线均值为 0 时未定义（None）；trend_state 斜率在 ATR<=0 或缺失时"
        "未定义（None）。ATR=0 或缺失时不反推：不生成斜率、不推无限仓位"
        "（算法合同 §5）。成交量为负属非法输入，ValueError 拒绝（坏值不静默归零）。"
    ),
    "display_invariance": (
        "显示窗口与工作区级别不是指标输入：同输入换显示窗口/级别，指标值变化 0 次"
        "（G-A02）；显示只裁剪输出展示范围，不重算、不改值。"
    ),
}

# FeatureSet.features 键名口径（app/schemas/trading_workspace.py 的 features:
# dict[str, Decimal | None]；与 profiles.py 的 IndicatorSpec.key 一一对齐）。
# 后缀是**输入 K 线周期**而非交易级别：周线视图引用日线 SMA50/200 时键名仍是
# sma50_daily（G-A02「周机会仍标日MA」）。
FEATURE_KEY_CLOSE = "close"
FEATURE_KEY_SMA50_DAILY = "sma50_daily"
FEATURE_KEY_SMA200_DAILY = "sma200_daily"
FEATURE_KEY_EMA20_4H = "ema20_4h"
FEATURE_KEY_EMA50_4H = "ema50_4h"
FEATURE_KEY_ATR14_WEEKLY = "atr14_weekly"
FEATURE_KEY_ATR14_DAILY = "atr14_daily"
FEATURE_KEY_ATR14_4H = "atr14_4h"
FEATURE_KEY_RVOL20_DAILY = "rvol20_daily"
FEATURE_KEY_RVOL20_4H = "rvol20_4h"

# 种子规格：显式三选一（见 FORMULA_NOTES["seed"]），无默认值是刻意的——
# 隐式种子会让口径漂移不可追溯。
SeedSpec = Literal["sma_n", "first"] | Decimal

_DECIMAL_ZERO = Decimal(0)
_DECIMAL_ONE = Decimal(1)


# ---------------------------------------------------------------------------
# 输出与趋势数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FeaturePoint:
    """单点指标输出（对齐 FeatureSet.features 的值 + 成熟度伴随信息）。

    - value=None：该点未定义（缺段/零分母/窗口不足/未播种）——不填零、不借用旧值；
    - value 非 None 且 mature=False：预热期值（可参与递归，不得当成熟值消费）；
    - mature=True：预热完成且值已定义（mature=True 必有值）。
    """

    value: Decimal | None
    mature: bool

    def __post_init__(self) -> None:
        if not isinstance(self.mature, bool):
            raise TypeError(f"mature must be bool, got {type(self.mature).__name__}")
        if self.mature and self.value is None:
            raise ValueError("mature=True requires a defined value")
        if self.value is not None:
            if isinstance(self.value, bool) or not isinstance(self.value, Decimal):
                raise TypeError(f"value must be Decimal or None, got {type(self.value).__name__}")
            if not self.value.is_finite():
                raise ValueError(f"value must be finite, got {self.value!r}")


FEATURE_UNDEFINED = FeaturePoint(None, False)


class TrendAlignment(str, Enum):
    """排列 = 快线/慢线的次序事实（默认语义 sma50 vs sma200）。

    不是方向票：above/below 只陈述均线次序，不压成多空分数；
    缺值/未定义一律 UNAVAILABLE，不充当多空方向（算法合同 §2/§5）。
    """

    FAST_ABOVE_SLOW = "fast_above_slow"
    FAST_BELOW_SLOW = "fast_below_slow"
    FAST_EQUAL_SLOW = "fast_equal_slow"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class TrendMaturity:
    """成熟度 = 预热完成度：趋势四输入中已成熟的比例。

    required = （快线, 慢线, ATR, 斜率锚点）共 4 项；close 是原始价格无预热，
    不计入。ratio = mature_count/required_count（Decimal 精确除法）。
    """

    mature_count: int
    required_count: int

    def __post_init__(self) -> None:
        if isinstance(self.required_count, bool) or not isinstance(self.required_count, int):
            raise TypeError("required_count must be int")
        if isinstance(self.mature_count, bool) or not isinstance(self.mature_count, int):
            raise TypeError("mature_count must be int")
        if self.required_count < 1:
            raise ValueError("required_count must be >= 1")
        if not 0 <= self.mature_count <= self.required_count:
            raise ValueError("mature_count must be within [0, required_count]")

    @property
    def ratio(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = WORKING_PRECISION
            ctx.rounding = ROUND_HALF_EVEN
            return Decimal(self.mature_count) / Decimal(self.required_count)

    @property
    def complete(self) -> bool:
        return self.mature_count == self.required_count


def _as_point(name: str, value: FeaturePoint | Decimal | None) -> FeaturePoint:
    """把 TrendFeatures 的宽松输入统一为 FeaturePoint。

    裸 Decimal 视为已成熟值（调用方自证）；None 视为未定义；
    预热期值请显式传 FeaturePoint(value, mature=False)。float/int/str 一律拒绝。
    """
    if value is None:
        return FEATURE_UNDEFINED
    if isinstance(value, FeaturePoint):
        return value
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise TypeError(
            f"trend_state features.{name} must be FeaturePoint/Decimal/None, "
            f"got {type(value).__name__}"
        )
    return FeaturePoint(value, True)


@dataclass(frozen=True, slots=True)
class TrendFeatures:
    """trend_state 的输入快照（键名语义与 FeatureSet.features 对齐）。

    - close：当前根收盘（FEATURE_KEY_CLOSE，原始价格无预热）；
    - fast_ma：关键快线，兼作「关键均线」（默认语义 FEATURE_KEY_SMA50_DAILY；
      4h 视图传 ema20_4h 的值）——斜率与价格位置都以它为基准；
    - slow_ma：关键慢线（默认语义 FEATURE_KEY_SMA200_DAILY；4h 视图传 ema50_4h）；
    - atr：波动尺度（FEATURE_KEY_ATR14_*）；0 表示无波动，不作分母；
    - fast_ma_prev：斜率锚点 = 快线在 slope_lookback（默认 1）根之前的值，
      由调用方从 sma/ema 滚动序列取对应历史点。
    """

    close: FeaturePoint | Decimal | None
    fast_ma: FeaturePoint | Decimal | None
    slow_ma: FeaturePoint | Decimal | None
    atr: FeaturePoint | Decimal | None
    fast_ma_prev: FeaturePoint | Decimal | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "close", _as_point("close", self.close))
        object.__setattr__(self, "fast_ma", _as_point("fast_ma", self.fast_ma))
        object.__setattr__(self, "slow_ma", _as_point("slow_ma", self.slow_ma))
        object.__setattr__(self, "atr", _as_point("atr", self.atr))
        object.__setattr__(self, "fast_ma_prev", _as_point("fast_ma_prev", self.fast_ma_prev))


@dataclass(frozen=True, slots=True)
class TrendState:
    """趋势四维独立输出（算法合同 §5）：不压成多空分数、不生成方向票。

    四字段互相独立：缺输入只把对应字段置未定义，不得从其他维度推断补值。
    预热期值可参与可计算字段（如实计算），成熟度字段独立标记预热状态；
    消费方必须先看成熟度，未成熟值不得用于触发/仓位。
    """

    alignment: TrendAlignment
    slope: Decimal | None
    price_position: Decimal | None
    maturity: TrendMaturity
    formula_version: str = FORMULA_VERSION


# ---------------------------------------------------------------------------
# 输入校验（Decimal 口径：金额/价格禁 float；缺段用 None 标记）
# ---------------------------------------------------------------------------


def _require_window(name: str, n: int) -> int:
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError(f"{name}: n must be int, got {type(n).__name__}")
    if n < 1:
        raise ValueError(f"{name}: n must be >= 1, got {n}")
    return n


def _require_series(name: str, values: Sequence[Decimal | None]) -> list[Decimal | None]:
    items = list(values)
    for index, item in enumerate(items):
        if item is None:
            continue
        if isinstance(item, bool) or not isinstance(item, Decimal):
            raise TypeError(
                f"{name}: values[{index}] must be Decimal or None, got {type(item).__name__}"
            )
        if not item.is_finite():
            raise ValueError(f"{name}: values[{index}] must be finite, got {item!r}")
    return items


def _require_seed(name: str, seed: SeedSpec) -> None:
    if isinstance(seed, str):
        if seed not in ("sma_n", "first"):
            raise ValueError(f"{name}: seed must be 'sma_n'/'first'/Decimal, got {seed!r}")
        return
    if isinstance(seed, bool) or not isinstance(seed, Decimal):
        raise TypeError(f"{name}: seed must be 'sma_n'/'first'/Decimal, got {type(seed).__name__}")
    if not seed.is_finite():
        raise ValueError(f"{name}: seed must be finite, got {seed!r}")


def _resolve_seed_anchor(
    name: str, items: list[Decimal | None], n: int, seed: SeedSpec
) -> tuple[int, Decimal] | None:
    """解析种子锚点 (锚点索引, 锚点值)；None = 无法播种（数据不足/缺段）。

    播种失败不静默降级：调用方把整条输出保持未定义（缺值不能填零、不猜种子）。
    """
    if isinstance(seed, str):
        if seed == "sma_n":
            if len(items) < n:
                return None
            head = items[:n]
            if any(item is None for item in head):
                return None
            with localcontext() as ctx:
                ctx.prec = WORKING_PRECISION
                ctx.rounding = ROUND_HALF_EVEN
                return n - 1, sum(head, _DECIMAL_ZERO) / Decimal(n)
        if not items or items[0] is None:
            return None
        return 0, items[0]
    # Decimal 显式种子：占索引 0 锚点，values[0] 不再消耗（FORMULA_NOTES["seed"]）。
    return 0, seed


# ---------------------------------------------------------------------------
# SMA / EMA / TR / ATR / RVOL
# ---------------------------------------------------------------------------


def sma(values: Sequence[Decimal | None], n: int) -> list[FeaturePoint]:
    """``SMA_n(t) = sum(v[t-n+1 .. t]) / n``，输出与输入逐位对齐。

    只接受完整连续窗口：t+1 < n（不足 n）或窗口内含缺段（None）时该点未定义
    （value=None），**不算部分均值**；窗口滑出缺口 n 根后自动恢复。
    """
    window = _require_window("sma", n)
    items = _require_series("sma", values)
    output: list[FeaturePoint] = []
    for index in range(len(items)):
        if index + 1 < window:
            output.append(FEATURE_UNDEFINED)
            continue
        chunk = items[index - window + 1 : index + 1]
        if any(item is None for item in chunk):
            output.append(FEATURE_UNDEFINED)
            continue
        with localcontext() as ctx:
            ctx.prec = WORKING_PRECISION
            ctx.rounding = ROUND_HALF_EVEN
            output.append(FeaturePoint(sum(chunk, _DECIMAL_ZERO) / Decimal(window), True))
    return output


def ema(values: Sequence[Decimal | None], n: int, seed: SeedSpec) -> list[FeaturePoint]:
    """``EMA_t = alpha*v_t + (1-alpha)*EMA_(t-1)``，``alpha = 2/(n+1)``，输出逐位对齐。

    种子显式参数化（FORMULA_NOTES["seed"]），递归从锚点+1 开始。预热期输出
    （t+1 < n）标 mature=False；缺口断链后全部未定义。递归式与旧 quant 的
    (v-ema)*alpha+ema 代数等价但舍入路径不同——本口径独立版本化，不改旧 EMA。
    """
    window = _require_window("ema", n)
    items = _require_series("ema", values)
    _require_seed("ema", seed)
    anchor = _resolve_seed_anchor("ema", items, window, seed)
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        alpha = Decimal(2) / (Decimal(window) + _DECIMAL_ONE)
        one_minus_alpha = _DECIMAL_ONE - alpha
    output: list[FeaturePoint] = []
    current: Decimal | None = None
    for index, item in enumerate(items):
        if anchor is None:
            output.append(FEATURE_UNDEFINED)
            continue
        anchor_index, anchor_value = anchor
        if index < anchor_index:
            output.append(FEATURE_UNDEFINED)
            continue
        if index == anchor_index:
            current = anchor_value
        elif item is None or current is None:
            # 缺段断链：递归平滑不跨缺口接线、不重播种（FORMULA_NOTES["gap_policy"]）。
            current = None
            output.append(FEATURE_UNDEFINED)
            continue
        else:
            with localcontext() as ctx:
                ctx.prec = WORKING_PRECISION
                ctx.rounding = ROUND_HALF_EVEN
                current = alpha * item + one_minus_alpha * current
        output.append(FeaturePoint(current, index + 1 >= window))
    return output


def true_range(
    high: Decimal | None, low: Decimal | None, prev_close: Decimal | None = None
) -> Decimal | None:
    """``TR = max(high-low, |high-prev_close|, |low-prev_close|)``（单根）。

    - high/low 任一缺失 → None（缺值不能填零）；
    - prev_close=None → TR = high-low：这是**首根约定**（Wilder 原始 TR 定义，
      无前收时只看当根振幅）。中段前收缺失不得用 None 冒充首根——调用方应把
      该根 high/low 置 None 使 TR 断链（FORMULA_NOTES["gap_policy"]）。
    """
    for name, item in (("high", high), ("low", low), ("prev_close", prev_close)):
        if item is None:
            continue
        if isinstance(item, bool) or not isinstance(item, Decimal):
            raise TypeError(
                f"true_range: {name} must be Decimal or None, got {type(item).__name__}"
            )
        if not item.is_finite():
            raise ValueError(f"true_range: {name} must be finite, got {item!r}")
    if high is None or low is None:
        return None
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr_wilder(
    values: Sequence[Decimal | None], n: int = 14, *, seed: SeedSpec
) -> list[FeaturePoint]:
    """Wilder 平滑 ATR：``ATR_t = ((n-1)*ATR_(t-1) + TR_t) / n``，输出逐位对齐。

    values 为 true_range 产出的 TR 序列（与 K 线逐位对齐）。种子显式参数化，
    预热期标未成熟、缺段断链，口径同 ema。舍入路径固定为一次除法
    ((n-1)*prev + tr)/n——与 prev + (tr-prev)/n 不同，v1 固定前者。
    ATR=0 是全平盘下的如实值（不反推仓位由消费方负责，见 trend_state）。
    """
    window = _require_window("atr_wilder", n)
    items = _require_series("atr_wilder", values)
    _require_seed("atr_wilder", seed)
    anchor = _resolve_seed_anchor("atr_wilder", items, window, seed)
    output: list[FeaturePoint] = []
    current: Decimal | None = None
    for index, item in enumerate(items):
        if anchor is None:
            output.append(FEATURE_UNDEFINED)
            continue
        anchor_index, anchor_value = anchor
        if index < anchor_index:
            output.append(FEATURE_UNDEFINED)
            continue
        if index == anchor_index:
            current = anchor_value
        elif item is None or current is None:
            current = None
            output.append(FEATURE_UNDEFINED)
            continue
        else:
            with localcontext() as ctx:
                ctx.prec = WORKING_PRECISION
                ctx.rounding = ROUND_HALF_EVEN
                current = (Decimal(window - 1) * current + item) / Decimal(window)
        output.append(FeaturePoint(current, index + 1 >= window))
    return output


def rvol(volume: Sequence[Decimal | None], n: int = 20) -> list[FeaturePoint]:
    """``RVOL_t = v_t / mean(v[t-n .. t-1])``，输出与输入逐位对齐。

    基线是**当前根之前的 n 根**（不含当前根）：基线里混入 v_t 会把比率向 1
    拖、系统性低估放量。t < n（基线不足）、基线含缺段、当前根缺失或基线均值
    为 0（分母 0，未定义）时输出 value=None；成交量为负属非法输入 ValueError
    （坏值不静默归零）。当前根为 0 而基线为正时 RVOL=0 是如实值。
    """
    window = _require_window("rvol", n)
    items = _require_series("rvol", volume)
    for index, item in enumerate(items):
        if item is not None and item < 0:
            raise ValueError(f"rvol: volume[{index}] must be >= 0, got {item}")
    output: list[FeaturePoint] = []
    for index, item in enumerate(items):
        if item is None or index < window:
            output.append(FEATURE_UNDEFINED)
            continue
        baseline = items[index - window : index]
        if any(entry is None for entry in baseline):
            output.append(FEATURE_UNDEFINED)
            continue
        with localcontext() as ctx:
            ctx.prec = WORKING_PRECISION
            ctx.rounding = ROUND_HALF_EVEN
            baseline_mean = sum(baseline, _DECIMAL_ZERO) / Decimal(window)
            if baseline_mean == 0:
                output.append(FEATURE_UNDEFINED)
                continue
            output.append(FeaturePoint(item / baseline_mean, True))
    return output


# ---------------------------------------------------------------------------
# 趋势四维（排列 / 斜率 / 价格位置 / 成熟度）
# ---------------------------------------------------------------------------


def trend_state(features: TrendFeatures) -> TrendState:
    """趋势四维独立输出（算法合同 §5）；四个字段互不推断、不压成多空分数。

    1) 排列：fast_ma 与 slow_ma 的次序关系（默认语义 sma50/sma200）；
       相等判定容差 v1 = 0（精确相等，见 FORMULA_NOTES["tolerance"]）；
       任一值缺失 → UNAVAILABLE（缺值不填零、不充当方向）。
    2) 斜率 = (fast_ma_t - fast_ma_{t-k}) / ATR（k=slope_lookback，默认 1，
       锚点由调用方经 fast_ma_prev 传入）。变化量/ATR 归一化：结果是「每 k 根
       关键均线移动相当于多少个 ATR」的无量纲比率；ATR<=0 或缺失 → None
       （不反推）。
    3) 价格位置 = close - fast_ma：价格相对关键均线的有符号距离（价格单位）。
       ATR 归一化变体（价格位置/ATR）由消费方自行派生，此处不重复输出。
    4) 成熟度 = 四输入（fast_ma/slow_ma/atr/fast_ma_prev）预热完成度
       （TrendMaturity）；close 无预热不计入。预热期值参与 1—3 的如实计算，
       由本字段独立标记，消费方先看成熟度。
    """
    close = features.close
    fast = features.fast_ma
    slow = features.slow_ma
    atr = features.atr
    fast_prev = features.fast_ma_prev

    # 1) 排列：次序事实，不是方向票。
    if fast.value is not None and slow.value is not None:
        if fast.value > slow.value:
            alignment = TrendAlignment.FAST_ABOVE_SLOW
        elif fast.value < slow.value:
            alignment = TrendAlignment.FAST_BELOW_SLOW
        else:
            alignment = TrendAlignment.FAST_EQUAL_SLOW
    else:
        alignment = TrendAlignment.UNAVAILABLE

    # 2) 斜率：变化量/ATR 归一化；ATR=0 或缺失时不反推（零分母边界）。
    slope: Decimal | None = None
    if (
        fast.value is not None
        and fast_prev.value is not None
        and atr.value is not None
        and atr.value > 0
    ):
        with localcontext() as ctx:
            ctx.prec = WORKING_PRECISION
            ctx.rounding = ROUND_HALF_EVEN
            slope = (fast.value - fast_prev.value) / atr.value

    # 3) 价格位置：相对关键均线距离（有符号，价格单位）。
    price_position: Decimal | None = None
    if close.value is not None and fast.value is not None:
        price_position = close.value - fast.value

    # 4) 成熟度：预热完成度（close 无预热，不计入 required）。
    required = (fast, slow, atr, fast_prev)
    maturity = TrendMaturity(
        mature_count=sum(1 for point in required if point.mature),
        required_count=len(required),
    )
    return TrendState(
        alignment=alignment,
        slope=slope,
        price_position=price_position,
        maturity=maturity,
    )
