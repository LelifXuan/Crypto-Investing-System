"""可开通标的清单与按标的能力解析（P07.4：ETH 与选定山寨币逐个开通）。

依据
- ``docs/trading-workspace-implementation-roadmap-20261111.md`` §12（P07 四步）P07.4：
  「ETH 及选定山寨币逐个开通，按真实覆盖启用模块；BTC 专属链上结论不外推」，
  检测标准 G-D01、G-U02「每标的至少一条真实纵向案例」。
- ``docs/trading-workspace-algorithm-spec-20261111.md`` §11（A08 资产隔离：
  ETH 与山寨币采用自身适用的数据，不复用 BTC 成本线阈值）、§12（A09 期权按资产
  适用性）。
- ``docs/trading-workspace-acceptance-matrix-20261111.md`` G-D01（标的/产品/来源/单位
  身份完整、跨身份混用 0 次）与 G-U02（切换后标的身份匹配、BTC 专属模块不流入其他资产）。

本模块**只登记能力与依据**：不抓源、不写库、不计算指标、不改 Profile、不改 contract。
数据读取仍归既有模块（结构→``research_swing``/``structure_bridge``，资金→``flow_context``，
链上→``onchain_context``，期权→``options_context``，事件→``market_context``）。本模块回答
的唯一问题是：**这个标的有哪些能力可用、依据在哪个文件/测试、缺口码是什么。**

一、显式登记制（不登记 = 不存在）
--------------------------------
每个标的登记 ``instrument_id`` / 资产 / venue / product / 报价与结算币 / 适用 profile，
并对五个能力逐项登记可用性与依据。查询未登记标的抛
``profiles.UnknownInstrumentError``——**绝不返回默认全集**：沿用 G-D01 对"未登记
instrument_id"的唯一错误语义，避免第二套词表。

| 能力 | 含义 | 判据 |
|---|---|---|
| ``structure`` | 结构/趋势（摆动+结构位+SMA/EMA） | 能否进入研究序列合同 |
| ``flow`` | 资金（现货/合约 CVD、OI、费率、基差） | 是否有该资产已接入并归档的流量/OI/费率来源 |
| ``onchain`` | 链上背景（费用/质押/提款/供应等） | 是否有**该资产自身**的来源 |
| ``options`` | 期权背景（期限/IV/偏斜/OI） | 是否有该资产的期权链来源 |
| ``events`` | 市场/宏观事件相关性 | 事件管线是否为该资产产出可归档条目 |

（``structure`` 的完整判据：能进入 ``history_assembly`` 的研究序列合同**并**产出
已确认摆动；只有原始 K 线不算。）

二、首版能力矩阵（2026-11-17 依据仓库内真实接入与归档回读）
----------------------------------------------------------
| 能力 | BTC | ETH | HYPE | OKB | SOL | BNB |
|---|---|---|---|---|---|---|
| structure | ready | ready | ready | ready | **n/a** | **n/a** |
| flow | ready | ready | ready | ready | **n/a** | **n/a** |
| onchain | partial | partial(自身) | partial(自身) | **n/a** | **n/a** | **n/a** |
| options | ready | **n/a** | **n/a** | **n/a** | **n/a** | **n/a** |
| events | ready | ready | ready | partial | partial | partial |

（``n/a`` = ``not_available``；每个 ``not_available`` 都带 gap_code 与原因。）

``not_available`` 一律带 ``gap_code`` 与文字原因；**没有证据的能力不猜**。
SOL/BNB 有 Gate 期货 K 线（见 ``OBSERVED_ARCHIVE_COVERAGE``），但研究序列合同
``RESEARCH_SERIES_ASSETS`` 目前只含 BTC/ETH/HYPE/OKB，因此它们的结构能力对
**工作区链路**仍是 ``not_available``（缺口码 ``research_series_asset_not_supported``）：
"有原始 K 线"不等于"能产出工作区机会"，登记表不把前者当后者。

三、BTC 专属能力的隔离（A08 硬约束，注册期即失败）
--------------------------------------------------
``asset_scope="btc_only"`` 的能力只允许登记在 BTC 上；非 BTC 标的的登记里若出现
BTC 群体成本线指标 token（``BTC_EXCLUSIVE_METRIC_TOKENS``：STH/LTH 已实现价格、
STH-SOPR、两条成本距离）也直接拒绝（``CapabilityLeakError``）。这与
``onchain_context`` 的四道资产硬闸同向：那边的闸保证"算不出跨资产值"，这边的闸保证
"连能力声明都登记不进去"。ETH 的链上能力必须由**自身来源**（信标链状态、验证者队列、
提款索引）支撑，且显式声明不复用 BTC 成本线。

四、Profile 的资产维度（合同扩展点，待主控决策）
----------------------------------------------
``profiles.ViewProfile`` / contract-v1 **没有 asset 维度**（只有 ``markets`` 市场枚举）。
本模块**不改**这两个合同，改为在 universe 层用 ``profile_ids`` 表达「该标的适用哪些
profile」，并在解析结果里显式标记 ``profile_asset_dimension``：
``supported_by_contract=False`` / ``decision_owner="main_control"``。
是否需要把 asset 提升进 Profile 合同（例如 ``crypto-daily-v2`` 增加 ``assets`` 字段）
属于合同变更，本模块只报告扩展点，不擅自升版本。

五、真实纵向案例：未交付
----------------------
每个登记条目的 ``vertical_case`` 恒为 ``"not_delivered"``：纵向案例要求"一条真实事件
从来源到发布快照的端到端读回"，需要真实接入运行与归档证据，本模块与配套测试**只用
明确标注为构造的样本**验证能力解析逻辑。测试断言没有任何条目声称已交付，避免把
"能力登记完成"说成"标的已开通"。

六、本模块不做的事
----------------
不抓源、不写库、不取墙钟、不做限流、不发布快照、不生成方向票、不把"存在文档"当
"已接入"、不把原始 K 线存在当"能力可用"、不因某资产有 catalog 行就宣称链上覆盖。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.schemas.trading_workspace import Market
from app.services.trading_workspace.profiles import PROFILE_IDS, UnknownInstrumentError

__all__ = [
    "ACTIVE_REGISTRATIONS",
    "ASSET_SCOPE_BTC_ONLY",
    "ASSET_SCOPE_PER_ASSET",
    "BTC_EXCLUSIVE_METRIC_TOKENS",
    "BUILTIN_REGISTRATIONS",
    "CAPABILITY_EVENTS",
    "CAPABILITY_FLOW",
    "CAPABILITY_ONCHAIN",
    "CAPABILITY_OPTIONS",
    "CAPABILITY_ORDER",
    "CAPABILITY_STRUCTURE",
    "INSTRUMENT_UNIVERSE",
    "INSTRUMENT_UNIVERSE_VERSION",
    "RETIRED_CRYPTO_INSTRUMENT_IDS",
    "OBSERVED_ARCHIVE_COVERAGE",
    "OBSERVED_COVERAGE_OBSERVED_ON",
    "PROFILE_ASSET_DIMENSION",
    "STATUS_NOT_AVAILABLE",
    "STATUS_PARTIAL",
    "STATUS_READY",
    "STATUSES",
    "VERTICAL_CASE_NOT_DELIVERED",
    "CapabilityContractError",
    "CapabilityEntry",
    "CapabilityLeakError",
    "CapabilityRegistrationConflict",
    "CapabilityUnavailableError",
    "EvidenceRef",
    "InstrumentRegistration",
    "InstrumentUniverse",
    "InstrumentUniverseError",
    "ObservedCoverage",
    "btc_exclusive_capabilities",
    "capability_matrix",
    "observed_coverage",
    "profile_applicability",
    "require_capability",
    "resolve_instrument_capabilities",
]

# ---------------------------------------------------------------------------
# 版本与错误
# ---------------------------------------------------------------------------

#: 能力口径版本：改变"哪个能力在哪个标的上可用/依据"必须发新版本号。
INSTRUMENT_UNIVERSE_VERSION = "trading-workspace-instrument-universe-v1"


class InstrumentUniverseError(ValueError):
    """能力登记或解析的合同违反。"""


class CapabilityContractError(InstrumentUniverseError):
    """登记条目自身不完整（缺能力、缺依据、缺缺口码、profile 未登记）。"""


class CapabilityLeakError(InstrumentUniverseError):
    """BTC 专属能力被登记到非 BTC 标的（A08 跨资产泄漏，注册期拒绝）。"""


class CapabilityRegistrationConflict(InstrumentUniverseError):
    """同 instrument_id 已登记不同能力事实（同 id 不同产品/能力反例）。"""


class CapabilityUnavailableError(InstrumentUniverseError):
    """要求的能力对该标的 ``not_available``：带稳定缺口码，不降级成"空但成功"。"""

    def __init__(
        self,
        message: str,
        *,
        instrument_id: str,
        capability: str,
        status: str,
        gap_code: str | None,
    ) -> None:
        super().__init__(message)
        self.instrument_id = instrument_id
        self.capability = capability
        self.status = status
        self.gap_code = gap_code


# ---------------------------------------------------------------------------
# 能力、状态与资产作用域
# ---------------------------------------------------------------------------

CAPABILITY_STRUCTURE = "structure"
CAPABILITY_FLOW = "flow"
CAPABILITY_ONCHAIN = "onchain"
CAPABILITY_OPTIONS = "options"
CAPABILITY_EVENTS = "events"

#: 冻结顺序（展示与测试都按此顺序，不依赖 dict 插入顺序）。
CAPABILITY_ORDER: tuple[str, ...] = (
    CAPABILITY_STRUCTURE,
    CAPABILITY_FLOW,
    CAPABILITY_ONCHAIN,
    CAPABILITY_OPTIONS,
    CAPABILITY_EVENTS,
)

STATUS_READY = "ready"
STATUS_PARTIAL = "partial"
STATUS_NOT_AVAILABLE = "not_available"
STATUSES: tuple[str, ...] = (STATUS_READY, STATUS_PARTIAL, STATUS_NOT_AVAILABLE)

#: 能力的作用域：``per_asset`` = 只用本资产来源；``btc_only`` = BTC 契约专属。
ASSET_SCOPE_PER_ASSET = "per_asset"
ASSET_SCOPE_BTC_ONLY = "btc_only"
ASSET_SCOPES: tuple[str, ...] = (ASSET_SCOPE_PER_ASSET, ASSET_SCOPE_BTC_ONLY)

#: 只能在 BTC 结论里出现的指标 token（算法合同 §11 / onchain_context A08）。
#: 非 BTC 登记中一旦出现即视为跨资产复用（``CapabilityLeakError``）。
BTC_EXCLUSIVE_METRIC_TOKENS: tuple[str, ...] = (
    "sth_realized_price",
    "lth_realized_price",
    "sth_sopr",
    "sth_cost_distance",
    "lth_cost_distance",
    "btc_cost_basis",
    "btc_holder_cost_basis",
)

#: 能独立支撑一个视图的能力（其余是辅助证据，缺失只降级不封视图）。
#: 结构不可用 ⇒ 该标的当前不能产出工作区机会（不拿资金/事件冒充结构）。
VIEW_REQUIRED_CAPABILITY = CAPABILITY_STRUCTURE

#: 纵向案例状态：能力登记 ≠ 标的开通（路线图 §12 的验收要求尚未满足）。
VERTICAL_CASE_NOT_DELIVERED = "not_delivered"

#: Profile 合同扩展点（待主控决策；本模块不改合同，只表达适用范围）。
PROFILE_ASSET_DIMENSION: dict[str, Any] = {
    "field": "assets",
    "supported_by_contract": False,
    "current_expression": "instrument_universe.profile_ids",
    "decision_owner": "main_control",
    "note": (
        "ViewProfile 只有 markets（crypto/commodity/equity），没有 asset 维度；"
        "把 asset 提升进 contract-v1 需要升合同版本（如 crypto-daily-v2 增 assets），"
        "本模块不擅自修改 profiles 或 schemas。"
    ),
}

# ---------------------------------------------------------------------------
# 依据与能力条目
# ---------------------------------------------------------------------------

KIND_SOURCE = "source"
KIND_TEST = "test"
KIND_DOC = "doc"
KIND_AUDIT = "audit"
EVIDENCE_KINDS: tuple[str, ...] = (KIND_SOURCE, KIND_TEST, KIND_DOC, KIND_AUDIT)


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """一条能力依据：仓库内可核对的文件、测试名或归档审计记录。

    ``kind="source"`` 用相对 ``source/`` 的路径，``kind="test"`` 用测试文件路径，
    ``kind="doc"`` 用相对仓库根的路径；``kind="audit"`` 是带日期口径的归档回读结论
    （不是"文档里写了"）。测试会逐条断言 source/test/doc 依据真实存在——依据不能编。
    """

    kind: str
    ref: str
    note: str = ""

    def __post_init__(self) -> None:
        if self.kind not in EVIDENCE_KINDS:
            raise CapabilityContractError(
                f"evidence kind must be one of {list(EVIDENCE_KINDS)}, got {self.kind!r}"
            )
        if not isinstance(self.ref, str) or not self.ref.strip():
            raise CapabilityContractError("evidence ref must not be blank")


@dataclass(frozen=True, slots=True)
class CapabilityEntry:
    """一个标的上的一个能力：状态 + 依据 + 缺口码。

    完整性边界（``CapabilityContractError``）：
    - ``capability`` ∈ :data:`CAPABILITY_ORDER`，``status`` ∈ :data:`STATUSES`；
    - ``evidence`` 恒非空——**任何**状态都必须能指出依据（ready 有来源与测试，
      not_available 有"为什么没有"的来源事实）；
    - ``not_available`` ⇒ ``gap_code`` 必填且 ``notes`` 必须解释原因；
    - ``partial`` ⇒ ``gap_code`` 或 ``notes`` 至少一项说明限制。
    """

    capability: str
    status: str
    evidence: tuple[EvidenceRef, ...]
    gap_code: str | None = None
    asset_scope: str = ASSET_SCOPE_PER_ASSET
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(self, "notes", tuple(self.notes))
        if self.capability not in CAPABILITY_ORDER:
            raise CapabilityContractError(
                f"capability must be one of {list(CAPABILITY_ORDER)}, got {self.capability!r}"
            )
        if self.status not in STATUSES:
            raise CapabilityContractError(
                f"{self.capability}: status must be one of {list(STATUSES)}, got {self.status!r}"
            )
        if self.asset_scope not in ASSET_SCOPES:
            raise CapabilityContractError(
                f"{self.capability}: asset_scope must be one of {list(ASSET_SCOPES)}, "
                f"got {self.asset_scope!r}"
            )
        if not self.evidence:
            raise CapabilityContractError(
                f"{self.capability}: evidence must not be empty (status {self.status!r})"
            )
        for item in self.evidence:
            if not isinstance(item, EvidenceRef):
                raise CapabilityContractError(
                    f"{self.capability}: evidence entries must be EvidenceRef, "
                    f"got {type(item).__name__}"
                )
        if self.gap_code is not None and not str(self.gap_code).strip():
            raise CapabilityContractError(f"{self.capability}: gap_code must not be blank")
        if self.status == STATUS_NOT_AVAILABLE:
            if self.gap_code is None:
                raise CapabilityContractError(
                    f"{self.capability}: not_available requires an explicit gap_code"
                )
            if not self.notes:
                raise CapabilityContractError(
                    f"{self.capability}: not_available requires a reason in notes"
                )
        if self.status == STATUS_PARTIAL and self.gap_code is None and not self.notes:
            raise CapabilityContractError(
                f"{self.capability}: partial requires gap_code or a limitation note"
            )

    def payload(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "status": self.status,
            "asset_scope": self.asset_scope,
            "gap_code": self.gap_code,
            "evidence": [
                {"kind": item.kind, "ref": item.ref, "note": item.note} for item in self.evidence
            ],
            "notes": list(self.notes),
        }

    def searchable_text(self) -> str:
        """供跨资产泄漏扫描的规范化文本（依据 + 原因 + 缺口码）。"""
        parts = [self.capability, self.gap_code or "", *self.notes]
        parts.extend(f"{item.kind}:{item.ref}:{item.note}" for item in self.evidence)
        return " ".join(parts).lower()


def _src(ref: str, note: str = "") -> EvidenceRef:
    return EvidenceRef(kind=KIND_SOURCE, ref=ref, note=note)


def _test(ref: str, note: str = "") -> EvidenceRef:
    return EvidenceRef(kind=KIND_TEST, ref=ref, note=note)


def _doc(ref: str, note: str = "") -> EvidenceRef:
    return EvidenceRef(kind=KIND_DOC, ref=ref, note=note)


def _audit(ref: str, note: str = "") -> EvidenceRef:
    return EvidenceRef(kind=KIND_AUDIT, ref=ref, note=note)


# ---------------------------------------------------------------------------
# 标的登记
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ObservedCoverage:
    """某一时点的**归档回读**事实（只读审计，不是实时保证）。

    数据来自 ``source/runtime/data/trading_system.db`` 的只读查询，日期见
    :data:`OBSERVED_COVERAGE_OBSERVED_ON`。它证明"登记时确有这些行"，**不**承诺当前
    仍在增长；运行时应重新读库，而不是把这个常量当实时覆盖。
    """

    asset: str
    candles_4h: int
    candles_1d: int
    candles_1w: int
    matched_events: int
    coinglass_leverage_rows: int
    onchain_evidence_sources: tuple[str, ...] = ()

    def payload(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "observed_on": OBSERVED_COVERAGE_OBSERVED_ON.isoformat(),
            "candles_by_timeframe": {
                "4h": self.candles_4h,
                "1d": self.candles_1d,
                "1w": self.candles_1w,
            },
            "matched_events": self.matched_events,
            "coinglass_leverage_rows": self.coinglass_leverage_rows,
            "onchain_evidence_sources": list(self.onchain_evidence_sources),
            "basis": "read_only_archive_query",
        }


#: 归档回读口径日期：改变这些数字必须同时改日期并保留旧值可追溯。
OBSERVED_COVERAGE_OBSERVED_ON = date(2026, 11, 17)

#: 2026-11-17 对 ``trading_system.db`` 的只读回读（K 线按 instrument × timeframe 计数，
#: 事件按 ``market_event_instruments`` 关联计数，资金按 CoinGlass leverage 证据行计数，
#: 链上按 ``research.evidence.v1`` 的 source 分组）。仅描述该时点存量。
OBSERVED_ARCHIVE_COVERAGE: tuple[ObservedCoverage, ...] = (
    ObservedCoverage(
        asset="BTC",
        candles_4h=891,
        candles_1d=1066,
        candles_1w=363,
        matched_events=387,
        coinglass_leverage_rows=1119,
        onchain_evidence_sources=("coinmetrics",),
    ),
    ObservedCoverage(
        asset="ETH",
        candles_4h=893,
        candles_1d=1071,
        candles_1w=364,
        matched_events=188,
        coinglass_leverage_rows=1126,
        onchain_evidence_sources=("publicnode", "publicnode_blockscout", "validatorqueue"),
    ),
    ObservedCoverage(
        asset="HYPE",
        candles_4h=893,
        candles_1d=680,
        candles_1w=98,
        matched_events=38,
        coinglass_leverage_rows=1084,
        onchain_evidence_sources=("hyperliquid",),
    ),
    ObservedCoverage(
        asset="OKB",
        candles_4h=893,
        candles_1d=1066,
        candles_1w=349,
        matched_events=0,
        coinglass_leverage_rows=1078,
        onchain_evidence_sources=(),
    ),
    ObservedCoverage(
        asset="SOL",
        candles_4h=803,
        candles_1d=1051,
        candles_1w=307,
        matched_events=101,
        coinglass_leverage_rows=0,
        onchain_evidence_sources=(),
    ),
    ObservedCoverage(
        asset="BNB",
        candles_4h=893,
        candles_1d=1066,
        candles_1w=358,
        matched_events=7,
        coinglass_leverage_rows=0,
        onchain_evidence_sources=(),
    ),
    # P08 传统首批（2026-11-17 回填实测）：OKX 现货原生 K 线，无 CoinGlass/链上。
    ObservedCoverage(
        asset="XQQQ",
        candles_4h=500,
        candles_1d=125,
        candles_1w=19,
        matched_events=0,
        coinglass_leverage_rows=0,
        onchain_evidence_sources=(),
    ),
    ObservedCoverage(
        asset="XAUT",
        candles_4h=500,
        candles_1d=500,
        candles_1w=200,
        matched_events=0,
        coinglass_leverage_rows=0,
        onchain_evidence_sources=(),
    ),
)

_OBSERVED_BY_ASSET: dict[str, ObservedCoverage] = {
    row.asset: row for row in OBSERVED_ARCHIVE_COVERAGE
}


@dataclass(frozen=True, slots=True)
class InstrumentRegistration:
    """一个可开通标的的完整登记：身份 + 五能力 + 适用 profile。

    身份字段与 contract-v1 ``Instrument`` 同口径（venue/product/报价/结算币），
    但本模块不构造该模型：登记表只声明能力，真正的 Instrument 仍由 profiles 的身份
    注册或目录映射产出，避免第二套身份来源。
    """

    instrument_id: str
    asset: str
    market: Market
    venue: str
    product: str
    quote_currency: str
    settle_currency: str
    label: str
    capabilities: tuple[CapabilityEntry, ...]
    profile_ids: tuple[str, ...]
    vertical_case: str = VERTICAL_CASE_NOT_DELIVERED
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", tuple(self.capabilities))
        object.__setattr__(self, "profile_ids", tuple(self.profile_ids))
        object.__setattr__(self, "notes", tuple(self.notes))
        object.__setattr__(self, "asset", str(self.asset).strip().upper())
        for name in (
            "instrument_id",
            "asset",
            "venue",
            "product",
            "quote_currency",
            "settle_currency",
            "label",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise CapabilityContractError(f"{name} must not be blank")
        if not isinstance(self.market, Market):
            raise CapabilityContractError(
                f"market must be app.schemas.trading_workspace.Market, "
                f"got {type(self.market).__name__}"
            )
        if self.vertical_case != VERTICAL_CASE_NOT_DELIVERED:
            raise CapabilityContractError(
                "vertical_case must stay 'not_delivered' until a real end-to-end read "
                "is archived for this instrument (registrations are not delivered cases)"
            )
        keys = [entry.capability for entry in self.capabilities]
        if len(keys) != len(set(keys)):
            raise CapabilityContractError(
                f"{self.instrument_id}: duplicate capability entries {sorted(keys)}"
            )
        missing = [cap for cap in CAPABILITY_ORDER if cap not in keys]
        if missing:
            raise CapabilityContractError(
                f"{self.instrument_id}: capability entries incomplete, missing {missing}; "
                "every registered instrument must declare all five capabilities explicitly"
            )
        self._check_btc_isolation()

    # -- 资产隔离（A08）----------------------------------------------------

    def _check_btc_isolation(self) -> None:
        """非 BTC 标的不得声明 BTC 专属能力，也不得引用 BTC 专属指标 token。"""
        exclusive = [e for e in self.capabilities if e.asset_scope == ASSET_SCOPE_BTC_ONLY]
        if self.asset == "BTC":
            return
        if exclusive:
            names = [entry.capability for entry in exclusive]
            raise CapabilityLeakError(
                f"{self.instrument_id} (asset {self.asset}) declares BTC-only capability "
                f"scope {names}; BTC-exclusive conclusions must not be registered for "
                "another asset (A08)"
            )
        for entry in self.capabilities:
            text = entry.searchable_text()
            hits = sorted(token for token in BTC_EXCLUSIVE_METRIC_TOKENS if token in text)
            if hits:
                raise CapabilityLeakError(
                    f"{self.instrument_id} (asset {self.asset}) capability "
                    f"{entry.capability!r} references BTC-exclusive metric tokens {hits}; "
                    "ETH/alts must use their own sources instead of BTC cost-basis metrics"
                )

    # -- 查询 -------------------------------------------------------------

    def capability(self, capability: str) -> CapabilityEntry:
        for entry in self.capabilities:
            if entry.capability == capability:
                return entry
        raise CapabilityContractError(
            f"{self.instrument_id}: capability {capability!r} is not declared"
        )

    def status(self, capability: str) -> str:
        return self.capability(capability).status

    def statuses(self) -> dict[str, str]:
        return {entry.capability: entry.status for entry in self.capabilities}

    def view_ready(self) -> bool:
        """结构能力可用才可能产出工作区机会；辅助能力缺失不封视图。"""
        return self.status(VIEW_REQUIRED_CAPABILITY) != STATUS_NOT_AVAILABLE

    def observed_coverage(self) -> ObservedCoverage | None:
        return _OBSERVED_BY_ASSET.get(self.asset)


class InstrumentUniverse:
    """能力登记表（显式登记、只读语义、不落库）。"""

    def __init__(self, registrations: Iterable[InstrumentRegistration] = ()) -> None:
        self._by_instrument: dict[str, InstrumentRegistration] = {}
        for registration in registrations:
            self.register(registration)

    def register(self, registration: InstrumentRegistration) -> InstrumentRegistration:
        if not isinstance(registration, InstrumentRegistration):
            raise CapabilityContractError(
                f"registration must be InstrumentRegistration, got {type(registration).__name__}"
            )
        unknown_profiles = [
            profile_id for profile_id in registration.profile_ids if profile_id not in PROFILE_IDS
        ]
        if unknown_profiles:
            raise CapabilityContractError(
                f"{registration.instrument_id}: profile_ids {unknown_profiles} are not "
                f"registered in profiles.PROFILE_IDS {list(PROFILE_IDS)}"
            )
        if not registration.profile_ids:
            raise CapabilityContractError(
                f"{registration.instrument_id}: profile_ids must not be empty "
                "(which views this asset may open must be explicit)"
            )
        existing = self._by_instrument.get(registration.instrument_id)
        if existing is not None:
            if existing == registration:
                return existing
            raise CapabilityRegistrationConflict(
                f"instrument_id {registration.instrument_id!r} already registered with "
                "different capability facts; a different product/venue/asset must use a "
                "different instrument_id (G-D01)"
            )
        self._by_instrument[registration.instrument_id] = registration
        return registration

    def resolve(self, instrument_id: str) -> InstrumentRegistration:
        """按 instrument_id 取登记；未登记明确拒绝，不返回默认全集。"""
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise UnknownInstrumentError("instrument_id must be a non-blank string")
        registration = self._by_instrument.get(instrument_id.strip())
        if registration is None:
            raise UnknownInstrumentError(
                f"unknown instrument_id {instrument_id!r}: it is not registered in the "
                "instrument universe, so no capability set is assumed "
                f"(registered: {sorted(self._by_instrument)})"
            )
        return registration

    def registrations(self) -> tuple[InstrumentRegistration, ...]:
        return tuple(self._by_instrument.values())

    def resolve_by_asset(self, asset: str) -> InstrumentRegistration:
        """按资产取登记（同一资产遗留多个 instrument_id 时显式拒绝，不乱选一个）。"""
        if not isinstance(asset, str) or not asset.strip():
            raise UnknownInstrumentError("asset must be a non-blank string")
        wanted = asset.strip().upper()
        matches = [r for r in self._by_instrument.values() if r.asset == wanted]
        if not matches:
            raise UnknownInstrumentError(
                f"unknown asset {asset!r}: no registered instrument for it "
                f"(registered assets: {list(self.assets())})"
            )
        if len(matches) > 1:
            raise CapabilityRegistrationConflict(
                f"asset {wanted!r} maps to multiple registered instruments "
                f"{[item.instrument_id for item in matches]}; query by instrument_id instead "
                "of guessing which product is meant"
            )
        return matches[0]

    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(self._by_instrument)

    def assets(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.asset for item in self._by_instrument.values()))

    def btc_exclusive_capabilities(self) -> tuple[tuple[str, str], ...]:
        """列出所有 ``btc_only`` 作用域的 (instrument_id, capability)。"""
        rows: list[tuple[str, str]] = []
        for registration in self._by_instrument.values():
            for entry in registration.capabilities:
                if entry.asset_scope == ASSET_SCOPE_BTC_ONLY:
                    rows.append((registration.instrument_id, entry.capability))
        return tuple(rows)


# ---------------------------------------------------------------------------
# 构造依据的公共片段（同一来源被多个标的复用时只写一次、引用同一路径）
# ---------------------------------------------------------------------------

_STRUCTURE_EVIDENCE: tuple[EvidenceRef, ...] = (
    _src("app/services/research_swing.py", "因果摆动内核（已确认锚点 + 确认时钟）"),
    _src("app/services/trading_workspace/structure_bridge.py", "摆动事实 → 结构位/趋势"),
    _src("app/services/trading_workspace/history_assembly.py", "归档 K 线 → 研究序列合同"),
    _test("tests/test_research_swing.py"),
    _test("tests/test_trading_workspace_structure_bridge.py"),
)

_FLOW_EVIDENCE: tuple[EvidenceRef, ...] = (
    _src("app/services/trading_workspace/flow_context.py", "CVD/OI/费率/基差身份与存量流量分离"),
    _src("app/integrations/coinglass_flow.py", "OKX 现货/合约 taker 量 + OI 同窗交集"),
    _src("app/integrations/coinglass_participation.py", "逐资产 4h 闭合桶参与度"),
    _test("tests/test_research_flow.py"),
    _test("tests/test_trading_workspace_flow_context.py"),
)

_EVENTS_EVIDENCE: tuple[EvidenceRef, ...] = (
    _src("app/services/trading_workspace/events.py", "事件身份/去重/修订"),
    _src("app/services/trading_workspace/market_context.py", "环境摘要 + 单资产影响书"),
    _src("app/services/market_events_feed.py", "RSS/日历抓取与品种匹配"),
    _test("tests/test_trading_workspace_market_context.py"),
    _test("tests/test_trading_workspace_events.py"),
)

_OPTIONS_BTC_EVIDENCE: tuple[EvidenceRef, ...] = (
    _src("app/services/trading_workspace/options_context.py", "期限/IV/偏斜/OI 派生与时钟分离"),
    _src("app/services/btc_derivatives/sources/deribit_inputs.py", "Deribit 反向 BTC 期权书"),
    _src("app/services/btc_derivatives/deribit_basis.py", "BTC/USD 指数与基差身份"),
    _test("tests/test_trading_workspace_options_context.py"),
    _test("tests/test_btc_option_aggregates.py"),
)

_MARKET_CANDLES_NOTE = (
    "归档来源为 gateio:futures.candlesticks，volume 是合约张数（contracts），"
    "quanto_multiplier 未在装配层登记 ⇒ RVOL/AVWAP 等成交量派生证据仍不可用；"
    "结构/趋势本身只用 OHLC，不受影响。"
)


def _structure_entry(*, gap_note: str | None = None) -> CapabilityEntry:
    return CapabilityEntry(
        capability=CAPABILITY_STRUCTURE,
        status=STATUS_READY,
        evidence=_STRUCTURE_EVIDENCE
        + (_audit("observed_archive_coverage", "4h/1d/1w 归档 K 线可读"),),
        notes=(_MARKET_CANDLES_NOTE, gap_note) if gap_note else (_MARKET_CANDLES_NOTE,),
    )


def _structure_unavailable() -> CapabilityEntry:
    return CapabilityEntry(
        capability=CAPABILITY_STRUCTURE,
        status=STATUS_NOT_AVAILABLE,
        evidence=(
            _src("app/services/bootstrap.py", "标的已在目录中播种（有 Gate 期货合约身份）"),
            _src(
                "app/services/trading_workspace/history_assembly.py",
                "RESEARCH_SERIES_ASSETS 只含 BTC/ETH/HYPE/OKB，其它资产在研究序列合同外",
            ),
            _test(
                "tests/test_trading_workspace_history_assembly.py",
                "series_asset_not_supported 反例",
            ),
            _audit("observed_archive_coverage", "Gate 4h/1d/1w K 线存在，但不能进入研究序列"),
        ),
        gap_code="research_series_asset_not_supported",
        notes=(
            "Gate 期货 K 线真实存在，但工作区结构链路要求 ResearchSeries 资产白名单；"
            "原始 K 线不等于可产出工作区机会，故按不可用登记。",
        ),
    )


def _flow_entry() -> CapabilityEntry:
    return CapabilityEntry(
        capability=CAPABILITY_FLOW,
        status=STATUS_READY,
        evidence=_FLOW_EVIDENCE
        + (
            _src("app/integrations/coinglass_research.py", "四资产 OI/费率/清算抓取与目录校验"),
            _audit("observed_archive_coverage", "coinglass leverage 证据行可读"),
        ),
        notes=(
            "CoinGlass 需 Key：无 Key 或额度耗尽时按来源不可用降级（保留 LKG），"
            "不得改写为中性或零流量。",
        ),
    )


def _flow_unavailable() -> CapabilityEntry:
    return CapabilityEntry(
        capability=CAPABILITY_FLOW,
        status=STATUS_NOT_AVAILABLE,
        evidence=(
            _src(
                "app/integrations/coinglass_research.py",
                "ASSETS 白名单只含 BTC/ETH/HYPE/OKB",
            ),
            _src(
                "app/integrations/coinglass_participation.py",
                "unsupported_research_asset 显式拒绝",
            ),
            _test("tests/test_coinglass_research.py"),
        ),
        gap_code="coinglass_asset_scope_not_supported",
        notes=("现有付费流量源不覆盖该资产；不得用另一个资产的 OI/费率冒充本资产资金面。",),
    )


def _options_unavailable(*, reason: str, gap_code: str) -> CapabilityEntry:
    return CapabilityEntry(
        capability=CAPABILITY_OPTIONS,
        status=STATUS_NOT_AVAILABLE,
        evidence=(
            _src(
                "app/services/btc_derivatives/sources/deribit_inputs.py",
                "期权链适配器把 currency/base_currency 硬限定为 BTC/USD，不静默放宽",
            ),
            _src(
                "app/services/trading_workspace/options_context.py",
                "派生层对 underlying 是通用参数，但没有该资产的链来源",
            ),
            _test(
                "tests/test_btc_deribit_inputs.py",
                "deribit_oi_unit 拒绝非 BTC 计价/结算合约（BTC_USDC-27NOV26 等）",
            ),
        ),
        gap_code=gap_code,
        notes=(reason,),
    )


# ---------------------------------------------------------------------------
# 内置登记（显式登记制：不在此表 = 未开通）
# ---------------------------------------------------------------------------

_CRYPTO_PROFILES: tuple[str, ...] = ("crypto_weekly", "crypto_daily", "crypto_h4")
#: C71/P08 传统视图（只有周/日，无 4h）。
_TRADITIONAL_PROFILES: tuple[str, ...] = ("traditional_weekly", "traditional_daily")

BTC_REGISTRATION = InstrumentRegistration(
    instrument_id="btc-usdt-perp",
    asset="BTC",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="BTC USDT 永续",
    capabilities=(
        _structure_entry(),
        _flow_entry(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_PARTIAL,
            asset_scope=ASSET_SCOPE_BTC_ONLY,
            evidence=(
                _src(
                    "app/services/trading_workspace/onchain_context.py",
                    "A08 群体成本线/派生 MVRV-NUPL 与四道资产硬闸",
                ),
                _src(
                    "app/integrations/coinmetrics_research.py",
                    "community-api 仅接入 FlowInExNtv/FlowOutExNtv（cap 未接入）",
                ),
                _test("tests/test_trading_workspace_onchain_context.py"),
                _doc("docs/crypto-research-data-coverage-20261019.md", "BTC 链上覆盖实况"),
                _audit("observed_archive_coverage", "coinmetrics onchain 证据行可读"),
            ),
            gap_code="btc_holder_cost_basis_source_not_integrated",
            notes=(
                "STH/LTH 已实现价格、STH-SOPR、成本距离只有调用方显式提供的观测才可用："
                "仓库内无 BGeometrics 适配器，MVRV/NUPL 派生需要显式 cap 快照。",
                "BTC 专属作用域：这些指标不得流入其它资产（A08）。",
                "4h 只继承链上背景，不存在 4h 链上更新。",
            ),
        ),
        CapabilityEntry(
            capability=CAPABILITY_OPTIONS,
            status=STATUS_READY,
            evidence=_OPTIONS_BTC_EVIDENCE
            + (
                _doc(
                    "docs/trading-workspace-implementation-roadmap-20261111.md",
                    "P07.3 期权期限/IV/偏斜/OI 上下文",
                ),
            ),
            notes=(
                "Deribit 公开文档把 OI 标为 8 小时延迟：OI 时钟独立于即时 ticker，"
                "延迟 OI 永不获得实时资格，也不用于伪实时 4h 增仓判断。",
            ),
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_READY,
            evidence=_EVENTS_EVIDENCE
            + (_audit("observed_archive_coverage", "已归档事件可读，覆盖 5 类"),),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
    notes=("BTC 是唯一持有 BTC 专属链上作用域（btc_only）的标的。",),
)

ETH_REGISTRATION = InstrumentRegistration(
    instrument_id="eth-usdt-perp",
    asset="ETH",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="ETH USDT 永续",
    capabilities=(
        _structure_entry(),
        _flow_entry(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_PARTIAL,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/services/research_eth_staking.py",
                    "信标链 finalize 状态（publicnode:eth_state）",
                ),
                _src(
                    "app/integrations/research_public.py",
                    "validatorqueue 进入/退出队列公开日度历史",
                ),
                _src(
                    "app/services/research_eth_withdrawals.py",
                    "完整 4h 窗口提款（RPC 头 + Blockscout 索引行根校验）",
                ),
                _test("tests/test_research_eth_staking.py"),
                _test("tests/test_research_eth_withdrawals.py"),
                _doc("docs/crypto-research-data-coverage-20261019.md", "ETH 队列/提款覆盖"),
                _audit("observed_archive_coverage", "publicnode/validatorqueue/blockscout 证据行"),
            ),
            gap_code="eth_holder_cost_basis_source_absent",
            notes=(
                "硬约束：不复用 BTC 成本线（STH/LTH 已实现价格、STH-SOPR、成本距离）。"
                "BTC 专属结论不进入 ETH，ETH 只用自身质押/提款/验证者队列样本。",
                "持有群体成本指标没有 ETH 契约来源；不得用 BTC 阈值解释 ETH。",
            ),
        ),
        _options_unavailable(
            gap_code="deribit_eth_option_adapter_absent",
            reason=(
                "期权链适配器把 currency/base_currency 限定为 BTC/USD；仓库内没有 ETH 期权"
                "来源接入。派生的 options_context 虽接受任意 underlying，但没有可读的 ETH 链，"
                "因此按不可用登记而不是开放一个会返回空值的入口。"
            ),
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_READY,
            evidence=_EVENTS_EVIDENCE
            + (_audit("observed_archive_coverage", "已归档事件可读，覆盖 5 类"),),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
)

HYPE_REGISTRATION = InstrumentRegistration(
    instrument_id="hype-usdt-perp",
    asset="HYPE",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="HYPE USDT 永续",
    capabilities=(
        _structure_entry(),
        _flow_entry(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_PARTIAL,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/integrations/research_public.py",
                    "Hyperliquid info：原生 token ID 核对后的基金存量/逐笔回购",
                ),
                _src(
                    "app/services/research_supply_schedule.py",
                    "13 节点固定解锁计划（reported，不等于实际卖出）",
                ),
                _test("tests/test_research_public.py"),
                _test("tests/test_research_supply_schedule.py"),
                _audit("observed_archive_coverage", "hyperliquid 证据行可读"),
            ),
            gap_code="hype_holder_cost_basis_source_absent",
            notes=(
                "只有基金存量/回购与 reported 解锁计划：计划 != 承诺领取 != 实际领取 != 可售，"
                "不得合并成一个数字。",
                "单次成交窗口限 24h、达到 2000 条明确拒绝完整汇总、上游仅保留最近 10000 笔，"
                "因此不宣称全历史。",
                "无 HYPE 持有群体成本指标来源；不得套用 BTC 成本线。",
            ),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 HYPE 期权链来源；只有 OKX 现货/永续，不假设存在期权市场。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_READY,
            evidence=_EVENTS_EVIDENCE
            + (
                _audit("observed_archive_coverage", "已归档事件可读"),
                _src(
                    "app/api/v1/endpoints/market_events.py",
                    "HYPE 固定解锁日历并入供给事件",
                ),
            ),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
)

OKB_REGISTRATION = InstrumentRegistration(
    instrument_id="okb-usdt-perp",
    asset="OKB",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="OKB USDT 永续",
    capabilities=(
        _structure_entry(),
        _flow_entry(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_NOT_AVAILABLE,
            evidence=(
                _doc(
                    "docs/crypto-research-data-coverage-20261019.md",
                    "OKB catalog 只列行情类数据，未列链上指标",
                ),
                _src(
                    "app/integrations/coinmetrics_research.py",
                    "社区端点对 OKB 只返回行情类 catalog 行",
                ),
                _audit("observed_archive_coverage", "OKB 无任何链上证据来源行"),
            ),
            gap_code="okb_onchain_source_absent",
            notes=(
                "有 catalog 行不等于有链上覆盖；不得因为能取行情就宣称链上可用，"
                "也不得借用其它资产的链上结论。",
            ),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 OKB 期权链来源。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_PARTIAL,
            evidence=(
                _src(
                    "app/monitoring/configs/market_event_normalization_rules.yaml",
                    "symbol_keywords 已登记 OKB",
                ),
                _src("app/services/market_events_feed.py", "标题/摘要关键字匹配入库"),
                _audit(
                    "observed_archive_coverage",
                    "回读时 OKB 匹配事件数为 0（管线已接入但无归档条目）",
                ),
            ),
            gap_code="event_rows_not_observed",
            notes=(
                "事件管线覆盖 OKB（关键字已登记），但归档回读为 0 条："
                "属于覆盖缺口而非接入缺口，不能显示为「有事件」或「无风险」。",
            ),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
)

SOL_REGISTRATION = InstrumentRegistration(
    instrument_id="sol-usdt-perp",
    asset="SOL",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="SOL USDT 永续",
    capabilities=(
        _structure_unavailable(),
        _flow_unavailable(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_NOT_AVAILABLE,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/integrations/coinmetrics_research.py",
                    "研究目录不覆盖 SOL 链上指标",
                ),
                _audit("observed_archive_coverage", "SOL 无任何链上证据来源行"),
                _test("tests/test_trading_workspace_history_assembly.py"),
            ),
            gap_code="sol_onchain_source_absent",
            notes=("仓库内没有 SOL 链上来源；不得用 BTC/ETH 的持币成本或质押结论替代。",),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 SOL 期权链来源。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_PARTIAL,
            evidence=(
                _src(
                    "app/services/market_events_feed.py",
                    "未登记别名时回退 base token 子串匹配",
                ),
                _audit("observed_archive_coverage", "已归档事件可读（5 类）"),
            ),
            gap_code="event_keyword_substring_match_risk",
            notes=(
                "symbol_keywords 未登记 SOL 别名，回退为 token 子串匹配："
                "SOL 会命中 SOLUTION/CONSOLE 等词，结果是高估而非漏报，需别名核对后再升 ready。",
            ),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
)

BNB_REGISTRATION = InstrumentRegistration(
    instrument_id="bnb-usdt-perp",
    asset="BNB",
    market=Market.CRYPTO,
    venue="GATEIO",
    product="perp",
    quote_currency="USDT",
    settle_currency="USDT",
    label="BNB USDT 永续",
    capabilities=(
        _structure_unavailable(),
        _flow_unavailable(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_NOT_AVAILABLE,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/api/v1/endpoints/market_events.py",
                    "仅有「未排期余额」覆盖披露，不生成推测节点",
                ),
                _doc("docs/bnb-source-coverage-20261025.md", "BNB 来源与接入核查"),
                _audit("observed_archive_coverage", "BNB 无链上证据来源行"),
            ),
            gap_code="bnb_onchain_source_absent",
            notes=(
                "BNB 有 OHLCV 覆盖核查记录，但没有链上指标来源；余额披露不等于链上能力，"
                "也不得冒充解锁计划。",
            ),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 BNB 期权链来源。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_PARTIAL,
            evidence=(
                _src(
                    "app/monitoring/configs/market_event_normalization_rules.yaml",
                    "symbol_keywords 已登记 BNB/BINANCE COIN 别名",
                ),
                _src(
                    "app/api/v1/endpoints/market_events.py",
                    "供给日历只披露未排期余额（no_verified_future_nodes）",
                ),
                _audit("observed_archive_coverage", "仅 7 条匹配事件，exchange/news 为主"),
            ),
            gap_code="event_coverage_thin",
            notes=("有可核验未来解锁日期的节点缺失：只披露剩余未释放数量，不生成推测事件。",),
        ),
    ),
    profile_ids=_CRYPTO_PROFILES,
)

#: C71/P08 传统首批：XQQQ-USDT/XAUT-USDT（OKX 现货代币，7x24，不依赖 NYSE 日历）。
#: 结构能力 READY（OKX history-candles 公开接口 + ResearchSeries XQQQ/XAUT 身份），
#: 资金/链上/期权明确不可用（不对传统资产复用 Crypto 规则）。
XQQQ_REGISTRATION = InstrumentRegistration(
    instrument_id="xqqq-usdt",
    asset="XQQQ",
    market=Market.TRADITIONAL,
    venue="OKX",
    product="spot",
    quote_currency="USDT",
    settle_currency="USDT",
    label="XQQQ USDT 现货（QQQ 代币）",
    capabilities=(
        _structure_entry(
            gap_note=(
                "OKX 现货 SPOT：volume 为基础币数量；quote_volume 未归档（沿用 OKX 契约口径）。"
            )
        ),
        _flow_unavailable(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_NOT_AVAILABLE,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/services/trading_workspace/instrument_universe.py",
                    "传统首批不接入链上指标（C71 范围外）",
                ),
            ),
            gap_code="traditional_onchain_not_in_scope",
            notes=("XQQQ 为股票指数代币，无链上含义；不得用 BTC/ETH 链上结论替代。",),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 XQQQ 期权链来源。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_PARTIAL,
            evidence=(
                _src(
                    "app/services/market_events_feed.py",
                    "instrument 匹配按 base_ccy 子串，XQQQ 关键字待显式登记",
                ),
                _audit("observed_archive_coverage", "XQQQ 事件关键字待登记"),
            ),
            gap_code="event_coverage_thin",
            notes=("股票指数代币事件覆盖待补；不生成推测事件。",),
        ),
    ),
    profile_ids=_TRADITIONAL_PROFILES,
)

XAUT_REGISTRATION = InstrumentRegistration(
    instrument_id="xaut-usdt",
    asset="XAUT",
    market=Market.TRADITIONAL,
    venue="OKX",
    product="spot",
    quote_currency="USDT",
    settle_currency="USDT",
    label="XAUT USDT 现货（黄金代币）",
    capabilities=(
        _structure_entry(
            gap_note=(
                "OKX 现货 SPOT：volume 为基础币数量；quote_volume 未归档（沿用 OKX 契约口径）。"
            )
        ),
        _flow_unavailable(),
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_NOT_AVAILABLE,
            asset_scope=ASSET_SCOPE_PER_ASSET,
            evidence=(
                _src(
                    "app/services/trading_workspace/instrument_universe.py",
                    "传统首批不接入链上指标（C71 范围外）",
                ),
            ),
            gap_code="traditional_onchain_not_in_scope",
            notes=("XAUT 为黄金代币，其链上转账不等同于黄金供需；不得用 BTC 链上结论替代。",),
        ),
        _options_unavailable(
            gap_code="no_option_market_integrated_for_asset",
            reason="仓库内没有 XAUT 期权链来源。",
        ),
        CapabilityEntry(
            capability=CAPABILITY_EVENTS,
            status=STATUS_PARTIAL,
            evidence=(
                _src(
                    "app/services/market_events_feed.py",
                    "instrument 匹配按 base_ccy 子串，XAUT 关键字待显式登记",
                ),
                _audit("observed_archive_coverage", "XAUT 事件关键字待登记"),
            ),
            gap_code="event_coverage_thin",
            notes=("黄金代币事件覆盖待补；不生成推测事件。",),
        ),
    ),
    profile_ids=_TRADITIONAL_PROFILES,
)

#: 首版显式登记表（冻结顺序；新增标的必须同时补齐五能力依据）。
BUILTIN_REGISTRATIONS: tuple[InstrumentRegistration, ...] = (
    BTC_REGISTRATION,
    ETH_REGISTRATION,
    HYPE_REGISTRATION,
    OKB_REGISTRATION,
    SOL_REGISTRATION,
    BNB_REGISTRATION,
    XQQQ_REGISTRATION,
    XAUT_REGISTRATION,
)

#: 全局登记表：查询入口默认使用它。未登记标的不会被推断出能力。
INSTRUMENT_UNIVERSE = InstrumentUniverse(BUILTIN_REGISTRATIONS)

# 历史判断、账本与市场事件仍需解析原标的。仅从活跃工作区及自动预热中退役。
RETIRED_CRYPTO_INSTRUMENT_IDS = frozenset({BNB_REGISTRATION.instrument_id})
ACTIVE_REGISTRATIONS = tuple(
    entry
    for entry in BUILTIN_REGISTRATIONS
    if entry.instrument_id not in RETIRED_CRYPTO_INSTRUMENT_IDS
)


# ---------------------------------------------------------------------------
# 公共解析 API
# ---------------------------------------------------------------------------


def _universe(universe: InstrumentUniverse | None) -> InstrumentUniverse:
    return INSTRUMENT_UNIVERSE if universe is None else universe


def resolve_instrument_capabilities(
    instrument_id: str, *, universe: InstrumentUniverse | None = None
) -> dict[str, Any]:
    """按标的解析五个能力的 ``status`` + 依据 + 缺口码（G-D01 / G-U02）。

    未登记标的抛 ``UnknownInstrumentError``——**不返回默认全集**：能力是登记事实，
    不是按资产类别的推断结果。返回结构可直接序列化（供 API/UI 消费）。
    """
    registry = _universe(universe)
    registration = registry.resolve(instrument_id)
    entries = [registration.capability(cap) for cap in CAPABILITY_ORDER]
    statuses = {entry.capability: entry.status for entry in entries}
    observed = registration.observed_coverage()
    return {
        "universe_version": INSTRUMENT_UNIVERSE_VERSION,
        "instrument_id": registration.instrument_id,
        "asset": registration.asset,
        "market": registration.market.value,
        "venue": registration.venue,
        "product": registration.product,
        "quote_currency": registration.quote_currency,
        "settle_currency": registration.settle_currency,
        "label": registration.label,
        "profile_ids": list(registration.profile_ids),
        "capabilities": {entry.capability: entry.payload() for entry in entries},
        "statuses": statuses,
        "ready": [cap for cap in CAPABILITY_ORDER if statuses[cap] == STATUS_READY],
        "partial": [cap for cap in CAPABILITY_ORDER if statuses[cap] == STATUS_PARTIAL],
        "not_available": [cap for cap in CAPABILITY_ORDER if statuses[cap] == STATUS_NOT_AVAILABLE],
        "gap_codes": {
            entry.capability: entry.gap_code for entry in entries if entry.gap_code is not None
        },
        "btc_exclusive_capabilities": [
            entry.capability for entry in entries if entry.asset_scope == ASSET_SCOPE_BTC_ONLY
        ],
        "cross_asset_reuse": False,
        "view_ready": registration.view_ready(),
        "view_blocked_by": [
            cap for cap in (VIEW_REQUIRED_CAPABILITY,) if statuses[cap] == STATUS_NOT_AVAILABLE
        ],
        "vertical_case": registration.vertical_case,
        "profile_asset_dimension": dict(PROFILE_ASSET_DIMENSION),
        "observed_coverage": observed.payload() if observed is not None else None,
        "notes": list(registration.notes),
    }


def require_capability(
    instrument_id: str, capability: str, *, universe: InstrumentUniverse | None = None
) -> CapabilityEntry:
    """取一个能力并要求它可用；``not_available`` 抛带缺口码的异常。

    调用方（端点/投影）用它在入口处挡住"BTC 专属模块流入其它资产"和"对未开通标的
    返回空成功"。``partial`` 允许通过：能力可用但限制已随条目透传，由调用方展示缺口。
    """
    registration = _universe(universe).resolve(instrument_id)
    entry = registration.capability(capability)
    if entry.status == STATUS_NOT_AVAILABLE:
        raise CapabilityUnavailableError(
            f"{registration.instrument_id}: capability {capability!r} is not available "
            f"for asset {registration.asset} (gap_code={entry.gap_code!r})",
            instrument_id=registration.instrument_id,
            capability=capability,
            status=entry.status,
            gap_code=entry.gap_code,
        )
    return entry


def capability_matrix(
    *, universe: InstrumentUniverse | None = None, asset: str | None = None
) -> list[dict[str, Any]]:
    """扁平能力矩阵行（标的 × 能力），供文档/UI 直接消费。"""
    registry = _universe(universe)
    wanted = asset.strip().upper() if isinstance(asset, str) and asset.strip() else None
    rows: list[dict[str, Any]] = []
    for registration in registry.registrations():
        if wanted is not None and registration.asset != wanted:
            continue
        for capability in CAPABILITY_ORDER:
            entry = registration.capability(capability)
            rows.append(
                {
                    "instrument_id": registration.instrument_id,
                    "asset": registration.asset,
                    "capability": capability,
                    "status": entry.status,
                    "asset_scope": entry.asset_scope,
                    "gap_code": entry.gap_code,
                    "evidence_count": len(entry.evidence),
                    "view_ready": registration.view_ready(),
                }
            )
    return rows


def btc_exclusive_capabilities(
    *, universe: InstrumentUniverse | None = None
) -> tuple[tuple[str, str], ...]:
    """列出全部 ``btc_only`` 作用域能力（A08 泄漏检查的正例白名单）。"""
    return _universe(universe).btc_exclusive_capabilities()


def profile_applicability(*, universe: InstrumentUniverse | None = None) -> dict[str, Any]:
    """反向视图：每个 profile_id 适用于哪些资产/instrument（universe 层表达）。

    这是任务卡第 3 点的"不改合同"实现：contract-v1 ``ViewProfile`` 只有 ``markets``，
    没有 asset 维度，因此"该 profile 适用于哪些 asset"只能在 universe 层表达。
    返回 ``contract_extension_pending=True``，明确这是待主控决策的合同扩展点。

    ``profile_ids`` 里出现但没有任何标的适用（或反之）都如实列出，不静默丢弃：
    空集本身是信息（该视图当前无用例），不是错误。
    """
    registry = _universe(universe)
    by_profile: dict[str, dict[str, Any]] = {
        profile_id: {"profile_id": profile_id, "assets": [], "instrument_ids": []}
        for profile_id in PROFILE_IDS
    }
    for registration in registry.registrations():
        for profile_id in registration.profile_ids:
            entry = by_profile[profile_id]
            if registration.asset not in entry["assets"]:
                entry["assets"].append(registration.asset)
            entry["instrument_ids"].append(registration.instrument_id)
    return {
        "universe_version": INSTRUMENT_UNIVERSE_VERSION,
        "by_profile": by_profile,
        "profiles_without_instruments": [
            profile_id for profile_id, entry in by_profile.items() if not entry["instrument_ids"]
        ],
        "contract_extension_pending": True,
        "profile_asset_dimension": dict(PROFILE_ASSET_DIMENSION),
        "note": (
            "profile 与 asset 的适用关系由 universe 层表达；contract-v1 ViewProfile 没有 "
            "assets 字段，是否把 asset 提升进 Profile 合同属主控决策。"
        ),
    }


def observed_coverage(asset: str, *, universe: InstrumentUniverse | None = None) -> dict[str, Any]:
    """取某资产的归档回读事实（标的分明登记；缺失时给空态而不是 0 覆盖）。"""
    registration = _universe(universe).resolve_by_asset(asset)
    observed = registration.observed_coverage()
    if observed is None:
        return {
            "asset": registration.asset,
            "status": "no_archived_coverage_record",
            "observed_on": OBSERVED_COVERAGE_OBSERVED_ON.isoformat(),
        }
    return observed.payload()
