"""T3 指标 float 口径登记：无量纲登记 vs 金额/价格合同迁移。

背景见 ``docs/tech-debt-execution-20261030.md``「未完成与限制」指标段：布林带
平方根、RSI 边界和指标价格数量缓存已按新版本修复，其他历史指标计算及黄金
指标统计仍有 float，应区分无量纲统计与金额/价格合同逐项核对。本登记表就是
那次逐项核对的机读结果，由 ``tests/test_float_caliber_registry.py`` 守卫。

判定规则（三分法，处置只有两类）：

1. 金额 / 价格 / 数量跨入合同（API 响应字段、DB 存储、决策输入）→
   ``decimal_contract``：Decimal 承载，JSON 边界输出十进制字符串
   （``decimal-text-v2`` / ``decimal_string`` 约定），禁止经 float 往返。
2. 无量纲统计输出（比率、百分比、分数、z-score、RSI/ADX/CCI/KDJ、置信度、
   阈值、方向票数）→ ``registered_float``：允许 float，在本表登记。
3. 价格量纲但只作符号 / 大小判断的中间量，随其来源序列口径：来源是
   ``decimal-text-v2`` 货币序列则按 Decimal 计算，比较或输出无量纲结论时
   再一次性转 float。

无量纲 float 与 Decimal 合同值的比较在 Python 中按精确值语义进行
（Decimal<float 比较可行，见 ``test_float_caliber_registry`` 的语义钉子），
因此登记为 ``registered_float`` 的比率可以直接与 Decimal 阈值比较；反向
（价格计算经 float 往返）一律不允许。
"""

from __future__ import annotations

from dataclasses import dataclass

# 维度（dimension）
DIMENSIONLESS = "dimensionless"  # 比率 / 百分比 / 分数 / 计数 / 评分
PRICE = "price"  # 价格
QUANTITY = "quantity"  # 数量
AMOUNT = "amount"  # 金额
PASS_THROUGH = "pass_through"  # 混维透传槽，按输入维度各自约束

# 处置（treatment）——卡片要求的两类
REGISTERED_FLOAT = "registered_float"  # 无量纲登记：允许 float
DECIMAL_CONTRACT = "decimal_contract"  # 金额/价格/数量合同迁移：Decimal 承载

_CONTRACT_DIMENSIONS = frozenset({PRICE, QUANTITY, AMOUNT, PASS_THROUGH})
_ALL_DIMENSIONS = _CONTRACT_DIMENSIONS | {DIMENSIONLESS}
_ALL_TREATMENTS = frozenset({REGISTERED_FLOAT, DECIMAL_CONTRACT})


@dataclass(frozen=True, slots=True)
class FloatCaliberEntry:
    module: str
    item: str
    dimension: str
    treatment: str
    note: str


# 本轮 T3 作用域内逐项分类（模块 → 浮点承载项）。module 用 source/ 相对路径。
FLOAT_CALIBER_REGISTRY: tuple[FloatCaliberEntry, ...] = (
    # ── app/quant/indicators.py ─────────────────────────────────────────
    FloatCaliberEntry(
        "app/quant/indicators.py",
        "series 入参 Sequence[Decimal | float | int]",
        PRICE,
        DECIMAL_CONTRACT,
        "输入兼容位：float/int 经 str() 即刻 Decimal 化（_to_decimal），无 float 存储",
    ),
    # ── app/services/indicator_judgement.py ─────────────────────────────
    FloatCaliberEntry(
        "app/services/indicator_judgement.py",
        "IndicatorJudgement.value（value_num 透传槽）",
        PASS_THROUGH,
        DECIMAL_CONTRACT,
        "价格维输入必须 Decimal/decimal-text（btc 行权价、classifier value_num）"
        "；无量纲以 float 透传",
    ),
    FloatCaliberEntry(
        "app/services/indicator_judgement.py",
        "IndicatorJudgement.confidence（0-100）",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "语义置信评分，无量纲；registry 默认值同为 float",
    ),
    # ── app/services/technical_risk.py ──────────────────────────────────
    FloatCaliberEntry(
        "app/services/technical_risk.py",
        "DivergenceRisk.score / confidence",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "背离分数与置信度（0-1），无量纲统计输出",
    ),
    FloatCaliberEntry(
        "app/services/technical_risk.py",
        "_as_float + min_active_confidence/strong_confidence 阈值",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "score/confidence 解析与阈值，无量纲",
    ),
    FloatCaliberEntry(
        "app/services/technical_risk.py",
        "score_divergence_for_snapshot 输出（availability/support/opposite）",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "0-100 / 0-1 评分，无量纲",
    ),
    # ── app/services/technical_signal_classifier.py ─────────────────────
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "classify_signals close",
        PRICE,
        DECIMAL_CONTRACT,
        "最新收盘价；ORM Decimal/decimal-text 不再经 float 往返（已迁移）",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_ema_structure e20/e50/e200 + value_num(close)",
        PRICE,
        DECIMAL_CONTRACT,
        "EMA 价格序列（decimal-text-v2）与 value_num 价格出口（已迁移 Decimal）",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_ema_structure spread_pct",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "均线离散百分比，价格/价格派生比率；Decimal 计算后 float 出口保持阈值语义",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_adx_direction adx/plus_di/minus_di + value_num",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "方向强度指数，无量纲",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_rsi rsi + value_num",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "RSI 0-100，无量纲",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_macd hist/prev/slope + value_num",
        PRICE,
        DECIMAL_CONTRACT,
        "MACD 柱为价格差量纲且来源是货币序列 macd_hist（decimal-text-v2）→ Decimal（已迁移）",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_bollinger upper/lower/middle + value_num(close)",
        PRICE,
        DECIMAL_CONTRACT,
        "布林带价格轨道与 value_num 价格出口（已迁移 Decimal）",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_bollinger width_pct / percent_b",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "带宽百分比与 %B，无量纲比率",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_atr atr + value_num",
        PRICE,
        DECIMAL_CONTRACT,
        "ATR 价格量纲（来源 atr_14 货币序列）→ Decimal（已迁移）",
    ),
    FloatCaliberEntry(
        "app/services/technical_signal_classifier.py",
        "_classify_atr natr",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "NATR = ATR/close*100，无量纲百分比",
    ),
    # ── app/services/xaut_market_state.py ───────────────────────────────
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "_decimal 读 close/high/low（价格解码）",
        PRICE,
        DECIMAL_CONTRACT,
        "DB Numeric(38,18)/decimal-text 价格不再经 float 往返（已迁移）",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "_decimal 读 volume（数量解码）",
        QUANTITY,
        DECIMAL_CONTRACT,
        "成交量数量口径 Decimal（已迁移）；仅派生无量纲 z-score",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "_sma + price/xaut_price/sma_50/sma_200",
        PRICE,
        DECIMAL_CONTRACT,
        "价格均线与价格输出字段（已迁移 Decimal；JSON 边界十进制字符串）",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "_window_payload ma（趋势比较用价格中间量）",
        PRICE,
        DECIMAL_CONTRACT,
        "与 latest 同为 Decimal 比较，只输出无量纲 trend 标签（已迁移）",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "ret_1d/ret_7d/ret_30d/ret_12w",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "收益率比率；Decimal 精确计算后 float 出口",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "drawdown_60d/drawdown_pct/window drawdown",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "回撤比率（与 policy.drawdown_threshold 的 Decimal 阈值精确比较）",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "natr_14/natr_pct",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "归一化 ATR 百分比",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "volume_zscore",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "成交量 z-score",
    ),
    FloatCaliberEntry(
        "app/services/xaut_market_state.py",
        "distance_to_ma50_pct / xaut_change_7d_pct",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "价格差百分比，无量纲",
    ),
    # ── app/services/gold_workbench.py ──────────────────────────────────
    FloatCaliberEntry(
        "app/services/gold_workbench.py",
        "build_gold_decisions 金额族（total/current/base/dip/cash）",
        AMOUNT,
        DECIMAL_CONTRACT,
        "已合规：Decimal 全程 + decimal_string 边界，无 float",
    ),
    FloatCaliberEntry(
        "app/services/gold_workbench.py",
        "build_gold_decisions drawdown_60d 入参",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "无量纲比率，与 Decimal 阈值按精确值比较（Decimal<float 比较可行）",
    ),
    # ── app/schemas/gold_allocation.py（xaut_market_state 输出合同）──────
    FloatCaliberEntry(
        "app/schemas/gold_allocation.py",
        "GoldMarketStateResponse price/xaut_price/sma_50/sma_200",
        PRICE,
        DECIMAL_CONTRACT,
        "价格字段 Decimal（已迁移）；JSON 输出十进制字符串",
    ),
    FloatCaliberEntry(
        "app/schemas/gold_allocation.py",
        "GoldMarketStateResponse ret/drawdown/natr/zscore/pct 字段",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "无量纲比率字段保持 float",
    ),
    # ── gold workbench 技术统计管线（app/api/v1/endpoints/gold.py）────────
    FloatCaliberEntry(
        "app/api/v1/endpoints/gold.py",
        "_compute_rsi/_compute_ema/_compute_bollinger_pct_b/_compute_cci",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "输出全为无量纲（rsi/pct_b/ema20_distance/cci）；价格仅中间量不落合同，float 管线登记",
    ),
    FloatCaliberEntry(
        "app/api/v1/endpoints/gold.py",
        "technical_summary.price/ma50/sma200 出口",
        PRICE,
        DECIMAL_CONTRACT,
        "由 xaut_market_state Decimal 输出透传 → JSON 十进制字符串（已迁移）",
    ),
    # ── gold workbench 方向/确认合成（app/services/gold_direction.py）─────
    FloatCaliberEntry(
        "app/services/gold_direction.py",
        "_num() 消费（price/ma50/sma200 大小比较）",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "价格仅作大小比较中间量，输出为方向/票数（无量纲）；"
        "float() 解码登记，精度注记见 ADJACENT_OPEN_ITEMS",
    ),
    FloatCaliberEntry(
        "app/services/gold_direction.py",
        "CONFIRMATION_CHECKS 阈值 + build_gold_market_direction 票数",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "RSI/%B/CCI/z-score 阈值与 vote/score，无量纲",
    ),
    # ── gold 执行引擎价格维（app/services/gold_dca_dip.py · T3 邻接清偿）─────
    FloatCaliberEntry(
        "app/services/gold_dca_dip.py",
        "Candle OHLCV（open/high/low/close/volume）",
        PRICE,
        DECIMAL_CONTRACT,
        "Decimal 端到端；normalize_candle 经 _decimal 解码，不再经 float 往返",
    ),
    FloatCaliberEntry(
        "app/services/gold_dca_dip.py",
        "IndicatorSnapshot.close/ema_20/ema_50/ema_200/atr_14",
        PRICE,
        DECIMAL_CONTRACT,
        "价格维 Decimal；indicators 载荷 JSON 边界输出十进制字符串",
    ),
    FloatCaliberEntry(
        "app/services/gold_dca_dip.py",
        "_ema/_atr/_pct_change 价格计算管线",
        PRICE,
        DECIMAL_CONTRACT,
        "EMA/ATR Decimal 精确计算；_pct_change 输出无量纲 float，输入兼容 Decimal",
    ),
    FloatCaliberEntry(
        "app/services/gold_dca_dip.py",
        "_rsi/_bollinger_percent_b/_cci/_volume_zscore + 信号阈值/卡片",
        DIMENSIONLESS,
        REGISTERED_FLOAT,
        "无量纲输出保持 float；_bollinger/_cci/_volume 输入经 float 兼容",
    ),
)

# 已核对为无 float 承载（全 Decimal 或无浮点）的 T3 作用域模块。
CLEAN_MODULES: frozenset[str] = frozenset(
    {
        "app/quant/directional.py",
        "app/quant/macro.py",
        "app/services/indicators.py",
        "app/api/v1/endpoints/indicators.py",
        "app/services/indicator_matrix.py",
        "app/services/research_technical.py",
        "app/schemas/research_technical.py",
    }
)

# 作用域内被逐项核对过的模块全集（registry ∪ clean 即覆盖）。
T3_SCOPE_MODULES: frozenset[str] = (
    frozenset(entry.module for entry in FLOAT_CALIBER_REGISTRY) | CLEAN_MODULES
)

# 相邻遗留：2026-11-17 起为空。黄金执行引擎三项（IndicatorSnapshot 价格维、
# Candle OHLCV、价格中间量管线）已按同一规则迁移为 Decimal 并登记在册。
ADJACENT_OPEN_ITEMS: tuple[str, ...] = ()


def contract_violations() -> list[FloatCaliberEntry]:
    """金额/价格/数量/混维项不允许登记为 float——守卫测试断言为空。"""
    return [
        entry
        for entry in FLOAT_CALIBER_REGISTRY
        if entry.dimension in _CONTRACT_DIMENSIONS and entry.treatment != DECIMAL_CONTRACT
    ]


def invalid_entries() -> list[str]:
    problems: list[str] = []
    for entry in FLOAT_CALIBER_REGISTRY:
        if entry.dimension not in _ALL_DIMENSIONS:
            problems.append(f"{entry.module}:{entry.item}: bad dimension {entry.dimension!r}")
        if entry.treatment not in _ALL_TREATMENTS:
            problems.append(f"{entry.module}:{entry.item}: bad treatment {entry.treatment!r}")
        if not entry.note:
            problems.append(f"{entry.module}:{entry.item}: missing note")
    return problems
