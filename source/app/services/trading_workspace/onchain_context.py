"""交易工作区链上持币成本与背景（W3-D / P07.2：A08 BTC 持币成本与链上背景）。

依据 ``docs/trading-workspace-algorithm-spec-20261111.md`` §11（A08）与 §19（来源能力表），
验收矩阵 ``docs/trading-workspace-acceptance-matrix-20261111.md`` 的 G-D03 / G-A08。

本模块是**纯计算**：不抓源、不写库、不取数、不调用网络、不生成方向票、不发布快照。
输入是调用方已经拿到、并带完整来源定义的链上观测；输出是带**定义、单位、频率、修订、
可知时钟、新鲜度、资产适用性**的描述性背景值。上游复用（只读）：

- ``app/services/onchain/metric_reader``：已确立"外层缓存新 ≠ 观测新"的口径，
  本模块沿用同一原则（外层任务时间不参与新鲜度判断，只看 ``event_time``）；
- ``app/integrations/coinmetrics_parser``：``availability_basis="first_observed"``、
  ``original_publication_time="unknown"`` 的诚实写法，本模块的 ``availability_basis``
  枚举与之对齐，并额外强制 ``first_observed`` 时 ``available_at == received_at``；
- ``app/integrations/coinmetrics_research``：无 Key 的 community-api 路径、限流与
  ``coinmetrics_endpoint_not_entitled`` 的降级语义；本模块不新增任何网络调用；
- ``app/services/trading_workspace/events.normalize_asset``：资产代码规范化唯一入口，
  避免第二个 ``US → GLOBAL`` 式的跨身份别名。

一、首版指标口径（``METRIC_SPECS``，运行时由 ``metric_caliber_table()`` 输出）
-----------------------------------------------------------------------------
| 指标 | 定义 | 单位 | 频率 | 派生 |
|---|---|---|---|---|
| ``sth_realized_price`` | STH 群体已实现价格（按持币时长边界重建成本） | USD | 1d / 1w | 否 |
| ``lth_realized_price`` | LTH 群体已实现价格（同一提供商的边界补集） | USD | 1d / 1w | 否 |
| ``sth_sopr`` | STH-SOPR = STH 花费产出价值 / STH 花费产出成本 | ratio | 1d | 否 |
| ``nupl`` | 提供商口径净未实现盈亏（群体/供应范围随定义透传） | ratio | 1d / 1w | 否 |
| ``mvrv`` | 市值 / 已实现市值（同一快照同一供应范围） | ratio | 1d / 1w | **是** |
| ``nupl_from_mvrv`` | ``1 - 1/MVRV``（同上，逐位派生） | ratio | 1d / 1w | **是** |
| ``sth_cost_distance`` | ``price / sth_realized_price - 1`` | 无量纲 | 派生 | **是** |
| ``lth_cost_distance`` | ``price / lth_realized_price - 1`` | 无量纲 | 派生 | **是** |

二、为什么"来源定义"是一等公民（G-A08「不兼容定义拼接 0 次」）
--------------------------------------------------------------
``OnchainDefinition`` 强制携带：``provider`` / ``metric`` / ``cohort`` /
``cohort_definition``（持币群体边界的规范化 token，例如 ``utxo_age_lt_155d``）/
``cohort_definition_text`` / ``supply_scope``（流通量、实体调整后供应、全发行量…）/
``frequency`` / ``revision_policy`` / ``unit`` / ``entity_adjustment``。
``identity`` 是上述字段的元组；本模块**只**在同一 ``identity`` 内做纵向比较：

- 多个提供商同时给出同一指标、而调用方没有显式选择 → ``definition_mismatch``
  （``conflict_scope="cross_provider"``），``value=None``。**绝不择一**，也绝不因为
  "数值看起来接近"就视为等价。
- 调用方显式 ``provider=...`` 时，只使用该提供商，其余进入
  ``ignored_providers``，并标注 ``explicit_provider_selection=True``；这是"显式声明
  使用谁"，不是"假定两家等价"。
- 同一提供商的历史序列里 ``identity`` 变化（供应范围、群体边界、频率、单位、
  实体调整改变）→ ``series_continuous=False``、``change=None``（
  ``change_status="definition_mismatch"``），但仍可发布**仅来自最新一条观测**的
  水平值，并标 ``level_basis="latest_observation_only_no_history_splice"``；
  不允许把两段拼成一条"历史变化"。
- 指标自身与定义自相矛盾（``sth_realized_price`` 的 cohort 写成 LTH、单位写成
  USD 的 SOPR、SOPR 声明周频、``entity_adjustment="unknown"``）→ 该指标
  ``definition_mismatch`` 且 ``value=None``；``revision_policy`` 未知在
  ``OnchainDefinition`` 构造期就被拒绝（``onchain_revision_policy_unknown``），
  因为"不知道修订策略"连"哪一版是当时可知的"都无法回答。

三、成本距离（§11 原文口径）
----------------------------
``cost_distance = price / realized_price - 1``。分母非正**不可用**，且分别给出
``realized_price_zero`` / ``realized_price_negative`` / ``realized_price_unavailable``
三个状态，**不返回 0 或负值冒充有效**；分子缺失/非正同理单独报
``price_unavailable`` / ``price_non_positive``。成本线是链上持币群体成本的重建值，
**不是持有人实际止损价**，也不是可直接下单的价位（``COST_LINE_NOTE``，且每个
成本距离输出都带 ``is_holder_stop_loss=False`` / ``is_execution_level=False``）。

四、同口径派生 NUPL（§11「同口径 MVRV」）
---------------------------------------
仅当 ``market_cap`` 与 ``realized_cap`` 来自**同资产、同提供商、同观测时刻、同
供应范围**时，才允许 ``MVRV = 市值 / 已实现市值`` 与 ``NUPL = 1 - 1/MVRV``。
派生值标 ``derived=True`` / ``derivation_id="nupl_from_mvrv_v1"``，并恒带
``equivalent_to_provider_entity_adjusted_nupl=False``：本模块**不宣称**它与提供商
经实体调整后的 NUPL 等价（两者供应范围与实体口径可能不同）。

五、可知时钟（G-D03「未来事实混入 0 次」）
-----------------------------------------
每条观测带 ``event_time``（指标所属时刻）/ ``available_at``（实际发布时刻）/
``received_at``（本系统收到时刻，强制 ``>= available_at``）。``as_of`` 回放只接受
``received_at <= as_of`` 且 ``event_time <= as_of`` 的观测；晚于 ``as_of`` 的一律
进入 ``rejected_observations``（``received_after_as_of`` / ``event_time_after_as_of``），
不参与任何值。修订不覆盖旧事实：同一 ``(metric, provider, event_time, available_at,
source_revision)`` 内容冲突时整条拒绝（``conflicting_duplicate``），修订版本按
``available_at`` 排序后取 ``as_of`` 当时已知的最新一版。

六、三级时钟语义（§11 末段）
----------------------------
- ``weekly``：只用**最新可知值 + 其年龄**（``change_status="latest_known_level_only"``），
  不把"本周内没更新"当成变化。
- ``daily``：只用**新发布变化**——最新观测的 ``available_at`` 必须落在
  ``DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS`` 内，且与前一条同定义观测做差；否则
  ``change=None`` + ``no_new_publication``（绝不把三天前的差值当"今日变化"）。
- ``h4``：**继承背景**，``intraday_update=False``、``fabricated_intraday_update=False``、
  ``change_status="inherited_background_only"``、``trigger_eligible=False``；
  频率为 ``4h`` 的定义在构造期就被拒绝（``onchain_frequency_unsupported``），
  链上不存在"伪造的 4h 更新"。

七、过期与触发（``stale_revalidating``）
--------------------------------------
源年龄按**事件时刻**计算（G-D06 注记：``source_age`` 用源事件时刻与观察截止），
另列 ``publication_age_seconds`` 供"发布滞后"解释。超龄 → ``state="stale_revalidating"``：
保留 last-known-good 值（``last_known_good=True``）+ ``risk_action="tighten_only"``
+ ``blocked_reasons=["onchain_source_stale"]`` + ``trigger_eligible=False``。
**过期值永不获得实时触发资格**，即使它是刚刚才发布（发布晚了一周）的。

八、资产隔离（G-A08 硬约束）
----------------------------
持币群体类指标（STH/LTH Realized Price、STH-SOPR、两条成本距离）只有 BTC 契约：
非 BTC 资产一律 ``state="not_applicable"`` + ``applies_to_assets=["BTC"]``，
传入的同类观测进入 ``rejected_observations``（``cohort_metric_unverified_for_asset``）。
派生 MVRV/NUPL 只用**本资产自己的** cap 快照；``asset`` 不一致的 cap 快照被
``asset_scope_rejected``，不产生任何值。BTC 结论因此没有进入其他资产的通道，
``cross_asset_reuse`` 恒为 False。

九、本模块不做的事
------------------
不抓源、不做限流、不写缓存、不落库、不发布快照、不构造方向票、不给进场/止损/目标价、
不把 0 当缺值、不把缺值当 0、不补插历史、不把周频观测插值成日频、不在 4h 上编造
链上更新。能力与缺口显式上报（``source_capabilities`` / ``coverage``）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any

from app.services.trading_workspace.events import normalize_asset

__all__ = [
    "COHORT_DEFINITIONS",
    "CONTEXT_NON_CLAIMS",
    "COST_DISTANCE_FORMULA",
    "COST_LINE_NOTE",
    "DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS",
    "DERIVED_METRIC_IDS",
    "ENTITY_ADJUSTMENT_VALUES",
    "FRESHNESS_MAX_AGE_SECONDS",
    "HORIZON_RULES",
    "METRIC_IDS",
    "METRIC_LTH_REALIZED_PRICE",
    "METRIC_NUPL",
    "METRIC_SPECS",
    "METRIC_STH_REALIZED_PRICE",
    "METRIC_STH_SOPR",
    "NUPL_DERIVATION_ID",
    "ONCHAIN_CONTEXT_VERSION",
    "REVISION_POLICIES",
    "SOURCE_CAPABILITIES",
    "STOP_LOSS_CLAIM_TERMS",
    "SUPPORTED_FREQUENCIES",
    "WORKING_PRECISION",
    "CapitalizationSnapshot",
    "MetricSpec",
    "OnchainContextError",
    "OnchainDefinition",
    "OnchainObservation",
    "SourceCapability",
    "build_onchain_context",
    "cost_distance",
    "derive_mvrv",
    "derive_nupl_from_mvrv",
    "forbidden_claim_hits",
    "metric_caliber_table",
    "source_capabilities",
]

# ---------------------------------------------------------------------------
# 版本、精度与指标身份
# ---------------------------------------------------------------------------

#: 口径版本：改变"哪个指标用哪种定义/单位/频率/派生规则"必须发新版本号。
ONCHAIN_CONTEXT_VERSION = "trading-workspace-onchain-context-v1"

#: 与 features/setups/flow_context 同口径：50 位有效数字 + HALF_EVEN。
WORKING_PRECISION = 50

ONE = Decimal(1)

METRIC_STH_REALIZED_PRICE = "sth_realized_price"
METRIC_LTH_REALIZED_PRICE = "lth_realized_price"
METRIC_STH_SOPR = "sth_sopr"
METRIC_NUPL = "nupl"

#: 首版允许的**来源指标**（派生指标另见 ``DERIVED_METRIC_IDS``）。
METRIC_IDS: tuple[str, ...] = (
    METRIC_STH_REALIZED_PRICE,
    METRIC_LTH_REALIZED_PRICE,
    METRIC_STH_SOPR,
    METRIC_NUPL,
)

DERIVED_METRIC_IDS: tuple[str, ...] = (
    "mvrv",
    "nupl_from_mvrv",
    "sth_cost_distance",
    "lth_cost_distance",
)

COHORT_STH = "STH"
COHORT_LTH = "LTH"
COHORT_ALL = "ALL"

#: 首版持币群体边界（文档默认值，仅作适配器参照；**采用哪一套必须由来源显式声明**）。
COHORT_DEFINITIONS: dict[str, dict[str, Any]] = {
    COHORT_STH: {
        "cohort_definition": "utxo_age_lt_155d",
        "cohort_definition_text": "持币时间短于 155 天的 UTXO 群体（短期持有者）",
        "max_age_days": 155,
    },
    COHORT_LTH: {
        "cohort_definition": "utxo_age_ge_155d",
        "cohort_definition_text": "持币时间不短于 155 天的 UTXO 群体（长期持有者）",
        "min_age_days": 155,
    },
    COHORT_ALL: {
        "cohort_definition": "all_supply",
        "cohort_definition_text": "全部供应持有者（市场整体口径）",
    },
}

SUPPORTED_FREQUENCIES: tuple[str, ...] = ("1d", "1w")
REVISION_POLICIES: tuple[str, ...] = ("first_print", "retroactive_revision")
#: ``unknown`` 是允许**构造**的：来源没声明是否做过实体调整时，观测仍可入账，
#: 但解析阶段会被 ``entity_adjustment_unknown`` 判为定义不完整，不参与计算。
ENTITY_ADJUSTMENT_VALUES: tuple[str, ...] = ("none", "entity_adjusted", "unknown")

#: 允许的单位：价格水平只有 USD，比值型指标无量纲。
UNITS: tuple[str, ...] = ("USD", "ratio")
AVAILABILITY_BASES: tuple[str, ...] = ("provider_published_at", "first_observed")
QUALITY_VALUES: tuple[str, ...] = ("ok", "revised", "suspect")

#: 各频率下"最新观测还算不算当前"的最大源年龄（按 event_time 计）。
#: 日频超过 3 天 = 至少漏了 3 次发布；周频超过 14 天 = 连漏 2 次。
FRESHNESS_MAX_AGE_SECONDS: dict[str, int] = {
    "1d": 3 * 86400,
    "1w": 14 * 86400,
}

#: 日线视图只认"新发布变化"：发布时刻超过这个窗口就不再算今日新发布。
#: 26h 覆盖"日频在 00:00 UTC 后发布 + 一次迟到 + 1 小时时钟容差"。
DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS = 26 * 3600.0

COST_DISTANCE_FORMULA = "price / realized_price - 1"

#: 成本线措辞门禁：任何对外解释文本不得含这些词（它们把重建成本说成交易价位）。
STOP_LOSS_CLAIM_TERMS: tuple[str, ...] = (
    "止损价",
    "止损位",
    "止盈价",
    "支撑位",
    "阻力位",
    "目标价",
    "必涨",
    "必跌",
    "抄底",
    "逃顶",
)

#: 否定语境标记：术语前后若紧跟这些词，说明是在**否认**该说法（"不是止损价"），
#: 属于要求保留的措辞，不应被门禁拦下。真正的断言（"成本线就是止损价"）不含它们。
_NEGATION_MARKERS: tuple[str, ...] = (
    "不是",
    "不等于",
    "并非",
    "非",
    "不得",
    "不可",
    "不能",
    "不构成",
    "不宣称",
    "不被",
    "无需",
    "勿",
    "禁止",
)
_NEGATION_WINDOW = 8


def forbidden_claim_hits(text: str) -> list[str]:
    """返回文本中**断言式**禁用术语（否定语境如"不是止损价"不算违规）。

    门禁目的：成本线措辞不得把重建成本说成交易价位。单纯出现"止损价"三个字
    不能判违规——本模块的免责声明本身就要说"不是持有人实际止损价"。
    """
    hits: list[str] = []
    for term in STOP_LOSS_CLAIM_TERMS:
        start = 0
        while True:
            index = text.find(term, start)
            if index < 0:
                break
            start = index + 1
            prefix = text[max(0, index - _NEGATION_WINDOW) : index]
            if any(marker in prefix for marker in _NEGATION_MARKERS):
                continue
            hits.append(term)
    return hits


COST_LINE_NOTE = (
    "成本线是链上持币群体平均成本的重建结果，不是持有人实际止损价，"
    "也不是可直接下单的价位；它只用于背景解释。"
)

NUPL_DERIVATION_ID = "nupl_from_mvrv_v1"
MVRV_DERIVATION_ID = "mvrv_from_caps_v1"

CONTEXT_NON_CLAIMS: tuple[str, ...] = (
    "holder_identity",
    "holder_actual_stop_loss_price",
    "execution_price_level",
    "realtime_onchain_update",
    "provider_definition_equivalence",
    "cross_asset_applicability",
    "directional_conclusion",
)

#: 三级视图规则（§11 末段）：4h 继承背景，不伪造 4h 链上更新。
HORIZON_RULES: dict[str, dict[str, Any]] = {
    "weekly": {
        "basis": "latest_known_level_with_age",
        "intraday_update": False,
        "inherits_background": False,
        "uses_new_publication_change": False,
    },
    "daily": {
        "basis": "new_publication_change_only",
        "intraday_update": False,
        "inherits_background": False,
        "uses_new_publication_change": True,
    },
    "h4": {
        "basis": "inherited_background",
        "intraday_update": False,
        "inherits_background": True,
        "uses_new_publication_change": False,
    },
}

DEFAULT_WARNINGS: tuple[str, ...] = (
    "持币成本线是链上重建值，不是持有人实际止损价，也不是可执行价位。",
    "不同提供商的群体边界、供应范围与实体调整口径可能不同，未被假定等价。",
    "链上指标按发布频率更新：4h 视图只继承背景，不存在 4h 链上更新。",
    "过期链上事实只保留为 last-known-good，不参与实时触发。",
)


class OnchainContextError(ValueError):
    """契约违反（时间/单位/定义/资产身份非法）；数据缺口走状态字段而不是异常。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 规范：指标 / 来源能力
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """首版指标合同：单位、群体、频率与资产适用范围都固定写在代码里。

    ``allowed_cohorts`` 是"这个指标名可以挂在哪些群体上"的白名单：同一指标名挂在
    不同群体上时，``cohort`` 进入定义身份，因此 STH-NUPL 与全供应 NUPL 永远不会
    被当成同一条序列。
    """

    metric: str
    label: str
    unit: str
    kind: str  # "level"（价格水平）| "ratio"（比值）
    allowed_cohorts: tuple[str, ...]
    frequencies: tuple[str, ...]
    btc_only: bool
    description: str


METRIC_SPECS: tuple[MetricSpec, ...] = (
    MetricSpec(
        metric=METRIC_STH_REALIZED_PRICE,
        label="STH Realized Price",
        unit="USD",
        kind="level",
        allowed_cohorts=(COHORT_STH,),
        frequencies=("1d", "1w"),
        btc_only=True,
        description="短期持有者群体的已实现价格（按来源声明的持币时长边界重建持币成本）",
    ),
    MetricSpec(
        metric=METRIC_LTH_REALIZED_PRICE,
        label="LTH Realized Price",
        unit="USD",
        kind="level",
        allowed_cohorts=(COHORT_LTH,),
        frequencies=("1d", "1w"),
        btc_only=True,
        description="长期持有者群体的已实现价格（与 STH 同一来源的同一套边界）",
    ),
    MetricSpec(
        metric=METRIC_STH_SOPR,
        label="STH-SOPR",
        unit="ratio",
        kind="ratio",
        allowed_cohorts=(COHORT_STH,),
        frequencies=("1d",),
        btc_only=True,
        description="短期持有者花费产出价值 / 花费产出成本；群体过滤与实体调整由来源声明",
    ),
    MetricSpec(
        metric=METRIC_NUPL,
        label="NUPL",
        unit="ratio",
        kind="ratio",
        # 提供商的 NUPL 有全供应与分群体两种发布口径；两者都是合法指标，但 cohort
        # 不同即不同身份，绝不互相替代。
        allowed_cohorts=(COHORT_ALL, COHORT_STH, COHORT_LTH),
        frequencies=("1d", "1w"),
        btc_only=False,
        description="提供商口径的净未实现盈亏；供应范围必须随定义透传，不与其他口径比较",
    ),
)

METRIC_SPEC_BY_ID: dict[str, MetricSpec] = {spec.metric: spec for spec in METRIC_SPECS}


@dataclass(frozen=True, slots=True)
class SourceCapability:
    """一个来源对某组指标的真实接入状态（诚实上报，不把"存在文档"当"已接入"）。"""

    provider: str
    metrics: tuple[str, ...]
    integration_state: str  # not_integrated | adapter_partial | verified
    auth_required: bool
    reason: str


#: 截至本模块编写时（2026-11-17）**仓库内**的真实状态：
#: - 没有任何 BGeometrics 适配器，也没有核对过 Key/配额合同；
#: - Coin Metrics community-api 适配器只实现 FlowInExNtv/FlowOutExNtv，
#:   ``CapMrktCurUSD`` / ``CapRealUSD`` 未接入，因此 MVRV/NUPL 派生只能由调用方
#:   以 ``CapitalizationSnapshot`` 显式传入，不能宣称"已从 Coin Metrics 取到"。
SOURCE_CAPABILITIES: tuple[SourceCapability, ...] = (
    SourceCapability(
        provider="bgeometrics",
        metrics=(
            METRIC_STH_REALIZED_PRICE,
            METRIC_LTH_REALIZED_PRICE,
            METRIC_STH_SOPR,
            METRIC_NUPL,
        ),
        integration_state="not_integrated",
        auth_required=True,
        reason=(
            "仓库内无 BGeometrics 适配器，未核对 Key/配额合同；"
            "公开页面对小时配额存在 8/10 次两种描述，不能照抄无 Key 直连经验。"
        ),
    ),
    SourceCapability(
        provider="coinmetrics",
        metrics=("mvrv", "nupl_from_mvrv"),
        integration_state="adapter_partial",
        auth_required=False,
        reason=(
            "community-api 适配器当前只实现 FlowInExNtv/FlowOutExNtv；"
            "CapMrktCurUSD/CapRealUSD 未接入，派生值必须由调用方显式提供 cap 快照。"
        ),
    ),
)


def source_capabilities(metric: str | None = None) -> list[dict[str, Any]]:
    """按指标（或不筛选）列出真实接入状态；``None`` 表示本模块无法自证已接入。"""
    rows = SOURCE_CAPABILITIES
    if metric is not None:
        rows = tuple(row for row in rows if metric in row.metrics)
    return [
        {
            "provider": row.provider,
            "metrics": list(row.metrics),
            "integration_state": row.integration_state,
            "auth_required": row.auth_required,
            "reason": row.reason,
        }
        for row in rows
    ]


def metric_caliber_table() -> list[dict[str, Any]]:
    """口径表（指标 | 定义 | 单位 | 频率 | 派生标记），供文档/UI 直接消费。"""
    rows: list[dict[str, Any]] = []
    for spec in METRIC_SPECS:
        rows.append(
            {
                "metric": spec.metric,
                "label": spec.label,
                "definition": spec.description,
                "unit": spec.unit,
                "frequency": "|".join(spec.frequencies),
                "cohort": "|".join(spec.allowed_cohorts),
                "derived": False,
                "btc_only": spec.btc_only,
            }
        )
    rows.extend(
        [
            {
                "metric": "mvrv",
                "label": "MVRV",
                "definition": "市值 / 已实现市值（同资产、同提供商、同观测时刻、同供应范围）",
                "unit": "ratio",
                "frequency": "1d|1w",
                "cohort": None,
                "derived": True,
                "btc_only": False,
            },
            {
                "metric": "nupl_from_mvrv",
                "label": "NUPL (derived)",
                "definition": "1 - 1/MVRV；派生值，不与提供商实体调整后的 NUPL 等价",
                "unit": "ratio",
                "frequency": "1d|1w",
                "cohort": None,
                "derived": True,
                "btc_only": False,
            },
            {
                "metric": "sth_cost_distance",
                "label": "STH Cost Distance",
                "definition": COST_DISTANCE_FORMULA,
                "unit": "dimensionless",
                "frequency": "derived_from_price_and_realized_price",
                "cohort": COHORT_STH,
                "derived": True,
                "btc_only": True,
            },
            {
                "metric": "lth_cost_distance",
                "label": "LTH Cost Distance",
                "definition": COST_DISTANCE_FORMULA,
                "unit": "dimensionless",
                "frequency": "derived_from_price_and_realized_price",
                "cohort": COHORT_LTH,
                "derived": True,
                "btc_only": True,
            },
        ]
    )
    return rows


# ---------------------------------------------------------------------------
# 精确数值与文本工具（禁 float、禁隐式上下文）
# ---------------------------------------------------------------------------


def _work() -> Context:
    """固定工作精度上下文（不读取调用方的全局 decimal context）。"""
    return Context(prec=WORKING_PRECISION, rounding=ROUND_HALF_EVEN)


def _text(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise OnchainContextError("onchain_text_required", f"{name}={value!r}")
    collapsed = " ".join(value.strip().split())
    if not collapsed:
        raise OnchainContextError("onchain_text_empty", name)
    return collapsed


def _token(name: str, value: Any) -> str:
    return _text(name, value).lower()


def _decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise OnchainContextError(
            "onchain_decimal_required", f"{name} must be Decimal, got {type(value).__name__}"
        )
    if not value.is_finite():
        raise OnchainContextError("onchain_decimal_not_finite", f"{name}={value!r}")
    return value


def _optional_decimal(name: str, value: Any) -> Decimal | None:
    if value is None:
        return None
    return _decimal(name, value)


def _as_utc(name: str, value: Any) -> datetime:
    """强制带时区并转 UTC；naive datetime 一律拒绝（不静默按 UTC 猜）。"""
    if not isinstance(value, datetime):
        raise OnchainContextError("onchain_datetime_required", f"{name}={value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise OnchainContextError("onchain_timezone_required", name)
    return value.astimezone(UTC)


def _asset(value: Any) -> str:
    try:
        return normalize_asset(value)
    except ValueError as error:  # EventIdentityError 是 ValueError 子类
        raise OnchainContextError("onchain_asset_invalid", str(error)) from error


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _decimal_text(value: Decimal | None) -> str:
    if value is None:
        return ""
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _digest(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unserializable payload value: {type(value).__name__}")


# ---------------------------------------------------------------------------
# 来源定义
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OnchainDefinition:
    """一个链上指标的**来源定义**；``identity`` 相同的观测才允许纵向比较。

    ``cohort_definition`` 是群体边界的规范化 token（不是自由文本），例如
    ``utxo_age_lt_155d`` 与 ``utxo_age_lt_150d`` 是两个不同群体，即使都叫 "STH"。
    ``supply_scope`` 同理：``circulating_supply`` 与 ``entity_adjusted_supply``
    不是同一个总体。``entity_adjustment`` 记录提供商是否做了实体调整（
    ``unknown`` 视为定义不完整，不参与计算）。
    """

    provider: str
    metric: str
    cohort: str
    cohort_definition: str
    cohort_definition_text: str
    supply_scope: str
    frequency: str
    revision_policy: str
    unit: str
    entity_adjustment: str = "none"

    def __post_init__(self) -> None:
        metric = _token("metric", self.metric)
        if metric not in METRIC_IDS:
            raise OnchainContextError("onchain_metric_unknown", metric)
        cohort = _text("cohort", self.cohort).upper()
        if cohort not in COHORT_DEFINITIONS:
            raise OnchainContextError("onchain_cohort_unknown", cohort)
        frequency = _token("frequency", self.frequency)
        if frequency not in SUPPORTED_FREQUENCIES:
            # 4h/小时级链上"更新"不在首版契约内：构造期直接拒绝，杜绝伪造。
            raise OnchainContextError("onchain_frequency_unsupported", frequency)
        revision_policy = _token("revision_policy", self.revision_policy)
        if revision_policy not in REVISION_POLICIES:
            raise OnchainContextError("onchain_revision_policy_unknown", revision_policy)
        entity = _token("entity_adjustment", self.entity_adjustment)
        if entity not in ENTITY_ADJUSTMENT_VALUES:
            raise OnchainContextError("onchain_entity_adjustment_unknown", entity)
        unit = _text("unit", self.unit)
        canonical_unit = next((name for name in UNITS if name.lower() == unit.lower()), None)
        if canonical_unit is None:
            raise OnchainContextError("onchain_unit_unknown", unit)
        unit = canonical_unit
        object.__setattr__(self, "provider", _token("provider", self.provider))
        object.__setattr__(self, "metric", metric)
        object.__setattr__(self, "cohort", cohort)
        object.__setattr__(
            self, "cohort_definition", _token("cohort_definition", self.cohort_definition)
        )
        object.__setattr__(
            self,
            "cohort_definition_text",
            _text("cohort_definition_text", self.cohort_definition_text),
        )
        object.__setattr__(self, "supply_scope", _token("supply_scope", self.supply_scope))
        object.__setattr__(self, "frequency", frequency)
        object.__setattr__(self, "revision_policy", revision_policy)
        object.__setattr__(self, "unit", unit)
        object.__setattr__(self, "entity_adjustment", entity)

    @property
    def identity(self) -> tuple[str, ...]:
        """定义身份：任一元素不同都不能纵向相减/拼接。"""
        return (
            self.provider,
            self.metric,
            self.cohort,
            self.cohort_definition,
            self.supply_scope,
            self.frequency,
            self.revision_policy,
            self.unit,
            self.entity_adjustment,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "metric": self.metric,
            "cohort": self.cohort,
            "cohort_definition": self.cohort_definition,
            "cohort_definition_text": self.cohort_definition_text,
            "supply_scope": self.supply_scope,
            "frequency": self.frequency,
            "revision_policy": self.revision_policy,
            "unit": self.unit,
            "entity_adjustment": self.entity_adjustment,
        }


@dataclass(frozen=True, slots=True)
class OnchainObservation:
    """一条链上观测：值 + 定义 + 三个时钟（事件 / 可知 / 收到）+ 修订标识。

    ``value=None`` 表示来源明确返回空值（缺值不是 0）；``availability_basis`` 是
    "我们凭什么说那时可知"的声明：

    - ``provider_published_at``：来源公布了发布时刻（``available_at`` 取该时刻）；
    - ``first_observed``：来源未公布发布时刻，``available_at`` 只能是首次收到时刻，
      因此强制 ``available_at == received_at``，不得把事后补录说成当时可知。
    """

    asset: str
    metric: str
    value: Decimal | None
    definition: OnchainDefinition
    event_time: datetime
    available_at: datetime
    received_at: datetime
    source_revision: str
    availability_basis: str = "provider_published_at"
    quality: str = "ok"

    def __post_init__(self) -> None:
        asset = _asset(self.asset)
        metric = _token("metric", self.metric)
        if metric not in METRIC_IDS:
            raise OnchainContextError("onchain_metric_unknown", metric)
        if not isinstance(self.definition, OnchainDefinition):
            raise OnchainContextError("onchain_definition_required", type(self.definition).__name__)
        if self.definition.metric != metric:
            raise OnchainContextError(
                "onchain_definition_metric_mismatch",
                f"{self.definition.metric} vs {metric}",
            )
        basis = _token("availability_basis", self.availability_basis)
        if basis not in AVAILABILITY_BASES:
            raise OnchainContextError("onchain_availability_basis_unknown", basis)
        quality = _token("quality", self.quality)
        if quality not in QUALITY_VALUES:
            raise OnchainContextError("onchain_quality_unknown", quality)
        event_time = _as_utc("event_time", self.event_time)
        available_at = _as_utc("available_at", self.available_at)
        received_at = _as_utc("received_at", self.received_at)
        if received_at < available_at:
            # 不可能在可知之前收到（与 Observation 合同同一不变量）。
            raise OnchainContextError("onchain_received_before_available")
        if event_time > available_at:
            # 事实不能先于它所属的时刻被发布（排期类事件不适用链上测量）。
            raise OnchainContextError("onchain_event_after_available")
        if basis == "first_observed" and available_at != received_at:
            raise OnchainContextError("onchain_first_observed_requires_equal_clocks")
        object.__setattr__(self, "asset", asset)
        object.__setattr__(self, "metric", metric)
        object.__setattr__(self, "value", _optional_decimal("value", self.value))
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "available_at", available_at)
        object.__setattr__(self, "received_at", received_at)
        object.__setattr__(self, "source_revision", _text("source_revision", self.source_revision))
        object.__setattr__(self, "availability_basis", basis)
        object.__setattr__(self, "quality", quality)

    def sort_key(self) -> tuple[str, ...]:
        return (
            self.metric,
            self.definition.provider,
            self.event_time.isoformat(),
            self.available_at.isoformat(),
            self.received_at.isoformat(),
            self.source_revision,
            _decimal_text(self.value),
        )

    def rejection_entry(self, reason: str) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "provider": self.definition.provider,
            "asset": self.asset,
            "event_time": _iso(self.event_time),
            "available_at": _iso(self.available_at),
            "received_at": _iso(self.received_at),
            "source_revision": self.source_revision,
            "reason": reason,
        }


@dataclass(frozen=True, slots=True)
class CapitalizationSnapshot:
    """一次同资产 cap 快照：派生 MVRV / NUPL 的唯一入口。

    ``market_cap_scope`` 与 ``realized_cap_scope`` 必须相同（都描述"哪个总体"），
    否则派生被 ``definition_mismatch`` 阻断；``entity_adjustment`` 说明该快照是否
    经实体调整（``entity_adjusted`` 时仍可派生，但派生值只代表**这个**口径）。
    """

    asset: str
    market_cap: Decimal | None
    realized_cap: Decimal | None
    provider: str
    event_time: datetime
    available_at: datetime
    received_at: datetime
    source_revision: str
    market_cap_scope: str = "circulating_supply"
    realized_cap_scope: str = "circulating_supply"
    frequency: str = "1d"
    entity_adjustment: str = "none"
    availability_basis: str = "provider_published_at"

    def __post_init__(self) -> None:
        asset = _asset(self.asset)
        market_scope = _token("market_cap_scope", self.market_cap_scope)
        realized_scope = _token("realized_cap_scope", self.realized_cap_scope)
        frequency = _token("frequency", self.frequency)
        if frequency not in SUPPORTED_FREQUENCIES:
            raise OnchainContextError("onchain_frequency_unsupported", frequency)
        entity = _token("entity_adjustment", self.entity_adjustment)
        if entity not in ENTITY_ADJUSTMENT_VALUES:
            raise OnchainContextError("onchain_entity_adjustment_unknown", entity)
        basis = _token("availability_basis", self.availability_basis)
        if basis not in AVAILABILITY_BASES:
            raise OnchainContextError("onchain_availability_basis_unknown", basis)
        event_time = _as_utc("event_time", self.event_time)
        available_at = _as_utc("available_at", self.available_at)
        received_at = _as_utc("received_at", self.received_at)
        if received_at < available_at:
            raise OnchainContextError("onchain_received_before_available")
        if event_time > available_at:
            raise OnchainContextError("onchain_event_after_available")
        if basis == "first_observed" and available_at != received_at:
            raise OnchainContextError("onchain_first_observed_requires_equal_clocks")
        object.__setattr__(self, "asset", asset)
        object.__setattr__(self, "market_cap", _optional_decimal("market_cap", self.market_cap))
        object.__setattr__(
            self, "realized_cap", _optional_decimal("realized_cap", self.realized_cap)
        )
        object.__setattr__(self, "provider", _token("provider", self.provider))
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "available_at", available_at)
        object.__setattr__(self, "received_at", received_at)
        object.__setattr__(self, "source_revision", _text("source_revision", self.source_revision))
        object.__setattr__(self, "market_cap_scope", market_scope)
        object.__setattr__(self, "realized_cap_scope", realized_scope)
        object.__setattr__(self, "frequency", frequency)
        object.__setattr__(self, "entity_adjustment", entity)
        object.__setattr__(self, "availability_basis", basis)

    @property
    def same_scope(self) -> bool:
        return self.market_cap_scope == self.realized_cap_scope


# ---------------------------------------------------------------------------
# 成本距离与同口径派生（纯函数，可单独测试）
# ---------------------------------------------------------------------------


def cost_distance(price: Any, realized_price: Any) -> dict[str, Any]:
    """``price / realized_price - 1``；分母非正**不可用**（不返回 0/负值当有效）。

    返回体固定带 ``is_holder_stop_loss=False`` / ``is_execution_level=False``：
    成本线不是持有人实际止损价。状态含义：

    - ``available``：双方都是有限正数；
    - ``price_unavailable`` / ``price_non_positive``：分子缺失或非正；
    - ``realized_price_unavailable`` / ``realized_price_zero`` /
      ``realized_price_negative``：分母缺失、为 0 或为负，三者分开上报。
    """
    price_value = _optional_decimal("price", price)
    realized = _optional_decimal("realized_price", realized_price)
    payload: dict[str, Any] = {
        "metric": "cost_distance",
        "formula": COST_DISTANCE_FORMULA,
        "unit": "dimensionless",
        "price": price_value,
        "realized_price": realized,
        "value": None,
        "status": "unavailable",
        "derived": True,
        "is_holder_stop_loss": False,
        "is_execution_level": False,
        "note": COST_LINE_NOTE,
    }
    if price_value is None:
        payload["status"] = "price_unavailable"
        return payload
    if price_value <= 0:
        payload["status"] = "price_non_positive"
        return payload
    if realized is None:
        payload["status"] = "realized_price_unavailable"
        return payload
    if realized == 0:
        payload["status"] = "realized_price_zero"
        return payload
    if realized < 0:
        payload["status"] = "realized_price_negative"
        return payload
    with localcontext(_work()):
        payload["value"] = price_value / realized - ONE
    payload["status"] = "available"
    return payload


def derive_mvrv(market_cap: Any, realized_cap: Any) -> dict[str, Any]:
    """``MVRV = market_cap / realized_cap``；分母非正不可用（不产出负 MVRV 当真值）。"""
    market = _optional_decimal("market_cap", market_cap)
    realized = _optional_decimal("realized_cap", realized_cap)
    payload: dict[str, Any] = {
        "metric": "mvrv",
        "derivation_id": MVRV_DERIVATION_ID,
        "formula": "market_cap / realized_cap",
        "unit": "ratio",
        "market_cap": market,
        "realized_cap": realized,
        "value": None,
        "status": "unavailable",
        "derived": True,
    }
    if market is None:
        payload["status"] = "market_cap_unavailable"
        return payload
    if market <= 0:
        payload["status"] = "market_cap_non_positive"
        return payload
    if realized is None:
        payload["status"] = "realized_cap_unavailable"
        return payload
    if realized <= 0:
        payload["status"] = "realized_cap_non_positive"
        return payload
    with localcontext(_work()):
        payload["value"] = market / realized
    payload["status"] = "available"
    return payload


def derive_nupl_from_mvrv(market_cap: Any, realized_cap: Any) -> dict[str, Any]:
    """``NUPL = 1 - 1/MVRV``（同口径 cap 才能派生）。

    返回体恒带 ``equivalent_to_provider_entity_adjusted_nupl=False``：派生值与
    提供商经实体调整后的 NUPL 可能不同，不得宣称等价。
    """
    mvrv = derive_mvrv(market_cap, realized_cap)
    payload: dict[str, Any] = {
        "metric": "nupl_from_mvrv",
        "derivation_id": NUPL_DERIVATION_ID,
        "formula": "1 - 1 / MVRV",
        "unit": "ratio",
        "market_cap": mvrv["market_cap"],
        "realized_cap": mvrv["realized_cap"],
        "mvrv": mvrv["value"],
        "value": None,
        "status": mvrv["status"],
        "derived": True,
        "equivalent_to_provider_entity_adjusted_nupl": False,
        "declared_equivalent": False,
        "note": "派生 NUPL 与提供商经实体调整后的 NUPL 可能不同，不宣称等价。",
    }
    if mvrv["status"] == "available":
        with localcontext(_work()):
            payload["value"] = ONE - (ONE / mvrv["value"])
        payload["status"] = "available"
    return payload


# ---------------------------------------------------------------------------
# 观测预处理（资产 / 时钟 / 供应商选择 / 去重）
# ---------------------------------------------------------------------------


def _prepare_observations(
    observations: Sequence[Any],
    *,
    asset: str,
    as_of: datetime,
) -> tuple[list[OnchainObservation], list[dict[str, Any]]]:
    """排序 → 资产/时钟过滤 → 去重；返回可用观测与逐条拒绝原因。

    提供商选择**不在这里**过滤：只有 ``_resolve_metric`` 知道"选了谁、忽略了谁"，
    忽略的来源要如实出现在 ``ignored_providers`` 里，而不是无声消失。
    """
    if isinstance(observations, (str, bytes)) or not isinstance(observations, Sequence):
        raise OnchainContextError("onchain_observations_sequence_required")
    rows: list[OnchainObservation] = []
    for position, item in enumerate(observations):
        if not isinstance(item, OnchainObservation):
            raise OnchainContextError(
                "onchain_observation_required",
                f"observations[{position}]={type(item).__name__}",
            )
        rows.append(item)
    accepted: list[OnchainObservation] = []
    rejected: list[dict[str, Any]] = []
    seen: dict[tuple[str, ...], OnchainObservation] = {}
    for observation in sorted(rows, key=OnchainObservation.sort_key):
        if observation.asset != asset:
            # 资产隔离第一道闸：别的资产的事实不参与本资产任何计算。
            rejected.append(observation.rejection_entry("asset_scope_rejected"))
            continue
        if observation.event_time > as_of:
            rejected.append(observation.rejection_entry("event_time_after_as_of"))
            continue
        if observation.received_at > as_of:
            rejected.append(observation.rejection_entry("received_after_as_of"))
            continue
        key = (
            observation.metric,
            observation.definition.provider,
            observation.event_time.isoformat(),
            observation.available_at.isoformat(),
            observation.source_revision,
        )
        existing = seen.get(key)
        if existing is not None:
            if existing.value != observation.value:
                # 同键不同值：整对拒绝，不选边、不静默覆盖。
                rejected.append(observation.rejection_entry("conflicting_duplicate"))
                accepted = [row for row in accepted if row is not existing]
                del seen[key]
                continue
            rejected.append(observation.rejection_entry("duplicate_observation"))
            continue
        seen[key] = observation
        accepted.append(observation)
    return accepted, rejected


def _definition_problems(spec: MetricSpec, definition: OnchainDefinition) -> list[str]:
    """指标自身与来源定义自相矛盾之处（任一存在即 definition_mismatch）。"""
    problems: list[str] = []
    if definition.cohort not in spec.allowed_cohorts:
        problems.append("cohort_metric_mismatch")
    if definition.unit != spec.unit:
        problems.append("unit_mismatch")
    if definition.frequency not in spec.frequencies:
        problems.append("unsupported_frequency")
    if definition.entity_adjustment == "unknown":
        problems.append("entity_adjustment_unknown")
    return problems


def _change_block(
    series: Sequence[OnchainObservation],
    *,
    horizon: str,
    as_of: datetime,
    definition: OnchainDefinition,
) -> tuple[dict[str, Any] | None, str]:
    """按视图级别产出变化块：周线不造变化、日线只认新发布、4h 只继承背景。"""
    if horizon == "h4":
        return None, "inherited_background_only"
    if horizon == "weekly":
        return None, "latest_known_level_only"
    if definition.frequency != "1d":
        # 周频观测不得插值/伪装成日频变化。
        return None, "frequency_not_supported_for_daily"
    if len(series) < 2:
        return None, "insufficient_history"
    latest, previous = series[-1], series[-2]
    if previous.event_time >= latest.event_time:
        return None, "insufficient_history"
    if previous.definition.identity != latest.definition.identity:
        return None, "definition_mismatch"
    publication_age = (as_of - latest.available_at).total_seconds()
    if publication_age > DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS:
        return None, "no_new_publication"
    if latest.value is None or previous.value is None:
        return None, "missing_value"
    with localcontext(_work()):
        change = latest.value - previous.value
        relative = None if previous.value == 0 else change / previous.value
    block = {
        "value": change,
        "unit": definition.unit,
        "relative": relative,
        "basis": "new_publication_vs_previous_known",
        "previous_event_time": _iso(previous.event_time),
        "previous_value": previous.value,
        "publication_age_seconds": publication_age,
        "max_publication_age_seconds": DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS,
    }
    return block, "newly_published"


# ---------------------------------------------------------------------------
# 单指标解析
# ---------------------------------------------------------------------------


def _metric_payload(spec: MetricSpec) -> dict[str, Any]:
    return {
        "metric": spec.metric,
        "label": spec.label,
        "kind": spec.kind,
        "unit": spec.unit,
        "allowed_cohorts": list(spec.allowed_cohorts),
        "cohort": spec.allowed_cohorts[0] if len(spec.allowed_cohorts) == 1 else None,
        "derived": False,
        "value": None,
        "raw_value": None,
        "level_status": "unavailable",
        "level_usable": False,
        "level_basis": None,
        "change": None,
        "change_status": "not_computed",
        "change_usable": False,
        "source_age_seconds": None,
        "publication_age_seconds": None,
        "max_age_seconds": None,
        "freshness": "unknown",
        "state": "source_unavailable",
        "last_known_good": False,
        "trigger_eligible": False,
        "trigger_block_reason": "source_unavailable",
        "risk_action": "none",
        "blocked_reasons": [],
        "definition": None,
        "frequency": None,
        "provider": None,
        "source_revision": None,
        "event_time": None,
        "available_at": None,
        "received_at": None,
        "availability_basis": None,
        "series_continuous": None,
        "series_definition_changed": None,
        "conflict_scope": None,
        "conflict_reason": None,
        "conflicts": [],
        "explicit_provider_selection": False,
        "ignored_providers": [],
        "scope": "btc_only" if spec.btc_only else "per_asset_definition_required",
        "applies_to_assets": ["BTC"] if spec.btc_only else None,
        "cross_asset_reuse": False,
        "source_basis": "caller_supplied_observations",
    }


def _resolve_metric(
    spec: MetricSpec,
    candidates: Sequence[OnchainObservation],
    *,
    asset: str,
    horizon: str,
    as_of: datetime,
    provider: str | None,
    max_age_seconds: float | None,
    rejected: list[dict[str, Any]],
    foreign_rows: Sequence[OnchainObservation] = (),
) -> dict[str, Any]:
    payload = _metric_payload(spec)
    payload["asset"] = asset

    if spec.btc_only and asset != "BTC":
        # A08 资产隔离：首版群体成本指标只有 BTC 契约，其他资产不得复用。
        # 已被资产闸拦下的同类观测也在此登记，说明"为什么这个概念在这里不适用"。
        for observation in [*candidates, *foreign_rows]:
            rejected.append(observation.rejection_entry("cohort_metric_unverified_for_asset"))
        payload.update(
            state="not_applicable",
            level_status="not_applicable",
            change_status="not_applicable",
            freshness="not_applicable",
            trigger_block_reason="asset_not_applicable",
            conflict_reason="cohort_metric_btc_only",
            level_usable=False,
            change_usable=False,
        )
        return payload

    if not candidates:
        payload.update(
            state="source_unavailable",
            level_status="source_unavailable",
            change_status="source_unavailable",
            trigger_block_reason="source_unavailable",
            conflict_reason="no_onchain_observations_supplied",
            source_capabilities=source_capabilities(spec.metric),
        )
        return payload

    by_provider: dict[str, list[OnchainObservation]] = {}
    for observation in candidates:
        by_provider.setdefault(observation.definition.provider, []).append(observation)

    if provider is not None:
        selected = by_provider.get(provider)
        if not selected:
            payload.update(
                state="source_unavailable",
                level_status="source_unavailable",
                change_status="source_unavailable",
                trigger_block_reason="source_unavailable",
                conflict_reason="selected_provider_absent",
                provider=provider,
                explicit_provider_selection=True,
                ignored_providers=sorted(set(by_provider) - {provider}),
            )
            return payload
    elif len(by_provider) > 1:
        # 多提供商且无显式选择：定义为不可比，报 definition_mismatch，绝不择一。
        conflicts = [
            {
                "provider": name,
                "definition": sorted(rows, key=OnchainObservation.sort_key)[
                    -1
                ].definition.as_dict(),
            }
            for name, rows in sorted(by_provider.items())
        ]
        payload.update(
            state="definition_mismatch",
            level_status="definition_mismatch",
            change_status="definition_mismatch",
            trigger_block_reason="definition_mismatch",
            conflict_scope="cross_provider",
            conflict_reason="provider_definitions_not_assumed_equal",
            conflicts=conflicts,
            providers=sorted(by_provider),
            level_usable=False,
            change_usable=False,
            blocked_reasons=["onchain_definition_mismatch"],
            risk_action="tighten_only",
        )
        return payload
    else:
        selected = next(iter(by_provider.values()))

    series = sorted(selected, key=OnchainObservation.sort_key)
    latest = series[-1]
    definition = latest.definition
    payload.update(
        provider=definition.provider,
        definition=definition.as_dict(),
        frequency=definition.frequency,
        event_time=_iso(latest.event_time),
        available_at=_iso(latest.available_at),
        received_at=_iso(latest.received_at),
        availability_basis=latest.availability_basis,
        source_revision=latest.source_revision,
        explicit_provider_selection=provider is not None,
        ignored_providers=sorted(set(by_provider) - {definition.provider}),
    )

    problems = _definition_problems(spec, definition)
    if problems:
        payload.update(
            state="definition_mismatch",
            level_status="definition_mismatch",
            change_status="definition_mismatch",
            trigger_block_reason="definition_mismatch",
            conflict_scope="observation_definition",
            conflict_reason=problems[0],
            conflicts=[
                {"definition": definition.as_dict(), "problems": problems},
            ],
            level_usable=False,
            change_usable=False,
            blocked_reasons=["onchain_definition_mismatch"],
            risk_action="tighten_only",
        )
        return payload

    # --- 水平值 -------------------------------------------------------------
    raw = latest.value
    value: Decimal | None = raw
    level_status = "available"
    if raw is None:
        value, level_status = None, "missing_value"
    elif spec.kind == "level" and raw <= 0:
        # 已实现价格必须为正；0/负不是"很便宜"，是无效来源值。
        value = None
        level_status = "realized_price_zero" if raw == 0 else "non_positive_realized_price"

    # --- 新鲜度（源年龄按 event_time，发布年龄另列） -------------------------
    source_age = (as_of - latest.event_time).total_seconds()
    publication_age = (as_of - latest.available_at).total_seconds()
    limit = (
        float(max_age_seconds)
        if max_age_seconds is not None
        else float(FRESHNESS_MAX_AGE_SECONDS[definition.frequency])
    )
    fresh = source_age <= limit

    identities = {observation.definition.identity for observation in series}
    continuous = len(identities) == 1
    level_basis = (
        "latest_known_observation" if continuous else "latest_observation_only_no_history_splice"
    )

    if level_status != "available":
        state = "missing" if level_status == "missing_value" else "invalid_source_value"
    elif not fresh:
        state = "stale_revalidating"
    else:
        state = "ready"

    change, change_status = _change_block(
        series, horizon=horizon, as_of=as_of, definition=definition
    )
    blocked: list[str] = []
    risk_action = "none"
    if state == "stale_revalidating":
        blocked.append("onchain_source_stale")
        risk_action = "tighten_only"
    elif state == "invalid_source_value":
        blocked.append("onchain_source_value_invalid")
        risk_action = "tighten_only"
    elif state in {"missing", "source_unavailable"}:
        blocked.append(f"onchain_{state}")
        risk_action = "tighten_only"
    if not continuous:
        # 历史定义变化：水平值只来自最新一条观测，绝不拼接两段历史；变化不可用。
        change, change_status, risk_action = None, "definition_mismatch", "tighten_only"
        if "onchain_series_definition_changed" not in blocked:
            blocked.append("onchain_series_definition_changed")

    level_usable = value is not None
    change_usable = change_status == "newly_published" and change is not None

    if horizon == "h4":
        eligible, reason = False, "inherited_background_only"
    elif state != "ready" or not continuous:
        eligible, reason = False, state if state != "ready" else "definition_mismatch"
    elif horizon == "daily" and change_status != "newly_published":
        eligible, reason = False, change_status
    else:
        eligible, reason = True, None

    payload.update(
        value=value,
        raw_value=raw,
        level_status=level_status,
        level_usable=level_usable,
        level_basis=level_basis,
        change=change,
        change_status=change_status,
        change_usable=change_usable,
        source_age_seconds=source_age,
        publication_age_seconds=publication_age,
        max_age_seconds=limit,
        freshness="fresh" if fresh else "stale",
        state=state,
        last_known_good=bool(state == "stale_revalidating" and value is not None),
        trigger_eligible=eligible,
        trigger_block_reason=reason,
        risk_action=risk_action,
        blocked_reasons=blocked,
        series_continuous=continuous,
        series_definition_changed=not continuous if len(series) > 1 else False,
    )
    if not continuous:
        payload.update(
            conflict_scope="series",
            conflict_reason="definition_changed_between_observations",
            change_status="definition_mismatch",
            conflicts=[
                {"definition": observation.definition.as_dict()}
                for observation in {row.definition.identity: row for row in series}.values()
            ],
        )
    elif state == "definition_mismatch":
        payload.update(
            conflict_scope="series",
            conflict_reason="definition_changed_between_observations",
        )
    return payload


# ---------------------------------------------------------------------------
# 成本距离与派生块
# ---------------------------------------------------------------------------


def _cost_entry(
    *,
    asset: str,
    cohort: str,
    metric_id: str,
    metric: Mapping[str, Any],
    price_value: Decimal | None,
) -> dict[str, Any]:
    """成本距离块：`price / realized_price - 1`；只作背景比值，永不给触发资格。

    来源定义不可比（``definition_mismatch``）时**不计算**：不知道分母属于哪个群体/
    供应范围，算出来的比值就没有解释力（``definition_mismatch`` 而不是猜一个）。
    """
    metric_name = f"{cohort.lower()}_cost_distance"
    entry: dict[str, Any] = {
        "metric": metric_name,
        "cohort": cohort,
        "realized_price_metric": metric_id,
        "realized_price_state": metric["state"],
        "freshness": metric["freshness"],
        "formula": COST_DISTANCE_FORMULA,
        "unit": "dimensionless",
        "derived": True,
        "participation": "background_ratio_only",
        "trigger_eligible": False,
        "trigger_block_reason": "background_ratio_only",
        "applies_to_assets": ["BTC"],
        "cross_asset_reuse": False,
        "is_holder_stop_loss": False,
        "is_execution_level": False,
        "note": COST_LINE_NOTE,
    }
    if asset != "BTC":
        entry.update(
            value=None,
            status="not_applicable",
            reason="cohort_metric_btc_only",
            price=price_value,
            realized_price=None,
        )
        return entry
    if metric["state"] == "definition_mismatch":
        entry.update(
            value=None,
            status="definition_mismatch",
            reason=metric.get("conflict_reason") or "definition_mismatch",
            price=price_value,
            realized_price=None,
        )
        return entry
    computed = cost_distance(price_value, metric.get("raw_value"))
    entry.update(
        {
            key: value
            for key, value in computed.items()
            if key in {"value", "status", "price", "realized_price", "note", "derived"}
        }
    )
    if computed["status"] == "available" and metric["state"] == "stale_revalidating":
        # 过期分母只保留为背景 LKG（值仍标注 stale），不获得任何触发资格。
        entry["last_known_good"] = True
        entry["risk_action"] = "tighten_only"
    return entry


def _capitalization_state(
    capitalization: CapitalizationSnapshot | None,
    *,
    asset: str,
    as_of: datetime,
    max_age_seconds: float | None,
) -> tuple[str, str | None, dict[str, Any] | None]:
    """cap 快照的可用性：返回 ``(state, reason, clock_block)``。"""
    if capitalization is None:
        return "not_supplied", "capitalization_snapshot_not_supplied", None
    if capitalization.asset != asset:
        return "asset_scope_rejected", "capitalization_asset_mismatch", None
    if capitalization.received_at > as_of or capitalization.event_time > as_of:
        return "unavailable", "capitalization_not_known_at_as_of", None
    source_age = (as_of - capitalization.event_time).total_seconds()
    limit = (
        float(max_age_seconds)
        if max_age_seconds is not None
        else float(FRESHNESS_MAX_AGE_SECONDS[capitalization.frequency])
    )
    clock_block = {
        "event_time": _iso(capitalization.event_time),
        "available_at": _iso(capitalization.available_at),
        "received_at": _iso(capitalization.received_at),
        "source_revision": capitalization.source_revision,
        "availability_basis": capitalization.availability_basis,
        "source_age_seconds": source_age,
        "publication_age_seconds": (as_of - capitalization.available_at).total_seconds(),
        "max_age_seconds": limit,
        "frequency": capitalization.frequency,
        "provider": capitalization.provider,
        "market_cap_scope": capitalization.market_cap_scope,
        "realized_cap_scope": capitalization.realized_cap_scope,
        "entity_adjustment": capitalization.entity_adjustment,
    }
    if not capitalization.same_scope:
        return "definition_mismatch", "market_and_realized_cap_scope_mismatch", clock_block
    if source_age > limit:
        return "stale_revalidating", "capitalization_source_stale", clock_block
    return "ready", None, clock_block


def _derived_payload(
    computed: Mapping[str, Any],
    *,
    state: str,
    reason: str | None,
    clock_block: Mapping[str, Any] | None,
    asset: str,
    capitalization: CapitalizationSnapshot | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "asset": asset,
        "state": state,
        "reason": reason,
        "value": None,
        "status": computed["status"],
        "unit": "ratio",
        "derived": True,
        "trigger_eligible": False,
        "trigger_block_reason": "pending_state_resolution",
        "risk_action": "none" if state == "ready" else "tighten_only",
        "blocked_reasons": [] if state == "ready" else [f"onchain_{state}"],
        "last_known_good": False,
        "source_basis": "caller_supplied_capitalization_snapshot",
    }
    for key in (
        "metric",
        "derivation_id",
        "formula",
        "market_cap",
        "realized_cap",
        "mvrv",
        "derived",
        "equivalent_to_provider_entity_adjusted_nupl",
        "declared_equivalent",
        "note",
    ):
        if key in computed:
            payload[key] = computed[key]
    if clock_block is not None:
        payload["clocks"] = dict(clock_block)
        payload["freshness"] = "stale" if state == "stale_revalidating" else "fresh"
    else:
        payload["freshness"] = "unknown"
    if capitalization is not None:
        payload["definition"] = {
            "provider": capitalization.provider,
            "frequency": capitalization.frequency,
            "market_cap_scope": capitalization.market_cap_scope,
            "realized_cap_scope": capitalization.realized_cap_scope,
            "entity_adjustment": capitalization.entity_adjustment,
        }
    if state == "ready":
        payload["value"] = computed["value"]
        # 派生 NUPL/MVRV 只是背景比值：日/周视图也不进入实时触发集合。
        payload["trigger_eligible"] = False
        payload["trigger_block_reason"] = "background_ratio_only"
    elif state == "stale_revalidating" and capitalization is not None:
        # LKG：保留值但只收紧，不给触发资格。
        payload["value"] = computed["value"]
        payload["last_known_good"] = computed["value"] is not None
        payload["trigger_block_reason"] = "onchain_source_stale"
    else:
        payload["value"] = None
        payload["trigger_block_reason"] = state
    return payload


def _derived_block(
    *,
    capitalization: CapitalizationSnapshot | None,
    asset: str,
    as_of: datetime,
    max_age_seconds: float | None,
) -> dict[str, Any]:
    state, reason, clock_block = _capitalization_state(
        capitalization, asset=asset, as_of=as_of, max_age_seconds=max_age_seconds
    )
    mvrv = derive_mvrv(
        None if capitalization is None else capitalization.market_cap,
        None if capitalization is None else capitalization.realized_cap,
    )
    nupl = derive_nupl_from_mvrv(
        None if capitalization is None else capitalization.market_cap,
        None if capitalization is None else capitalization.realized_cap,
    )
    return {
        "mvrv": _derived_payload(
            mvrv,
            state=state,
            reason=reason,
            clock_block=clock_block,
            asset=asset,
            capitalization=capitalization,
        ),
        "nupl_from_mvrv": _derived_payload(
            nupl,
            state=state,
            reason=reason,
            clock_block=clock_block,
            asset=asset,
            capitalization=capitalization,
        ),
        "same_scope_required": True,
        "entity_adjusted_equivalence_claimed": False,
    }


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def build_onchain_context(
    observations: Sequence[OnchainObservation] = (),
    *,
    asset: str = "BTC",
    horizon: str,
    as_of: datetime,
    price: Any = None,
    capitalization: CapitalizationSnapshot | None = None,
    provider: str | None = None,
    max_age_seconds: float | None = None,
) -> dict[str, Any]:
    """派生工作区链上成本与背景（A08）。纯函数：不抓源、不写库、不含执行时间。

    ``horizon`` 只接受 ``weekly`` / ``daily`` / ``h4``；``provider`` 是**显式**选择
    （只有此时才忽略其他提供商，并如实标注），``max_age_seconds`` 覆盖默认源年龄上限。
    同一输入（含观测顺序无关）产生同一 ``context_digest``，可回放比对。
    """
    if horizon not in HORIZON_RULES:
        raise OnchainContextError(
            "onchain_horizon_unknown", f"horizon={horizon!r}, allowed={sorted(HORIZON_RULES)}"
        )
    resolved_asset = _asset(asset)
    at = _as_utc("as_of", as_of)
    selected_provider = _token("provider", provider) if provider is not None else None
    price_value = _optional_decimal("price", price)

    accepted, rejected = _prepare_observations(observations, asset=resolved_asset, as_of=at)
    # 被资产闸拦下的同类观测：仅用于给 not_applicable 指标补一条拒绝说明。
    foreign = [
        row
        for row in observations
        if isinstance(row, OnchainObservation) and row.asset != resolved_asset
    ]
    metrics: dict[str, Any] = {}
    for spec in METRIC_SPECS:
        metrics[spec.metric] = _resolve_metric(
            spec,
            [row for row in accepted if row.metric == spec.metric],
            asset=resolved_asset,
            horizon=horizon,
            as_of=at,
            provider=selected_provider,
            max_age_seconds=max_age_seconds,
            rejected=rejected,
            foreign_rows=[row for row in foreign if row.metric == spec.metric],
        )

    cost = {
        "STH": _cost_entry(
            asset=resolved_asset,
            cohort="STH",
            metric_id=METRIC_STH_REALIZED_PRICE,
            metric=metrics[METRIC_STH_REALIZED_PRICE],
            price_value=price_value,
        ),
        "LTH": _cost_entry(
            asset=resolved_asset,
            cohort="LTH",
            metric_id=METRIC_LTH_REALIZED_PRICE,
            metric=metrics[METRIC_LTH_REALIZED_PRICE],
            price_value=price_value,
        ),
    }
    derived = _derived_block(
        capitalization=capitalization,
        asset=resolved_asset,
        as_of=at,
        max_age_seconds=max_age_seconds,
    )

    clocks = {
        "as_of": _iso(at),
        "horizon": horizon,
        "horizon_basis": HORIZON_RULES[horizon]["basis"],
        "intraday_onchain_supported": False,
        "fabricated_intraday_update": False,
        "per_metric": {
            metric: {
                "provider": payload["provider"],
                "event_time": payload["event_time"],
                "available_at": payload["available_at"],
                "received_at": payload["received_at"],
                "availability_basis": payload["availability_basis"],
                "source_revision": payload["source_revision"],
                "frequency": payload["frequency"],
                "source_age_seconds": payload["source_age_seconds"],
                "publication_age_seconds": payload["publication_age_seconds"],
                "max_age_seconds": payload["max_age_seconds"],
                "freshness": payload["freshness"],
            }
            for metric, payload in metrics.items()
        },
        "capitalization": derived["mvrv"].get("clocks"),
    }

    states = {metric: payload["state"] for metric, payload in metrics.items()}
    statuses = {
        "ready": [metric for metric, state in states.items() if state == "ready"],
        "stale_revalidating": [
            metric for metric, state in states.items() if state == "stale_revalidating"
        ],
        "definition_mismatch": [
            metric for metric, state in states.items() if state == "definition_mismatch"
        ],
        "source_unavailable": [
            metric
            for metric, state in states.items()
            if state in {"source_unavailable", "missing", "invalid_source_value"}
        ],
        "not_applicable": [metric for metric, state in states.items() if state == "not_applicable"],
    }
    if statuses["not_applicable"] and len(statuses["not_applicable"]) == len(states):
        coverage_status = "not_applicable"
    elif statuses["ready"] and not (
        statuses["stale_revalidating"]
        or statuses["definition_mismatch"]
        or statuses["source_unavailable"]
    ):
        coverage_status = "ok"
    elif statuses["ready"] or statuses["stale_revalidating"] or statuses["definition_mismatch"]:
        coverage_status = "partial"
    else:
        coverage_status = "source_unavailable"

    warnings = list(DEFAULT_WARNINGS)
    if horizon == "h4":
        warnings.append("4h 视图继承链上背景，不存在 4h 链上更新，不参与 4h 触发。")
    if statuses["stale_revalidating"]:
        warnings.append("存在过期链上观测：仅保留 last-known-good，风险只收紧不放宽。")
    if statuses["definition_mismatch"]:
        warnings.append("存在定义冲突：不同提供商/不同口径未被假定等价，相关值不发布。")
    if resolved_asset != "BTC":
        warnings.append(f"{resolved_asset} 不复用 BTC 持币成本线：群体成本指标不在本资产契约内。")
    if derived["mvrv"]["state"] == "not_supplied":
        warnings.append("未提供同口径市值/已实现市值快照，派生 MVRV/NUPL 不可用。")

    payload: dict[str, Any] = {
        "context_version": ONCHAIN_CONTEXT_VERSION,
        "asset": resolved_asset,
        "scope": "btc_holder_cost_basis" if resolved_asset == "BTC" else "onchain_background",
        "horizon": horizon,
        "horizon_rules": dict(HORIZON_RULES[horizon]),
        "as_of": _iso(at),
        "price": {
            "value": price_value,
            "unit": "USD",
            "status": "available" if price_value is not None and price_value > 0 else "unavailable",
            "source_basis": "caller_supplied",
            "role": "background_reference_only",
        },
        "metrics": metrics,
        "cost_distance": cost,
        "derived": derived,
        "clocks": clocks,
        "applicability": {
            "asset": resolved_asset,
            "btc_only_metrics": [spec.metric for spec in METRIC_SPECS if spec.btc_only],
            "not_applicable_metrics": statuses["not_applicable"],
            "cross_asset_reuse": False,
            "asset_scope_enforced": True,
            "provider_definition_equivalence_assumed": False,
        },
        "coverage": {
            "status": coverage_status,
            "metrics": states,
            **statuses,
            "rejected_observations": sorted(
                rejected,
                key=lambda row: (
                    row["metric"],
                    row["provider"],
                    row["event_time"] or "",
                    row["reason"],
                ),
            ),
        },
        "provider_integration": source_capabilities(),
        "metric_caliber": metric_caliber_table(),
        "directional_conclusion": None,
        "realtime_trigger": False,
        "trigger": None,
        "non_claims": list(CONTEXT_NON_CLAIMS),
        "warnings": warnings,
        "inputs": {
            "observation_count": len(accepted) + len(rejected),
            "accepted_observation_count": len(accepted),
            "rejected_observation_count": len(rejected),
            "explicit_provider_selection": selected_provider,
            "capitalization_supplied": capitalization is not None,
        },
    }
    payload["context_digest"] = _digest(payload)
    return payload
