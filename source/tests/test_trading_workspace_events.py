"""W3-A / P06.1 测试：事件身份、跨源去重/修订、预期差与资产适用性（G-A10）。

覆盖任务卡 W3-A-p06.1 验收项（分母固定、逐条可复现）：

- **事件身份唯一**：日历排期 / 新闻引用 / 发布值三条通道得到**同一事件键**；
  发布机构是事实所有者（BLS），抓取通道（forex_factory / investing_calendar /
  bls_curated）进入 ``source_id`` 而不进键；用通道当机构被显式拒绝。
- **去重与修订**（G-A10「登记重复事件正确归并 100%，独立事件误合并 0 次」）：
  fixture 里 8 条重复上报全部归并（归并率 100%），4 条独立事件 0 误合并；
  修订追加版本、旧版本仍在、``version_at`` 按当时可知时钟回放。
- **预期差**：同统计期/单位/口径才相减；跨期、跨单位、跨口径、公布后"预期"、
  as_of 早于发布、同快照冲突全部 0 数字输出；历史不足/零方差只给原始差；
  标准化用样本标准差手算核对（ddof=1）。
- **可知时钟**：``available_at`` 可早于 ``event_time``（排期）；
  ``received_at >= available_at`` 强制；公布后数据不泄漏到公布前。
- **时区**：美东 08:30（EDT）→ 12:30 UTC、夏令时切换前后换算、春季缺口与秋季
  重叠的显式拒绝/flod 选择。
- **资产适用性**：COT 统计日 vs 公布日；财报盘前/盘后 + 当地交易日；解锁阶段
  混淆 0 次（计划量不当卖压、可售与交易所存入不重复相加）；宏观影响逐资产单列。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.services.trading_workspace.events import (
    EARNINGS_SESSIONS,
    EVENT_SCHEMA_VERSION,
    EVENT_TYPES,
    KEY_VERSION,
    STANDARDIZED_MIN_HISTORY,
    SURPRISE_NOTES,
    SURPRISE_VERSION,
    AssetApplicabilityError,
    AssetImpactBook,
    AssetImpactRule,
    EventClockError,
    EventIdentityError,
    EventMergeError,
    EventRecord,
    EventValueError,
    Expectation,
    PriceReaction,
    SupplyStage,
    SurpriseSample,
    asset_impacts,
    compare_surprise,
    cot_report,
    cot_statistical_date,
    earnings_release,
    event_key,
    event_uid,
    macro_event,
    macro_event_key,
    merge_events,
    news_reference,
    normalize_publisher,
    normalize_reference_period,
    parse_event_key,
    stage_is_sell_pressure,
    summarize_unlock,
    to_utc,
    token_unlock,
)

D = Decimal

NOW = datetime(2026, 10, 14, 15, 0, tzinfo=UTC)
# 2026-09 CPI 的排定发布时刻（美东 08:30 EDT = 12:30 UTC）。
RELEASE_AT = datetime(2026, 10, 14, 12, 30, tzinfo=UTC)
PRIOR_DAY = RELEASE_AT - timedelta(days=5)
CP_KEY = macro_event_key(
    publisher="BLS", subject="US", reference_period="2026-09", metric="us_core_cpi_mom"
)


def _release(
    actual: str | None,
    *,
    source_id: str = "bls_curated",
    source_record_id: str = "release-1",
    available_at: datetime = RELEASE_AT,
    received_at: datetime | None = None,
    unit: str = "percentage_points",
    caliber: str = "mom/SA",
    reference_period: str = "2026-09",
    metric: str = "us_core_cpi_mom",
    revision_label: str | None = None,
    publisher: str = "BLS",
) -> object:
    return macro_event(
        publisher=publisher,
        subject="US",
        reference_period=reference_period,
        metric=metric,
        source_id=source_id,
        source_record_id=source_record_id,
        role="release",
        event_time=RELEASE_AT,
        available_at=available_at,
        received_at=received_at or available_at,
        unit=unit,
        caliber=caliber,
        values={} if actual is None else {"actual": D(actual)},
        revision_label=revision_label,
    )


def _schedule(
    *,
    source_id: str = "forex_factory",
    source_record_id: str = "cal-1",
    available_at: datetime = PRIOR_DAY,
    reference_period: str = "2026-09",
) -> object:
    return macro_event(
        publisher="BLS",
        subject="GLOBAL",  # 直写规范值，验证与 "US" 归一到同一身份
        reference_period=reference_period,
        metric="us_core_cpi_mom",
        source_id=source_id,
        source_record_id=source_record_id,
        role="schedule",
        event_time=RELEASE_AT,
        available_at=available_at,
        received_at=available_at + timedelta(minutes=1),
    )


# ---------------------------------------------------------------------------
# 0. 版本与口径声明
# ---------------------------------------------------------------------------


def test_versions_and_notes_are_explicit():
    assert EVENT_SCHEMA_VERSION == "trading-workspace-events-v1"
    assert KEY_VERSION == "event-key-v1"
    assert SURPRISE_VERSION == "event-surprise-v1"
    # 标准化门槛必须是正数：0 门槛等于「不算历史就标准化」。
    assert STANDARDIZED_MIN_HISTORY >= 2
    for key in ("identity", "dedupe", "pre_release", "standardization", "raw_difference", "clock"):
        assert SURPRISE_NOTES.get(key), f"SURPRISE_NOTES[{key!r}] must document the policy"
    # 已知通道不能当发布机构，这条必须写在文档里（否则后人会重新引入双身份）。
    assert "source_id" in SURPRISE_NOTES["identity"]
    assert "not_proven" in SURPRISE_NOTES["pre_release"]
    assert "只输出原始差" in SURPRISE_NOTES["standardization"]


def test_supply_stages_cover_all_seven_and_pressure_only_after_sellable():
    assert [stage.value for stage in SupplyStage] == [
        "planned",
        "committed",
        "claimed",
        "unstaking",
        "sellable",
        "exchange_deposit",
        "absorbed",
    ]
    pressure = {stage.value for stage in SupplyStage if stage_is_sell_pressure(stage)}
    assert pressure == {"sellable", "exchange_deposit"}


# ---------------------------------------------------------------------------
# 1. 事件身份：日历 / 新闻 / 发布值引用同一事件（同事件重复展示 0 次）
# ---------------------------------------------------------------------------


def test_schedule_news_and_release_share_one_event_key():
    release = _release("0.3")
    schedule = _schedule()
    news = news_reference(
        target_key=CP_KEY,
        referenced_event_time=RELEASE_AT,
        source_id="crypto.cointelegraph.markets",
        source_record_id="news-1",
        published_at=RELEASE_AT + timedelta(minutes=20),
        received_at=RELEASE_AT + timedelta(minutes=21),
    )
    assert release.key == schedule.key == news.key == CP_KEY
    assert release.uid == schedule.uid == news.uid
    merged = merge_events([release, schedule, news])
    # 三条通道 ⇒ 一个事件，0 次重复展示。
    assert len(merged.events) == 1
    assert merged.events[0].roles == ("news", "release", "schedule")
    assert merged.events[0].record_count == 3


def test_publisher_aliases_normalize_to_one_owner_but_channels_do_not():
    for spelling in (
        "BLS",
        "bls.gov",
        "U.S. Bureau of Labor Statistics",
        "  bureau of labor   statistics ",
    ):
        assert normalize_publisher(spelling) == "bls"
    # 抓取通道不是事实所有者：当成机构会造出第二个身份，结构上拒绝。
    for channel in ("forex_factory", "investing_calendar", "bls_curated", "trading_economics"):
        with pytest.raises(EventIdentityError):
            normalize_publisher(channel)


def test_macro_subject_us_and_global_are_the_same_identity():
    us = macro_event_key(
        publisher="BLS", subject="US", reference_period="2026-09", metric="us_core_cpi_mom"
    )
    global_ = macro_event_key(
        publisher="bls", subject="GLOBAL", reference_period="2026-09", metric="us_core_cpi_mom"
    )
    assert us == global_ == CP_KEY
    # 新闻/财报标的**不做**国家→全局映射：AAPL 与 US 不能互相归一。
    assert parse_event_key(_release("0.1").key).subject == "GLOBAL"


def test_event_key_components_and_uid_are_stable_and_parsable():
    parts = parse_event_key(CP_KEY)
    assert (parts.event_type, parts.publisher, parts.subject) == ("macro_release", "bls", "GLOBAL")
    assert (parts.reference_period, parts.identity) == ("2026-09", "us_core_cpi_mom")
    # 内容寻址：同一键跨进程得到同一 uid，且不含时间戳。
    assert event_uid(CP_KEY) == event_uid(CP_KEY) != event_uid(CP_KEY.replace("2026-09", "2026-08"))
    assert event_uid(CP_KEY).startswith("evt-") and len(event_uid(CP_KEY)) == 36
    with pytest.raises(EventIdentityError):
        parse_event_key("macro_release|bls|GLOBAL|2026-09")
    with pytest.raises(EventIdentityError):
        parse_event_key("|bls|GLOBAL|2026-09|us_core_cpi_mom")


def test_reference_period_normalization_covers_five_verifiable_forms():
    assert normalize_reference_period("2026-9") == "2026-09"
    assert normalize_reference_period("2026/09/30") == "2026-09-30"
    assert normalize_reference_period("2026-Q3") == "2026-Q3"
    assert normalize_reference_period("2026w5") == "2026-W05"
    assert normalize_reference_period("2026") == "2026"
    # 无法验证的期间一律拒绝：自然语言月份会制造跨期配对风险。
    for bad in ("September 2026", "2026-13", "2026-02-30", "2026-Q5", "2026-W54", ""):
        with pytest.raises(EventIdentityError):
            normalize_reference_period(bad)


def test_unknown_event_type_and_identity_are_rejected():
    with pytest.raises(EventIdentityError):
        event_key(
            event_type="rumour",
            publisher="bls",
            subject="US",
            reference_period="2026-09",
            identity="x",
        )
    with pytest.raises(EventIdentityError):
        macro_event_key(publisher="BLS", subject="US", reference_period="2026-09", metric="  ")
    assert EVENT_TYPES == {
        "macro_release",
        "cot_report",
        "earnings_release",
        "token_unlock",
        "news",
    }


# ---------------------------------------------------------------------------
# 2. 跨源去重与修订（G-A10 归并率 100% / 误合并 0）
# ---------------------------------------------------------------------------


def test_duplicate_fixture_merge_rate_one_and_no_false_merge():
    """8 条重复上报全部归并为 1 个版本；4 个独立事件互不合并。"""
    duplicates = [
        _release(
            "0.3",
            source_record_id=f"copy-{index}",
            received_at=RELEASE_AT + timedelta(minutes=index),
        )
        for index in range(8)
    ]
    # 书写精度不同但数值相同（0.30 ≡ 0.3）：仍是同一内容状态，不得因此新增版本。
    duplicates.append(
        _release(
            "0.30", source_record_id="copy-precision", received_at=RELEASE_AT + timedelta(minutes=9)
        )
    )
    independents = [
        _release("0.1", source_record_id="aug", reference_period="2026-08"),
        _release("0.4", source_record_id="jul", reference_period="2026-07"),
        # 同一统计期的 y/y 是不同事件身份，不能被压成一条。
        _release("2.9", source_record_id="cpi-yoy", metric="us_core_cpi_yoy", caliber="yoy/NSA"),
        # 同一事件但不同单位/口径不足以拆身份，但这里是不同 metric ⇒ 独立事件。
        _release("0.2", source_record_id="ppi", metric="us_ppi_mom"),
    ]
    merged = merge_events(duplicates + independents)
    assert len(merged.events) == 5  # 1 个重复事件 + 4 个独立事件
    assert merged.record_count == 13
    assert merged.content_record_count == 13
    assert merged.version_count == 5
    assert merged.duplicate_record_count == 8
    # 「登记重复事件正确归并 100%」：所有重复上报都折进已有版本。
    assert merged.duplicate_merge_rate == D(1)
    # merge_rate 是 6 位小数的**上报指标**（1 - 5/13），不是决策输入。
    assert merged.merge_rate == D("0.615385")
    # 「独立事件误合并 0 次」：每个独立事件各自成一个事件，键各不相同。
    keys = [event.key for event in merged.events]
    assert len(keys) == len(set(keys)) == 5
    # 3 条事件共享 2026-09 统计期（cpi m/m、cpi y/y、ppi m/m），但身份不同 ⇒ 不合并。
    periods = sorted(event.reference_period for event in merged.events)
    assert periods.count("2026-09") == 3
    identities = {event.identity for event in merged.events if event.reference_period == "2026-09"}
    assert identities == {"us_core_cpi_mom", "us_core_cpi_yoy", "us_ppi_mom"}


def test_revision_appends_version_and_keeps_old_version():
    first = _release("0.3", source_record_id="v1")
    revised = _release(
        "0.2",
        source_record_id="v2",
        available_at=datetime(2026, 11, 10, 12, 30, tzinfo=UTC),
        received_at=datetime(2026, 11, 10, 12, 40, tzinfo=UTC),
        revision_label="rev-2",
    )
    merged = merge_events([first, revised])
    event = merged.events[0]
    assert len(event.versions) == 2 and event.revision_count == 1
    # append-only：旧版本仍在，且内容未被覆盖。
    assert event.versions[0].value("actual") == D("0.3")
    assert event.latest.value("actual") == D("0.2")
    # 按当时可知时钟回放：修订前的 as_of 只能看到初版。
    assert event.version_at(datetime(2026, 10, 20, tzinfo=UTC)).value("actual") == D("0.3")
    assert event.version_at(datetime(2026, 11, 15, tzinfo=UTC)).value("actual") == D("0.2")
    # 早于任何版本可知时刻 ⇒ None（不是 0、不是最新值）。
    assert event.version_at(datetime(2026, 10, 1, tzinfo=UTC)) is None


def test_revision_label_allows_true_revert_to_old_value():
    """来源显式标版本时，「改回旧值」是真实修订而不是陈旧重发。"""
    records = [
        _release("0.3", source_record_id="a", revision_label="r1"),
        _release(
            "0.2",
            source_record_id="b",
            revision_label="r2",
            available_at=datetime(2026, 11, 10, tzinfo=UTC),
            received_at=datetime(2026, 11, 10, tzinfo=UTC),
        ),
        _release(
            "0.3",
            source_record_id="c",
            revision_label="r3",
            available_at=datetime(2026, 12, 10, tzinfo=UTC),
            received_at=datetime(2026, 12, 10, tzinfo=UTC),
        ),
    ]
    event = merge_events(records).events[0]
    assert [version.revision_label for version in event.versions] == ["r1", "r2", "r3"]
    assert [version.value("actual") for version in event.versions] == [D("0.3"), D("0.2"), D("0.3")]


def test_revision_label_with_two_contents_is_rejected():
    records = [
        _release("0.3", source_record_id="a", revision_label="r1"),
        _release("0.2", source_record_id="b", revision_label="r1"),
    ]
    with pytest.raises(EventMergeError):
        merge_events(records)


def test_same_source_record_id_cannot_point_to_two_events():
    records = [
        _release("0.3", source_record_id="same"),
        _release("0.1", source_record_id="same", reference_period="2026-08"),
    ]
    with pytest.raises(EventMergeError):
        merge_events(records)


def test_news_reference_does_not_create_a_content_version():
    release = _release("0.3")
    news = news_reference(
        target_key=CP_KEY,
        referenced_event_time=RELEASE_AT,
        source_id="crypto.theblock.rss",
        source_record_id="n-1",
        published_at=RELEASE_AT + timedelta(minutes=5),
        received_at=RELEASE_AT + timedelta(minutes=6),
    )
    event = merge_events([release, news]).events[0]
    # 新闻不定义内容：版本仍只有 1 个，新闻只挂在 references。
    assert len(event.versions) == 1
    assert len(event.references) == 1
    assert event.revision_count == 0
    assert event.latest.value("actual") == D("0.3")
    assert event.record_count == 2


def test_merge_is_order_independent_and_replayable():
    records = [
        _release("0.3", source_record_id="a"),
        _schedule(),
        _release(
            "0.2",
            source_record_id="b",
            revision_label="r2",
            available_at=datetime(2026, 11, 10, tzinfo=UTC),
            received_at=datetime(2026, 11, 10, tzinfo=UTC),
        ),
    ]
    forward = merge_events(records)
    backward = merge_events(list(reversed(records)))
    assert forward.events[0].to_payload() == backward.events[0].to_payload()
    assert [v.fingerprint for v in forward.events[0].versions] == [
        v.fingerprint for v in backward.events[0].versions
    ]


def test_merge_rejects_non_record_input():
    with pytest.raises(TypeError):
        merge_events(["not-a-record"])


# ---------------------------------------------------------------------------
# 3. 可知时钟（available_at 可早于 event_time；received_at >= available_at）
# ---------------------------------------------------------------------------


def test_schedule_available_at_may_precede_event_time():
    schedule = _schedule()
    assert schedule.available_at < schedule.event_time
    assert schedule.role == "schedule"
    # 排期先于事件可知是正常事实，不是「未来信息」。
    event = merge_events([schedule]).events[0]
    version = event.version_at(PRIOR_DAY + timedelta(minutes=5))
    assert version is not None and version.event_time == RELEASE_AT


def test_received_at_before_available_at_is_rejected():
    with pytest.raises(EventClockError):
        _release("0.3", available_at=RELEASE_AT, received_at=RELEASE_AT - timedelta(seconds=1))


def test_naive_datetimes_are_rejected_not_assumed_utc():
    with pytest.raises(EventClockError):
        macro_event(
            publisher="BLS",
            subject="US",
            reference_period="2026-09",
            metric="us_core_cpi_mom",
            source_id="s",
            source_record_id="r",
            role="release",
            event_time=datetime(2026, 10, 14, 12, 30),  # naive
            available_at=RELEASE_AT,
            received_at=RELEASE_AT,
        )


def test_published_and_received_basis_are_distinct_clocks():
    """来源发布时钟已到、但本系统尚未收到 ⇒ received 基准仍不得使用。"""
    published = datetime(2026, 11, 10, 12, 30, tzinfo=UTC)
    received = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
    revised = _release(
        "0.2",
        source_record_id="rev",
        available_at=published,
        received_at=received,
        revision_label="rev-2",
    )
    event = merge_events([_release("0.3", source_record_id="first"), revised]).events[0]
    probe = datetime(2026, 11, 11, tzinfo=UTC)
    assert event.version_at(probe, basis="received").value("actual") == D("0.3")
    assert event.version_at(probe, basis="published").value("actual") == D("0.2")
    with pytest.raises(EventValueError):
        event.version_at(probe, basis="guessed")


# ---------------------------------------------------------------------------
# 4. 时区转换（时间区转换错误 0 次）
# ---------------------------------------------------------------------------


def test_us_eastern_release_time_converts_across_dst_boundaries():
    # 夏令时期间（EDT, UTC-4）：08:30 → 12:30 UTC。
    assert to_utc(datetime(2026, 10, 14, 8, 30), "America/New_York") == RELEASE_AT
    # 冬令时期间（EST, UTC-5）：08:30 → 13:30 UTC。
    assert to_utc(datetime(2026, 12, 10, 8, 30), "America/New_York") == datetime(
        2026, 12, 10, 13, 30, tzinfo=UTC
    )
    # 2026-03-08 春季前进：01:30 EST / 02:30 不存在 / 03:30 EDT。
    assert to_utc(datetime(2026, 3, 8, 1, 30), "America/New_York") == datetime(
        2026, 3, 8, 6, 30, tzinfo=UTC
    )
    assert to_utc(datetime(2026, 3, 8, 3, 30), "America/New_York") == datetime(
        2026, 3, 8, 7, 30, tzinfo=UTC
    )


def test_dst_gap_is_rejected_and_overlap_requires_explicit_fold():
    with pytest.raises(EventClockError):
        to_utc(datetime(2026, 3, 8, 2, 30), "America/New_York")  # 不存在的墙上时间
    with pytest.raises(EventClockError):
        to_utc(datetime(2026, 11, 1, 1, 30), "America/New_York")  # 出现两次
    assert to_utc(datetime(2026, 11, 1, 1, 30), "America/New_York", fold=0) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    )
    assert to_utc(datetime(2026, 11, 1, 1, 30), "America/New_York", fold=1) == datetime(
        2026, 11, 1, 6, 30, tzinfo=UTC
    )


def test_to_utc_rejects_tz_aware_local_input_and_unknown_zone():
    aware = datetime(2026, 10, 14, 8, 30, tzinfo=UTC)
    with pytest.raises(EventClockError):
        to_utc(aware, "America/New_York")
    with pytest.raises(EventClockError):
        to_utc(datetime(2026, 10, 14, 8, 30), "Mars/Olympus_Mons")


# ---------------------------------------------------------------------------
# 5. 预期差（A10）：配对条件与降级
# ---------------------------------------------------------------------------


def _expectation(
    value: str = "0.2",
    *,
    key: str = CP_KEY,
    unit: str = "percentage_points",
    caliber: str = "mom/SA",
    known_at: datetime = PRIOR_DAY,
    source_published_at: datetime | None = None,
    basis: str = "vendor_estimate",
    provider: str = "forex_factory_feed",
    vintage: str = "v1",
) -> Expectation:
    return Expectation(
        key=key,
        value=D(value),
        unit=unit,
        caliber=caliber,
        basis=basis,
        provider=provider,
        known_at=known_at,
        source_published_at=source_published_at,
        vintage=vintage,
    )


def test_paired_surprise_uses_exact_decimal_difference():
    result = compare_surprise(_release("0.3"), [_expectation()], as_of=NOW)
    assert result.status == "paired"
    assert result.actual_value == D("0.3") and result.selected.value == D("0.2")
    assert result.raw_difference == D("0.1")
    assert result.pre_release_basis == "system_observed"
    assert result.formula_version == SURPRISE_VERSION
    # 无历史样本 ⇒ 只给原始差，标准化为 None 且原因明确。
    assert result.standardized is None
    assert result.standardization_status == "insufficient_history"
    assert result.to_payload()["raw_difference"] == "0.1"


def test_negative_surprise_sign_is_preserved():
    result = compare_surprise(_release("0.1"), [_expectation("0.3")], as_of=NOW)
    assert result.raw_difference == D("-0.2")
    assert str(result.to_payload()["raw_difference"]) == "-0.2"


@pytest.mark.parametrize(
    "expectation,expected_status",
    [
        (
            _expectation(
                key=macro_event_key(
                    publisher="BLS",
                    subject="US",
                    reference_period="2026-08",
                    metric="us_core_cpi_mom",
                )
            ),
            "period_mismatch",
        ),
        (_expectation(unit="percent"), "unit_mismatch"),
        (_expectation(caliber="mom/NSA"), "caliber_mismatch"),
        (_expectation(known_at=RELEASE_AT + timedelta(minutes=1)), "expectation_not_pre_release"),
    ],
)
def test_unusable_expectations_produce_no_number(expectation, expected_status):
    result = compare_surprise(_release("0.3"), [expectation], as_of=NOW)
    assert result.status == expected_status
    # 「无匹配不算预期差」：三个数字字段必须全部为空。
    assert result.raw_difference is None
    assert result.standardized is None
    assert result.selected is None


def test_cross_period_expectation_is_recorded_as_rejection_not_silently_dropped():
    august = _expectation(
        key=macro_event_key(
            publisher="BLS", subject="US", reference_period="2026-08", metric="us_core_cpi_mom"
        )
    )
    result = compare_surprise(_release("0.3"), [august], as_of=NOW)
    assert result.status == "period_mismatch"
    assert [rejection.reason for rejection in result.rejected] == ["period_mismatch"]
    assert result.rejected[0].expectation.key != CP_KEY


def test_no_expectation_and_missing_actual_value_degrade_explicitly():
    assert compare_surprise(_release("0.3"), [], as_of=NOW).status == "no_expectation"
    missing = compare_surprise(_release(None), [_expectation()], as_of=NOW)
    assert missing.status == "missing_actual_value"
    assert missing.raw_difference is None


def test_actual_not_known_yet_never_leaks_into_pre_release_decision():
    """as_of 早于发布：不得输出任何差值，只报状态与可知时刻。"""
    result = compare_surprise(
        _release("0.3"), [_expectation()], as_of=RELEASE_AT - timedelta(minutes=1)
    )
    assert result.status == "actual_not_known_yet"
    assert result.raw_difference is None and result.standardized is None
    assert result.actual_known_at == RELEASE_AT


def test_price_reaction_is_type_incompatible_with_expectation():
    reaction = PriceReaction(
        key=CP_KEY,
        released_at=RELEASE_AT,
        observed_at=RELEASE_AT + timedelta(hours=1),
        close_before=D("60000"),
        close_after=D("61000"),
    )
    with pytest.raises(TypeError):
        compare_surprise(_release("0.3"), [reaction], as_of=NOW)
    with pytest.raises(EventClockError):
        PriceReaction(
            key=CP_KEY,
            released_at=RELEASE_AT,
            observed_at=RELEASE_AT - timedelta(seconds=1),
            close_before=D("60000"),
            close_after=D("61000"),
        )


def test_source_reported_basis_requires_a_pre_release_publisher_clock():
    # 系统是发布后才收到的，但来源确实在事件前公布 ⇒ 可算 source_reported。
    from_source = _expectation(
        known_at=RELEASE_AT + timedelta(minutes=2),
        source_published_at=RELEASE_AT - timedelta(days=2),
    )
    result = compare_surprise(_release("0.3"), [from_source], as_of=NOW)
    assert result.status == "paired"
    assert result.pre_release_basis == "source_reported"
    assert result.raw_difference == D("0.1")


def test_expectation_known_after_as_of_is_excluded():
    late = _expectation(known_at=NOW + timedelta(minutes=1))
    result = compare_surprise(_release("0.3"), [late], as_of=NOW)
    assert result.status == "expectation_not_pre_release"
    assert [rejection.reason for rejection in result.rejected] == ["known_after_as_of"]


def test_conflicting_consensus_at_same_snapshot_is_not_resolved_by_ordering():
    first = _expectation("0.2", vintage="a")
    second = _expectation("0.3", vintage="a")  # 同 provider/同快照、不同值
    result = compare_surprise(_release("0.5"), [first, second], as_of=NOW)
    assert result.status == "conflicting_consensus"
    assert result.raw_difference is None


def test_same_provider_reobservation_does_not_manufacture_votes():
    early = _expectation("0.2", known_at=PRIOR_DAY)
    rerun = _expectation("0.2", known_at=PRIOR_DAY + timedelta(hours=6))
    result = compare_surprise(_release("0.3"), [early, rerun], as_of=NOW)
    assert result.status == "paired"
    # 同 provider 同证明路径只保留最新一版：alternatives 里没有重复投票。
    assert result.selected is rerun
    assert result.alternatives == ()


def test_standardization_matches_hand_computed_sample_stddev():
    history = [
        SurpriseSample("percentage_points", "mom/SA", D(value))
        for value in ("0.1", "-0.1", "0.05", "-0.05", "0.2", "-0.2", "0.15", "-0.15")
    ]
    result = compare_surprise(_release("0.3"), [_expectation()], as_of=NOW, history=history)
    assert result.status == "paired" and result.raw_difference == D("0.1")
    # 手算：mean=0，sum(x^2)=0.15，样本方差=0.15/7，std=sqrt(0.15/7)≈0.146385…
    # z = 0.1/0.146385… ≈ 0.6831300510639732
    assert result.standardization_status == "standardized"
    assert result.history_sample_size == 8
    assert result.standardized is not None
    assert abs(result.standardized - D("0.6831300510639732")) < D("1e-15")


def test_standardization_needs_enough_history_and_skips_other_calibers():
    seven = [
        SurpriseSample("percentage_points", "mom/SA", D("0.1") * index) for index in range(1, 8)
    ]
    short = compare_surprise(_release("0.3"), [_expectation()], as_of=NOW, history=seven)
    assert short.standardized is None
    assert short.standardization_status == "insufficient_history"
    assert short.history_sample_size == 7
    # 口径不同（yoy/NSA）的历史样本不计入本口径样本数。
    mixed = seven + [SurpriseSample("percentage_points", "yoy/NSA", D("0.1")) for _ in range(5)]
    result = compare_surprise(_release("0.3"), [_expectation()], as_of=NOW, history=mixed)
    assert result.history_sample_size == 7
    assert result.standardization_status == "insufficient_history"


def test_zero_variance_history_only_yields_raw_difference():
    flat = [
        SurpriseSample("percentage_points", "mom/SA", D("0"))
        for _ in range(STANDARDIZED_MIN_HISTORY)
    ]
    result = compare_surprise(_release("0.3"), [_expectation()], as_of=NOW, history=flat)
    assert result.standardized is None
    assert result.standardization_status == "zero_variance"
    assert result.raw_difference == D("0.1")


def test_expectation_rejects_non_decimal_values_and_unknown_basis():
    with pytest.raises(TypeError):
        Expectation(
            key=CP_KEY,
            value=0.2,
            unit="pp",
            caliber="mom/SA",
            basis="vendor_estimate",
            provider="p",
            known_at=PRIOR_DAY,
        )
    with pytest.raises(EventIdentityError):
        _expectation(basis="post_release_price_reaction")


def test_min_history_below_two_is_rejected():
    with pytest.raises(EventValueError):
        compare_surprise(_release("0.3"), [_expectation()], as_of=NOW, min_history=1)


# ---------------------------------------------------------------------------
# 6. 资产适用性：COT / 财报 / 解锁 / 跨资产
# ---------------------------------------------------------------------------


def test_cot_keeps_statistical_date_and_publication_date_separate():
    statistical = date(2026, 10, 6)  # 周二统计日
    published = datetime(2026, 10, 9, 19, 30, tzinfo=UTC)  # 周五 15:30 ET 公布
    record = cot_report(
        contract="GOLD",
        report_category="managed_money_net",
        statistical_date=statistical,
        publication_at=published,
        received_at=published + timedelta(minutes=10),
        source_id="cftc",
        source_record_id="2026-10-06",
        values={"net_pct_of_oi": D("23.5")},
    )
    assert cot_statistical_date(record) == statistical
    assert record.event_time == datetime(2026, 10, 6, tzinfo=UTC)
    # 公布日必须晚于统计日：可知时刻不是统计日。
    assert record.available_at == published
    assert record.available_at > record.event_time
    assert record.context["statistical_date"] == "2026-10-06"
    event = merge_events([record]).events[0]
    # 统计日当天不可知，公布前 1 秒也不可知。
    assert event.version_at(datetime(2026, 10, 6, 12, tzinfo=UTC)) is None
    assert event.version_at(published - timedelta(seconds=1)) is None
    # 公布时刻来源已发布，但本系统 10 分钟后才收到：received 基准要等到收到为止。
    assert event.version_at(published) is None
    assert event.version_at(published, basis="published") is not None
    assert event.version_at(published + timedelta(minutes=10)) is not None


def test_cot_publication_must_be_strictly_after_statistical_date():
    same_day = datetime(2026, 10, 6, 0, 0, tzinfo=UTC)
    with pytest.raises(EventClockError):
        cot_report(
            contract="GOLD",
            report_category="managed_money_net",
            statistical_date=date(2026, 10, 6),
            publication_at=same_day,
            received_at=same_day,
            source_id="cftc",
            source_record_id="x",
            values={"net_pct_of_oi": D("1")},
        )
    with pytest.raises(EventIdentityError):
        cot_report(
            contract="GOLD",
            report_category="managed_money_net",
            statistical_date=datetime(2026, 10, 6, tzinfo=UTC),
            publication_at=datetime(2026, 10, 9, tzinfo=UTC),
            received_at=datetime(2026, 10, 9, tzinfo=UTC),
            source_id="cftc",
            source_record_id="x",
            values={},
        )


def test_cot_statistical_date_reader_rejects_other_event_types():
    with pytest.raises(AssetApplicabilityError):
        cot_statistical_date(_release("0.3"))


def test_earnings_keeps_session_and_local_trading_date():
    # 2026-10-29 美东 16:30（EDT）= 20:30 UTC，属于盘后。
    post = earnings_release(
        issuer="Apple Inc.",
        instrument="AAPL",
        fiscal_period="2026-Q3",
        session="post_market",
        reported_at=datetime(2026, 10, 29, 20, 30, tzinfo=UTC),
        received_at=datetime(2026, 10, 29, 20, 31, tzinfo=UTC),
        source_id="sec_edgar",
        source_record_id="aapl-2026q3",
    )
    assert post.session == "post_market"
    assert post.context["session"] == "post_market"
    assert post.context["trading_date"] == "2026-10-29"
    assert post.context["exchange_timezone"] == "America/New_York"

    # 2026-11-30 美东 07:00（EST）= 12:00 UTC，属于盘前；UTC 日期仍是 11-30。
    pre = earnings_release(
        issuer="Apple Inc.",
        instrument="AAPL",
        fiscal_period="2026-Q4",
        session="pre_market",
        reported_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
        received_at=datetime(2026, 11, 30, 12, 1, tzinfo=UTC),
        source_id="sec_edgar",
        source_record_id="aapl-2026q4",
    )
    assert pre.session == "pre_market"
    assert pre.context["trading_date"] == "2026-11-30"


def test_earnings_session_must_match_local_clock():
    base = dict(
        issuer="Apple Inc.",
        instrument="AAPL",
        fiscal_period="2026-Q3",
        source_id="sec_edgar",
        source_record_id="aapl",
    )
    # 盘后却报在 09:00 ET → 拒绝。
    with pytest.raises(AssetApplicabilityError):
        earnings_release(
            session="post_market",
            reported_at=datetime(2026, 10, 29, 13, 0, tzinfo=UTC),
            received_at=datetime(2026, 10, 29, 13, 1, tzinfo=UTC),
            **base,
        )
    # 盘前却报在 11:00 ET → 拒绝。
    with pytest.raises(AssetApplicabilityError):
        earnings_release(
            session="pre_market",
            reported_at=datetime(2026, 10, 29, 15, 0, tzinfo=UTC),
            received_at=datetime(2026, 10, 29, 15, 1, tzinfo=UTC),
            **base,
        )
    # 盘中却报在 17:00 ET → 拒绝。
    with pytest.raises(AssetApplicabilityError):
        earnings_release(
            session="during_hours",
            reported_at=datetime(2026, 10, 29, 21, 0, tzinfo=UTC),
            received_at=datetime(2026, 10, 29, 21, 1, tzinfo=UTC),
            **base,
        )


def test_earnings_rejects_unknown_session_and_missing_session():
    base = dict(
        issuer="Apple Inc.",
        instrument="AAPL",
        fiscal_period="2026-Q3",
        reported_at=datetime(2026, 10, 29, 20, 30, tzinfo=UTC),
        received_at=datetime(2026, 10, 29, 20, 31, tzinfo=UTC),
        source_id="sec_edgar",
        source_record_id="aapl",
    )
    with pytest.raises(AssetApplicabilityError):
        earnings_release(session="after_hours", **base)
    with pytest.raises(AssetApplicabilityError):
        earnings_release(session=None, **base)
    assert EARNINGS_SESSIONS == {"pre_market", "during_hours", "post_market"}


def _unlock(stage: str, quantity: str, available_at: datetime, *, record_id: str = "u-1"):
    return token_unlock(
        project="Tokenomist",
        asset="HYPE",
        unlock_period="2026-12",
        allocation="core_contributors",
        stage=stage,
        event_time=datetime(2026, 12, 1, tzinfo=UTC),
        available_at=available_at,
        received_at=available_at + timedelta(minutes=1),
        quantity=D(quantity),
        source_id="tokenomist",
        source_record_id=record_id,
    )


def test_unlock_stages_are_stored_separately_and_never_added_up():
    event_at = datetime(2026, 12, 1, tzinfo=UTC)
    planned = _unlock("planned", "1000", datetime(2026, 11, 1, tzinfo=UTC), record_id="p")
    sellable = _unlock("sellable", "800", event_at + timedelta(hours=6), record_id="s")
    deposit = _unlock("exchange_deposit", "300", event_at + timedelta(hours=8), record_id="d")
    event = merge_events([planned, sellable, deposit]).events[0]
    assert event.stages == ("exchange_deposit", "planned", "sellable")
    # 阶段推进不是修订。
    assert event.revision_count == 0
    assert event.stage_advance_count == 2

    before = summarize_unlock(event, as_of=datetime(2026, 11, 5, tzinfo=UTC))
    # 计划阶段只有计划量：不得当作卖压（供给阶段混淆 0 次）。
    assert before.planned_quantity == D("1000")
    assert before.sellable_quantity is None
    assert before.additive_supply_quantity is None
    assert before.sell_pressure_basis == "none"
    assert before.planned_only is True

    after = summarize_unlock(event, as_of=datetime(2026, 12, 2, tzinfo=UTC))
    assert after.planned_quantity == D("1000")
    assert after.sellable_quantity == D("800")
    assert after.exchange_deposit_quantity == D("300")
    # 关键：可售口径只取 SELLABLE，交易所存入是可售量的去向，不重复相加。
    assert after.additive_supply_quantity == D("800")
    assert after.sell_pressure_basis == "sellable"


def test_unlock_deposit_only_event_reports_exchange_deposit_basis():
    event_at = datetime(2026, 12, 1, tzinfo=UTC)
    deposit = _unlock("exchange_deposit", "300", event_at + timedelta(hours=2))
    summary = summarize_unlock(
        merge_events([deposit]).events[0], as_of=event_at + timedelta(days=1)
    )
    assert summary.sell_pressure_basis == "exchange_deposit"
    assert summary.additive_supply_quantity == D("300")
    assert summary.sellable_quantity is None


def test_realized_unlock_stage_cannot_be_known_before_the_event():
    event_at = datetime(2026, 12, 1, tzinfo=UTC)
    with pytest.raises(EventClockError):
        _unlock("sellable", "800", event_at - timedelta(days=1))
    # 计划阶段先排期是合法的（available_at < event_time）。
    planned = _unlock("planned", "1000", event_at - timedelta(days=30))
    assert planned.available_at < planned.event_time
    assert planned.role == "schedule"


def test_unlock_requires_stage_and_quantity_and_rejects_stage_on_other_types():
    event_at = datetime(2026, 12, 1, tzinfo=UTC)
    with pytest.raises(AssetApplicabilityError):
        _unlock("claimed_and_sold", "1000", event_at)
    with pytest.raises(AssetApplicabilityError):
        # 数量为 None 的解锁节点：无法区分计划量与可售量，明确拒绝而不是存成空值。
        token_unlock(
            project="P",
            asset="HYPE",
            unlock_period="2026-12",
            allocation="a",
            stage="planned",
            event_time=event_at,
            available_at=event_at - timedelta(days=1),
            received_at=event_at,
            quantity=None,
            source_id="s",
            source_record_id="x",
        )
    # stage 只能出现在解锁事件上：把供给阶段塞进宏观事件必须被拒。
    # （macro_event 是领域构造器，没有 stage 形参；这里直接走 EventRecord 验证守卫。）
    with pytest.raises(AssetApplicabilityError):
        EventRecord(
            event_type="macro_release",
            publisher="BLS",
            subject="US",
            reference_period="2026-09",
            identity="us_core_cpi_mom",
            source_id="s",
            source_record_id="x",
            role="release",
            event_time=RELEASE_AT,
            available_at=RELEASE_AT,
            received_at=RELEASE_AT,
            stage="sellable",
        )
    # session 只能出现在财报事件上。
    with pytest.raises(AssetApplicabilityError):
        EventRecord(
            event_type="macro_release",
            publisher="BLS",
            subject="US",
            reference_period="2026-09",
            identity="us_core_cpi_mom",
            source_id="s",
            source_record_id="y",
            role="release",
            event_time=RELEASE_AT,
            available_at=RELEASE_AT,
            received_at=RELEASE_AT,
            session="post_market",
        )


def test_summarize_unlock_rejects_non_unlock_event():
    with pytest.raises(AssetApplicabilityError):
        summarize_unlock(merge_events([_release("0.3")]).events[0], as_of=NOW)


def test_impact_asset_codes_do_not_inherit_macro_country_alias():
    """资产代码是工具身份，不是事件标的：``US`` 不得被归一成 GLOBAL。"""
    rule = AssetImpactRule(
        event_type="macro_release",
        identity="us_core_cpi_mom",
        channel="real_yield",
        direction="suppresses",
        condition="x",
        assets=("US",),
    )
    assert rule.assets == ("US",)
    assert rule.applies_to("US") is True
    assert rule.applies_to("GLOBAL") is False
    assert rule.applies_to("BTC") is False
    book = asset_impacts("US", merge_events([_release("0.4")]).events, [rule], as_of=NOW)
    assert book.asset == "US"
    # 同一批事件对 GLOBAL 没有任何规则 ⇒ 0 影响（不借用 US 的结论）。
    assert (
        asset_impacts("GLOBAL", merge_events([_release("0.4")]).events, [rule], as_of=NOW).impacts
        == ()
    )


def test_macro_impacts_are_per_asset_and_never_aggregated_into_one_score():
    release = _release("0.4", source_record_id="cpi")
    events = merge_events([release]).events
    rules = [
        AssetImpactRule(
            event_type="macro_release",
            identity="us_core_cpi_mom",
            channel="real_yield",
            direction="suppresses",
            condition="CPI surprise above consensus implies higher real yields",
            assets=("BTC", "ETH"),
        ),
        AssetImpactRule(
            event_type="macro_release",
            identity="us_core_cpi_mom",
            channel="gold_real_yield",
            direction="suppresses",
            condition="real yields up pressure non-yielding assets",
            assets=("XAUT",),
        ),
    ]
    btc = asset_impacts("BTC", events, rules, as_of=NOW)
    xaut = asset_impacts("XAUT", events, rules, as_of=NOW)
    spy = asset_impacts("SPY", events, rules, as_of=NOW)
    assert btc.channels() == ("real_yield",)
    assert xaut.channels() == ("gold_real_yield",)
    # 没有登记规则的资产：0 条影响 + 事件被列为未映射缺口，不继承别的资产结论。
    assert spy.impacts == ()
    assert spy.unmapped_event_keys == (events[0].key,)
    # 影响书**没有**全市场总分字段：方向必须逐资产逐通道。
    assert not hasattr(btc, "total_score") and not hasattr(btc, "overall_direction")
    assert isinstance(btc, AssetImpactBook)
    assert btc.impacts[0].value == D("0.4")
    assert btc.impacts[0].reference_period == "2026-09"


def test_impact_rule_requires_explicit_assets_and_known_direction():
    with pytest.raises(AssetApplicabilityError):
        AssetImpactRule(
            event_type="macro_release",
            identity="us_core_cpi_mom",
            channel="c",
            direction="supports",
            condition="x",
            assets=(),
        )
    with pytest.raises(AssetApplicabilityError):
        AssetImpactRule(
            event_type="macro_release",
            identity="us_core_cpi_mom",
            channel="c",
            direction="bullish",
            condition="x",
            assets=("BTC",),
        )


def test_asset_impact_respects_available_clock():
    release = _release("0.4", source_record_id="cpi")
    events = merge_events([release]).events
    rules = [
        AssetImpactRule(
            event_type="macro_release",
            identity="us_core_cpi_mom",
            channel="real_yield",
            direction="suppresses",
            condition="x",
            assets=("BTC",),
        )
    ]
    pre = asset_impacts("BTC", events, rules, as_of=RELEASE_AT - timedelta(hours=1))
    assert pre.impacts == ()
    assert pre.unmapped_event_keys == (events[0].key,)


# ---------------------------------------------------------------------------
# 7. 反例汇总：G-A10 四类 0 次
# ---------------------------------------------------------------------------


def test_g_a10_zero_counts_are_mechanically_enforced():
    """把四条「0 次」写成可执行断言，而不是只在文档里声明。"""
    # 1) 同事件重复展示 0 次：三通道一条事件。
    merged = merge_events([_release("0.3"), _schedule(), _release("0.3", source_record_id="dup")])
    assert len(merged.events) == 1

    # 2) 跨期预期配对 0 次。
    august_key = macro_event_key(
        publisher="BLS", subject="US", reference_period="2026-08", metric="us_core_cpi_mom"
    )
    cross = compare_surprise(
        _release("0.3"),
        [_expectation(key=august_key)],
        as_of=NOW,
    )
    assert cross.status == "period_mismatch" and cross.raw_difference is None

    # 3) 修订回填 0 次：修订前的 as_of 永远看不到新值。
    revised = _release(
        "0.2",
        source_record_id="rev",
        available_at=datetime(2026, 11, 10, tzinfo=UTC),
        received_at=datetime(2026, 11, 10, tzinfo=UTC),
        revision_label="r2",
    )
    event = merge_events([_release("0.3"), revised]).events[0]
    assert event.version_at(RELEASE_AT + timedelta(days=1)).value("actual") == D("0.3")

    # 4) 供给阶段混淆 0 次：只有计划量时不给可售口径。
    planned = _unlock("planned", "1000", datetime(2026, 11, 1, tzinfo=UTC))
    summary = summarize_unlock(
        merge_events([planned]).events[0], as_of=datetime(2026, 11, 2, tzinfo=UTC)
    )
    assert summary.additive_supply_quantity is None and summary.planned_only
