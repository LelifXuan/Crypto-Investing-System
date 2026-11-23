"""交易工作区历史装配（P01.3 来源能力 + P05.2 结构输入接线，2026-11-17）。

P11 预检阻断项 #1 的接线层：``/api/v1/trading-workspace/opportunities`` 之前把结构
输入写死成 ``return "mixed", []``，真实请求必然 0 条机会。预检只读探针证明同一批
已闭合 K 线补上已确认结构位后立刻产出机会——**缺的是接线，不是算法**。本模块就是
那条接线，且严格保持"内存装配 + 纯计算"：

- 不读库、不写库、不抓源、不落盘、不建 refresh job（持久化属 ``publication.py``）；
- 不重算摆动：``ResearchSwingFrame`` 必须由 ``app.services.research_swing`` 给出；
- 不另写结构判定：结构位一律经 ``structure_bridge`` 从帧的**已确认锚点**翻译；
- 不造机会：结构未确认 / 数据不足时 ``setups`` 如实返回 ``state=None``。

一、装配口径（为什么这四件事必须显式）
------------------------------------
``ResearchHistory`` 是研究链路唯一的"已闭合同源输入"契约，它不是随手拼一个
dict 就能满足的：

1. **series 身份**：``ResearchSeries`` 把 provider 固定为 ``okx``、资产限制在
   BTC/ETH/HYPE/OKB、product 只有 SPOT/SWAP、timeframe 只有 4h/1d。因此本模块
   **不把任意来源的数据贴上 okx 标签**：归档来源先经 ``ARCHIVE_SOURCE_CONTRACTS``
   登记（provider token + 成交量口径 + 文档 URL），未登记来源直接拒绝，宁可
   ``structure_source="unconfirmed"`` 也不冒充研究序列（G-D01 跨身份混用 0 次）。
2. **duration_ms 必须由 bar_interval 显式推导**：``BAR_INTERVAL_DURATION_MS`` 是
   唯一出处（4h=14_400_000、1d=86_400_000、1w=604_800_000）。不从时间戳差值反推、
   不从"看起来像"猜、不接受调用方自报的 duration；推导结果还要与
   ``ResearchSeries.duration_ms`` 交叉核对，两者不一致即 ``series_duration_mismatch``。
3. **received_at 必须是同源归档的真实接收时刻**：本模块只接受调用方给出的
   ``received_at`` **加**其来源标记（``received_at_source``）；缺失即为
   ``history_received_at_unverifiable``，**绝不用 ``datetime.now()`` 兜底**。理由：
   ``ResearchSwingFrame`` 的 ``source_available_at`` 参与事件时钟校验，一旦用"现在"
   填充，历史 ``as_of`` 回放就会看到当时不可能已知的确认（G-D03 可知时钟失效）。
   归档适配器从 ``market_candles.created_at``（server_default=CURRENT_TIMESTAMP 的
   写库时刻）取最大值，并要求 **每根被采用的 K 线都满足 created_at >= 其收盘时刻**；
   不满足的行会被剔除并计数，全部不满足则整体拒绝。这样"archive 能证明我们在收盘
   之后就持有这根已闭合 K 线"是可核验的，而不是声明出来的。
4. **单位与来源**：成交量口径由来源契约声明（``volume_basis``：base / contracts），
   本模块只做**显式映射**，不做"看起来像"的换算。``market_candles`` 只有一个成交量
   列，OKX 历史 K 线的 ``quote_volume``（raw[7]）**没有被这层归档持久化**——此时
   ``quote_volume`` 写入 0 占位并**同时**在 ``gaps`` 标注 ``quote_volume_not_archived``、
   在结果里记录 ``quote_volume_basis="not_archived"``；本链路不消费成交量字段，依赖
   该字段的 RVOL/AVWAP 仍受 G-M1（乘数未登记）约束、必须保持不可用。

二、reason code 两族（调用方必须分开处理）
---------------------------------------
- ``INTEGRITY_REASON_CODES``：**调用方可控的契约违反**（缺字段、混源、缺根、收盘
  时刻未归档、A/D 时钟不可核验……）。端点按 409 明确拒绝——继续算就是伪造。
- ``CAPABILITY_REASON_CODES``：**当前能力边界**（归档来源未登记、资产/产品/报价/
  周期超出 ``ResearchSeries`` 合同）。这类不是调用方错误：端点如实降级为
  ``structure_source="unconfirmed"`` + 缺口码，页面继续显示真实行情，只是不产机会。

三、端到端守卫（为什么"接线"必须被测试钉住）
---------------------------------------
``build_workspace_from_history`` 是整条链路的唯一入口：

    已闭合同源 K 线 → ResearchHistory → build_swing_frame → structure_bridge
    → evaluate_workspace → Opportunity

测试同时钉住两个方向：300 根构造 K 线 + 已确认摆动结构**必须产出 >= 1 条机会**
（证明链路真的接通）；10 根**必须 0 条且 gaps 非空**（证明不是无条件出机会）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any

from pydantic import ValidationError

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.trading_workspace import Instrument
from app.services.research_swing import build_swing_frame
from app.services.trading_workspace.profiles import ViewProfile
from app.services.trading_workspace.service import (
    ServiceInputError,
    WorkspaceResult,
    evaluate_workspace,
)
from app.services.trading_workspace.setups import Bar, StructureTrend
from app.services.trading_workspace.structure_bridge import (
    StructureBridgeError,
    StructureBridgeResult,
    build_structure_bridge,
)

__all__ = [
    "ARCHIVE_SOURCE_CONTRACTS",
    "BAR_INTERVAL_ANCHOR_PHASES_MS",
    "BAR_INTERVAL_DURATION_MS",
    "CAPABILITY_REASON_CODES",
    "HISTORY_ASSEMBLY_VERSION",
    "HISTORY_FORMULA_VERSIONS",
    "INTEGRITY_REASON_CODES",
    "RECEIVED_AT_SOURCE_ARCHIVE",
    "REASON_CODES",
    "ArchiveAssembly",
    "ArchiveSourceContract",
    "HistoryAssemblyError",
    "HistoryCandle",
    "HistorySeriesIdentity",
    "SeriesResolution",
    "WorkspaceHistoryOutcome",
    "assemble_archive_history",
    "assemble_research_history",
    "build_workspace_from_history",
    "closed_rows_for_workspace",
    "duration_ms_for_bar_interval",
    "history_capability",
    "resolve_research_series",
]

#: 装配口径版本：改变"哪些归档事实进入 ResearchHistory / 单位如何映射"必须发新版本号。
HISTORY_ASSEMBLY_VERSION = "trading-workspace-history-assembly-v1"

#: provider → ResearchHistory.formula_version（C71/D1：Gate 不得沿用 okx 版本）。
HISTORY_FORMULA_VERSIONS: Mapping[str, str] = MappingProxyType(
    {
        "okx": "okx-history-v1",
        "gateio": "gateio-history-v1",
    }
)

#: K 线周期 → 时长（毫秒）的**唯一**出处。新增周期必须显式登记，禁止按时间戳差值反推。
BAR_INTERVAL_DURATION_MS: Mapping[str, int] = MappingProxyType(
    {
        "4h": 14_400_000,
        "1d": 86_400_000,
        "1w": 604_800_000,
    }
)

#: 每个周期允许的「开盘相位」（``ts_open_ms % duration``）。
#:
#: 不能用 ``ts_open_ms % duration == 0`` 判断对齐：Unix epoch 是**周四**，
#: 因此任何以周一或周日夜为界的周线都必然落在非零相位，校验会把真实归档
#: 全部判成 ``candle_interval_misaligned``（2026-11-18 生产周线任务失败的
#: 根因）。相位必须按各周期的真实开市约定显式登记：
#:
#: - 4h / 1d：UTC 整点／零时开盘 ⇒ 相位 0。
#: - 1w：已登记来源存在两种真实约定，均为合法相位：
#:   * Gate 期货周线周一 00:00 UTC 开盘 ⇒ 345_600_000（= 4 天）。
#:   * OKX 周线按东八区周一切分，即周日 16:00 UTC 开盘 ⇒ 316_800_000。
#:
#: 相位之外的周线（例如周三开盘）仍被拒绝，因为那与已登记来源的开市约定
#: 不符，无法证明是同一根周 K。
BAR_INTERVAL_ANCHOR_PHASES_MS: Mapping[str, tuple[int, ...]] = MappingProxyType(
    {
        "4h": (0,),
        "1d": (0,),
        # 345_600_000 = 4 天（epoch 为周四 ⇒ 周一 00:00 UTC 相位）；
        # 316_800_000 = 3 天 16 小时（周日 16:00 UTC，即 OKX 的东八区周一切分）。
        "1w": (345_600_000, 316_800_000),
    }
)


def interval_phase_is_valid(ts_open_ms: int, bar_interval: str) -> bool:
    """``ts_open_ms`` 是否落在该周期的已登记开盘相位上（唯一出处）。

    未登记相位的周期直接拒绝（``False``），由调用方按 ``candle_interval_misaligned``
    报错——新增周期必须先登记相位，不能默认放行。
    """
    duration = duration_ms_for_bar_interval(bar_interval)
    phases = BAR_INTERVAL_ANCHOR_PHASES_MS.get(bar_interval)
    if not phases:
        return False
    return ts_open_ms % duration in phases


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

#: ``ResearchSeries`` 合同当前允许的取值（schema 只读，本模块只做前置拒绝）。
# 2026-11-17 C71/D1 受约束方案A：放开 gateio，但装配必须显式传真实来源
# （resolve_research_series 以 contract.provider 构造 series，不借 OKX 默认值）。
# OKX 与 Gate 同资产禁共享缓存/发布/机会/原文身份（由调用方按 series.key 隔离，
# key 首段即 provider）。Gate 历史装配版本见 HISTORY_ASSEMBLY_VERSIONS。
RESEARCH_SERIES_PROVIDERS: tuple[str, ...] = ("okx", "gateio")
# C71/P08 传统首批：XQQQ/XAUT（OKX 现货 SPOT）。合约/永续仍仅四币（G-D01）。
RESEARCH_SERIES_ASSETS: tuple[str, ...] = ("BTC", "ETH", "HYPE", "OKB", "XQQQ", "XAUT")
RESEARCH_SERIES_QUOTES: tuple[str, ...] = ("USDT",)
RESEARCH_SERIES_TIMEFRAMES: tuple[str, ...] = ("4h", "1d")

#: 目录 product 词 → ``ResearchSeries.product`` 的**显式**映射（其余一律拒绝）。
_PRODUCT_TO_SERIES: Mapping[str, str] = MappingProxyType(
    {
        "spot": "SPOT",
        "cash": "SPOT",
        "swap": "SWAP",
        "perp": "SWAP",
        "perpetual": "SWAP",
        "linear_perp": "SWAP",
    }
)

#: ``ResearchCandle.volume`` 的单位语义（schema 注释）：SPOT=基础币、SWAP=合约张数。
_SERIES_VOLUME_BASIS: Mapping[str, str] = MappingProxyType({"SPOT": "base", "SWAP": "contracts"})

#: 归档适配器写入的 received_at 来源标记（可审计：不是"现在"）。
RECEIVED_AT_SOURCE_ARCHIVE = "archive.market_candles.created_at"

#: 结构链路"数据不足"的缺口码（进 gaps，不是拒绝理由）。
GAP_SWING_ATR_WARMING = "swing_atr_warming"
GAP_STRUCTURE_INSUFFICIENT_EXTREMES = "structure_insufficient_confirmed_extremes"
GAP_STRUCTURE_FUTURE_BARS = "structure_future_bars_ignored"
GAP_QUOTE_VOLUME_NOT_ARCHIVED = "quote_volume_not_archived"
GAP_ARCHIVE_WINDOW_TRIMMED = "archive_window_trimmed"

# ---------------------------------------------------------------------------
# reason code 登记表
# ---------------------------------------------------------------------------

#: **契约违反**：调用方可以修复（补字段、换同源序列、提供可核验时钟）。端点 → 409。
INTEGRITY_REASON_CODES: tuple[str, ...] = (
    "bar_interval_missing",
    "bar_interval_unsupported",
    "series_identity_incomplete",
    "series_duration_mismatch",
    "history_source_missing",
    "history_source_url_missing",
    "history_source_url_invalid",
    "history_source_provider_mismatch",
    "archive_source_not_uniform",
    "archive_volume_basis_mismatch",
    "history_candles_empty",
    "candle_timestamp_invalid",
    "candle_interval_misaligned",
    "candle_not_closed",
    "candle_value_not_decimal",
    "candle_ohlc_invalid",
    "candle_duplicate_ts",
    "candle_gap",
    "candle_quote_volume_unverifiable",
    "history_received_at_unverifiable",
    "history_received_at_not_utc",
    "history_received_at_before_last_close",
    "history_received_at_in_future",
    "history_contract_invalid",
    "history_clock_not_utc",
    "history_as_of_not_utc",
    "history_not_known_at_as_of",
    "history_reconstruction_clock_invalid",
    "swing_frame_rejected",
    "structure_bridge_rejected",
    "workspace_evaluation_rejected",
    "structure_bridge_not_applied",
)

#: **能力边界**：当前来源/身份登记不足，不是调用方错误。端点 → 降级 + 缺口码。
CAPABILITY_REASON_CODES: tuple[str, ...] = (
    "archive_source_not_registered",
    "series_provider_not_supported",
    "series_asset_not_supported",
    "series_product_not_supported",
    "series_quote_not_supported",
    "series_timeframe_not_supported",
    "series_bar_calendar_not_supported",
)

#: 全部稳定 reason code（供发布/审计侧枚举与测试比对，不重复列出）。
REASON_CODES: tuple[str, ...] = INTEGRITY_REASON_CODES + CAPABILITY_REASON_CODES


class HistoryAssemblyError(ValueError):
    """装配/链路**契约**违反（可审计的 ``code`` + 人类可读 ``detail``）。

    ``code`` 是稳定字符串，落在 ``REASON_CODES`` 里；调用方必须先按
    ``CAPABILITY_REASON_CODES`` / ``INTEGRITY_REASON_CODES`` 分流再决定 HTTP 语义。
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 归档来源登记（P01.3 的最小只读切片）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ArchiveSourceContract:
    """一个**已核验**的归档来源的能力声明（单位/供应商/文档 URL）。

    只登记语义已经明确写在适配器里的来源；没登记的来源一律拒绝，不按"看起来像"
    推断。``volume_basis_by_product`` 说明 ``market_candles.volume`` 这一列在
    该来源、该产品下是什么口径（base=基础币、contracts=合约张数、quote=计价币额）。
    """

    source_key: str
    provider: str
    source_url: str
    volume_basis_by_product: Mapping[str, str]
    #: 该来源的归档是否持久化了 ``quote_volume``（market_candles 只有一个成交量列）。
    quote_volume_archived: bool
    notes: str = ""

    def volume_basis(self, series_product: str) -> str:
        return self.volume_basis_by_product.get(series_product, "")


#: 已登记来源。key 必须与 ``market_candles.source`` 逐字相等（不做前缀猜测）。
ARCHIVE_SOURCE_CONTRACTS: Mapping[str, ArchiveSourceContract] = MappingProxyType(
    {
        "okx:history-candles": ArchiveSourceContract(
            source_key="okx:history-candles",
            provider="okx",
            source_url="https://www.okx.com/api/v5/market/history-candles",
            volume_basis_by_product=MappingProxyType({"SPOT": "base", "SWAP": "contracts"}),
            quote_volume_archived=False,
            notes=(
                "OKX 原始 K 线同时返回基础/合约量与 quote_volume（raw[5]/raw[7]），但 "
                "market_candles 只持久化一列 volume；quote_volume 因此未归档。"
            ),
        ),
        # 2026-11-17（P0#1 报告阻塞项 #2）：生产库 96k 根 K 线全部来自
        # gateio:futures.candlesticks，但契约只登记了 OKX → 真实请求一律降级
        # unconfirmed，永远产不出机会。此处按**适配器实际解析**登记该来源。
        #
        # 口径依据（app/integrations/gateio.py::parse_futures_candle）：列表形态取
        # row[1] 作为 volume；Gate 期货 K 线该字段是**合约张数**（contracts），
        # 不是基础币数量。换算需要 quanto_multiplier，而乘数尚未在本层登记
        # （W0-A 缺口 M1/M2/M3），因此：volume_basis 如实声明 contracts，
        # 依赖成交量的 RVOL/AVWAP 仍必须保持不可用（不得把张数当币数）。
        "gateio:futures.candlesticks": ArchiveSourceContract(
            source_key="gateio:futures.candlesticks",
            provider="gateio",
            source_url="https://www.gate.io/docs/developers/futures/ws/en/",
            volume_basis_by_product=MappingProxyType({"SWAP": "contracts"}),
            quote_volume_archived=False,
            notes=(
                "Gate 期货 K 线 volume 为合约张数（contracts），换算基础币数量需 "
                "quanto_multiplier；该乘数未在本层登记，故 RVOL/AVWAP 等成交量派生指标"
                "必须继续不可用。quote_volume 未归档。"
            ),
        ),
    }
)


def archive_source_contract(source: str) -> ArchiveSourceContract:
    """按 ``market_candles.source`` 取来源契约；未登记 → 能力边界码。"""
    if not isinstance(source, str) or not source.strip():
        raise HistoryAssemblyError("history_source_missing", "candle source must not be blank")
    contract = ARCHIVE_SOURCE_CONTRACTS.get(source.strip())
    if contract is None:
        raise HistoryAssemblyError(
            "archive_source_not_registered",
            f"{source!r} is not a registered archive source "
            f"(registered: {tuple(ARCHIVE_SOURCE_CONTRACTS)}); its provider/units cannot be "
            "declared, so it cannot be represented as a research series",
        )
    return contract


# ---------------------------------------------------------------------------
# 身份与单位解析
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HistorySeriesIdentity:
    """调用方声明的序列身份（目录字段原样传入，不做大小写/别名猜测）。

    ``venue`` 是标的的**交易场所**，必须与该序列的归档来源同一家：把 OKX 的历史
    K 线贴到 GATEIO 的合约身份上（或反过来）就是跨身份混用（G-D01）。
    """

    instrument_id: str
    bar_interval: str
    asset: str
    product: str
    quote_currency: str
    venue: str = ""


@dataclass(frozen=True, slots=True)
class SeriesResolution:
    """身份 → 研究序列的解析结果（含单位口径与来源契约）。"""

    series: ResearchSeries
    duration_ms: int
    contract: ArchiveSourceContract
    volume_basis: str
    quote_volume_basis: str


def duration_ms_for_bar_interval(bar_interval: Any) -> int:
    """``bar_interval`` → 毫秒（**唯一**出处；不猜、不从数据反推）。"""
    if not isinstance(bar_interval, str) or not bar_interval.strip():
        raise HistoryAssemblyError("bar_interval_missing", "bar_interval must not be blank")
    interval = bar_interval.strip()
    duration = BAR_INTERVAL_DURATION_MS.get(interval)
    if duration is None:
        raise HistoryAssemblyError(
            "bar_interval_unsupported",
            f"{interval!r} is not a registered bar interval "
            f"(registered: {tuple(BAR_INTERVAL_DURATION_MS)})",
        )
    return duration


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def resolve_research_series(identity: HistorySeriesIdentity, *, source: str) -> SeriesResolution:
    """目录身份 + 归档来源 → ``ResearchSeries`` 与单位口径（缺任一项即拒绝）。

    检查顺序固定为"周期（可推导）→ 来源（已登记）→ 资产/产品/报价/时间框（合同
    允许）→ 单位（可显式映射）"，这样最先报出的原因总是最接近调用方错误的那个。
    """
    if not isinstance(identity, HistorySeriesIdentity):
        raise TypeError(f"identity must be HistorySeriesIdentity, got {type(identity).__name__}")
    duration_ms = duration_ms_for_bar_interval(identity.bar_interval)
    contract = archive_source_contract(source)

    missing = [
        name
        for name, value in (
            ("instrument_id", identity.instrument_id),
            ("asset", identity.asset),
            ("product", identity.product),
            ("quote_currency", identity.quote_currency),
        )
        if not _text(value)
    ]
    if missing:
        raise HistoryAssemblyError(
            "series_identity_incomplete",
            "missing/blank series identity fields: " + ", ".join(missing),
        )

    asset = _text(identity.asset).upper()
    if asset not in RESEARCH_SERIES_ASSETS:
        raise HistoryAssemblyError(
            "series_asset_not_supported",
            f"asset {asset!r} is outside the research series contract {RESEARCH_SERIES_ASSETS}",
        )

    product_token = _text(identity.product).lower()
    series_product = _PRODUCT_TO_SERIES.get(product_token)
    if series_product is None:
        raise HistoryAssemblyError(
            "series_product_not_supported",
            f"product {identity.product!r} has no declared mapping to the research series "
            f"contract (declared: {tuple(_PRODUCT_TO_SERIES)})",
        )

    quote = _text(identity.quote_currency).upper()
    if quote not in RESEARCH_SERIES_QUOTES:
        raise HistoryAssemblyError(
            "series_quote_not_supported",
            f"quote {quote!r} is outside the research series contract {RESEARCH_SERIES_QUOTES}",
        )

    timeframe = _text(identity.bar_interval)
    if timeframe not in RESEARCH_SERIES_TIMEFRAMES:
        # 1w 的 duration 已显式登记（604800000），但 ResearchSeries 没有周线时间框；
        # 周K聚合属 series_publication，不得在这里冒充研究序列。
        raise HistoryAssemblyError(
            "series_timeframe_not_supported",
            f"bar interval {timeframe!r} has no research series timeframe "
            f"(supported: {RESEARCH_SERIES_TIMEFRAMES}); weekly bars are aggregated by "
            "series_publication, not by the swing contract",
        )

    if contract.provider not in RESEARCH_SERIES_PROVIDERS:
        raise HistoryAssemblyError(
            "series_provider_not_supported",
            f"archive provider {contract.provider!r} is outside the research series contract "
            f"{RESEARCH_SERIES_PROVIDERS}",
        )

    venue = _text(identity.venue).lower()
    if venue and venue != contract.provider:
        # 跨身份混用反例：GATEIO 的合约身份 + OKX 的历史 K 线不是同一条序列。
        raise HistoryAssemblyError(
            "history_source_provider_mismatch",
            f"instrument venue {venue!r} differs from the archive provider "
            f"{contract.provider!r}; candles from another venue cannot be relabeled as this "
            "instrument's series",
        )

    series = ResearchSeries(
        provider=contract.provider,
        asset=asset,
        product=series_product,
        timeframe=timeframe,
    )
    if series.duration_ms != duration_ms:
        raise HistoryAssemblyError(
            "series_duration_mismatch",
            f"bar interval {timeframe!r} derives {duration_ms} ms but the research series "
            f"declares {series.duration_ms} ms",
        )

    declared_basis = contract.volume_basis(series_product)
    expected_basis = _SERIES_VOLUME_BASIS[series_product]
    if declared_basis != expected_basis:
        raise HistoryAssemblyError(
            "archive_volume_basis_mismatch",
            f"source {contract.source_key!r} archives {series_product} volume as "
            f"{declared_basis or 'undeclared'!r}, but the research candle semantic is "
            f"{expected_basis!r}; an implicit conversion would fabricate volume units",
        )

    return SeriesResolution(
        series=series,
        duration_ms=duration_ms,
        contract=contract,
        volume_basis=declared_basis,
        quote_volume_basis="archived" if contract.quote_volume_archived else "not_archived",
    )


# ---------------------------------------------------------------------------
# 已闭合 K 线（坐标显式）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HistoryCandle:
    """一根**已闭合**K 线（epoch ms 开盘时刻，OHLCV 全 Decimal）。

    ``quote_volume=None`` 表示归档没有该列——由装配层显式拒绝（``HistoryCandle``
    自身不补 0），避免"缺值"被悄悄写成"零成交"。
    """

    ts_open_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal | None = None
    closed: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.ts_open_ms, bool) or not isinstance(self.ts_open_ms, int):
            raise HistoryAssemblyError("candle_timestamp_invalid", "ts_open_ms must be int")
        if self.ts_open_ms < 0:
            raise HistoryAssemblyError("candle_timestamp_invalid", "ts_open_ms must be >= 0")
        for name in ("open", "high", "low", "close"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise HistoryAssemblyError(
                    "candle_value_not_decimal", f"{name} must be Decimal (float is forbidden)"
                )
            if not value.is_finite() or value <= 0:
                raise HistoryAssemblyError(
                    "candle_value_not_decimal", f"{name} must be finite and > 0, got {value!r}"
                )
        for name in ("volume", "quote_volume"):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise HistoryAssemblyError(
                    "candle_value_not_decimal", f"{name} must be Decimal (float is forbidden)"
                )
            if not value.is_finite() or value < 0:
                raise HistoryAssemblyError(
                    "candle_value_not_decimal", f"{name} must be finite and >= 0, got {value!r}"
                )
        if self.high < max(self.open, self.close, self.low):
            raise HistoryAssemblyError(
                "candle_ohlc_invalid", f"high {self.high} is below open/close/low"
            )
        if self.low > min(self.open, self.close, self.high):
            raise HistoryAssemblyError(
                "candle_ohlc_invalid", f"low {self.low} is above open/close/high"
            )
        if not isinstance(self.closed, bool):
            raise HistoryAssemblyError("candle_not_closed", "closed must be bool")


def _require_aware(name: str, value: Any, code: str) -> datetime:
    if not isinstance(value, datetime):
        raise HistoryAssemblyError(code, f"{name} must be datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise HistoryAssemblyError(code, f"{name} must be UTC-aware (naive time is rejected)")
    return value.astimezone(timezone.utc)


def _ms(value: datetime) -> int:
    elapsed = value - _EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


# ---------------------------------------------------------------------------
# 装配：契约层（调用方给全部事实）
# ---------------------------------------------------------------------------


def assemble_research_history(
    *,
    series: ResearchSeries | None,
    candles: Sequence[HistoryCandle],
    source: str | None,
    source_url: str | None,
    received_at: datetime | None,
    received_at_source: str | None,
    quote_volume_basis: str = "archived",
    exhausted: bool = False,
) -> ResearchHistory:
    """已闭合 K 线 → ``ResearchHistory``（缺身份/单位/来源/时钟一律明确拒绝）。

    ``received_at`` 必须由调用方给出**并**说明其来源（``received_at_source``）；两者
    缺一即 ``history_received_at_unverifiable``——本函数没有"现在"可用，也不会去取。

    ``quote_volume_basis`` 是**显式声明**而不是推断：

    - ``"archived"``（默认，最严）：每根 K 线都必须带归档的 ``quote_volume``，缺一即
      ``candle_quote_volume_unverifiable``；
    - ``"not_archived"``：调用方已按来源契约确认该归档**没有** quote_volume 列，此时
      允许 ``None`` 并按 ``0`` 占位。这只描述"该字段不可核验"，因此调用方必须把
      ``quote_volume_not_archived`` 计入 gaps，并且**不得**用该帧的任何成交量派生
      指标（RVOL/AVWAP 仍受 G-M1 约束）。
    """
    if quote_volume_basis not in {"archived", "not_archived"}:
        raise HistoryAssemblyError(
            "history_contract_invalid",
            f"quote_volume_basis must be 'archived' or 'not_archived', got {quote_volume_basis!r}",
        )
    if series is None or not isinstance(series, ResearchSeries):
        raise HistoryAssemblyError("series_identity_incomplete", "series must be ResearchSeries")
    instrument_token = _text(source)
    if not instrument_token:
        raise HistoryAssemblyError(
            "history_source_missing", "source must name the archive the candles came from"
        )
    if instrument_token.split(":", 1)[0].strip().lower() != series.provider:
        raise HistoryAssemblyError(
            "history_source_provider_mismatch",
            f"archive source {instrument_token!r} is not provided by {series.provider!r}; "
            "relabeling another venue's candles as this series is refused",
        )
    url = _text(source_url)
    if not url:
        raise HistoryAssemblyError("history_source_url_missing", "source_url must not be blank")
    if not url.lower().startswith(("https://", "http://")):
        raise HistoryAssemblyError(
            "history_source_url_invalid", f"source_url must be an absolute HTTP(S) URL, got {url!r}"
        )

    rows = tuple(candles)
    if not rows:
        raise HistoryAssemblyError(
            "history_candles_empty", "at least one closed candle is required"
        )
    if not _text(received_at_source):
        raise HistoryAssemblyError(
            "history_received_at_unverifiable",
            "received_at_source is required: a receive clock without provenance is "
            "indistinguishable from wall-clock time (G-D03)",
        )
    if received_at is None:
        raise HistoryAssemblyError(
            "history_received_at_unverifiable",
            "the archive recorded no receive time; refusing to substitute the current clock",
        )
    received = _require_aware("received_at", received_at, "history_received_at_not_utc")

    duration = duration_ms_for_bar_interval(series.timeframe)
    if duration != series.duration_ms:
        raise HistoryAssemblyError(
            "series_duration_mismatch",
            f"timeframe {series.timeframe!r} derives {duration} ms but series declares "
            f"{series.duration_ms} ms",
        )

    ordered = sorted(rows, key=lambda row: row.ts_open_ms)
    previous_open: int | None = None
    for position, row in enumerate(ordered):
        if not row.closed:
            raise HistoryAssemblyError(
                "candle_not_closed", f"candles[{position}] is not a closed bar"
            )
        if not interval_phase_is_valid(row.ts_open_ms, series.timeframe):
            raise HistoryAssemblyError(
                "candle_interval_misaligned",
                f"candles[{position}].ts_open_ms {row.ts_open_ms} is not on an registered "
                f"open phase for {series.timeframe!r} "
                f"(duration {duration} ms, epoch is Thursday)",
            )
        if previous_open is not None:
            if row.ts_open_ms == previous_open:
                raise HistoryAssemblyError(
                    "candle_duplicate_ts",
                    f"duplicate ts_open_ms {row.ts_open_ms} in the same archive source",
                )
            if row.ts_open_ms != previous_open + duration:
                raise HistoryAssemblyError(
                    "candle_gap",
                    f"candles[{position}] opens {row.ts_open_ms}, expected "
                    f"{previous_open + duration} (contiguous closed bars required by the "
                    "swing engine)",
                )
        if row.quote_volume is None and quote_volume_basis == "archived":
            raise HistoryAssemblyError(
                "candle_quote_volume_unverifiable",
                f"candles[{position}] has no archived quote_volume; filling 0 would assert "
                "zero quote turnover",
            )
        previous_open = row.ts_open_ms

    last_close_ms = ordered[-1].ts_open_ms + duration
    if _ms(received) < last_close_ms:
        raise HistoryAssemblyError(
            "history_received_at_before_last_close",
            f"received_at {received.isoformat()} precedes the last bar close "
            f"({_EPOCH + timedelta(milliseconds=last_close_ms)}).isoformat(); the archive "
            "does not prove the closed bar was known at that time",
        )

    built: list[ResearchCandle] = []
    for position, row in enumerate(ordered):
        try:
            built.append(
                ResearchCandle(
                    ts_open=row.ts_open_ms,
                    open=row.open,
                    high=row.high,
                    low=row.low,
                    close=row.close,
                    volume=row.volume,
                    quote_volume=(Decimal(0) if row.quote_volume is None else row.quote_volume),
                    closed=True,
                )
            )
        except ValidationError as exc:
            raise HistoryAssemblyError(
                "history_contract_invalid", f"candles[{position}]: {exc}"
            ) from exc

    try:
        return ResearchHistory(
            series=series,
            candles=tuple(built),
            received_at=received,
            source_url=url,
            exhausted=exhausted,
            # C71/D1：按 provider 显式选版本，Gate 不得沿用 okx-history-v1。
            formula_version=HISTORY_FORMULA_VERSIONS.get(series.provider, "okx-history-v1"),
        )
    except ValidationError as exc:
        raise HistoryAssemblyError("history_contract_invalid", str(exc)) from exc


# ---------------------------------------------------------------------------
# 装配：归档适配层（从 market_candles 行取数）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ArchiveAssembly:
    """归档装配结果 + 可审计元数据（用到几根、剔了几根、为什么）。"""

    history: ResearchHistory
    series: ResearchSeries
    source: str
    source_url: str
    duration_ms: int
    volume_basis: str
    quote_volume_basis: str
    received_at: datetime
    received_at_source: str
    rows_loaded: int
    rows_forming: int
    rows_unverifiable: int
    rows_before_window: int
    gaps: tuple[str, ...]

    @property
    def candles_used(self) -> int:
        return len(self.history.candles)


def _field(row: Any, name: str) -> Any:
    """同时接受 dict 与属性对象（仓储 ORM 行 / 测试 fixture）。"""
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _archive_utc(name: str, value: Any) -> datetime:
    """归档行时间归一化为 UTC。

    SQLite 的 ``DateTime(timezone=True)`` 不保存 tzinfo，读回来是 naive；写库路径
    （``server_default=func.now()`` / 应用层 UTC 时间戳）一律是 UTC，因此这里对
    **归档行**按 UTC 解释，而不是当成调用方声明的 naive 时间（那种情况仍然拒绝）。
    """
    if not isinstance(value, datetime):
        raise HistoryAssemblyError(
            "candle_timestamp_invalid", f"{name} must be datetime, got {type(value).__name__}"
        )
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _row_received_ms(row: Any) -> int | None:
    """归档行自己的写入时刻（``created_at``）→ epoch ms；缺失/非法返回 None。

    这是「这份 OHLC 字节版本首次入库」的证据，不是"现在"。展示路径用它判定一根
    K 线是否真是收盘后才写入的已闭合事实；无法核验时返回 None，由调用方决定
    是拒绝（装配链）还是仅不施加该约束（展示链）。
    """
    return _clock_field_ms(row, "created_at")


def _row_confirmed_ms(row: Any) -> int | None:
    """归档行「收盘后首次以相同值确认」的时刻 → epoch ms；缺失/非法返回 None。

    与 ``created_at`` 分开：首次入库可能发生在盘中（半根），收盘后来源再以相同值
    返回时只更新本列。老库/历史行为 None，表示"升级前没记录过该证据"，不等于已确认。
    """
    return _clock_field_ms(row, "closed_confirmed_at")


def _clock_field_ms(row: Any, name: str) -> int | None:
    """统一把 ORM/dict 时间列归一化为 **真** epoch ms（naive 按 UTC 解释）。

    此前用 ``_ms()`` 直接相减 ``_EPOCH``：对 aware datetime 会把 utcoffset 误算成
    时长（UTC+8 的行被算多 8 小时），且对 naive 直接做减法会抛 TypeError。两条
    读取路径都要求"这根是否在收盘后"，容不得时区误差，因此统一走 epoch 换算。
    """
    raw = _field(row, name)
    if not isinstance(raw, datetime):
        return None
    try:
        return int(_archive_utc(name, raw).timestamp() * 1000)
    except (HistoryAssemblyError, ValueError, OverflowError, OSError):
        return None


def _archive_decimal(name: str, value: Any, *, minimum: Decimal, strict: bool) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise HistoryAssemblyError(
            "candle_value_not_decimal", f"{name} must be Decimal/int/str (float is forbidden)"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation as exc:
            raise HistoryAssemblyError(
                "candle_value_not_decimal", f"{name}={value!r} is not a decimal"
            ) from exc
    else:
        raise HistoryAssemblyError(
            "candle_value_not_decimal",
            f"{name} must be Decimal/int/str, got {type(value).__name__}",
        )
    if not result.is_finite() or result < minimum or (strict and result <= minimum):
        raise HistoryAssemblyError(
            "candle_value_not_decimal",
            f"{name} must be finite and {'>' if strict else '>='} {minimum}, got {result!r}",
        )
    return result


def assemble_archive_history(
    rows: Iterable[Any], *, identity: HistorySeriesIdentity, now: datetime
) -> ArchiveAssembly:
    """同源归档行 → ``ResearchHistory``（只采用时钟可核验的已闭合 K 线）。

    "已闭合"由真实时钟判定（``ts_open + duration <= now``）：``market_candles`` 没有
    ``closed`` 列，不能声明。``created_at`` 是归档的接收证据：只有
    ``created_at >= 该根收盘时刻`` 的行才算"收盘之后才写进来的已闭合事实"。

    剔除规则与"不能编造连续序列"一致——摆动引擎要求**稠密连续**的已闭合 K 线，
    所以保留窗口只能是**可核验行构成的最长连续后缀**：

    - 尾部尚未收盘的根（形成中）：剔出窗口，计入 ``rows_forming``；
    - 某根无法核验其接收时刻（无 ``created_at`` 或写在收盘之前）：该根及其之前
      所有根都不能进入窗口（跳过一根等于伪造缺口），计入 ``rows_unverifiable``；
    - 归档本身有缺根：缺口之前的根同样不能进入窗口，计入 ``rows_before_window``。

    窗口内一根都不剩时整体拒绝 ``history_received_at_unverifiable``——绝不用"现在"
    顶替归档接收时刻。
    """
    now_utc = _require_aware("now", now, "history_clock_not_utc")
    loaded = list(rows)
    if not loaded:
        raise HistoryAssemblyError("history_candles_empty", "the archive returned no candles")

    sources = {_text(_field(row, "source")) for row in loaded}
    if "" in sources:
        raise HistoryAssemblyError("history_source_missing", "candle row has a blank source")
    if len(sources) != 1:
        raise HistoryAssemblyError(
            "archive_source_not_uniform",
            f"candles come from multiple sources {sorted(sources)}; mixing them would "
            "fabricate a continuous series",
        )
    source = sources.pop()
    resolution = resolve_research_series(identity, source=source)
    duration = resolution.duration_ms
    now_ms = _ms(now_utc)

    # 每项：(ts_open_ms, candle|None, created_ms|None)。None 表示该根不能进入窗口。
    classified: list[tuple[int, HistoryCandle | None, int | None]] = []
    forming = 0
    unverifiable = 0
    for position, row in enumerate(loaded):
        ts_open = _archive_utc(f"rows[{position}].ts_open", _field(row, "ts_open"))
        ts_open_ms = _ms(ts_open)
        if not interval_phase_is_valid(ts_open_ms, identity.bar_interval):
            raise HistoryAssemblyError(
                "candle_interval_misaligned",
                f"rows[{position}].ts_open {ts_open.isoformat()} is not on a registered "
                f"open phase for bar_interval {identity.bar_interval!r} "
                f"(duration {duration} ms, epoch is Thursday)",
            )
        close_ms = ts_open_ms + duration
        if close_ms > now_ms:
            # 尚未收盘：不是事实，剔除（不拒绝整批——最新一根总是在形成中）。
            forming += 1
            classified.append((ts_open_ms, None, None))
            continue
        created_raw = _field(row, "created_at")
        confirmed_raw = _field(row, "closed_confirmed_at")
        # 收盘后确认证据（2026-11-21，Codex 复核 T03）：值在盘中入库过，但收盘后
        # 来源以**相同值**再次确认。此时 created_at 必然早于收盘，不能让这一条
        # 单独否决——否则窄幅震荡日的那根永远进不了可核验窗口。
        confirmed_ms: int | None = None
        if confirmed_raw is not None:
            confirmed = _archive_utc(f"rows[{position}].closed_confirmed_at", confirmed_raw)
            candidate = _ms(confirmed)
            if candidate >= close_ms:
                confirmed_ms = candidate
        if created_raw is None and confirmed_ms is None:
            unverifiable += 1
            classified.append((ts_open_ms, None, None))
            continue
        created_ms: int | None = None
        if created_raw is not None:
            created = _archive_utc(f"rows[{position}].created_at", created_raw)
            created_ms = _ms(created)
            if created_ms > now_ms:
                raise HistoryAssemblyError(
                    "history_received_at_in_future",
                    f"rows[{position}].created_at {created.isoformat()} is after now "
                    f"{now_utc.isoformat()}",
                )
        # 确认时刻**晚于 now** 不是错误：它只说明"as_of 那一刻还没做过这次确认"。
        # 把它从可知证据里剔除即可（见下方 known_ms）；若剔除后没有别的证据，
        # 该根在 as_of 时点确实还不可核验——按不可核验处理，而不是抛"未来时钟"。
        #
        # 2026-11-21 Codex 复核 T03 的第二个反例正是：05:30 入库、08:00 确认、
        # as_of=06:00。旧实现按 confirmed_ms > now 抛 history_received_at_in_future，
        # 使一份原本完整可回放的资料整体失败。
        confirmed_visible = confirmed_ms is not None and confirmed_ms <= now_ms
        # 可核验 = 「收盘后才首次入库」或「收盘后以相同值确认」至少一条成立。
        if (created_ms is None or created_ms < close_ms) and not confirmed_visible:
            # 收盘前就写库（形成期快照）：归档不能证明"收盘事实何时可知"。
            unverifiable += 1
            classified.append((ts_open_ms, None, None))
            continue
        # 该根"收盘事实何时可知"：在**不超过 now** 的可用时钟里取最早的那个。
        #
        # 2026-11-21 Codex 复核 T03 的反例：一根 05:00 收盘的 4h 在 05:30 入库、
        # 08:00 才做同值确认。若把 08:00 直接当作 received_at，那么 as_of=06:00
        # 的回放会因为它"晚于 now"而整批报 history_received_at_in_future——但
        # 06:00 时这根**已经**是可核验的收盘事实，只是还没被"确认"一次。
        # 确认时刻比 now 新不该改写历史可知性；它只是更晚的一份重复证据。
        known_ms = [
            value
            for value in (
                created_ms if created_ms is not None and created_ms >= close_ms else None,
                confirmed_ms if confirmed_visible else None,
            )
            if value is not None
        ]
        classified.append(
            (
                ts_open_ms,
                HistoryCandle(
                    ts_open_ms=ts_open_ms,
                    open=_archive_decimal(
                        f"rows[{position}].open",
                        _field(row, "open"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    high=_archive_decimal(
                        f"rows[{position}].high",
                        _field(row, "high"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    low=_archive_decimal(
                        f"rows[{position}].low",
                        _field(row, "low"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    close=_archive_decimal(
                        f"rows[{position}].close",
                        _field(row, "close"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    volume=_archive_decimal(
                        f"rows[{position}].volume",
                        _field(row, "volume"),
                        minimum=Decimal(0),
                        strict=False,
                    ),
                    # 归档没有 quote_volume 列时写入 0 **占位**并在 gaps 标注；本链路不消费
                    # 成交量字段，依赖它的 RVOL/AVWAP 仍因 G-M1 不可用。
                    quote_volume=(
                        _archive_decimal(
                            f"rows[{position}].quote_volume",
                            _field(row, "quote_volume"),
                            minimum=Decimal(0),
                            strict=False,
                        )
                        if resolution.quote_volume_basis == "archived"
                        else Decimal(0)
                    ),
                    closed=True,
                ),
                # 该根"收盘事实何时可知"：在不超过 now 的可用时钟里取**最早**者。
                #
                # 取最早而非最晚：可知时刻问的是"最早什么时候能确定这根收盘"。
                # 若取最晚（此前写法），一根 05:30 就已可核验的 4h 会因为 08:00
                # 的重复确认而被推迟到 08:00 才"可知"，使 as_of=06:00 的回放丢掉
                # 本应可见的数据。晚于 now 的确认不参与（见 known_ms 构造）。
                min(known_ms) if known_ms else created_ms,
            )
        )

    ordered = sorted(classified, key=lambda item: item[0])
    seen: set[int] = set()
    for ts_open_ms, _candle, _created in ordered:
        if ts_open_ms in seen:
            raise HistoryAssemblyError(
                "candle_duplicate_ts",
                f"duplicate ts_open {ts_open_ms} in the same archive source",
            )
        seen.add(ts_open_ms)

    # 最长可核验连续后缀：先跳过尾部不可用的根（形成中的最后一根总是在尾部），
    # 再从最新一根往前退；遇到"不可核验"或"时间不连续"就停。
    end = len(ordered) - 1
    while end >= 0 and ordered[end][1] is None:
        end -= 1
    start = end + 1
    for position in range(end, -1, -1):
        ts_open_ms, candle, _created = ordered[position]
        if candle is None:
            break
        if position < end and ordered[position + 1][0] != ts_open_ms + duration:
            break
        start = position
    window = ordered[start:]
    kept = [candle for _ts, candle, _created in window if candle is not None]
    received_ms = [created for _ts, candle, created in window if candle is not None]
    # 窗口之前被排除的**已收盘可核验**根（被不可核验根或缺口切掉的连续段）：计数留痕，
    # 不静默丢弃——"少用了多少根"必须是可解释的数字。
    rows_before_window = sum(1 for _ts, candle, _created in ordered[:start] if candle is not None)

    if not kept:
        raise HistoryAssemblyError(
            "history_received_at_unverifiable",
            f"none of the {len(loaded)} archived rows proves both closedness and its receive "
            f"time (forming={forming}, unverifiable={unverifiable}); refusing to substitute "
            "the current clock",
        )

    received_at = _EPOCH + timedelta(milliseconds=max(received_ms))
    history = assemble_research_history(
        series=resolution.series,
        candles=kept,
        source=source,
        source_url=resolution.contract.source_url,
        received_at=received_at,
        received_at_source=RECEIVED_AT_SOURCE_ARCHIVE,
        quote_volume_basis=resolution.quote_volume_basis,
    )
    gaps: tuple[str, ...] = ()
    if resolution.quote_volume_basis != "archived":
        gaps += (GAP_QUOTE_VOLUME_NOT_ARCHIVED,)
    if rows_before_window:
        # 窗口被裁剪（前半段不可核验/有缺口）：如实上报，别让"用了多少根"看起来
        # 像"归档本来就这么长"。
        gaps += (GAP_ARCHIVE_WINDOW_TRIMMED,)
    return ArchiveAssembly(
        history=history,
        series=resolution.series,
        source=source,
        source_url=resolution.contract.source_url,
        duration_ms=duration,
        volume_basis=resolution.volume_basis,
        quote_volume_basis=resolution.quote_volume_basis,
        received_at=received_at,
        received_at_source=RECEIVED_AT_SOURCE_ARCHIVE,
        rows_loaded=len(loaded),
        rows_forming=forming,
        rows_unverifiable=unverifiable,
        rows_before_window=rows_before_window,
        gaps=gaps,
    )


def history_capability(
    identity: HistorySeriesIdentity, *, source: str | None
) -> tuple[str | None, str | None]:
    """能力探测：``(structure_source, reason)``，不装配、不计算。

    给 ``/versions`` 用：能力清单必须反映**当前实例的实际可产性**，而不是静态声明。
    """
    if not _text(source):
        return "unconfirmed", "no_closed_candles"
    try:
        resolve_research_series(identity, source=str(source))
    except HistoryAssemblyError as exc:
        return "unconfirmed", exc.code
    return "swing_bridge", None


def verified_closed_row(row: Any, *, bar_interval: str) -> bool:
    """展示/时钟判定：这行归档是否是「收盘后才确认」的可核验已闭合事实。

    两条证据任一成立即可：

    1. ``created_at >= 收盘时刻`` —— 这份字节版本本身就是收盘后首次入库的；
    2. ``closed_confirmed_at >= 收盘时刻`` —— 值在盘中入库过，但收盘后来源以**相同
       值**再次确认过（2026-11-21 Codex 复核 T03 提出的场景）。

    第 2 条为什么必须存在：provider 响应含形成中的那根，盘中入库只有半根；窄幅震荡
    日或来源提前给出终值时，收盘后的值与盘中**完全相同**。此时「值未变不写」会跳过
    写入，``created_at`` 永远停在盘中，该根被永久排除在可核验窗口之外。归档现在用
    独立列记录"收盘后首次确认"，既保住首次入库语义，又能证明收盘事实。

    - 两列都缺失 → ``True``（审计列缺失不构成"这是盘中快照"的证据，不因此隐藏
      真实行情；装配链仍会按自己的时钟合同拒绝）；
    - 两列都存在但都早于收盘 → ``False``（盘中半根，收盘价从未成立）。

    为什么需要它：provider 响应包含形成中的那根，盘中入库后值不会自动修正
    （2026-11-20 实测 BTC 日线 40 根里 10 根如此），把这种行当已收盘事实展示会
    给出从未存在过的价位。
    """
    try:
        duration = duration_ms_for_bar_interval(bar_interval)
    except HistoryAssemblyError:
        return True
    raw_opened = _field(row, "ts_open")
    opened_ms = raw_opened if isinstance(raw_opened, int) else None
    if opened_ms is None:
        if not isinstance(raw_opened, datetime):
            return True
        try:
            opened_ms = _ms(_archive_utc("ts_open", raw_opened))
        except HistoryAssemblyError:
            return True
    close_ms = opened_ms + duration
    received_ms = _row_received_ms(row)
    if received_ms is not None and received_ms >= close_ms:
        return True
    confirmed_ms = _row_confirmed_ms(row)
    if confirmed_ms is not None and confirmed_ms >= close_ms:
        return True
    if received_ms is None and confirmed_ms is None:
        return True
    return False


def closed_rows_for_workspace(
    rows: Iterable[Any], *, bar_interval: str, now: datetime
) -> list[dict[str, Any]]:
    """归档行 → ``evaluate_workspace(candles=...)`` 可消费的**已闭合** K 线。

    能力边界分支（结构无法装配）仍然要显示真实行情，所以这里只做三件必要的事：

    1. 把 SQLite 读回来的 naive 时间按 UTC 解释（``DateTime(timezone=True)`` 在
       SQLite 上不保存 tzinfo，``build_bars`` 会拒绝 naive——不归一化就等于整页 409）；
    2. 剔除尚未收盘的根，并用真实收盘时刻作为 ``closed_at``；
    3. 剔除**写入时刻早于收盘**的根（2026-11-20 修复）。

    第 3 点与 :func:`assemble_archive_history` 的 ``created_at >= close`` 判定同源：
    provider 响应包含形成中的那根，它在盘中入库时只有半根 OHLC。若把这种行当成
    已收盘事实展示，页面会显示一个从未存在过的收盘价（实测 2026-11-19 BTC 日线
    展示高点 63280.9，真实收盘区间是 61364.5–64055）。两条读取路径口径必须一致，
    否则同一根 K 线在结构链路里是"不可核验"、在展示链路里却"已收盘"。

    它**不**做结构判定、不要求来源登记、也不声称成交量口径——那是装配链的职责。
    """
    now_utc = _require_aware("now", now, "history_clock_not_utc")
    duration = duration_ms_for_bar_interval(bar_interval)
    now_ms = _ms(now_utc)
    parsed: list[tuple[int, dict[str, Any]]] = []
    for position, row in enumerate(rows):
        ts_open = _archive_utc(f"rows[{position}].ts_open", _field(row, "ts_open"))
        ts_open_ms = _ms(ts_open)
        native_okx_day = (
            bar_interval == "1d"
            and _field(row, "source") == "okx:history-candles"
            and ts_open_ms % duration == 16 * 60 * 60 * 1000
        )
        if not interval_phase_is_valid(ts_open_ms, bar_interval) and not native_okx_day:
            raise HistoryAssemblyError(
                "candle_interval_misaligned",
                f"rows[{position}].ts_open {ts_open.isoformat()} is not on a registered "
                f"open phase for bar_interval {bar_interval!r} "
                f"(duration {duration} ms, epoch is Thursday)",
            )
        close_ms = ts_open_ms + duration
        if close_ms > now_ms:
            continue
        # 与 verified_closed_row 同一判定：收盘后首次入库或收盘后同值确认，
        # 任一成立即为可核验的已收盘事实。此处复用该函数避免两处口径漂移。
        if not verified_closed_row(row, bar_interval=bar_interval):
            continue
        parsed.append(
            (
                ts_open_ms,
                {
                    "ts_open": ts_open,
                    "closed_at": _EPOCH + timedelta(milliseconds=close_ms),
                    "open": _archive_decimal(
                        f"rows[{position}].open",
                        _field(row, "open"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    "high": _archive_decimal(
                        f"rows[{position}].high",
                        _field(row, "high"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    "low": _archive_decimal(
                        f"rows[{position}].low",
                        _field(row, "low"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                    "close": _archive_decimal(
                        f"rows[{position}].close",
                        _field(row, "close"),
                        minimum=Decimal(0),
                        strict=True,
                    ),
                },
            )
        )
    parsed.sort(key=lambda item: item[0])
    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    for ts_open_ms, payload in parsed:
        if ts_open_ms in seen:
            raise HistoryAssemblyError(
                "candle_duplicate_ts", f"duplicate ts_open {ts_open_ms} in the archive read"
            )
        seen.add(ts_open_ms)
        result.append(payload)
    return result


# ---------------------------------------------------------------------------
# 链路：ResearchHistory → swing frame → 结构桥 → 机会
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkspaceHistoryOutcome:
    """一次完整链路的产物（纯内存；不写库、不发布、不含执行时间）。"""

    history: ResearchHistory
    frame: Any
    bridge: StructureBridgeResult
    workspace: WorkspaceResult
    degree: str
    bar_interval: str
    duration_ms: int
    gaps: tuple[str, ...]
    assembly: ArchiveAssembly | None = None

    @property
    def opportunities(self) -> tuple[Any, ...]:
        return self.workspace.opportunities

    @property
    def structure_source(self) -> str:
        return self.workspace.structure_source

    @property
    def as_of(self) -> datetime:
        return self.workspace.as_of

    def as_dict(self) -> dict[str, Any]:
        """结构证据（发布/审计/接口透传用；Decimal 一律字符串）。"""
        assembly = self.assembly
        received_at = assembly.received_at if assembly is not None else self.history.received_at
        payload: dict[str, Any] = {
            "version": HISTORY_ASSEMBLY_VERSION,
            "structure_source": self.workspace.structure_source,
            "degree": self.degree,
            "bar_interval": self.bar_interval,
            "duration_ms": self.duration_ms,
            "trend": self.bridge.trend.value,
            "trend_reason": self.bridge.evidence.reason,
            "levels": [
                {
                    "kind": level.kind.value,
                    "price": str(level.price),
                    "bar_index": level.bar_index,
                    "confirmed_at_index": level.confirmed_at_index,
                    "label": level.label,
                }
                for level in self.bridge.levels
            ],
            "range": None if self.bridge.range is None else self.bridge.range.as_dict(),
            "bars_used": self.bridge.bars_used,
            "future_bars_ignored": self.bridge.future_bars_ignored,
            "frame_id": self.bridge.frame_id,
            "as_of": self.workspace.as_of.isoformat(),
            "received_at": received_at.isoformat(),
            "received_at_source": (
                assembly.received_at_source if assembly is not None else "caller_supplied"
            ),
            "archive_source": self.history.source_url,
            "gaps": list(self.gaps),
        }
        if assembly is not None:
            payload["archive"] = {
                "source": assembly.source,
                "rows_loaded": assembly.rows_loaded,
                "rows_used": assembly.candles_used,
                "rows_forming": assembly.rows_forming,
                "rows_unverifiable": assembly.rows_unverifiable,
                "rows_before_window": assembly.rows_before_window,
                "volume_basis": assembly.volume_basis,
                "quote_volume_basis": assembly.quote_volume_basis,
            }
        return payload


def _history_bars(history: ResearchHistory, duration_ms: int) -> tuple[Bar, ...]:
    """``ResearchHistory`` → 与 ``setups`` 逐位对齐的 ``Bar``（closed_at=真实收盘）。"""
    bars: list[Bar] = []
    for position, candle in enumerate(history.candles):
        closed_at = _EPOCH + timedelta(milliseconds=candle.ts_open + duration_ms)
        bars.append(
            Bar(
                index=position,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                closed_at=closed_at,
            )
        )
    return tuple(bars)


def build_workspace_from_history(
    history: ResearchHistory,
    *,
    instrument: Instrument,
    profile: ViewProfile,
    as_of: datetime | None = None,
    reconstructed_at: datetime | None = None,
    degree: str = "local",
    episode_prefix: str = "ep",
    source_refs: Sequence[str] = (),
    assembly: ArchiveAssembly | None = None,
) -> WorkspaceHistoryOutcome:
    """已装配历史 → 摆动帧 → 结构桥 → 机会（**整条链路的唯一入口**）。

    ``as_of`` 默认取 ``history.received_at``：那是这批归档"最晚可知"的时刻，比
    ``datetime.now()`` 更适合作为 PIT 边界——用现在会让历史回放看到当时不可能已知的
    确认，也会让同一份输入产生不同的 snapshot_id。

    ``reconstructed_at`` 同样默认取 ``as_of``：本函数不读墙钟，重建时刻只参与
    "reconstructed_at >= as_of" 的门禁，因此不能让真实时间进入内容身份。
    """
    if not isinstance(history, ResearchHistory):
        raise TypeError(f"history must be ResearchHistory, got {type(history).__name__}")
    if not isinstance(instrument, Instrument):
        raise TypeError(
            f"instrument must be contract-v1 Instrument, got {type(instrument).__name__}"
        )

    duration_ms = duration_ms_for_bar_interval(history.series.timeframe)
    if duration_ms != history.series.duration_ms:
        raise HistoryAssemblyError(
            "series_duration_mismatch",
            f"history series timeframe {history.series.timeframe!r} derives {duration_ms} ms "
            f"but the series declares {history.series.duration_ms} ms",
        )

    cutoff = (
        history.received_at
        if as_of is None
        else _require_aware("as_of", as_of, "history_as_of_not_utc")
    )
    if cutoff < history.received_at:
        raise HistoryAssemblyError(
            "history_not_known_at_as_of",
            f"as_of {cutoff.isoformat()} precedes the history receive time "
            f"{history.received_at.isoformat()}; the input was not known at that cutoff",
        )
    rebuild_at = (
        cutoff
        if reconstructed_at is None
        else _require_aware(
            "reconstructed_at", reconstructed_at, "history_reconstruction_clock_invalid"
        )
    )
    if rebuild_at < cutoff:
        raise HistoryAssemblyError(
            "history_reconstruction_clock_invalid",
            f"reconstructed_at {rebuild_at.isoformat()} precedes as_of {cutoff.isoformat()}",
        )

    bars = _history_bars(history, duration_ms)
    try:
        frame = build_swing_frame(history, as_of=cutoff, reconstructed_at=rebuild_at)
    except ValueError as exc:
        raise HistoryAssemblyError("swing_frame_rejected", str(exc)) from exc
    try:
        bridge = build_structure_bridge(frame, bars=bars, as_of=cutoff, degree=degree)
    except (StructureBridgeError, ValueError) as exc:
        raise HistoryAssemblyError("structure_bridge_rejected", str(exc)) from exc
    try:
        workspace = evaluate_workspace(
            instrument=instrument,
            profile=profile,
            as_of=cutoff,
            candles=bars,
            swing_frame=frame,
            structure_degree=degree,
            episode_prefix=episode_prefix,
            source_refs=source_refs,
        )
    except ServiceInputError as exc:
        raise HistoryAssemblyError("workspace_evaluation_rejected", str(exc)) from exc
    if workspace.structure_source != "swing_bridge":
        # 生产路径必须是摆动桥：若服务层回退到未确认结构，说明接线断了（不要静默）。
        raise HistoryAssemblyError(
            "structure_bridge_not_applied",
            f"service reported structure_source={workspace.structure_source!r} although a "
            "swing frame was supplied",
        )

    gaps: list[str] = []
    if any(layer.state == "atr_warming" for layer in frame.layers):
        # closed_bars < 15：ATR14 还没播种，摆动链路给不出已确认锚点（不是"无机会"结论）。
        gaps.append(GAP_SWING_ATR_WARMING)
    if bridge.evidence.trend is StructureTrend.UNKNOWN:
        gaps.append(GAP_STRUCTURE_INSUFFICIENT_EXTREMES)
    if bridge.future_bars_ignored:
        gaps.append(GAP_STRUCTURE_FUTURE_BARS)
    for gap in workspace.gaps:
        if gap not in gaps:
            gaps.append(gap)
    if assembly is not None:
        for gap in assembly.gaps:
            if gap not in gaps:
                gaps.append(gap)

    return WorkspaceHistoryOutcome(
        history=history,
        frame=frame,
        bridge=bridge,
        workspace=workspace,
        degree=degree,
        bar_interval=history.series.timeframe,
        duration_ms=duration_ms,
        gaps=tuple(gaps),
        assembly=assembly,
    )
