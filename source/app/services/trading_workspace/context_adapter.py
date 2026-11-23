"""交易工作区环境上下文的**数据适配层**（P11 阻断项 #2 接线：只读库 → 纯计算输入）。

依据
- ``docs/execution/p11-preflight-20261117.md`` §4.1（9 个已交付模块无生产消费者）与
  §7 阻断项 #2（``events`` 无任何 endpoint/worker 调用）。
- ``trading_workspace/market_context.py``（三组环境摘要 + 事件时间线）与
  ``trading_workspace/events.py``（事件身份 / 去重 / 逐资产条件解释）的输入合同。

本模块是两者之间**唯一**的适配层，只做三件事：

1. 把库里的宏观观测（``indicator_observations``）转成 :class:`MacroReading`；
2. 把库里的事件事实（``macro_event_calendar`` / ``market_events``）转成
   :class:`EventRecord`，身份归一**全部**交给 ``events`` 的键规则，不复制第二套；
3. 把 ``build_market_context`` 的输出按"发布时钟不可核验"的现实做**显式覆盖层**
   （只改缺失原因，绝不改数值/可用态），并追加 ``adapter`` 证据块。

一、为什么必须有这个适配层：三元时钟在库里并不总存在
--------------------------------------------------
``market_context.MacroReading`` 强制 ``event_time`` / ``available_at`` /
``received_at`` 三元时钟，且 ``received_at >= available_at``。而生产库里：

- ``macro_event_calendar`` 表**有** ``released_at`` / ``available_at`` 列，但 ORM 模型
  （``app/db/models/market.py::MacroEventCalendar``）没有映射它们，且生产库里这两列
  **全为 NULL**——真实发布时钟不存在；
- ``indicator_observations`` 表**只有** ``observation_ts``（事实所属时刻）与
  ``inserted_at``（本系统收到时刻），**没有**来源发布时刻；``effective_start_ts`` 与
  ``observation_ts`` 在生产库中逐行相等，不是发布时钟。

把 ``observation_ts`` 或 ``inserted_at`` 当成 ``available_at`` 会制造一个"宏观已接入
且实时"的假象：``inserted_at`` 是**我们**收到数据的时刻（可能是补抓、回填、重算后的
时刻），不是来源公布时刻。因此本模块的规则是：

- ``available_at`` **只能**来自**显式声明**的发布时钟字段：``value_json`` /
  ``payload_json`` 里的 ``published_at`` / ``available_at`` / ``released_at`` /
  ``release_ts`` / ``publication_ts``，或 ``provenance.<block>.<同上>``；
- 没有声明 → 该观测**不构造** ``MacroReading``，并在环境值上把 ``missing_reason``
  覆盖为 :data:`PUBLICATION_CLOCK_UNVERIFIABLE`（``publication_clock_unverifiable``），
  ``value`` 保持 ``None``、``availability`` 保持 ``missing``、``trigger_eligible=False``。
  **绝不**用 ``inserted_at`` 冒充、也**绝不**返回 0 或上一次的值。

结论（生产库现状，必须如实汇报）：``indicator_observations`` 里**所有**宏观序列都缺
发布时钟声明，因此三组环境摘要的 9 个默认核心值当前**恒为 missing**
（``publication_clock_unverifiable``）。这不是"暂时没有数据"，而是"有观测、但我们无法
证明它在某个历史时刻可知"。一旦上游把发布时钟写进 ``value_json``，同一适配层无需改动
即可产出 ``ready``——测试用构造记录覆盖了这条路径。

二、事件侧：机构是事实所有者，抓取通道只进 ``source_id``
------------------------------------------------------
- ``macro_event_calendar``：``provider_key``（bls / federal_reserve / ism …）是**发布机构**；
  ``source_id`` 固定为表名 ``macro_event_calendar``。``country_code`` 为 ``US`` 时经
  ``events.normalize_subject`` 归一为 ``GLOBAL``，于是按 ``market_context`` 的
  ``market_background`` 规则作为**所有资产共用**的宏观背景进时间线（不附带任何逐资产
  方向结论）。统计期从 ``title`` 的 ``(YYYY-MM)`` 显式解析；解析不到则退化为
  ``scheduled_at`` 的日期并记 ``context.reference_period_source=scheduled_at_date``，
  **不猜**。
- ``market_events``：``source`` 列（The Block / Decrypt / Cointelegraph Markets /
  Federal Reserve Press …）是**发布机构**，``payload_json.source_id``
  （``crypto.theblock.rss`` 之类）是**抓取通道**，只进 ``source_id``。若某行把通道写成
  机构（例如 ``forex_factory``），``events.normalize_publisher`` 会直接拒绝——
  本模块如实收进 ``rejected``，**不改写**成一个"看起来像机构"的名字。

三、新闻为什么进 ``news_references`` 而不是时间线
----------------------------------------------
``events`` 的语义是：``role="news"`` 的记录**只建立引用关系**，不生成内容版本
（``MergedEvent.versions`` 为空 ⇒ ``version_at(as_of)`` 返回 ``None``），因此
纯新闻库产不出时间线条目。生产 ``market_events`` 是 RSS 新闻（1369 条，无事件身份
字段），把它硬塞成 ``role="observation"`` 会让每条历史新闻都变成
``pending_release=True``（"该发布了但没收到值"）——那是**伪造**语义。所以：
新闻按 ``events`` 键规则归一后进 ``adapter.news_references``（默认 ≤3 条，完整列表需
``include_full_timeline=True``），**不进**时间线摘要；相关性只用
``market_event_instruments`` 的**已见证标的链接**过滤，不做标题关键词猜测。

四、``as_of`` 之后的事实一律排除（G-D03）
----------------------------------------
- 观测：SQL 侧按 ``observation_ts <= as_of`` 取数，另有 ``inserted_at > as_of`` 的行交给
  ``market_context._prepare_readings`` 用 ``reading_received_after_as_of`` 明确拒绝
  （复用既有实现，不新造原因码）；
- 事件：``created_at <= as_of``（排期可知时刻）+ ``version_at(as_of)``（``merge_events``
  的版本回放）双重约束；
- 新闻：``ts_event <= as_of`` 且 ``ts_ingest <= as_of`` 在 SQL 侧过滤。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.paths import app_paths
from app.db.models.market import (
    IndicatorObservation,
    MacroEventCalendar,
    MarketEvent,
    MarketEventInstrument,
)
from app.repositories.market_repository import MarketRepository
from app.services.macro.indicator_key_aliases import canonical_macro_key
from app.services.trading_workspace.events import (
    AssetImpactRule,
    EventError,
    EventRecord,
    macro_event,
)
from app.services.trading_workspace.market_context import (
    CORE_VALUE_SPECS,
    CORE_VALUES_PER_GROUP,
    EVENT_SUMMARY_LIMIT,
    MacroReading,
    build_market_context,
)

__all__ = [
    "ADAPTER_VERSION",
    "CALENDAR_EVENT_UNITS",
    "CORE_VALUES_PER_GROUP",
    "DEFAULT_NEWS_LIMIT",
    "EVENT_SUMMARY_LIMIT",
    "EXPANDED_NEWS_LIMIT",
    "MACRO_CATEGORY",
    "PUBLICATION_CLOCK_KEYS",
    "PUBLICATION_CLOCK_UNVERIFIABLE",
    "ClockGap",
    "ContextInputs",
    "EventBatch",
    "NewsBatch",
    "NewsReference",
    "ReadingBatch",
    "apply_publication_clock_overlay",
    "build_context_payload",
    "declared_units",
    "event_records_from_calendar",
    "load_calendar_events",
    "load_macro_readings",
    "load_news_references",
    "macro_readings_from_observations",
    "news_references_from_market_events",
    "publication_clock",
    "series_indicator_keys",
]

ADAPTER_VERSION = "trading-workspace-context-adapter-v1"
"""适配层口径版本：字段映射 / 时钟规则 / 覆盖层语义变化都必须升版。"""

PUBLICATION_CLOCK_UNVERIFIABLE = "publication_clock_unverifiable"
"""缺真实发布时钟时的**唯一**缺失原因（不得用 inserted_at 冒充 available_at）。"""

PUBLICATION_CLOCK_KEYS: tuple[str, ...] = (
    "published_at",
    "available_at",
    "released_at",
    "release_ts",
    "publication_ts",
)
"""允许作为 ``available_at`` 的**显式声明**字段白名单（顶层或 provenance 块内）。

只认这些名字：任何"看起来像时间"的字段都不接受，避免把抓取/回填时刻误当发布时刻。
"""

MACRO_CATEGORY = "macro"
"""``indicator_observations.category`` 中代表宏观观测的取值（technical 不得混入）。"""

VALUE_STATES_NOT_RELEASED: frozenset[str] = frozenset(
    {"pending_release", "source_unavailable", "missing", "unavailable_placeholder"}
)
"""``value_json.state`` 里表示"还没有可发布数值"的状态：带数值也不得进环境摘要。"""

DEFAULT_NEWS_LIMIT = 3
"""工作区新闻引用默认上限（G-U03：事件摘要 ≤3）。"""

EXPANDED_NEWS_LIMIT = 20
"""``include_full_timeline=True`` 时的新闻引用上限（完整列表需显式参数）。"""

_MACRO_CONFIG_PATH = (
    app_paths.resource_root / "app" / "monitoring" / "configs" / "macro_data_sources.v2.json"
)
#: 统计期只认 ``(YYYY-MM)``；全角括号``（）``/``［］`` 与 ``YYYY/MM`` 都在**解析期**归一，
#: 否则「US CPI (2026-10)」与「美国 CPI（2026-10）」会被压成两个事件身份。
_REFERENCE_PERIOD_PATTERN = re.compile(r"[(（\[]\s*(\d{4})[-/]\s*(\d{1,2})\s*[)）\]]")

CALENDAR_EVENT_UNITS: Mapping[str, str] = {
    # ``macro_event_calendar.event_key`` → ``macro_data_sources.v2.json`` 声明的单位。
    # 只登记与 config 指标**同名同量纲**的键；未登记的键不猜单位（unit=None）。
    "us_cpi": "percent",
    "us_ppi": "percent",
    "us_nfp": "thousand_persons",
    "fomc": "percent",
    "ism_mfg": "index",
    "ism_srv": "index",
}
"""日历事件键到单位声明的手工映射（仅当该行带可核验发布时钟、要下发数值时才用到）。"""


# ---------------------------------------------------------------------------
# 时钟与数值的小工具
# ---------------------------------------------------------------------------


def _utc(value: Any) -> datetime | None:
    """把库里的时间归一为 UTC；无法解析返回 None（不抛、不猜成 now）。

    SQLite 的 ``DateTime(timezone=True)`` 读回来是 naive datetime，本项目全库按 UTC
    存储（AGENTS §三），因此 naive 值补 ``UTC``；字符串接受 ISO8601（含 ``Z``），
    整数/浮点按 epoch_ms 解释（与 ``schemas.trading_workspace`` 的 epoch_ms 口径一致）。
    """
    if value is None:
        return None
    parsed: datetime
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(float(value) / 1000.0, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def publication_clock(payload: Any) -> tuple[datetime | None, str | None]:
    """从声明载荷里取**来源发布时钟**。

    返回 ``(clock, declared_field)``：

    - ``(None, None)``：载荷里没有声明任何发布时钟（生产库现状）；
    - ``(None, "<field>")``：字段在，但值不可解析（调用方按"不可核验"处理）；
    - ``(datetime, "<field>")``：可用发布时钟。

    只认 :data:`PUBLICATION_CLOCK_KEYS` 白名单，顶层与 ``provenance.<block>`` 一层。
    """
    if not isinstance(payload, Mapping):
        return None, None
    for key in PUBLICATION_CLOCK_KEYS:
        raw = payload.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        return _utc(raw), key
    provenance = payload.get("provenance")
    if isinstance(provenance, Mapping):
        for block_name, block in provenance.items():
            if not isinstance(block, Mapping):
                continue
            for key in PUBLICATION_CLOCK_KEYS:
                raw = block.get(key)
                if raw is None or (isinstance(raw, str) and not raw.strip()):
                    continue
                return _utc(raw), f"provenance.{block_name}.{key}"
    return None, None


def _as_decimal(value: Any) -> Decimal | None:
    """数值化；``bool``/非有限值/字符串一律不降级成 Decimal 猜测。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            return None
        return parsed if parsed.is_finite() else None
    return None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    collapsed = " ".join(value.strip().split())
    return collapsed or None


def _json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unserializable payload value: {type(value).__name__}")


def digest_payload(payload: Mapping[str, Any]) -> str:
    """适配层最终载荷的内容摘要（键序无关；不含自身摘要字段）。"""
    blob = json.dumps(
        {key: value for key, value in payload.items() if key != "adapter_digest"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 序列 ⇄ 指标键 / 单位（唯一声明来源：market_context 规格表 + macro 配置）
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _macro_config() -> Mapping[str, Any]:
    try:
        return json.loads(_MACRO_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # pragma: no cover — 配置文件缺失属部署故障
        return {}


@lru_cache(maxsize=1)
def declared_units() -> dict[str, str]:
    """``macro_data_sources.v2.json`` 里每个指标 ``id`` 声明的单位。

    环境摘要的 ``unit`` 必须来自**来源声明**，不能由本模块猜：这里读的是既有配置
    （``macro_context`` 文档指明的同一份），不引入第二套单位表。
    """
    units: dict[str, str] = {}
    for module in _macro_config().get("modules", ()):
        for indicator in module.get("indicators", ()):
            identifier = indicator.get("id")
            unit = indicator.get("unit")
            if isinstance(identifier, str) and isinstance(unit, str) and unit.strip():
                units[identifier] = unit.strip()
    return units


@lru_cache(maxsize=1)
def series_indicator_keys() -> dict[str, tuple[str, ...]]:
    """环境摘要序列 → 库里 ``indicator_key`` 候选（配置 id + 既有别名）。

    别名来自 ``services.macro.indicator_key_aliases.CANONICAL_MACRO_KEYS``
    （``dxy→dollar_index`` / ``hy_spread→hy_oas`` / ``reverse_repo→on_rrp`` …），
    **不**做模糊匹配：只做"同一个量纲的两种书写"。
    """
    mapping: dict[str, tuple[str, ...]] = {}
    for spec in CORE_VALUE_SPECS:
        for series in spec.series:
            mapping[series] = tuple(sorted({series, canonical_macro_key(series)}))
    return mapping


# ---------------------------------------------------------------------------
# 批次载荷
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClockGap:
    """一条序列因**缺发布时钟**被整体挡在环境摘要之外（如实上报，不静默丢）。"""

    series: str
    reason: str
    rows: int
    latest_event_time: datetime | None
    indicator_keys: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "series": self.series,
            "reason": self.reason,
            "rows": self.rows,
            "latest_event_time": (
                None if self.latest_event_time is None else self.latest_event_time.isoformat()
            ),
            "indicator_keys": list(self.indicator_keys),
        }


@dataclass(frozen=True, slots=True)
class ReadingBatch:
    """宏观观测适配结果：可直接喂给 ``build_market_context`` + 时钟缺口证据。"""

    readings: tuple[MacroReading, ...]
    clock_gaps: tuple[ClockGap, ...]
    rejected: tuple[dict[str, Any], ...]
    rows_read: int
    series_requested: tuple[str, ...]

    @property
    def clock_gap_series(self) -> frozenset[str]:
        return frozenset(gap.series for gap in self.clock_gaps)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_read": self.rows_read,
            "readings": len(self.readings),
            "series_requested": list(self.series_requested),
            "series_accepted": sorted({reading.series for reading in self.readings}),
            "clock_gaps": [gap.as_dict() for gap in self.clock_gaps],
            "rejected": [dict(item) for item in self.rejected],
        }


@dataclass(frozen=True, slots=True)
class EventBatch:
    """事件记录适配结果（``EventRecord`` 由 ``events`` 的键规则校验过）。"""

    records: tuple[EventRecord, ...]
    rejected: tuple[dict[str, Any], ...]
    rows_read: int
    values_withheld: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_read": self.rows_read,
            "records": len(self.records),
            "rejected": [dict(item) for item in self.rejected],
            "values_withheld": [dict(item) for item in self.values_withheld],
        }


@dataclass(frozen=True, slots=True)
class NewsReference:
    """一条媒体参考（``role="news"``）：只建立引用，不定义事件内容。"""

    record: EventRecord
    event_id: str
    category: str
    title: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "category": self.category,
            "title": self.title,
            "role": self.record.role,
            "publisher": self.record.publisher,
            "subject": self.record.subject,
            "reference_period": self.record.reference_period,
            "event_key": self.record.key,
            "event_uid": self.record.uid,
            "source_id": self.record.source_id,
            "event_time": self.record.event_time.isoformat(),
            "available_at": self.record.available_at.isoformat(),
            "received_at": self.record.received_at.isoformat(),
            "defines_event_content": False,
        }


@dataclass(frozen=True, slots=True)
class NewsBatch:
    references: tuple[NewsReference, ...]
    rejected: tuple[dict[str, Any], ...]
    excluded_after_as_of: int
    rows_read: int
    limit: int

    @property
    def truncated(self) -> bool:
        return self.rows_read >= self.limit

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_read": self.rows_read,
            "references": [item.as_dict() for item in self.references],
            "reference_count": len(self.references),
            "limit": self.limit,
            "truncated": self.truncated,
            "excluded_after_as_of": self.excluded_after_as_of,
            "rejected": [dict(item) for item in self.rejected],
            "note": (
                "媒体参考只说明'这条报道存在'，不定义事件身份、不下发数值、不进时间线摘要；"
                "完整列表需 include_full_timeline=true。"
            ),
        }


@dataclass(frozen=True, slots=True)
class ContextInputs:
    """适配层产出（端点只需把这三个批次交给 :func:`build_context_payload`）。"""

    readings: ReadingBatch
    events: EventBatch
    news: NewsBatch


# ---------------------------------------------------------------------------
# 宏观观测 → MacroReading
# ---------------------------------------------------------------------------


def macro_readings_from_observations(
    rows: Iterable[Any],
    *,
    units: Mapping[str, str],
    series_keys: Mapping[str, tuple[str, ...]] | None = None,
) -> ReadingBatch:
    """把 ``indicator_observations`` 行转成 ``MacroReading``（缺发布时钟即不转）。

    逐行规则（任一不满足即进 ``rejected`` 或 ``clock_gaps``，**不**降级猜测）：

    1. ``category`` 必须是 ``macro``（技术指标行即使键名相同也不得混入环境摘要）；
    2. ``indicator_key`` 必须映射到 ``CORE_VALUE_SPECS`` 里的某个 ``series``；
    3. ``value_num`` 必须可数值化，且 ``value_json.state`` 不得是 pending/unavailable；
    4. 该 ``series`` 必须在配置里**声明了单位**（``units``），否则不构造（``unit_not_declared``）；
    5. ``available_at`` 必须来自显式声明字段；缺失 → 记 ``ClockGap``；
    6. ``event_time = observation_ts``、``received_at = inserted_at``；
    7. ``available_at`` 必须落在 ``[event_time, received_at]`` 之间（发布不能早于事实、
       也不能晚于我们收到它的时刻），否则进 ``rejected``。

    第 7 条是真实的完整性检查：生产库里 ``inserted_at`` 常与 ``observation_ts`` 同日，
    若某行的"发布时刻"晚于它自己的入库时刻，那这个时钟一定不是发布时钟。
    """
    mapping = series_keys if series_keys is not None else series_indicator_keys()
    reverse: dict[str, str] = {}
    for series, keys in mapping.items():
        for indicator_key in keys:
            reverse[indicator_key] = series

    readings: list[MacroReading] = []
    rejected: list[dict[str, Any]] = []
    gap_rows: dict[str, list[datetime | None]] = {}
    gap_keys: dict[str, set[str]] = {}
    gap_reasons: dict[str, set[str]] = {}
    rows_read = 0

    for row in rows:
        rows_read += 1
        indicator_key = getattr(row, "indicator_key", None)
        series = reverse.get(indicator_key) if isinstance(indicator_key, str) else None
        event_time = _utc(getattr(row, "observation_ts", None))
        if series is None:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "reason": "series_not_in_environment_spec",
                    "event_time": None if event_time is None else event_time.isoformat(),
                }
            )
            continue
        if getattr(row, "category", None) != MACRO_CATEGORY:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "category_not_macro",
                    "category": getattr(row, "category", None),
                }
            )
            continue
        value = _as_decimal(getattr(row, "value_num", None))
        value_json = getattr(row, "value_json", None)
        state = value_json.get("state") if isinstance(value_json, Mapping) else None
        if value is None:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "value_not_numeric",
                    "value_text": _text(getattr(row, "value_text", None)),
                }
            )
            continue
        if isinstance(state, str) and state in VALUE_STATES_NOT_RELEASED:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "value_state_not_released",
                    "state": state,
                }
            )
            continue
        unit = units.get(series)
        if not unit:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "unit_not_declared",
                }
            )
            continue
        if event_time is None:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "observation_time_missing",
                }
            )
            continue
        received_at = _utc(getattr(row, "inserted_at", None))
        if received_at is None:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "receipt_clock_missing",
                    "event_time": event_time.isoformat(),
                }
            )
            continue

        available_at, declared = publication_clock(value_json)
        if declared is None:
            gap_rows.setdefault(series, []).append(event_time)
            gap_keys.setdefault(series, set()).add(indicator_key)
            gap_reasons.setdefault(series, set()).add(PUBLICATION_CLOCK_UNVERIFIABLE)
            continue
        if available_at is None:
            gap_rows.setdefault(series, []).append(event_time)
            gap_keys.setdefault(series, set()).add(indicator_key)
            gap_reasons.setdefault(series, set()).add("publication_clock_unparsable")
            continue
        if available_at < event_time:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "publication_before_observation",
                    "declared_field": declared,
                    "event_time": event_time.isoformat(),
                    "available_at": available_at.isoformat(),
                }
            )
            continue
        if available_at > received_at:
            rejected.append(
                {
                    "indicator_key": indicator_key,
                    "series": series,
                    "reason": "publication_after_receipt",
                    "declared_field": declared,
                    "available_at": available_at.isoformat(),
                    "received_at": received_at.isoformat(),
                }
            )
            continue

        source = _text(getattr(row, "source_provider", None)) or "unknown_source"
        revision = _text(getattr(row, "source_ref", None))
        readings.append(
            MacroReading(
                series=series,
                value=value,
                unit=unit,
                event_time=event_time,
                available_at=available_at,
                received_at=received_at,
                source=source,
                source_revision=revision,
            )
        )

    clock_gaps = tuple(
        ClockGap(
            series=series,
            reason=sorted(gap_reasons[series])[0],
            rows=len(gap_rows[series]),
            latest_event_time=max(
                (item for item in gap_rows[series] if item is not None), default=None
            ),
            indicator_keys=tuple(sorted(gap_keys[series])),
        )
        for series in sorted(gap_rows)
    )
    readings.sort(key=lambda item: (item.series, *item.sort_key()))
    return ReadingBatch(
        readings=tuple(readings),
        clock_gaps=clock_gaps,
        rejected=tuple(rejected),
        rows_read=rows_read,
        series_requested=tuple(sorted(mapping)),
    )


# ---------------------------------------------------------------------------
# macro_event_calendar → EventRecord
# ---------------------------------------------------------------------------


def _calendar_reference_period(row: Any, scheduled_at: datetime) -> tuple[str, str]:
    """统计期：优先从 ``title`` 的 ``(YYYY-MM)`` 显式解析，否则退化为日期并标注口径。"""
    title = _text(getattr(row, "title", None)) or ""
    match = _REFERENCE_PERIOD_PATTERN.search(title)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}", "title_year_month"
    return scheduled_at.date().isoformat(), "scheduled_at_date"


def event_records_from_calendar(rows: Iterable[Any]) -> EventBatch:
    """把 ``macro_event_calendar`` 行转成 ``EventRecord``（排期恒可用，发布值需时钟）。

    - 排期事实：``event_time = scheduled_at``，``available_at = received_at = created_at``。
      排期在**入库那一刻**才为本系统所知，所以用入库时钟作为"可知时刻"是**保守**方向
      （绝不会让未来才排定的会议提前出现在历史 as_of 里）。
    - 发布值：只有 ``payload_json`` 里带显式发布时钟时才随 ``values`` 下发；否则
      ``role="schedule"``（无值），并把该行记进 ``values_withheld``——时间线随后会以
      ``pending_release`` 表达"该发布了但无法证明值在何时可知"，**不填假数值**。
    """
    records: list[EventRecord] = []
    rejected: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    rows_read = 0

    for row in rows:
        rows_read += 1
        event_id = _text(getattr(row, "event_id", None))
        event_time = _utc(getattr(row, "scheduled_at", None))
        received_at = _utc(getattr(row, "created_at", None)) or _utc(
            getattr(row, "updated_at", None)
        )
        publisher = _text(getattr(row, "provider_key", None))
        subject = _text(getattr(row, "country_code", None)) or "US"
        metric = _text(getattr(row, "event_key", None))
        if event_id is None or event_time is None or received_at is None:
            rejected.append({"event_id": event_id, "reason": "calendar_clock_or_id_missing"})
            continue
        if publisher is None or metric is None:
            rejected.append({"event_id": event_id, "reason": "calendar_identity_missing"})
            continue

        reference_period, period_source = _calendar_reference_period(row, event_time)
        payload = getattr(row, "payload_json", None)
        available_at, declared = publication_clock(payload)
        values: dict[str, Decimal | None] = {}
        role = "schedule"
        if declared is not None and available_at is not None and available_at <= received_at:
            values = {
                "actual": _as_decimal(getattr(row, "actual_value_num", None)),
                "consensus": _as_decimal(getattr(row, "consensus_value_num", None)),
                "previous": _as_decimal(getattr(row, "previous_value_num", None)),
            }
            role = "release"
        reference: dict[str, Any] = {}
        if role != "release" and any(
            getattr(row, name, None) is not None
            for name in ("actual_value_num", "consensus_value_num", "previous_value_num")
        ):
            # 只有**没能进入 values** 的行才需要参考值通道：有发布时钟的行已经作为
            # 正式发布值下发，再标"发布时间待核"就是自相矛盾。
            withheld.append(
                {
                    "event_id": event_id,
                    "event_key": metric,
                    "reason": PUBLICATION_CLOCK_UNVERIFIABLE,
                    "has_actual": getattr(row, "actual_value_num", None) is not None,
                }
            )
            # 2026-11-21（Codex 复核）：归档里确实有已公布值（如 ISM Services
            # 2026-10 = 52.3），只是缺发布时钟。按 C54 不能把当前入库/抓取时刻
            # 倒填成历史可知时刻，所以它**不进 values**、不参与 PIT 回放；
            # 但它可以作为**现期参考读数**如实展示，并标明发布时间待核。
            #
            # 两者是不同的数据身份：values 回答"某时点已可知什么"，
            # reference 回答"来源给了什么值、但我们不知道它何时可知"。
            actual_value = _as_decimal(getattr(row, "actual_value_num", None))
            if actual_value is not None:
                reference = {
                    "reference_value": str(actual_value),
                    "reference_unit": CALENDAR_EVENT_UNITS.get(metric),
                    "reference_period": reference_period,
                    "reference_clock": PUBLICATION_CLOCK_UNVERIFIABLE,
                }

        context = {
            "calendar_event_id": event_id,
            "calendar_status": _text(getattr(row, "status", None)) or "unknown",
            "importance": _text(getattr(row, "importance", None)) or "unknown",
            "reference_period_source": period_source,
        }
        # 目录里的 ``title`` 是人类可读名称（如 "US CPI (2026-01)"）。此前未进入
        # 时间线条目，前端只能显示 ``macro_release|bls|GLOBAL|2026-10|us_ppi|...``
        # 这种机器键（2026-11-18 用户截图）。事件身份键仍是机器身份的权威来源，
        # title 只作为展示标签——缺 title 时回显 event_key，不编造名称。
        if reference:
            context.update(reference)
        display_title = _text(getattr(row, "title", None))
        if display_title:
            context["display_title"] = display_title
        country = _text(getattr(row, "country_code", None))
        if country:
            context["country_code"] = country
        try:
            records.append(
                macro_event(
                    publisher=publisher,
                    subject=subject,
                    reference_period=reference_period,
                    metric=metric,
                    source_id="macro_event_calendar",
                    source_record_id=event_id,
                    role=role,
                    event_time=event_time,
                    # 排期可知时刻 = 入库时刻；发布值缺时钟时同样用它（保守，不冒险）。
                    available_at=available_at if role == "release" else received_at,
                    received_at=received_at,
                    unit=CALENDAR_EVENT_UNITS.get(metric),
                    values=values,
                    context=context,
                )
            )
        except EventError as error:
            rejected.append(
                {
                    "event_id": event_id,
                    "event_key": metric,
                    "publisher": publisher,
                    "reason": getattr(error, "code", str(error)),
                }
            )

    records.sort(key=lambda item: (item.event_time, item.available_at, item.key))
    return EventBatch(
        records=tuple(records),
        rejected=tuple(rejected),
        rows_read=rows_read,
        values_withheld=tuple(withheld),
    )


# ---------------------------------------------------------------------------
# market_events → 媒体参考（role="news"）
# ---------------------------------------------------------------------------


def news_references_from_market_events(
    rows: Iterable[Any],
    *,
    asset: str,
    as_of: datetime,
    limit: int = DEFAULT_NEWS_LIMIT,
) -> NewsBatch:
    """把 ``market_events`` 新闻行归一成 ``EventRecord(role="news")`` 参考。

    身份口径（**机构是事实所有者，抓取通道不算机构**）：

    - ``publisher = row.source``（The Block / Decrypt / Federal Reserve Press …）；
    - ``source_id = payload_json.source_id``（``crypto.theblock.rss`` 之类抓取通道）；
    - ``subject = asset``（来自 ``market_event_instruments`` 的**已见证**标的链接，
      不是从标题猜）；
    - ``reference_period = ts_event 的 UTC 日期``（可验证形式，避免跨期错配）；
    - ``identity = event_id``（每条报道是独立参考，不冒充同一事件的多源重复）。

    ``as_of`` 之后发布或之后才收到的行直接排除（G-D03），计入 ``excluded_after_as_of``。
    """
    cutoff = _utc(as_of)
    if cutoff is None:
        raise ValueError("as_of must be a timezone-aware datetime")
    references: list[NewsReference] = []
    rejected: list[dict[str, Any]] = []
    excluded = 0
    rows_read = 0

    for row in rows:
        rows_read += 1
        event_id = _text(getattr(row, "event_id", None))
        payload = getattr(row, "payload_json", None)
        event_time = _utc(getattr(row, "ts_event", None))
        received_at = _utc(getattr(row, "ts_ingest", None)) or _utc(
            getattr(row, "created_at", None)
        )
        if event_id is None or event_time is None or received_at is None:
            rejected.append({"event_id": event_id, "reason": "news_clock_or_id_missing"})
            continue
        channel = _text(payload.get("source_id")) if isinstance(payload, Mapping) else None
        declared_published, _declared_key = publication_clock(payload)
        available_at = declared_published or event_time
        if event_time > cutoff or available_at > cutoff or received_at > cutoff:
            excluded += 1
            continue
        if received_at < available_at:
            rejected.append(
                {
                    "event_id": event_id,
                    "reason": "received_before_available",
                    "available_at": available_at.isoformat(),
                    "received_at": received_at.isoformat(),
                }
            )
            continue
        publisher = _text(getattr(row, "source", None))
        if publisher is None:
            rejected.append({"event_id": event_id, "reason": "publisher_missing"})
            continue
        try:
            record = EventRecord(
                event_type="news",
                publisher=publisher,
                subject=asset,
                reference_period=event_time.date().isoformat(),
                identity=event_id,
                source_id=channel or "market_events",
                source_record_id=event_id,
                role="news",
                event_time=event_time,
                available_at=available_at,
                received_at=received_at,
            )
        except EventError as error:
            rejected.append(
                {
                    "event_id": event_id,
                    "publisher": publisher,
                    "reason": getattr(error, "code", str(error)),
                }
            )
            continue
        references.append(
            NewsReference(
                record=record,
                event_id=event_id,
                category=_text(getattr(row, "category", None)) or "unknown",
                title=_text(getattr(row, "title", None)) or "",
            )
        )

    references.sort(key=lambda item: (item.record.event_time, item.event_id), reverse=True)
    return NewsBatch(
        references=tuple(references[:limit]),
        rejected=tuple(rejected),
        excluded_after_as_of=excluded,
        rows_read=rows_read,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# 覆盖层：发布时钟不可核验 → 只改缺失原因，不改数值/可用态
# ---------------------------------------------------------------------------


def apply_publication_clock_overlay(
    payload: dict[str, Any], *, clock_gaps: Mapping[str, ClockGap]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """把"有观测但无可核验发布时钟"的缺失原因写清楚（幂等、只收紧不放宽）。

    ``market_context`` 只能看到"没有可用读数"，于是给出 ``no_reading_for_series``——
    那会被误读成"库里没有数据"。本层把**只**因缺发布时钟而缺失的值改写为
    :data:`PUBLICATION_CLOCK_UNVERIFIABLE`，并保证：

    - ``value`` 恒为 ``None``、``availability`` 仍为 ``missing``（绝不升级成 ready/stale）；
    - ``risk_action="tighten_only"``、``trigger_eligible=False``；
    - 只影响 ``clock_gaps`` 里列出的序列，其他缺失原因原样保留。

    返回 ``(payload, report)``；``report`` 记录被改写的键，便于审计与断言。
    """
    patched: list[dict[str, Any]] = []
    specs = {spec.key: spec for spec in CORE_VALUE_SPECS}
    environment = payload.get("environment")
    if not isinstance(environment, dict):
        return payload, {"patched_keys": [], "skipped": "environment_missing"}

    for group in environment.get("groups", ()):
        for bucket in ("core_values", "folded_values"):
            for item in group.get(bucket) or ():
                if not isinstance(item, dict):
                    continue
                spec = specs.get(item.get("key"))
                if spec is None:
                    continue
                gap = next(
                    (clock_gaps[series] for series in spec.series if series in clock_gaps), None
                )
                if gap is None:
                    continue
                if item.get("availability") != "missing":
                    # ready/stale 一律不动：覆盖层只解释缺失，不否定已有结论。
                    continue
                if item.get("value") is not None:  # pragma: no cover — 防御性不变量
                    continue
                item["missing_reason"] = gap.reason
                item["missing_detail"] = (
                    f"series={gap.series}; rows={gap.rows}; "
                    f"indicator_keys={list(gap.indicator_keys)}; "
                    "no declared publication clock; inserted_at is receipt, not publication"
                )
                item["blocked_reasons"] = [f"environment_{gap.reason}"]
                item["risk_action"] = "tighten_only"
                item["trigger_eligible"] = False
                patched.append(
                    {
                        "key": item.get("key"),
                        "series": gap.series,
                        "bucket": bucket,
                        "reason": gap.reason,
                    }
                )

    environment["publication_clock_gaps"] = [gap.as_dict() for gap in clock_gaps.values()]
    return payload, {"patched_keys": patched, "patched_count": len(patched)}


def _context_availability(environment: Mapping[str, Any]) -> str:
    """块级可用态：取**最坏**状态，只用 ``AvailabilityState`` 既有词汇。

    不用 ``environment.status`` 原样当 ``availability``：``partial`` 不是合同里的可用态
    （``schemas.trading_workspace.AvailabilityState`` 只有 ready/stale/missing/
    unavailable/not_applicable）。块级"ready"意味着**全部**默认核心值都在新鲜度预算内；
    只要有核心值缺失/未接入，块级就是 "missing"（原状态保留在
    ``environment.status`` 与 ``coverage_status``，信息不丢）。
    """
    status = environment.get("status")
    if status == "ok":
        return "ready"
    ready = environment.get("ready_keys") or ()
    stale = environment.get("stale_keys") or ()
    missing = environment.get("missing_or_unavailable_keys") or ()
    if not missing and (ready or stale):
        return "stale"
    return "missing"


# ---------------------------------------------------------------------------
# 组装：market_context 纯函数 + 适配层证据
# ---------------------------------------------------------------------------


def build_context_payload(
    *,
    asset: str,
    horizon: str,
    as_of: datetime,
    readings: ReadingBatch,
    events: EventBatch,
    news: NewsBatch,
    impact_rules: Sequence[AssetImpactRule] = (),
    instrument_id: str | None = None,
    include_folded_values: bool = False,
    include_full_timeline: bool = False,
) -> dict[str, Any]:
    """构建工作区环境上下文响应（三组摘要 + 时间线 + 适配层证据）。

    纯函数：``build_market_context`` 负责口径与时钟，本函数只做三件事——调用它、
    应用发布时钟覆盖层、把"数据是怎么来的/哪些被挡住"写成 ``adapter`` 块。
    """
    payload = build_market_context(
        readings.readings,
        events.records,
        asset=asset,
        horizon=horizon,
        as_of=as_of,
        instrument_id=instrument_id,
        impact_rules=impact_rules,
        include_folded_values=include_folded_values,
        include_full_timeline=include_full_timeline,
    )
    gaps = {gap.series: gap for gap in readings.clock_gaps}
    payload, overlay = apply_publication_clock_overlay(payload, clock_gaps=gaps)
    environment = payload.get("environment", {})
    gaps_out: list[str] = []
    if readings.clock_gaps:
        gaps_out.append(PUBLICATION_CLOCK_UNVERIFIABLE)
    if events.values_withheld:
        gaps_out.append("calendar_release_values_withheld")
    if events.rejected:
        gaps_out.append("event_records_rejected")
    if news.rejected:
        gaps_out.append("news_references_rejected")

    if readings.clock_gaps and not readings.readings:
        macro_status = "no_verifiable_publication_clock"
    elif readings.clock_gaps:
        macro_status = "partial"
    elif readings.readings:
        macro_status = "ok"
    else:
        macro_status = "no_observations"

    payload["adapter"] = {
        "version": ADAPTER_VERSION,
        "publication_clock_rule": (
            "available_at 只来自显式声明字段 "
            f"{list(PUBLICATION_CLOCK_KEYS)}（或 provenance.<block>.<field>）；"
            "observation_ts 是事实时刻、inserted_at 是接收时刻，两者都不得冒充发布时刻。"
        ),
        "macro": {**readings.as_dict(), "status": macro_status},
        "events": events.as_dict(),
        "news": news.as_dict(),
        "overlay": overlay,
        "impact_rules_registered": len(impact_rules),
        "impact_rules_note": (
            "本适配层不发明经济学结论：未登记 AssetImpactRule 时 asset_conditionals.impacts "
            "为空，相关事件只进 unmapped_event_keys（透明缺口）。"
        ),
    }
    payload["availability"] = _context_availability(environment)
    payload["coverage_status"] = environment.get("status")
    payload["gaps"] = gaps_out
    payload["versions"] = {
        "adapter": ADAPTER_VERSION,
        "market_context": payload.get("context_version"),
        "derivation": payload.get("derivation_version"),
        "events": payload.get("event_schema_version"),
    }
    payload["summary_budget"] = {
        "core_values_per_group": CORE_VALUES_PER_GROUP,
        "events": EVENT_SUMMARY_LIMIT,
        "news_references": news.limit,
        "full_timeline_requested": bool(include_full_timeline),
    }
    payload["digest_basis"] = "adapter_final_payload_v1"
    # 摘要必须最后算：``digest_payload`` 排除自身字段，其余字段全部参与。
    payload["adapter_digest"] = digest_payload(payload)
    return payload


# ---------------------------------------------------------------------------
# 只读加载（端点唯一入口；不抓源、不写库）
# ---------------------------------------------------------------------------


async def load_macro_readings(
    session: AsyncSession,
    *,
    as_of: datetime,
    per_key_limit: int = 5,
) -> ReadingBatch:
    """读库内宏观观测（``indicator_observations``），不抓任何外部源。

    每个候选 ``indicator_key`` 走既有仓储方法 ``list_indicator_observations``，
    因此沿用其 provenance 过滤（legacy 日历 stub 被挡在最新行排序之前）。
    SQL 侧只按 ``observation_ts <= as_of`` 取数；``inserted_at > as_of`` 的行交给
    ``market_context`` 用 ``reading_received_after_as_of`` 明确拒绝。
    """
    repository = MarketRepository(session)
    units = declared_units()
    mapping = series_indicator_keys()
    rows: list[IndicatorObservation] = []
    for candidates in mapping.values():
        for indicator_key in candidates:
            rows.extend(
                await repository.list_indicator_observations(
                    indicator_key=indicator_key, end_ts=as_of, limit=per_key_limit
                )
            )
    return macro_readings_from_observations(rows, units=units, series_keys=mapping)


async def load_calendar_events(
    session: AsyncSession,
    *,
    as_of: datetime,
    lookback_days: int = 30,
    forward_days: int = 60,
    limit: int = 400,
) -> EventBatch:
    """读 ``macro_event_calendar`` 的排期/发布事实（窗口外由 ``market_context`` 再收窄）。"""
    stmt = (
        select(MacroEventCalendar)
        .where(MacroEventCalendar.scheduled_at >= as_of - timedelta(days=lookback_days))
        .where(MacroEventCalendar.scheduled_at <= as_of + timedelta(days=forward_days))
        .where(MacroEventCalendar.created_at <= as_of)
        .order_by(MacroEventCalendar.scheduled_at)
        .limit(limit)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return event_records_from_calendar(rows)


async def load_news_references(
    session: AsyncSession,
    *,
    instrument_id: str,
    asset: str,
    as_of: datetime,
    limit: int = DEFAULT_NEWS_LIMIT,
) -> NewsBatch:
    """读该标的**已见证链接**的媒体参考（``market_event_instruments`` 联表）。"""
    stmt = (
        select(MarketEvent)
        .join(
            MarketEventInstrument,
            MarketEventInstrument.event_id == MarketEvent.event_id,
        )
        .where(MarketEventInstrument.instrument_id == instrument_id)
        .where(MarketEvent.ts_event <= as_of)
        .where(MarketEvent.ts_ingest <= as_of)
        .order_by(desc(MarketEvent.ts_event), desc(MarketEvent.event_id))
        .limit(limit)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return news_references_from_market_events(rows, asset=asset, as_of=as_of, limit=limit)
