"""P11 阻断项 #2 接线测试：库记录 → ``market_context`` / ``events`` 输入适配。

**全部数据都是构造的**：本文件不使用 ``runtime/data/trading_system.db`` 的任何行，
也不连接数据库。理由（AGENTS §十二）：验证输入必须可复现、可审计；生产库的行会随
抓取变化，用它断言"缺发布时钟"会让门禁随数据漂移。构造记录按生产库的真实列形状
（``indicator_observations`` / ``macro_event_calendar`` / ``market_events``）建
``SimpleNamespace``，字段名与 ORM 模型逐字对应。

覆盖的硬约束：

1. **缺发布时钟 ⇒ 不标 ready**：``indicator_observations`` 只有 ``observation_ts`` /
   ``inserted_at``，没有来源发布时刻；适配层必须拒绝构造 ``MacroReading``，并把缺失
   原因写成 ``publication_clock_unverifiable``，``value`` 保持 ``None``。
2. **有发布时钟 ⇒ 正常 ready**（反证适配层不是"恒 missing"）：显式声明
   ``published_at`` 的同一行必须产出 ``availability="ready"`` 与真实数值。
3. **机构是事实所有者**：``market_events.source`` 进 ``publisher``，
   ``payload_json.source_id`` 只进 ``source_id``；把抓取通道当机构会被 ``events``
   的键规则拒绝，适配层如实上报而不改写。
4. **按 instrument 过滤**：BTC 不收到股票专属事件；媒体参考只来自
   ``market_event_instruments`` 的已见证链接。
5. **``as_of`` 未来排除**：``observation_ts`` / ``ts_event`` / ``ts_ingest`` /
   ``created_at`` 任一超过 ``as_of`` 的事实不得进入载荷（G-D03）。
6. **≤3 硬断言**：每组核心值 ≤3、事件摘要 ≤3、默认媒体参考 ≤3；
   ``include_full_timeline=True`` 只放宽"完整列表"，不放宽摘要预算。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.trading_workspace import context_adapter as ca
from app.services.trading_workspace.events import AssetImpactRule, macro_event
from app.services.trading_workspace.market_context import (
    CORE_VALUE_SPECS,
    CORE_VALUES_PER_GROUP,
    EVENT_SUMMARY_LIMIT,
)

D = Decimal
AS_OF = datetime(2026, 11, 17, 9, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


# ---------------------------------------------------------------------------
# 构造记录（列名与 app/db/models/market.py 逐字一致）
# ---------------------------------------------------------------------------


def _observation(
    *,
    indicator_key: str = "vix",
    value: str | None = "19.03",
    category: str = "macro",
    event_time: datetime | None = None,
    inserted_at: datetime | None = None,
    value_json: dict | None = None,
    source_provider: str = "fred",
    observation_id: str = "obs-1",
) -> SimpleNamespace:
    return SimpleNamespace(
        observation_id=observation_id,
        indicator_key=indicator_key,
        category=category,
        observation_ts=event_time if event_time is not None else AS_OF - 6 * HOUR,
        inserted_at=inserted_at if inserted_at is not None else AS_OF - 5 * HOUR,
        value_num=None if value is None else D(value),
        value_text=None,
        value_json={} if value_json is None else value_json,
        source_provider=source_provider,
        source_ref=f"{source_provider}:{indicator_key}",
        effective_start_ts=None,
        effective_end_ts=None,
        is_preliminary=False,
    )


def _calendar_row(
    *,
    event_id: str = "mec_cpi_1",
    provider_key: str = "bls",
    event_key: str = "us_cpi",
    title: str = "US CPI (2026-10)",
    scheduled_at: datetime | None = None,
    created_at: datetime | None = None,
    actual: str | None = "2.9",
    consensus: str | None = "2.8",
    previous: str | None = "2.7",
    payload: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        event_id=event_id,
        provider_key=provider_key,
        event_key=event_key,
        country_code="US",
        title=title,
        scheduled_at=scheduled_at if scheduled_at is not None else AS_OF - 3 * DAY,
        actual_value_num=None if actual is None else D(actual),
        consensus_value_num=None if consensus is None else D(consensus),
        previous_value_num=None if previous is None else D(previous),
        importance="high",
        status="released" if actual is not None else "scheduled",
        payload_json={} if payload is None else payload,
        created_at=created_at if created_at is not None else AS_OF - 20 * DAY,
        updated_at=created_at if created_at is not None else AS_OF - 20 * DAY,
    )


def _news_row(
    *,
    event_id: str = "feed-1",
    source: str = "The Block",
    title: str = "SEC approves new spot ETF",
    event_time: datetime | None = None,
    ingest_time: datetime | None = None,
    payload_source_id: str = "crypto.theblock.rss",
    category: str = "regulatory",
) -> SimpleNamespace:
    return SimpleNamespace(
        event_id=event_id,
        category=category,
        title=title,
        summary=None,
        source=source,
        reliability="high",
        ts_event=event_time if event_time is not None else AS_OF - 2 * HOUR,
        ts_ingest=ingest_time if ingest_time is not None else AS_OF - 1 * HOUR,
        payload_json={
            "link": f"https://example.invalid/{event_id}",
            "source_id": payload_source_id,
        },
        created_at=ingest_time if ingest_time is not None else AS_OF - 1 * HOUR,
    )


def _empty_news(limit: int = ca.DEFAULT_NEWS_LIMIT) -> ca.NewsBatch:
    return ca.NewsBatch(
        references=(), rejected=(), excluded_after_as_of=0, rows_read=0, limit=limit
    )


def _build(
    *,
    readings: ca.ReadingBatch | None = None,
    events: ca.EventBatch | None = None,
    news: ca.NewsBatch | None = None,
    asset: str = "BTC",
    as_of: datetime = AS_OF,
    include_full_timeline: bool = False,
    impact_rules: tuple[AssetImpactRule, ...] = (),
) -> dict:
    return ca.build_context_payload(
        asset=asset,
        horizon="daily",
        as_of=as_of,
        readings=readings
        if readings is not None
        else ca.macro_readings_from_observations([], units=ca.declared_units()),
        events=events if events is not None else ca.EventBatch((), (), 0),
        news=news if news is not None else _empty_news(),
        impact_rules=impact_rules,
        instrument_id="btc-usdt-perp",
        include_full_timeline=include_full_timeline,
    )


def _core_values(payload: dict) -> list[dict]:
    return [item for group in payload["environment"]["groups"] for item in group["core_values"]]


# ---------------------------------------------------------------------------
# 1. 缺发布时钟 ⇒ 不标 ready（核心诚实性断言）
# ---------------------------------------------------------------------------


def test_observation_without_publication_clock_is_not_promoted_to_ready():
    """只有 observation_ts / inserted_at：不得构造 MacroReading，不得返回数值。"""
    batch = ca.macro_readings_from_observations(
        [_observation(indicator_key="vix")], units=ca.declared_units()
    )
    assert batch.readings == ()
    assert batch.rows_read == 1
    assert [(gap.series, gap.reason, gap.rows) for gap in batch.clock_gaps] == [
        ("vix", ca.PUBLICATION_CLOCK_UNVERIFIABLE, 1)
    ]

    payload = _build(readings=batch)
    vix = next(item for item in _core_values(payload) if item["key"] == "vix")
    assert vix["availability"] == "missing"
    assert vix["missing_reason"] == ca.PUBLICATION_CLOCK_UNVERIFIABLE
    assert vix["value"] is None
    assert vix["display_value"] is None
    assert vix["trigger_eligible"] is False
    assert vix["risk_action"] == "tighten_only"
    assert payload["availability"] == "missing"
    assert ca.PUBLICATION_CLOCK_UNVERIFIABLE in payload["gaps"]
    # 证据不丢：缺口里带行数与最新观测量时刻
    gaps = payload["adapter"]["macro"]["clock_gaps"]
    assert gaps and gaps[0]["indicator_keys"] == ["vix"]
    assert gaps[0]["latest_event_time"].startswith("2026-11-17T03:00:00")


def test_inserted_at_is_never_used_as_available_at():
    """接收时钟 ≠ 发布时钟：把 inserted_at 当 available_at 会制造"实时宏观"假象。"""
    row = _observation(
        indicator_key="sofr",
        event_time=AS_OF - 10 * DAY,
        inserted_at=AS_OF - 1 * HOUR,
        value_json={},
    )
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert batch.readings == ()
    assert batch.clock_gaps[0].reason == ca.PUBLICATION_CLOCK_UNVERIFIABLE


def test_declared_publication_clock_yields_ready_value():
    """反证：显式声明 published_at 的同一行必须 ready —— 适配层不是"恒 missing"。"""
    published = AS_OF - 4 * HOUR
    row = _observation(
        indicator_key="vix",
        event_time=AS_OF - 6 * HOUR,
        inserted_at=AS_OF - 3 * HOUR,
        value_json={"published_at": published.isoformat()},
    )
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert len(batch.readings) == 1
    reading = batch.readings[0]
    assert reading.series == "vix"
    assert reading.unit == "%" or reading.unit == "index"  # 来自配置声明，不是猜
    assert reading.available_at == published
    assert reading.received_at == AS_OF - 3 * HOUR
    assert batch.clock_gaps == ()

    payload = _build(readings=batch)
    vix = next(item for item in _core_values(payload) if item["key"] == "vix")
    assert vix["availability"] == "ready"
    assert vix["display_value"] == "19.03"
    assert vix["available_at"] == published.isoformat()
    assert vix["trigger_eligible"] is False  # 环境值恒为背景，不构成触发


def test_publication_clock_can_come_from_provenance_block():
    published = AS_OF - 4 * HOUR
    row = _observation(
        indicator_key="hy_oas",
        value="3.4",
        event_time=AS_OF - 6 * HOUR,
        inserted_at=AS_OF - 3 * HOUR,
        value_json={"provenance": {"actual": {"published_at": published.isoformat()}}},
    )
    clock, field = ca.publication_clock(row.value_json)
    assert clock == published
    assert field == "provenance.actual.published_at"
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert len(batch.readings) == 1


@pytest.mark.parametrize(
    ("value_json", "reason"),
    [
        ({"published_at": "not-a-timestamp"}, "publication_clock_unparsable"),
        ({}, ca.PUBLICATION_CLOCK_UNVERIFIABLE),
    ],
)
def test_unusable_publication_clock_is_reported_not_guessed(value_json, reason):
    row = _observation(indicator_key="vix", value_json=value_json)
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert batch.readings == ()
    assert batch.clock_gaps[0].reason == reason


def test_publication_after_receipt_is_rejected():
    """发布时刻晚于本系统收到时刻 ⇒ 时钟自相矛盾，不得当发布时钟用。"""
    row = _observation(
        indicator_key="vix",
        event_time=AS_OF - 6 * HOUR,
        inserted_at=AS_OF - 5 * HOUR,
        value_json={"published_at": (AS_OF - 1 * HOUR).isoformat()},
    )
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert batch.readings == ()
    assert batch.clock_gaps == ()
    assert batch.rejected[0]["reason"] == "publication_after_receipt"


def test_pending_release_state_never_becomes_a_value():
    row = _observation(
        indicator_key="vix",
        value_json={
            "state": "pending_release",
            "published_at": (AS_OF - 4 * HOUR).isoformat(),
        },
    )
    batch = ca.macro_readings_from_observations([row], units=ca.declared_units())
    assert batch.readings == ()
    assert batch.rejected[0]["reason"] == "value_state_not_released"


def test_technical_rows_and_undeclared_units_are_refused():
    technical = _observation(indicator_key="vix", category="technical")
    undeclared = _observation(indicator_key="move_index", value="110")
    units = {key: value for key, value in ca.declared_units().items() if key != "move_index"}
    batch = ca.macro_readings_from_observations([technical, undeclared], units=units)
    reasons = {item["reason"] for item in batch.rejected}
    assert reasons == {"category_not_macro", "unit_not_declared"}
    assert batch.readings == ()


def test_unknown_series_is_rejected_without_guessing():
    batch = ca.macro_readings_from_observations(
        [_observation(indicator_key="adx_14")], units=ca.declared_units()
    )
    assert batch.readings == ()
    assert batch.rejected[0]["reason"] == "series_not_in_environment_spec"


def test_overlay_never_touches_ready_values():
    """覆盖层只解释缺失：已有的 ready 值不得被改写成 missing。"""
    batch = ca.macro_readings_from_observations(
        [
            _observation(
                indicator_key="vix",
                event_time=AS_OF - 6 * HOUR,
                inserted_at=AS_OF - 3 * HOUR,
                value_json={"published_at": (AS_OF - 4 * HOUR).isoformat()},
            ),
            # 同一序列另有缺时钟的行：不得因此把上面那条 ready 值降级
            _observation(
                indicator_key="vix",
                observation_id="obs-2",
                event_time=AS_OF - 12 * HOUR,
                inserted_at=AS_OF - 11 * HOUR,
            ),
        ],
        units=ca.declared_units(),
    )
    assert len(batch.readings) == 1
    assert batch.clock_gaps[0].series == "vix"
    payload = _build(readings=batch)
    vix = next(item for item in _core_values(payload) if item["key"] == "vix")
    assert vix["availability"] == "ready"
    assert vix["missing_reason"] is None


# ---------------------------------------------------------------------------
# 2. as_of 未来排除（G-D03）
# ---------------------------------------------------------------------------


def test_observation_after_as_of_is_excluded():
    """``as_of`` 之后才知道的观测不得进入载荷（G-D03）。

    时钟不变量是 ``event_time <= available_at <= received_at``，因此
    ``event_time > as_of`` 必然推出 ``received_at > as_of``——两条拒绝分支在真实
    数据上不可分；``market_context`` 先按 ``received_at`` 拒绝（更早可知的那条）。
    这里同时构造"事实在未来"和"事实在过去但收到在未来"两种行，断言两者都被排除。
    """
    at = AS_OF
    future_event = _observation(
        indicator_key="vix",
        event_time=at + 1 * HOUR,
        inserted_at=at + 2 * HOUR,
        value_json={"published_at": (at + 1 * HOUR).isoformat()},
    )
    future_receipt = _observation(
        indicator_key="hy_oas",
        observation_id="obs-2",
        event_time=at - 2 * HOUR,
        inserted_at=at + 1 * HOUR,
        value_json={"published_at": (at - 1 * HOUR).isoformat()},
    )
    batch = ca.macro_readings_from_observations(
        [future_event, future_receipt], units=ca.declared_units()
    )
    payload = _build(readings=batch, as_of=at)
    rejected = payload["coverage"]["rejected_readings"]
    reasons = {(item["series"], item["reason"]) for item in rejected}
    assert ("vix", "reading_received_after_as_of") in reasons
    assert ("hy_spread", "reading_received_after_as_of") in reasons
    for item in _core_values(payload):
        if item["key"] in {"vix", "credit_spread"}:
            assert item["value"] is None
            assert item["availability"] in {"missing", "unavailable"}


def test_calendar_event_created_after_as_of_is_excluded():
    """排期在 as_of 之后才入库 ⇒ 当时不可知，不得出现在历史回放里。"""
    at = AS_OF
    row = _calendar_row(
        event_key="us_nfp",
        title="US NFP (2026-11)",
        scheduled_at=at - 1 * DAY,
        created_at=at + 1 * DAY,
    )
    batch = ca.event_records_from_calendar([row])
    payload = _build(events=batch, as_of=at)
    timeline = payload["event_timeline"]
    assert timeline["summary_events"] == []
    assert timeline["total_relevant_events"] == 0


def test_news_after_as_of_is_counted_as_excluded():
    at = AS_OF
    future_time = _news_row(
        event_id="feed-future", event_time=at + 1 * HOUR, ingest_time=at + 2 * HOUR
    )
    future_ingest = _news_row(
        event_id="feed-late", event_time=at - 2 * HOUR, ingest_time=at + 1 * HOUR
    )
    batch = ca.news_references_from_market_events(
        [future_time, future_ingest], asset="BTC", as_of=at
    )
    assert batch.references == ()
    assert batch.excluded_after_as_of == 2
    assert batch.rows_read == 2


def test_basis_news_reference_is_included_before_as_of():
    batch = ca.news_references_from_market_events([_news_row()], asset="BTC", as_of=AS_OF)
    assert len(batch.references) == 1
    reference = batch.references[0]
    assert reference.record.role == "news"
    assert reference.record.available_at == AS_OF - 2 * HOUR
    assert reference.as_dict()["defines_event_content"] is False


# ---------------------------------------------------------------------------
# 3. 事件：机构是事实所有者，通道只进 source_id
# ---------------------------------------------------------------------------


def test_market_event_publisher_is_institution_and_channel_only_source_id():
    batch = ca.news_references_from_market_events([_news_row()], asset="BTC", as_of=AS_OF)
    record = batch.references[0].record
    assert record.publisher == "the_block"
    assert record.source_id == "crypto.theblock.rss"


def test_data_channel_as_publisher_is_rejected_not_renamed():
    """把抓取通道当机构会被 events 键规则拒绝；适配层如实上报，不改写成"像机构"的名字。"""
    batch = ca.news_references_from_market_events(
        [_news_row(source="forex_factory")], asset="BTC", as_of=AS_OF
    )
    assert batch.references == ()
    assert batch.rejected[0]["reason"] == "publisher_is_data_channel_not_owner:forex_factory"


def test_calendar_events_use_platform_as_publisher_and_global_subject():
    batch = ca.event_records_from_calendar(
        [
            _calendar_row(event_id="mec-1", event_key="us_cpi"),
            _calendar_row(
                event_id="mec-2",
                provider_key="federal_reserve",
                event_key="fomc",
                title="FOMC (2026-12)",
                scheduled_at=AS_OF + 5 * DAY,
                actual=None,
                consensus=None,
                previous=None,
            ),
        ]
    )
    assert len(batch.records) == 2
    by_metric = {record.identity: record for record in batch.records}
    assert by_metric["us_cpi"].publisher == "bls"
    assert by_metric["fomc"].publisher == "federal_reserve"
    assert by_metric["us_cpi"].subject == "GLOBAL"  # US → GLOBAL（仅 macro_release）
    assert by_metric["us_cpi"].reference_period == "2026-10"
    assert by_metric["us_cpi"].source_id == "macro_event_calendar"


def test_calendar_release_values_are_withheld_without_publication_clock():
    """日历行有 actual 但无发布时钟：不把值当成"公布后可知"，只下发排期。"""
    batch = ca.event_records_from_calendar([_calendar_row()])
    row = batch.records[0]
    assert row.role == "schedule"
    assert dict(row.values).get("actual") is None
    assert batch.values_withheld[0]["reason"] == ca.PUBLICATION_CLOCK_UNVERIFIABLE
    payload = _build(events=batch)
    entry = payload["event_timeline"]["summary_events"][0]
    assert entry["value_state"] == "scheduled_only"
    assert entry["pending_release"] is True  # 已到发布时刻但无可核验值
    assert entry["values"] == {}


@pytest.mark.parametrize(
    "title",
    [
        "US CPI (2026-10)",
        "美国 CPI（2026-10）",
        "美国 CPI [2026/10]",
    ],
)
def test_reference_period_is_normalized_across_title_scripts_and_brackets(title):
    """全角括号 / 斜杠 / 方括号必须归一到同一统计期。

    生产库里同一统计事实既有英文标题「US CPI (2026-10)」也有中文标题
    「美国 CPI（2026-10）」；若只认半角括号，两者会得到不同的 ``reference_period``，
    于是同一事件被 ``events`` 当成两个身份（跨期配对风险 G-A10）。回归守卫。
    """
    batch = ca.event_records_from_calendar(
        [
            _calendar_row(title=title),
            _calendar_row(event_id="mec_en", title="US CPI (2026-10)"),
        ]
    )
    periods = {record.reference_period for record in batch.records}
    assert periods == {"2026-10"}
    assert len({record.key for record in batch.records}) == 1  # 同一事件键
    assert all(
        dict(record.context)["reference_period_source"] == "title_year_month"
        for record in batch.records
    )


def test_calendar_release_uses_declared_clock_when_present():
    published = AS_OF - 2 * DAY
    batch = ca.event_records_from_calendar(
        [
            _calendar_row(
                payload={"released_at": published.isoformat()},
                created_at=AS_OF - 1 * DAY,
            )
        ]
    )
    row = batch.records[0]
    assert row.role == "release"
    assert row.available_at == published
    assert dict(row.values)["actual"] == D("2.9")
    assert batch.values_withheld == ()


def test_calendar_publication_clock_after_receipt_is_not_trusted():
    """发布时刻晚于入库时刻 ⇒ 该"时钟"不可能是发布时钟，值不下发。"""
    batch = ca.event_records_from_calendar(
        [
            _calendar_row(
                payload={"released_at": (AS_OF - 2 * DAY).isoformat()},
                created_at=AS_OF - 20 * DAY,
            )
        ]
    )
    row = batch.records[0]
    assert row.role == "schedule"
    assert dict(row.values).get("actual") is None
    assert batch.values_withheld[0]["reason"] == ca.PUBLICATION_CLOCK_UNVERIFIABLE


def test_calendar_reference_period_falls_back_to_date_and_is_labelled():
    batch = ca.event_records_from_calendar(
        [_calendar_row(title="US CPI release", scheduled_at=AS_OF - 3 * DAY)]
    )
    row = batch.records[0]
    assert row.reference_period == (AS_OF - 3 * DAY).date().isoformat()
    assert dict(row.context)["reference_period_source"] == "scheduled_at_date"


# ---------------------------------------------------------------------------
# 4. 按 instrument / asset 过滤
# ---------------------------------------------------------------------------


def test_btc_does_not_receive_stock_specific_impacts():
    """只在 assets=("SPY",) 登记的股票专属结论不得出现在 BTC 工作区。"""
    published = AS_OF - 2 * DAY
    record = macro_event(
        publisher="bls",
        subject="US",
        reference_period="2026-10",
        metric="us_cpi",
        source_id="macro_event_calendar",
        source_record_id="mec-1",
        role="release",
        event_time=AS_OF - 3 * DAY,
        available_at=published,
        received_at=AS_OF - 2 * DAY,
        values={"actual": D("2.9")},
    )
    spy_rule = AssetImpactRule(
        event_type="macro_release",
        identity="us_cpi",
        channel="equity_risk_premium",
        direction="suppresses",
        condition="CPI 高于预期时压制估值",
        assets=("SPY",),
    )
    btc_rule = AssetImpactRule(
        event_type="macro_release",
        identity="us_cpi",
        channel="real_yield_pressure",
        direction="suppresses",
        condition="CPI 高于预期推高实际利率",
        assets=("BTC",),
    )
    events = ca.EventBatch(records=(record,), rejected=(), rows_read=1)

    btc_payload = _build(events=events, asset="BTC", impact_rules=(spy_rule, btc_rule))
    channels = [item["channel"] for item in btc_payload["asset_conditionals"]["impacts"]]
    assert channels == ["real_yield_pressure"]
    assert "equity_risk_premium" not in channels

    # 反向：SPY 视图不拿到 BTC 专属通道
    spy_payload = _build(events=events, asset="SPY", impact_rules=(spy_rule, btc_rule))
    spy_channels = [item["channel"] for item in spy_payload["asset_conditionals"]["impacts"]]
    assert spy_channels == ["equity_risk_premium"]


def test_other_asset_news_is_not_referenced_for_btc():
    """媒体库里有 SOL 专属行：BTC 适配只处理已 witness 给 BTC 的行（由 loader 过滤）。"""
    btc_rows = [_news_row(event_id="feed-btc")]
    batch = ca.news_references_from_market_events(btc_rows, asset="BTC", as_of=AS_OF)
    assert all(item.record.subject == "BTC" for item in batch.references)
    # 同一条事实在 ETH 视图里是另一个 subject（身份不跨资产复用）
    eth_batch = ca.news_references_from_market_events(btc_rows, asset="ETH", as_of=AS_OF)
    assert all(item.record.subject == "ETH" for item in eth_batch.references)
    assert eth_batch.references[0].record.key != batch.references[0].record.key


# ---------------------------------------------------------------------------
# 5. ≤3 硬断言（G-U03）
# ---------------------------------------------------------------------------


def test_core_values_per_group_are_at_most_three():
    batch = ca.macro_readings_from_observations([], units=ca.declared_units())
    payload = _build(readings=batch)
    groups = payload["environment"]["groups"]
    assert len(groups) == 3
    for group in groups:
        assert group["core_value_limit"] == CORE_VALUES_PER_GROUP
        assert len(group["core_values"]) <= CORE_VALUES_PER_GROUP
    assert payload["summary_budget"]["core_values_per_group"] == CORE_VALUES_PER_GROUP


def test_event_summary_is_at_most_three_even_with_many_events():
    rows = [
        _calendar_row(
            event_id=f"mec-{index}",
            event_key="us_cpi",
            title=f"US CPI (2026-{index + 1:02d})",
            scheduled_at=AS_OF - index * DAY,
            created_at=AS_OF - 30 * DAY,
        )
        for index in range(1, 8)
    ]
    batch = ca.event_records_from_calendar(rows)
    payload = _build(events=batch, include_full_timeline=True)
    timeline = payload["event_timeline"]
    assert len(timeline["summary_events"]) <= EVENT_SUMMARY_LIMIT
    assert timeline["summary_count"] <= EVENT_SUMMARY_LIMIT
    assert timeline["summary_limit"] == EVENT_SUMMARY_LIMIT
    # 完整列表只有显式参数才下发，且比摘要更全
    assert timeline["all_events"] is not None
    assert len(timeline["all_events"]) >= len(timeline["summary_events"])
    assert payload["summary_budget"]["events"] == EVENT_SUMMARY_LIMIT


def test_default_news_reference_limit_is_three_and_expansion_is_explicit():
    rows = [_news_row(event_id=f"feed-{index}") for index in range(10)]
    default = ca.news_references_from_market_events(rows, asset="BTC", as_of=AS_OF)
    assert default.limit == ca.DEFAULT_NEWS_LIMIT == 3
    assert len(default.references) <= 3
    assert default.truncated is True

    expanded = ca.news_references_from_market_events(
        rows, asset="BTC", as_of=AS_OF, limit=ca.EXPANDED_NEWS_LIMIT
    )
    assert len(expanded.references) > len(default.references)
    assert len(expanded.references) <= ca.EXPANDED_NEWS_LIMIT


# ---------------------------------------------------------------------------
# 6. 无数据 ⇒ missing + 原因（不填零、不空成功）
# ---------------------------------------------------------------------------


def test_no_data_yields_missing_with_reasons_and_no_zero_fill():
    payload = _build()
    assert payload["availability"] == "missing"
    assert "publication_clock_unverifiable" not in payload["gaps"]  # 没有读数就没有该缺口
    for item in _core_values(payload):
        assert item["value"] is None
        assert item["display_value"] is None
        assert item["availability"] in {"missing", "unavailable"}
        assert item["missing_reason"]
    assert payload["event_timeline"]["summary_events"] == []
    assert payload["event_timeline"]["total_relevant_events"] == 0


def test_versions_and_digest_are_present_for_replay():
    payload = _build()
    assert payload["versions"]["adapter"] == ca.ADAPTER_VERSION
    assert payload["versions"]["market_context"]
    assert payload["versions"]["events"]
    assert payload["adapter_digest"] == ca.digest_payload(payload)
    # 同一输入顺序无关 → 同一摘要
    again = _build()
    assert again["adapter_digest"] == payload["adapter_digest"]


def test_adapter_declares_no_fake_live_macro_claim():
    """载荷必须自述"宏观未接入实时"，避免前端把环境块读成实时结论。

    两种现状都要如实区分：库里一个字都没有（``no_observations``）vs 有观测但
    无法证明发布时刻（``no_verifiable_publication_clock``）。两者都不得声称 ready。
    """
    empty = _build()
    assert "realtime_macro_update" in empty["non_claims"]
    assert empty["adapter"]["macro"]["status"] == "no_observations"
    assert empty["availability"] == "missing"

    gapped = _build(
        readings=ca.macro_readings_from_observations(
            [_observation(indicator_key="vix")], units=ca.declared_units()
        )
    )
    assert gapped["adapter"]["macro"]["status"] == "no_verifiable_publication_clock"
    assert gapped["availability"] == "missing"
    assert "inserted_at" in gapped["adapter"]["publication_clock_rule"]
    assert gapped["directional_conclusion"] is None
    assert gapped["trade_permission"] is None


def test_registry_has_exactly_the_declared_core_specs():
    """适配层的序列映射覆盖规格表全部序列（缺一个会让该值恒 missing 且无解释）。"""
    mapping = ca.series_indicator_keys()
    declared = {series for spec in CORE_VALUE_SPECS for series in spec.series}
    assert set(mapping) == declared
    units = ca.declared_units()
    # policy_rate / cpi_yoy / nfp 等核心序列必须在配置里有单位声明
    for series in ("effr", "cpi_yoy", "nfp", "vix", "hy_spread", "dxy"):
        assert series in units
