"""五视图 Profile 注册表与 Instrument/Series 身份注册（W1-A / P01.1）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §2/§3/§4 与
docs/trading-workspace-p00-freeze-20261116.md §1.2/§2/§3：

- 五个视图的结构与趋势输入、辅助证据集、容差、primary_horizon、bar_interval
  在此冻结为版本化 Profile（算法合同 §3 表）。调参不得覆盖旧版本：注册表按
  profile_version 只增不改，改参数必须注册新版本号，旧版本保留可回放。
- 用户已确认内容仅两项：日线 SMA50/200 的身份、4h 使用 EMA（提案 §1；已确认参数
  表 #4）。其余参数（ATR14 风险尺度、RVOL20、周 RSI14/MACD12/26/9、4h EMA20/50
  具体参数、AVWAP 锚点等，待定 #7/#10）一律 research_only=True——是候选基线，
  不是已校准交易参数。
- Instrument/Series 身份以 app/schemas/trading_workspace.py（trading-workspace-
  contract-v1）为条目类型。缺 venue/product/单位/日历的身份记录明确拒绝
  （G-D01 正反例）；分析标的与执行产品分开登记，XAUT 代理、黄金现货、黄金期货
  是不同身份（算法合同 §2）。
- 既有 instrument 目录（app/db/models/instrument.py）只读适配：映射不到的身份
  字段如实列入 missing_fields，不造默认值、不写库、不建表、不改 models。

边界条件：
- primary_horizon 是交易级别，bar_interval 是 K 线计算周期，两者不得混用
  （算法合同 §2）；周线视图的 SMA50/200 输入是日线（input_bar_interval="1d"），
  不得误标成周均线（G-A02「周机会仍标日MA」）。
- 时间字段必须 UTC aware；naive datetime 视为无效，不静默补时区。
- 金额/价格/乘数只接受 Decimal/int/str 精确输入，float 一律拒绝（金额禁 float）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.schemas.trading_workspace import Instrument, Market, Series

# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class ProfileContractError(ValueError):
    """Profile 冻结字段缺失或不自洽（结构/证据/容差/级别/周期/版本）。"""


class ProfileVersionConflict(ValueError):
    """同 profile_version 已存在且内容不同：调参不覆盖旧版本，必须发新版本号。"""


class IdentityValidationError(ValueError):
    """G-D01：缺 venue/product/单位/日历等身份字段或字段无效时明确拒绝。"""

    def __init__(self, message: str, missing_fields: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.missing_fields = tuple(missing_fields)


class IdentityConflictError(ValueError):
    """同 instrument_id/series_id 已登记不同身份事实（同名不同产品反例）。"""


class IdentityMismatchError(ValueError):
    """跨身份混用：请求的资产/产品/角色与登记身份不符。"""


class UnknownInstrumentError(IdentityMismatchError):
    """Series 或查询引用了未登记的 instrument_id。"""


# ---------------------------------------------------------------------------
# Profile 冻结数据结构
# ---------------------------------------------------------------------------

ROLE_STRUCTURE_TREND = "structure_trend"
ROLE_AUXILIARY_EVIDENCE = "auxiliary_evidence"
ROLE_TOLERANCE = "tolerance"
_ROLES = (ROLE_STRUCTURE_TREND, ROLE_AUXILIARY_EVIDENCE, ROLE_TOLERANCE)

# primary_horizon（交易级别）与 bar_interval（K 线周期）的合法取值及对应关系。
_PRIMARY_HORIZONS = ("weekly", "daily", "h4")
_BAR_INTERVAL_BY_HORIZON = {"weekly": "1w", "daily": "1d", "h4": "4h"}

# volume_unit 规范集合（contract-v1 注释口径）；“币/张/USD”不是同一单位维度，
# "USD" 是货币不是成交量单位——单位混乱的记录按 G-D01 单位反例拒绝。
VOLUME_UNITS = ("contracts", "coins", "shares", "currency")

# 需要 K 线输入的指标族：input_bar_interval 必填。
# STRUCTURE/EVIDENCE 是结构/证据类别声明，可以没有计算周期。
_INDICATOR_KINDS = ("SMA", "EMA", "ATR", "RSI", "MACD", "RVOL", "AVWAP")

PROFILE_VERSION_RE_TEMPLATE = r"^{prefix}-v([1-9][0-9]*)$"


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    """单一输入的身份与参数（结构与趋势、辅助证据、容差共用）。

    - kind：指标族（SMA/EMA/ATR/RSI/MACD/RVOL）或证据类别（EVIDENCE 等）。
    - input_bar_interval：计算所用 K 线周期。周线视图引用日线 SMA50/200 时
      这里是 "1d"，与 profile 自身的 bar_interval（"1w"）不同——这是特性，
      不是错误（算法合同 §3「日线MA在周线视图中使用当时最新可知日线值」）。
    - params：冻结参数，值一律精确字符串（如 ("period", "50")），不存 float。
    - research_only：True = 候选/未校准参数（待定表 #7/#10 等），调参需新
      profile_version；False = 用户已确认身份或无参数证据类别。
    """

    key: str
    kind: str
    input_bar_interval: str
    params: tuple[tuple[str, str], ...]
    role: str
    research_only: bool
    note: str = ""

    def param(self, name: str) -> str | None:
        for key, value in self.params:
            if key == name:
                return value
        return None


@dataclass(frozen=True, slots=True)
class ViewProfile:
    """一个视图的冻结配置（算法合同 §3 表的一行）。

    完整性边界（ProfileContractError）：
    - 结构与趋势输入、辅助证据集、容差均非空；
    - primary_horizon ∈ {weekly, daily, h4}，且与 bar_interval 对应一致；
    - profile_version 形如 crypto-weekly-v1（与 profile_id 同名前缀 + -vN）；
    - 每个 spec 的 role 必须与其所在分组一致，key 不得重复。
    """

    profile_id: str
    profile_version: str
    markets: tuple[Market, ...]
    primary_horizon: str
    bar_interval: str
    structure_trend: tuple[IndicatorSpec, ...]
    auxiliary_evidence: tuple[IndicatorSpec, ...]
    tolerance: tuple[IndicatorSpec, ...]
    structure_trend_summary: str
    auxiliary_evidence_summary: str
    tolerance_summary: str
    deadline_basis: str
    notes: tuple[str, ...] = field(default=())

    def all_specs(self) -> tuple[IndicatorSpec, ...]:
        return self.structure_trend + self.auxiliary_evidence + self.tolerance

    def spec(self, key: str) -> IndicatorSpec | None:
        for item in self.all_specs():
            if item.key == key:
                return item
        return None


def validate_profile(profile: ViewProfile) -> ViewProfile:
    """校验 Profile 冻结字段完整性；不完整或不自洽时明确拒绝。"""
    if not profile.profile_id:
        raise ProfileContractError("profile_id must not be empty")
    if not profile.markets:
        raise ProfileContractError(f"{profile.profile_id}: markets must not be empty")
    if profile.primary_horizon not in _PRIMARY_HORIZONS:
        raise ProfileContractError(
            f"{profile.profile_id}: primary_horizon {profile.primary_horizon!r} "
            f"must be one of {_PRIMARY_HORIZONS}"
        )
    expected_interval = _BAR_INTERVAL_BY_HORIZON[profile.primary_horizon]
    if profile.bar_interval != expected_interval:
        # 交易级别 ≠ K 线周期不是错误，但 profile 的 bar_interval 必须与
        # primary_horizon 的默认周期合同一致；确需不同时另立 profile_version。
        raise ProfileContractError(
            f"{profile.profile_id}: bar_interval {profile.bar_interval!r} does not "
            f"match primary_horizon {profile.primary_horizon!r} (expected {expected_interval!r})"
        )
    prefix = profile.profile_id.replace("_", "-")
    version_re = PROFILE_VERSION_RE_TEMPLATE.format(prefix=re.escape(prefix))
    if not re.match(version_re, profile.profile_version):
        raise ProfileContractError(
            f"{profile.profile_id}: profile_version {profile.profile_version!r} "
            f"must match {prefix}-v<N>"
        )
    if not profile.structure_trend_summary:
        raise ProfileContractError(
            f"{profile.profile_id}: structure_trend_summary must not be empty"
        )
    if not profile.auxiliary_evidence_summary:
        raise ProfileContractError(
            f"{profile.profile_id}: auxiliary_evidence_summary must not be empty"
        )
    if not profile.tolerance_summary:
        raise ProfileContractError(f"{profile.profile_id}: tolerance_summary must not be empty")
    if not profile.deadline_basis:
        raise ProfileContractError(f"{profile.profile_id}: deadline_basis must not be empty")

    seen_keys: set[str] = set()
    for group_name, group, role in (
        ("structure_trend", profile.structure_trend, ROLE_STRUCTURE_TREND),
        ("auxiliary_evidence", profile.auxiliary_evidence, ROLE_AUXILIARY_EVIDENCE),
        ("tolerance", profile.tolerance, ROLE_TOLERANCE),
    ):
        if not group:
            raise ProfileContractError(f"{profile.profile_id}: {group_name} must not be empty")
        for spec in group:
            if not spec.key or not spec.kind:
                raise ProfileContractError(
                    f"{profile.profile_id}: {group_name} spec key/kind must not be empty"
                )
            if spec.role != role:
                raise ProfileContractError(
                    f"{profile.profile_id}: spec {spec.key!r} role {spec.role!r} "
                    f"does not match group {group_name!r}"
                )
            if spec.kind in _INDICATOR_KINDS and not spec.input_bar_interval:
                raise ProfileContractError(
                    f"{profile.profile_id}: indicator spec {spec.key!r} "
                    "input_bar_interval must not be empty"
                )
            if spec.key in seen_keys:
                raise ProfileContractError(f"{profile.profile_id}: duplicate spec key {spec.key!r}")
            seen_keys.add(spec.key)
    return profile


class ProfileRegistry:
    """按 profile_version 只增不改的版本注册表。

    版本不覆盖语义（算法合同 §3）：
    - 同 profile_version + 同内容：幂等，允许重复注册；
    - 同 profile_version + 不同内容：ProfileVersionConflict，旧版本保留，
      调参必须发新版本号；
    - 新版本号：追加注册，旧版本继续可按版本号读取（可回放）。
    """

    def __init__(self) -> None:
        self._by_version: dict[str, ViewProfile] = {}
        self._versions_by_id: dict[str, list[str]] = {}

    def register(self, profile: ViewProfile) -> ViewProfile:
        validate_profile(profile)
        existing = self._by_version.get(profile.profile_version)
        if existing is not None:
            if existing == profile:
                return existing
            raise ProfileVersionConflict(
                f"profile_version {profile.profile_version!r} already registered with "
                "different content; tuning must register a NEW version instead of "
                "overwriting the old one"
            )
        self._by_version[profile.profile_version] = profile
        self._versions_by_id.setdefault(profile.profile_id, []).append(profile.profile_version)
        return profile

    def get(self, profile_version: str) -> ViewProfile:
        try:
            return self._by_version[profile_version]
        except KeyError:
            raise ProfileVersionConflict(f"unknown profile_version {profile_version!r}") from None

    def versions(self, profile_id: str) -> tuple[str, ...]:
        return tuple(self._versions_by_id.get(profile_id, ()))

    def latest(self, profile_id: str) -> ViewProfile:
        versions = self._versions_by_id.get(profile_id)
        if not versions:
            raise ProfileVersionConflict(f"unknown profile_id {profile_id!r}")
        return self._by_version[versions[-1]]

    def all_profiles(self) -> tuple[ViewProfile, ...]:
        return tuple(self._by_version.values())


# ---------------------------------------------------------------------------
# 五个视图的 v1 冻结配置（算法合同 §3 表 + P00 冻结 §1.2）
# ---------------------------------------------------------------------------

# 用户已确认身份（已确认参数表 #4）：日线 SMA50/200。period 是确认内容的一部分。
_SMA50_DAILY = IndicatorSpec(
    key="sma50_daily",
    kind="SMA",
    input_bar_interval="1d",
    params=(("period", "50"),),
    role=ROLE_STRUCTURE_TREND,
    research_only=False,
    note="用户已确认：周/日视图引用日线 SMA50/200（已确认 #4）",
)
_SMA200_DAILY = IndicatorSpec(
    key="sma200_daily",
    kind="SMA",
    input_bar_interval="1d",
    params=(("period", "200"),),
    role=ROLE_STRUCTURE_TREND,
    research_only=False,
    note="用户已确认：周/日视图引用日线 SMA50/200（已确认 #4）",
)


def _structure(key: str, note: str = "") -> IndicatorSpec:
    return IndicatorSpec(
        key=key,
        kind="STRUCTURE",
        input_bar_interval="",
        params=(),
        role=ROLE_STRUCTURE_TREND,
        research_only=False,
        note=note,
    )


def _evidence(
    key: str,
    note: str = "",
    *,
    research_only: bool = False,
    role: str = ROLE_AUXILIARY_EVIDENCE,
) -> IndicatorSpec:
    return IndicatorSpec(
        key=key,
        kind="EVIDENCE",
        input_bar_interval="",
        params=(),
        role=role,
        research_only=research_only,
        note=note,
    )


def _atr14(interval: str, key: str) -> IndicatorSpec:
    return IndicatorSpec(
        key=key,
        kind="ATR",
        input_bar_interval=interval,
        params=(("period", "14"),),
        role=ROLE_TOLERANCE,
        research_only=True,
        note="ATR14 为候选风险尺度（算法合同 §3 末段；待定 #10），非已校准参数",
    )


_WEEKLY_NOTES = (
    "日线 MA 在周线视图使用当时最新可知日线值；周动量只用完整周K，两个时钟分别展示",
    "各级别独立生成机会：周线偏多不能消灭允许的 4h 逆势空头机会（算法合同 §3）",
    "周线计划下钻 4h 只改变观察/执行窗口，预算和主要失效逻辑仍归周线",
)
_TRADITIONAL_NOTES = (
    "美股/商品按各自交易所日历聚合；周内提前休市、节假日、夏令时不是数据缺口（§4）",
    "传统资产只有周/日两视图，不得出现 4h 假入口（G-U01）",
)

CRYPTO_WEEKLY_V1 = ViewProfile(
    profile_id="crypto_weekly",
    profile_version="crypto-weekly-v1",
    markets=(Market.CRYPTO,),
    primary_horizon="weekly",
    bar_interval="1w",
    structure_trend=(
        _structure("weekly_structure", "周结构（已确认摆动锚点才生成正式结构）"),
        _SMA50_DAILY,
        _SMA200_DAILY,
    ),
    auxiliary_evidence=(
        IndicatorSpec(
            key="rsi14_weekly",
            kind="RSI",
            input_bar_interval="1w",
            params=(("period", "14"),),
            role=ROLE_AUXILIARY_EVIDENCE,
            research_only=True,
            note="候选基线（待定 #10）；只用完整周K",
        ),
        IndicatorSpec(
            key="macd_weekly",
            kind="MACD",
            input_bar_interval="1w",
            params=(("fast", "12"), ("slow", "26"), ("signal", "9")),
            role=ROLE_AUXILIARY_EVIDENCE,
            research_only=True,
            note="候选基线（待定 #10）；只用完整周K；MACD/PPO 同族不重复计票",
        ),
        _evidence("btc_cost_basis", "BTC 持币成本线（BTC 专属，不流入其他资产，G-A08）"),
        _evidence("options_background_midlong", "中长期期权背景（按覆盖与期限可用性）"),
    ),
    tolerance=(
        _atr14("1w", "atr14_weekly"),
        _evidence(
            "full_week_boundary",
            "以完整周K计期限：CRYPTO 完整周 = 周一 00:00 UTC 起 7 个完整日线，缺一日不可用",
            role=ROLE_TOLERANCE,
        ),
    ),
    structure_trend_summary="周结构；日线SMA50/200的排列、斜率和距离",
    auxiliary_evidence_summary="周RSI14、MACD12/26/9；BTC成本线；中长期期权背景",
    tolerance_summary="以周结构/周ATR表达空间，按完整周K计期限",
    deadline_basis="full_week_bar",
    notes=_WEEKLY_NOTES,
)

CRYPTO_DAILY_V1 = ViewProfile(
    profile_id="crypto_daily",
    profile_version="crypto-daily-v1",
    markets=(Market.CRYPTO,),
    primary_horizon="daily",
    bar_interval="1d",
    structure_trend=(
        _structure("daily_structure", "日结构"),
        _SMA50_DAILY,
        _SMA200_DAILY,
    ),
    auxiliary_evidence=(
        IndicatorSpec(
            key="rvol20_daily",
            kind="RVOL",
            input_bar_interval="1d",
            params=(("period", "20"),),
            role=ROLE_AUXILIARY_EVIDENCE,
            research_only=True,
            note="候选基线（待定 #10）；RVOL20 基线不含当前根，分母为 0 时未定义",
        ),
        IndicatorSpec(
            key="avwap_daily",
            kind="AVWAP",
            input_bar_interval="1d",
            params=(),
            role=ROLE_AUXILIARY_EVIDENCE,
            research_only=True,
            note="AVWAP 两类锚点为候选基线（待定 #10）；缺量不伪造真实 VWAP",
        ),
        _evidence(
            "momentum_selected_daily",
            "选定的一种动量（MACD/PPO 同族，不重复计票）；具体族待定",
            research_only=True,
        ),
        _evidence("funding_same_window", "同窗资金费率"),
        _evidence("recent_events_daily", "近期事件"),
    ),
    tolerance=(
        _atr14("1d", "atr14_daily"),
        _evidence("full_day_boundary", "完整日K期限", role=ROLE_TOLERANCE),
    ),
    structure_trend_summary="日结构；日线SMA50/200背景",
    auxiliary_evidence_summary="RVOL20、AVWAP、选定的一种动量、同窗资金与近期事件",
    tolerance_summary="日结构/日ATR、完整日K期限",
    deadline_basis="full_day_bar",
)

CRYPTO_H4_V1 = ViewProfile(
    profile_id="crypto_h4",
    profile_version="crypto-h4-v1",
    markets=(Market.CRYPTO,),
    primary_horizon="h4",
    bar_interval="4h",
    structure_trend=(
        _structure("h4_structure", "4h 结构"),
        IndicatorSpec(
            key="ema20_4h",
            kind="EMA",
            input_bar_interval="4h",
            params=(("period", "20"),),
            role=ROLE_STRUCTURE_TREND,
            research_only=True,
            note="4h 使用 EMA 已确认（已确认 #4）；EMA20 为候选参数（待定 #7）",
        ),
        IndicatorSpec(
            key="ema50_4h",
            kind="EMA",
            input_bar_interval="4h",
            params=(("period", "50"),),
            role=ROLE_STRUCTURE_TREND,
            research_only=True,
            note="4h 使用 EMA 已确认（已确认 #4）；EMA50 为候选参数（待定 #7）",
        ),
    ),
    auxiliary_evidence=(
        IndicatorSpec(
            key="rvol20_4h",
            kind="RVOL",
            input_bar_interval="4h",
            params=(("period", "20"),),
            role=ROLE_AUXILIARY_EVIDENCE,
            research_only=True,
            note="候选基线（待定 #10）",
        ),
        _evidence("spot_futures_cvd", "现货/合约 CVD 分开统计，不混用（G-A06）"),
        _evidence("oi_quantity_4h", "数量 OI（合约张数先确认乘数，G-A07）"),
        _evidence("funding_rate_4h", "资金费率"),
        _evidence("higher_tf_background", "继承高周期背景（周/日），不改写高周期机会"),
    ),
    tolerance=(
        _atr14("4h", "atr14_4h"),
        _evidence("full_h4_boundary", "完整 4hK 期限", role=ROLE_TOLERANCE),
    ),
    structure_trend_summary="4h结构；候选EMA20/50",
    auxiliary_evidence_summary="RVOL20、现货/合约CVD、数量OI、费率；继承高周期背景",
    tolerance_summary="4h结构/4hATR、完整4hK期限",
    deadline_basis="full_h4_bar",
    notes=(
        "4h 池只分配 CRYPTO（已确认 #2）；传统资产不得出现 4h 假入口",
        "EMA 种子/预热沿用旧版本定义；新 profile 不悄悄改变旧 EMA（算法合同 §5）",
    ),
)

TRADITIONAL_WEEKLY_V1 = ViewProfile(
    profile_id="traditional_weekly",
    profile_version="traditional-weekly-v1",
    markets=(Market.COMMODITY, Market.EQUITY),
    primary_horizon="weekly",
    bar_interval="1w",
    structure_trend=(
        _structure("market_weekly_structure", "市场周结构"),
        _SMA50_DAILY,
        _SMA200_DAILY,
    ),
    auxiliary_evidence=(
        _evidence("relative_strength", "相对强弱"),
        _evidence("cot_supply_demand", "商品 COT/供需（商品侧证据）"),
        _evidence("sector_fundamentals", "股票行业与基本面（股票侧证据）"),
        _evidence("options_by_coverage", "按覆盖加入期权；无覆盖不造值"),
    ),
    tolerance=(
        _atr14("1w", "atr14_weekly"),
        _evidence(
            "trading_calendar_week",
            "交易日历定义的周K与事件窗口；提前休市/节假日/夏令时不是数据缺口",
            role=ROLE_TOLERANCE,
        ),
    ),
    structure_trend_summary="市场周结构；日线SMA50/200背景",
    auxiliary_evidence_summary="相对强弱；商品COT/供需或股票行业与基本面；按覆盖加入期权",
    tolerance_summary="交易日历定义的周K与事件窗口",
    deadline_basis="trading_calendar_week",
    notes=_TRADITIONAL_NOTES,
)

TRADITIONAL_DAILY_V1 = ViewProfile(
    profile_id="traditional_daily",
    profile_version="traditional-daily-v1",
    markets=(Market.COMMODITY, Market.EQUITY),
    primary_horizon="daily",
    bar_interval="1d",
    structure_trend=(
        _structure("daily_structure", "日结构"),
        _structure("daily_trend", "日趋势"),
        _structure("daily_volatility", "日波动"),
        _SMA50_DAILY,
        _SMA200_DAILY,
    ),
    auxiliary_evidence=(
        _evidence("participation", "成交参与度"),
        _evidence("earnings_inventory_events", "财报/库存等事件"),
        _evidence("derivatives_by_applicability", "产品适用时加入衍生品；不适用标 not_applicable"),
    ),
    tolerance=(
        _atr14("1d", "atr14_daily"),
        _evidence("valid_trading_day", "有效交易日K", role=ROLE_TOLERANCE),
        _evidence("gap_and_instrument_rules", "跳空与实际工具规则", role=ROLE_TOLERANCE),
    ),
    structure_trend_summary="日结构、日趋势与波动",
    auxiliary_evidence_summary="成交参与度、财报/库存等事件；产品适用时加入衍生品",
    tolerance_summary="有效交易日K、跳空与实际工具规则",
    deadline_basis="valid_trading_day",
    notes=_TRADITIONAL_NOTES
    + (
        "SMA50/200 按已确认 #4「周/日视图引用日线 SMA50/200」补入；"
        "算法合同 §3 该行未逐项列出，主控如裁定不适用可降级为证据项",
    ),
)

BUILTIN_PROFILES: tuple[ViewProfile, ...] = (
    CRYPTO_WEEKLY_V1,
    CRYPTO_DAILY_V1,
    CRYPTO_H4_V1,
    TRADITIONAL_WEEKLY_V1,
    TRADITIONAL_DAILY_V1,
)

PROFILE_IDS: tuple[str, ...] = tuple(p.profile_id for p in BUILTIN_PROFILES)

#: 全局默认注册表：五个视图的 v1 冻结版本；调参请注册新版本，勿改此处内容。
PROFILE_REGISTRY = ProfileRegistry()
for _profile in BUILTIN_PROFILES:
    PROFILE_REGISTRY.register(_profile)


def get_profile(profile_id: str, *, version: str | None = None) -> ViewProfile:
    """按视图取 Profile；默认取最新注册版本，可指定历史版本号回放。"""
    if version is not None:
        profile = PROFILE_REGISTRY.get(version)
        if profile.profile_id != profile_id:
            raise ProfileVersionConflict(
                f"profile_version {version!r} belongs to {profile.profile_id!r}, not {profile_id!r}"
            )
        return profile
    return PROFILE_REGISTRY.latest(profile_id)


# ---------------------------------------------------------------------------
# Instrument / Series 身份注册（条目类型 = contract-v1）
# ---------------------------------------------------------------------------

ROLE_ANALYSIS = "analysis"
ROLE_EXECUTION = "execution"
ROLE_ANALYSIS_AND_EXECUTION = "analysis_and_execution"
INSTRUMENT_ROLES = (ROLE_ANALYSIS, ROLE_EXECUTION, ROLE_ANALYSIS_AND_EXECUTION)

_INSTRUMENT_TEXT_FIELDS = (
    "instrument_id",
    "asset",
    "venue",
    "product",
    "quote_currency",
    "settle_currency",
    "calendar_id",
)
_INSTRUMENT_DECIMAL_FIELDS = ("multiplier", "tick_size", "lot_size")
_SERIES_TEXT_FIELDS = (
    "series_id",
    "instrument_id",
    "bar_interval",
    "price_basis",
    "volume_unit",
    "provider",
)
_IDENTITY_COMPARE_FIELDS = (
    "market",
    "asset",
    "venue",
    "product",
    "quote_currency",
    "settle_currency",
    "role",
)


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _parse_decimal_strict(name: str, value: Any) -> Decimal:
    """精确 Decimal 解析：float 一律拒绝（金额/价格禁 float）。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise IdentityValidationError(
            f"{name} must be an exact Decimal/int/str, float is forbidden",
            missing_fields=(name,),
        )
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation:
            raise IdentityValidationError(
                f"{name} is not a valid decimal: {value!r}", missing_fields=(name,)
            ) from None
    raise IdentityValidationError(
        f"{name} must be an exact Decimal/int/str, got {type(value).__name__}",
        missing_fields=(name,),
    )


def _parse_utc_datetime(name: str, value: Any) -> datetime:
    """UTC aware 时间解析；naive datetime 明确拒绝（时间统一 UTC）。"""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            raise IdentityValidationError(
                f"{name} is not a valid ISO datetime: {value!r}", missing_fields=(name,)
            ) from None
    else:
        raise IdentityValidationError(
            f"{name} must be a datetime or ISO string, got {type(value).__name__}",
            missing_fields=(name,),
        )
    if parsed.tzinfo is None:
        raise IdentityValidationError(
            f"{name} must be a UTC-aware datetime (naive time is rejected)"
        )
    return parsed.astimezone(timezone.utc)


def validate_instrument_payload(payload: Mapping[str, Any]) -> Instrument:
    """G-D01 校验：缺 venue/product/单位/日历等身份字段时明确拒绝。

    正例：完整记录构造 contract-v1 Instrument（金额 Decimal、时间 UTC aware）。
    反例：缺任一身份字段、字段空白、float 价格、naive 时间、非法 market，
    均抛 IdentityValidationError，missing_fields 列出缺失字段名。
    """
    missing: list[str] = []
    for name in _INSTRUMENT_TEXT_FIELDS:
        if name not in payload or _is_blank(payload.get(name)):
            missing.append(name)
    for name in _INSTRUMENT_DECIMAL_FIELDS:
        if name not in payload or payload.get(name) is None:
            missing.append(name)
    if "valid_from" not in payload or payload.get("valid_from") is None:
        missing.append("valid_from")
    if missing:
        raise IdentityValidationError(
            "instrument identity incomplete, missing/blank fields: " + ", ".join(missing),
            missing_fields=missing,
        )

    market_raw = payload.get("market")
    try:
        market = Market(market_raw)
    except ValueError:
        raise IdentityValidationError(
            f"market must be one of {[m.value for m in Market]}, got {market_raw!r}"
        ) from None

    decimals = {
        name: _parse_decimal_strict(name, payload.get(name)) for name in _INSTRUMENT_DECIMAL_FIELDS
    }
    if decimals["multiplier"] < 0:
        raise IdentityValidationError("multiplier must be >= 0")
    if decimals["tick_size"] <= 0:
        raise IdentityValidationError("tick_size must be > 0")
    if decimals["lot_size"] <= 0:
        raise IdentityValidationError("lot_size must be > 0")

    valid_from = _parse_utc_datetime("valid_from", payload.get("valid_from"))
    valid_to: datetime | None = None
    if payload.get("valid_to") is not None:
        valid_to = _parse_utc_datetime("valid_to", payload.get("valid_to"))

    shortable = payload.get("shortable", False)
    borrow_uncertain = payload.get("borrow_uncertain", False)
    if not isinstance(shortable, bool) or not isinstance(borrow_uncertain, bool):
        raise IdentityValidationError("shortable/borrow_uncertain must be bool")

    return Instrument(
        instrument_id=str(payload["instrument_id"]).strip(),
        market=market,
        asset=str(payload["asset"]).strip(),
        venue=str(payload["venue"]).strip(),
        product=str(payload["product"]).strip(),
        quote_currency=str(payload["quote_currency"]).strip(),
        settle_currency=str(payload["settle_currency"]).strip(),
        multiplier=decimals["multiplier"],
        tick_size=decimals["tick_size"],
        lot_size=decimals["lot_size"],
        calendar_id=str(payload["calendar_id"]).strip(),
        valid_from=valid_from,
        valid_to=valid_to,
        shortable=shortable,
        borrow_uncertain=borrow_uncertain,
    )


def validate_series_payload(payload: Mapping[str, Any]) -> Series:
    """Series 身份校验：缺周期/价格口径/成交量单位/来源时明确拒绝。

    单位反例（G-D01「币/张/USD单位反例」）：volume_unit 必须是
    contracts/coins/shares/currency 之一——"USD" 是货币不是成交量单位。
    """
    missing: list[str] = []
    for name in _SERIES_TEXT_FIELDS:
        if name not in payload or _is_blank(payload.get(name)):
            missing.append(name)
    if missing:
        raise IdentityValidationError(
            "series identity incomplete, missing/blank fields: " + ", ".join(missing),
            missing_fields=missing,
        )
    volume_unit = str(payload["volume_unit"]).strip()
    if volume_unit not in VOLUME_UNITS:
        raise IdentityValidationError(
            f"volume_unit must be one of {list(VOLUME_UNITS)} "
            f"(coins/contracts/shares vs currency are different dimensions), "
            f"got {volume_unit!r}"
        )
    session = payload.get("session", "regular")
    if _is_blank(session):
        raise IdentityValidationError("session must not be blank", missing_fields=("session",))
    return Series(
        series_id=str(payload["series_id"]).strip(),
        instrument_id=str(payload["instrument_id"]).strip(),
        bar_interval=str(payload["bar_interval"]).strip(),
        session=str(session).strip(),
        price_basis=str(payload["price_basis"]).strip(),
        volume_unit=volume_unit,
        provider=str(payload["provider"]).strip(),
    )


@dataclass(frozen=True, slots=True)
class InstrumentEntry:
    """身份注册条目：contract-v1 Instrument + 分析/执行角色与代理属性。

    分析标的与执行产品分开登记（算法合同 §2）：XAUT 是黄金的加密代币化代理，
    不是黄金现货，也不是黄金期货——三者是不同 instrument_id，代理属性写在
    is_proxy/proxy_for/identity_notes，禁止跨身份当同一标的使用。
    """

    instrument: Instrument
    role: str
    is_proxy: bool = False
    proxy_for: str | None = None
    identity_notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SeriesEntry:
    """Series 身份条目：contract-v1 Series + 附加登记备注。"""

    series: Series
    identity_notes: tuple[str, ...] = ()


class IdentityRegistry:
    """Instrument/Series 身份注册表（内存、只读语义，不落库）。

    拒绝规则（G-D01）：
    - 缺字段/空白字段/单位混乱 → IdentityValidationError（validate_* 函数）；
    - 同 id 不同身份事实 → IdentityConflictError（同名不同产品反例）；
    - Series 引用未登记 instrument → UnknownInstrumentError；
    - ensure_identity/ensure_role 与登记身份不符 → IdentityMismatchError
      （XAUT 代理 ≠ 黄金现货，分析标的 ≠ 执行产品）。
    """

    def __init__(self) -> None:
        self._instruments: dict[str, InstrumentEntry] = {}
        self._series: dict[str, SeriesEntry] = {}

    def register_instrument(
        self,
        instrument: Instrument | Mapping[str, Any],
        *,
        role: str,
        is_proxy: bool = False,
        proxy_for: str | None = None,
        identity_notes: Sequence[str] = (),
    ) -> InstrumentEntry:
        if role not in INSTRUMENT_ROLES:
            raise IdentityValidationError(
                f"role must be one of {list(INSTRUMENT_ROLES)}, got {role!r}"
            )
        if isinstance(instrument, Instrument):
            model = instrument
        elif isinstance(instrument, Mapping):
            model = validate_instrument_payload(instrument)
        else:
            raise IdentityValidationError(
                f"instrument must be contract-v1 Instrument or mapping, "
                f"got {type(instrument).__name__}"
            )
        if is_proxy and _is_blank(proxy_for):
            raise IdentityValidationError(
                "proxy instruments must declare proxy_for (what they are a proxy of)"
            )
        entry = InstrumentEntry(
            instrument=model,
            role=role,
            is_proxy=is_proxy,
            proxy_for=proxy_for,
            identity_notes=tuple(identity_notes),
        )
        existing = self._instruments.get(model.instrument_id)
        if existing is not None:
            if existing == entry:
                return existing
            raise IdentityConflictError(
                f"instrument_id {model.instrument_id!r} already registered with "
                "different identity facts (same id, different product/venue/units "
                "is refused; register a different instrument_id)"
            )
        self._instruments[model.instrument_id] = entry
        return entry

    def register_series(
        self, series: Series | Mapping[str, Any], *, identity_notes: Sequence[str] = ()
    ) -> SeriesEntry:
        if isinstance(series, Series):
            model = series
        elif isinstance(series, Mapping):
            model = validate_series_payload(series)
        else:
            raise IdentityValidationError(
                f"series must be contract-v1 Series or mapping, got {type(series).__name__}"
            )
        if model.instrument_id not in self._instruments:
            raise UnknownInstrumentError(
                f"series {model.series_id!r} references unregistered "
                f"instrument_id {model.instrument_id!r} (cross-identity binding refused)"
            )
        entry = SeriesEntry(series=model, identity_notes=tuple(identity_notes))
        existing = self._series.get(model.series_id)
        if existing is not None:
            if existing == entry:
                return existing
            raise IdentityConflictError(
                f"series_id {model.series_id!r} already registered with different identity facts"
            )
        self._series[model.series_id] = entry
        return entry

    def require_instrument(self, instrument_id: str) -> InstrumentEntry:
        entry = self._instruments.get(instrument_id)
        if entry is None:
            raise UnknownInstrumentError(f"unknown instrument_id {instrument_id!r}")
        return entry

    def require_series(self, series_id: str) -> SeriesEntry:
        entry = self._series.get(series_id)
        if entry is None:
            raise IdentityMismatchError(f"unknown series_id {series_id!r}")
        return entry

    def ensure_identity(self, instrument_id: str, **expected: Any) -> InstrumentEntry:
        """校验登记身份与期望一致，不一致（跨身份混用）明确拒绝。

        expected 可含 market/asset/venue/product/quote_currency/settle_currency/role，
        值与登记值逐一比对；任一不符抛 IdentityMismatchError 并列出差异。
        """
        entry = self.require_instrument(instrument_id)
        mismatches: list[str] = []
        for name, value in expected.items():
            if name not in _IDENTITY_COMPARE_FIELDS:
                raise IdentityMismatchError(
                    f"unsupported identity field {name!r}; "
                    f"expected one of {list(_IDENTITY_COMPARE_FIELDS)}"
                )
            actual = getattr(entry.instrument, name) if name != "role" else entry.role
            actual_cmp = actual.value if isinstance(actual, Market) else actual
            if actual_cmp != value:
                mismatches.append(f"{name}: expected {value!r}, registered {actual_cmp!r}")
        if mismatches:
            raise IdentityMismatchError(
                f"instrument {instrument_id!r} identity mismatch — " + "; ".join(mismatches)
            )
        return entry

    def ensure_role(self, instrument_id: str, required_role: str) -> InstrumentEntry:
        """执行/分析角色校验：分析标的不得当执行产品登记使用，反之亦然。"""
        entry = self.require_instrument(instrument_id)
        if required_role not in INSTRUMENT_ROLES:
            raise IdentityMismatchError(
                f"required_role must be one of {list(INSTRUMENT_ROLES)}, got {required_role!r}"
            )
        if required_role == ROLE_ANALYSIS_AND_EXECUTION:
            satisfied = entry.role == ROLE_ANALYSIS_AND_EXECUTION
        else:
            satisfied = entry.role in (required_role, ROLE_ANALYSIS_AND_EXECUTION)
        if not satisfied:
            raise IdentityMismatchError(
                f"instrument {instrument_id!r} registered as role {entry.role!r}, "
                f"cannot be used as {required_role!r}"
            )
        return entry

    def instruments(self) -> tuple[InstrumentEntry, ...]:
        return tuple(self._instruments.values())

    def series_entries(self) -> tuple[SeriesEntry, ...]:
        return tuple(self._series.values())


# ---------------------------------------------------------------------------
# 既有 instrument 目录只读适配（app/db/models/instrument.py）
# ---------------------------------------------------------------------------

# 目录 metadata_json 中可补全的身份键（老记录缺 calendar_id/valid_from 等时，
# 由目录维护方在 metadata 登记，或调用方以 overrides 显式声明——两者都不
# 是本模块凭空造值）。
_CATALOG_META_KEYS = (
    "market",
    "asset",
    "product",
    "calendar_id",
    "valid_from",
    "valid_to",
    "shortable",
    "borrow_uncertain",
)

# asset_class → market 的保守映射：只映射无歧义标记；"SPOT"/"FUTURES" 可能是
# 商品或加密，缺 metadata 声明时如实报 missing，不猜（缺数据不造值）。
_CATALOG_ASSET_CLASS_MARKET = {
    "crypto": Market.CRYPTO,
    "token": Market.CRYPTO,
    "coin": Market.CRYPTO,
    "perp": Market.CRYPTO,
    "swap": Market.CRYPTO,
    "crypto_spot": Market.CRYPTO,
    "equity": Market.EQUITY,
    "stock": Market.EQUITY,
    "etf": Market.EQUITY,
    "fund": Market.EQUITY,
    "commodity": Market.COMMODITY,
    "metal": Market.COMMODITY,
}

# asset_class → product 的保守映射（与 market.py _infer_product_type 同口径的
# spot 家族；其余需要目录 metadata 显式声明产品类型）。
_CATALOG_ASSET_CLASS_PRODUCT = {
    "spot": "spot",
    "crypto_spot": "spot",
    "token": "spot",
    "cash": "spot",
    "perp": "perp",
    "swap": "swap",
    "futures": "futures",
}


@dataclass(frozen=True, slots=True)
class CatalogMapping:
    """只读目录映射结果：能构造则给 Instrument，否则如实列缺失字段。"""

    instrument: Instrument | None
    missing_fields: tuple[str, ...]
    notes: tuple[str, ...]
    source: str = "app.db.models.instrument:instruments"


def map_catalog_instrument(
    row: Any, *, overrides: Mapping[str, Any] | None = None
) -> CatalogMapping:
    """把既有 instruments 目录记录映射为 contract-v1 Instrument（只读）。

    - 不写库、不建表、不改 models；只读取行属性与 metadata_json。
    - metadata 解析优先级：调用方 overrides > metadata_json["trading_workspace"]
      > metadata_json 顶层同名键。
    - 映射不到的必需身份字段（典型：calendar_id、valid_from、market/product
      歧义）如实列入 missing_fields，instrument=None，绝不造默认值。
    - 目录 created_at 是记录写入时间，不是身份 valid_from，不采用。
    """
    from app.db.models.instrument import Instrument as CatalogInstrument  # function 级 import

    if not isinstance(row, CatalogInstrument):
        raise TypeError(
            f"row must be app.db.models.instrument.Instrument, got {type(row).__name__}"
        )

    meta: dict[str, Any] = {}
    raw_meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    for key in _CATALOG_META_KEYS:
        if key in raw_meta:
            meta[key] = raw_meta[key]
    nested = raw_meta.get("trading_workspace")
    if isinstance(nested, dict):
        meta.update({k: v for k, v in nested.items() if k in _CATALOG_META_KEYS})
    if overrides:
        meta.update({k: v for k, v in overrides.items() if k in _CATALOG_META_KEYS})

    # Legacy local Gate catalogs used placeholder sizes and no identity dates.
    # Project the verified contract into the workspace only, without changing
    # stored rows, historical trades, or explicit overrides.
    from app.services.trading_workspace.gate_perpetuals import legacy_gate_seed

    gate = legacy_gate_seed(row) if not overrides else None
    if gate:
        meta.update(gate.workspace_metadata())

    # Older local OKX seeds declared the calendar but omitted the listing
    # instant. Resolve only that exact seed, without rewriting a catalog row
    # or overriding an explicit (including invalid) field.
    if (
        "valid_from" not in meta
        and raw_meta.get("seeded") is True
        and meta.get("market") == "traditional"
        and meta.get("calendar_id") == "crypto-24x7"
    ):
        from app.services.trading_workspace.traditional_spot import verified_spot_listing

        listing = verified_spot_listing(row)
        if listing is not None:
            meta["valid_from"] = listing.listed_at

    missing: list[str] = []
    notes: list[str] = []

    values: dict[str, Any] = {}
    for target, source_name in (
        ("instrument_id", "instrument_id"),
        ("venue", "venue"),
        ("asset", "base_ccy"),
        ("quote_currency", "quote_ccy"),
        ("settle_currency", "settle_ccy"),
    ):
        raw = getattr(row, source_name, None)
        if _is_blank(raw):
            missing.append(target)
        else:
            values[target] = str(raw).strip()

    if not _is_blank(getattr(row, "symbol", None)):
        notes.append(f"catalog symbol: {row.symbol}")

    sizes = gate or row
    for target, source_name in (
        ("multiplier", "contract_multiplier"),
        ("tick_size", "tick_size"),
        ("lot_size", "lot_size"),
    ):
        raw = getattr(sizes, source_name, None)
        if raw is None:
            missing.append(target)
            continue
        try:
            parsed = _parse_decimal_strict(target, raw)
        except IdentityValidationError:
            missing.append(target)
            continue
        if target in ("tick_size", "lot_size") and parsed <= 0:
            missing.append(target)
            continue
        if target == "multiplier" and parsed < 0:
            missing.append(target)
            continue
        values[target] = parsed

    market_value: Market | None = None
    meta_market = meta.get("market")
    if not _is_blank(meta_market):
        try:
            market_value = Market(str(meta_market).strip())
        except ValueError:
            missing.append("market")
    else:
        asset_class = str(getattr(row, "asset_class", "") or "").strip().lower()
        mapped = _CATALOG_ASSET_CLASS_MARKET.get(asset_class)
        if mapped is None:
            missing.append("market")
            notes.append(
                f"asset_class {asset_class!r} is ambiguous for market; "
                "declare metadata market explicitly"
            )
        else:
            market_value = mapped

    product_value: str | None = None
    if not _is_blank(meta.get("product")):
        product_value = str(meta["product"]).strip()
    else:
        asset_class = str(getattr(row, "asset_class", "") or "").strip().lower()
        mapped = _CATALOG_ASSET_CLASS_PRODUCT.get(asset_class)
        if mapped is None:
            missing.append("product")
        else:
            product_value = mapped

    if _is_blank(meta.get("calendar_id")):
        missing.append("calendar_id")
    else:
        values["calendar_id"] = str(meta["calendar_id"]).strip()

    valid_from: datetime | None = None
    if meta.get("valid_from") is not None:
        try:
            valid_from = _parse_utc_datetime("valid_from", meta["valid_from"])
        except IdentityValidationError:
            missing.append("valid_from")
    else:
        missing.append("valid_from")
        notes.append(
            "valid_from not registered in catalog; created_at is not identity "
            "valid_from and is not used (no fabricated value)"
        )

    valid_to: datetime | None = None
    if meta.get("valid_to") is not None:
        try:
            valid_to = _parse_utc_datetime("valid_to", meta["valid_to"])
        except IdentityValidationError:
            missing.append("valid_to")

    shortable = bool(meta.get("shortable", False))
    borrow_uncertain = bool(meta.get("borrow_uncertain", False))
    if "shortable" not in meta and "borrow_uncertain" not in meta:
        notes.append(
            "shortable/borrow_uncertain not registered in catalog; default False "
            "(conservative: no unverified short capability)"
        )

    if missing:
        return CatalogMapping(
            instrument=None,
            missing_fields=tuple(dict.fromkeys(missing)),
            notes=tuple(notes),
        )

    instrument = Instrument(
        instrument_id=values["instrument_id"],
        market=market_value,
        asset=values["asset"],
        venue=values["venue"],
        product=product_value,
        quote_currency=values["quote_currency"],
        settle_currency=values["settle_currency"],
        multiplier=values["multiplier"],
        tick_size=values["tick_size"],
        lot_size=values["lot_size"],
        calendar_id=values["calendar_id"],
        valid_from=valid_from,
        valid_to=valid_to,
        shortable=shortable,
        borrow_uncertain=borrow_uncertain,
    )
    return CatalogMapping(instrument=instrument, missing_fields=(), notes=tuple(notes))
