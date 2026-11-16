"""W3-E / P06.2 测试：三组环境摘要 + 事件时间线（G-U03 / G-A10 / G-D03）。

覆盖任务卡 P06.2 的硬约束，每个"不该发生"的事都以显式断言封死：

G-U03（默认视图预算）
- 三组固定且顺序固定；**每组默认核心值 ≤3**（硬断言，逐组 + 总数）；
- 每个核心值都带 ``value`` / ``unit`` / ``event_time`` / ``available_at`` / ``source``
  / ``availability`` / ``missing_reason`` 七个字段（折叠项字段集合与核心项完全一致——
  折叠不删证据）；
- 工作区事件摘要 ≤3 条；完整列表要显式 ``include_full_timeline=True`` 才下发，
  且展开后``summary_events`` 仍是同一条 ≤3 列表（展开不改变默认预算）；
- 折叠项展开后原值、单位、三元时钟、来源与核心项同样完整。

G-A10（事件身份与逐资产条件解释）
- 事件记录交给 ``events.merge_events`` 合并：同一事实的日历 + 发布值只出现一次；
- BTC 只收到 ``assets=("BTC",)`` 规则里的条件解释；只在 ``assets=("SPY",)`` 登记的
  股票专属结论**不出现**在 BTC 的 impacts / 时间线里（跨资产泄漏 0 次）；
- 未登记规则的事件进 ``unmapped_event_keys``（透明缺口），不继承别的资产结论；
- 没有跨资产总分字段（``asset_conditionals["aggregate_score"] is None``）。

G-D03（可知时钟 / 未来事实混入 0 次）
- ``received_at > as_of`` 的读数被拒（``reading_received_after_as_of``），值不出现；
- ``event_time > as_of`` 的读数被拒（``reading_event_time_after_as_of``）；
- 未来版本的修订不回流：``as_of`` 前的旧版本值 + ``as_of`` 后收到的新版本，
  时间线只显示旧版本，``version`` 与 ``values`` 都是当时的；
- 同一输入不同顺序 → 同一 ``context_digest``（可回放比对）。

缺失 / 过期如实标注（不填零、不冒称当前）
- 无读数 → ``availability="missing"``、``value is None``、有 ``missing_reason``；
- 超龄 → ``availability="stale"``、保留 last-known-good、``trigger_eligible=False``、
  ``risk_action="tighten_only"``；
- 单位不匹配 → ``missing``/``unit_mismatch``，不静默按同单位解读；
- 未接入来源（MOVE）→ ``unavailable``/``source_not_integrated``，且不进默认视图；
- 净流动性缺一腿 → ``missing``，**不做部分相减**（结果不是"少的那个数"）；
- 动量缺回看历史 → ``missing``，返回值不是 0。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import AvailabilityState
from app.services.trading_workspace.events import (
    AssetImpactRule,
    EventClockError,
    macro_event,
    macro_event_key,
    merge_events,
)
from app.services.trading_workspace.market_context import (
    CORE_VALUE_SPECS,
    CORE_VALUES_PER_GROUP,
    DERIVED_MAX_LEG_SKEW_SECONDS,
    ENVIRONMENT_GROUPS,
    EVENT_SUMMARY_LIMIT,
    GROUP_LABELS,
    HORIZON_WINDOWS,
    MARKET_CONTEXT_VERSION,
    MOMENTUM_MIN_LOOKBACK_DAYS,
    NET_LIQUIDITY_DERIVATION_ID,
    NON_CLAIMS,
    RISK_ASSET_MOMENTUM_DERIVATION_ID,
    MacroReading,
    MarketContextError,
    build_market_context,
    core_value_table,
    environment_groups,
    event_relevance_rules,
    source_gap_table,
)

D = Decimal

AS_OF = datetime(2026, 11, 17, 9, 0, tzinfo=UTC)
HOUR = 3600

VALUE_FIELDS = (
    "key",
    "group_id",
    "label",
    "role",
    "unit",
    "value",
    "display_value",
    "event_time",
    "available_at",
    "received_at",
    "source",
    "availability",
    "missing_reason",
    "freshness",
    "max_age_seconds",
    "last_known_good",
    "risk_action",
    "trigger_eligible",
    "folded",
    "default_rank",
    "directional_conclusion",
)


def reading(
    series: str,
    value: str,
    unit: str,
    *,
    hours_ago: float = 6,
    source: str = "fred",
    as_of: datetime = AS_OF,
    available_hours_ago: float | None = None,
    source_revision: str | None = None,
) -> MacroReading:
    """构造一条在 ``as_of`` 当时已知的读数（event/available/received 同一时刻）。"""
    event_time = as_of - timedelta(hours=hours_ago)
    available_at = (
        event_time if available_hours_ago is None else as_of - timedelta(hours=available_hours_ago)
    )
    return MacroReading(
        series=series,
        value=D(value),
        unit=unit,
        event_time=event_time,
        available_at=available_at,
        received_at=max(available_at, event_time),
        source=source,
        source_revision=source_revision,
    )


def full_bundle(*, as_of: datetime = AS_OF) -> list[MacroReading]:
    """三组共 9 个核心值的完整读数（全部新鲜）。"""
    return [
        reading("effr", "3.63", "percent", hours_ago=6, as_of=as_of),
        reading("fed_balance_sheet", "6500000", "million_usd", hours_ago=24, as_of=as_of),
        reading("tga", "850000", "million_usd", hours_ago=30, as_of=as_of),
        reading("reverse_repo", "180", "billion_usd", hours_ago=20, as_of=as_of),
        reading("dxy", "121.4", "index", hours_ago=8, as_of=as_of),
        reading("cpi_yoy", "2.8", "percent", hours_ago=24 * 20, as_of=as_of),
        reading("core_cpi_yoy", "3.1", "percent", hours_ago=24 * 20, as_of=as_of),
        reading("nfp", "119", "thousand_persons", hours_ago=24 * 12, as_of=as_of),
        reading("vix", "17.2", "index", hours_ago=10, as_of=as_of),
        reading("hy_spread", "3.85", "%", hours_ago=12, as_of=as_of),
        reading("spy", "640", "index", hours_ago=10, as_of=as_of),
        reading("spy", "610", "index", hours_ago=24 * 30, as_of=as_of),
    ]


def group_by_id(context: dict, group_id: str) -> dict:
    for group in context["environment"]["groups"]:
        if group["group_id"] == group_id:
            return group
    raise AssertionError(f"group missing: {group_id}")


def value_by_key(context: dict, key: str) -> dict:
    for group in context["environment"]["groups"]:
        for item in group["core_values"]:
            if item["key"] == key:
                return item
        for item in group["folded_values"] or ():
            if item["key"] == key:
                return item
    raise AssertionError(f"value missing: {key}")


def btc_impact_rules() -> list[AssetImpactRule]:
    return [
        AssetImpactRule(
            event_type="macro_release",
            identity="us_cpi_yoy",
            channel="real_yield",
            direction="suppresses",
            condition="CPI surprise above consensus implies higher real yields",
            assets=("BTC",),
        ),
        AssetImpactRule(
            event_type="macro_release",
            identity="quarterly_results",
            channel="equity_earnings",
            direction="neutral",
            condition="股票专属：财报不改变加密资产的现金流锚",
            assets=("SPY",),
        ),
    ]


# ---------------------------------------------------------------------------
# 规格表与分组
# ---------------------------------------------------------------------------


def test_three_groups_in_fixed_order_with_labels():
    assert [group.value for group in ENVIRONMENT_GROUPS] == [
        "liquidity_rates",
        "inflation_labor",
        "risk_appetite",
    ]
    assert set(GROUP_LABELS) == set(ENVIRONMENT_GROUPS)
    assert [row["group_id"] for row in environment_groups()] == [
        group.value for group in ENVIRONMENT_GROUPS
    ]


def test_core_values_per_group_never_exceed_three():
    """G-U03 硬约束：默认视图每组 ≤3 个核心值（逐组断言，不靠汇总掩盖）。"""
    declared = environment_groups()
    assert len(declared) == 3
    for group in declared:
        assert group["core_value_limit"] == CORE_VALUES_PER_GROUP
        assert len(group["core_value_keys"]) <= CORE_VALUES_PER_GROUP, group["group_id"]
        assert len(group["core_value_keys"]) == 3, group["group_id"]
        assert group["core_value_keys"] == [
            # rank 1-3 的顺序即默认视图顺序
            spec.key
            for spec in sorted(
                (item for item in CORE_VALUE_SPECS if item.group.value == group["group_id"]),
                key=lambda item: item.default_rank or 0,
            )
            if spec.is_core
        ]
        # 折叠项不是被删除：键名恒下发
        assert group["folded_value_keys"]
        assert not set(group["folded_value_keys"]) & set(group["core_value_keys"])


def test_selected_core_values_match_declared_rationale_table():
    """三组各选了哪些核心值——与任务卡的选值一致，且每个都有 rationale。"""
    expected = {
        "liquidity_rates": ["policy_rate", "net_liquidity", "dollar_index"],
        "inflation_labor": ["cpi_yoy", "core_cpi_yoy", "nfp"],
        "risk_appetite": ["vix", "credit_spread", "risk_asset_momentum"],
    }
    for group in environment_groups():
        assert group["core_value_keys"] == expected[group["group_id"]]


def test_core_value_table_covers_every_spec_with_reason_and_units():
    table = core_value_table()
    assert len(table) == len(CORE_VALUE_SPECS)
    declared = {
        "policy_rate",
        "net_liquidity",
        "dollar_index",
        "sofr",
        "bank_reserves",
        "cpi_yoy",
        "core_cpi_yoy",
        "nfp",
        "unemployment_rate",
        "initial_claims",
        "vix",
        "credit_spread",
        "risk_asset_momentum",
        "ig_spread",
        "financial_conditions",
        "move_index",
    }
    assert {row["key"] for row in table} == declared
    for row in table:
        assert row["rationale"].strip(), row["key"]
        assert row["unit"].strip(), row["key"]
        assert row["series"], row["key"]
        assert row["in_default_view"] is (row["default_rank"] is not None)


def test_derived_specs_declare_versioned_formula_and_legs():
    by_key = {spec.key: spec for spec in CORE_VALUE_SPECS}
    net = by_key["net_liquidity"]
    assert net.derivation == NET_LIQUIDITY_DERIVATION_ID
    assert net.formula == "fed_balance_sheet(USD) - tga(USD) - reverse_repo(USD)"
    assert net.series == ("fed_balance_sheet", "tga", "reverse_repo")
    momentum = by_key["risk_asset_momentum"]
    assert momentum.derivation == RISK_ASSET_MOMENTUM_DERIVATION_ID
    assert momentum.unit == "ratio"
    # level 型不得携带派生公式（口径混淆 0 次）
    for spec in CORE_VALUE_SPECS:
        if spec.role == "level":
            assert spec.derivation is None and spec.formula is None


def test_move_index_is_declared_not_integrated_and_folded():
    gaps = source_gap_table()
    assert [row["key"] for row in gaps] == ["move_index"]
    assert gaps[0]["reason"] == "source_not_integrated"
    group = {row["group_id"]: row for row in environment_groups()}["risk_appetite"]
    assert "move_index" in group["folded_value_keys"]
    assert "move_index" not in group["core_value_keys"]


def test_event_relevance_rules_are_explicit_and_cover_the_four_branches():
    rules = event_relevance_rules()
    assert [row["rule"] for row in rules] == [
        "asset_subject",
        "asset_impact_rule",
        "market_background",
        "not_relevant",
    ]
    assert all(row["condition"].strip() for row in rules)


# ---------------------------------------------------------------------------
# 默认视图预算
# ---------------------------------------------------------------------------


def test_default_view_each_group_has_exactly_three_core_values():
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    environment = context["environment"]
    assert len(environment["groups"]) == 3
    assert environment["core_value_count"] == 9
    assert environment["core_value_limit"] == CORE_VALUES_PER_GROUP
    for group in environment["groups"]:
        assert group["core_value_count"] == 3, group["group_id"]
        assert len(group["core_values"]) == 3, group["group_id"]
        assert group["core_value_count"] <= CORE_VALUES_PER_GROUP
    # 默认视图不下发折叠项的值（只给键名与数量）
    for group in environment["groups"]:
        assert group["folded_values"] is None
        assert group["expanded"] is False
        assert group["folded_count"] == len(group["folded_keys"]) > 0


def test_each_value_carries_unit_clock_and_source():
    """单位与时钟完整性：每个值都有 event_time / available_at / source。"""
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    for group in context["environment"]["groups"]:
        for item in group["core_values"]:
            for field in VALUE_FIELDS:
                assert field in item, (item["key"], field)
            assert item["unit"], item["key"]
            assert item["availability"] in {state.value for state in AvailabilityState}
            if item["availability"] in {"ready", "stale"}:
                assert item["event_time"], item["key"]
                assert item["available_at"], item["key"]
                assert item["received_at"], item["key"]
                assert item["source"], item["key"]
                assert item["value"] is not None
                # 时钟顺序：事实时刻 ≤ 可知时刻 ≤ 收到时刻
                assert (
                    datetime.fromisoformat(item["event_time"])
                    <= datetime.fromisoformat(item["available_at"])
                    <= datetime.fromisoformat(item["received_at"])
                ), item["key"]


def test_full_bundle_marks_every_core_value_ready():
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    assert context["environment"]["status"] == "ok"
    assert context["environment"]["stale_keys"] == []
    assert context["environment"]["missing_or_unavailable_keys"] == []
    for group in context["environment"]["groups"]:
        assert all(item["availability"] == "ready" for item in group["core_values"])


def test_expanded_view_keeps_value_clock_source_for_folded_values():
    """折叠保留原值和来源：展开后的折叠项字段集合与核心项完全一致。"""
    context = build_market_context(
        full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF, include_folded_values=True
    )
    seen = 0
    for group in context["environment"]["groups"]:
        assert group["expanded"] is True
        assert group["evidence_preserved_when_folded"] is True
        assert group["folded_values"] is not None
        assert len(group["folded_values"]) == group["folded_count"]
        for item in group["folded_values"]:
            assert item["folded"] is True
            assert set(item) == set(VALUE_FIELDS) | {
                "display_value",
                "source_unit",
                "unit_conversion",
                "sources",
                "source_revision",
                "missing_detail",
                "source_age_seconds",
                "publication_age_seconds",
                "blocked_reasons",
                "derivation",
                "unit_note",
                "asset_scope",
            }
            seen += 1
    assert seen == 7  # SoFR/准备金 + 失业率/初请 + IG 利差/NFCI/MOVE

    # 展开后核心值仍是 3 个（展开不等于把折叠项塞回默认视图）
    for group in context["environment"]["groups"]:
        assert len(group["core_values"]) == 3


def test_expanded_values_preserve_full_payload_for_available_series():
    bundle = full_bundle() + [
        reading("sofr", "3.70", "percent", hours_ago=7),
        reading("unemployment_rate", "4.2", "percent", hours_ago=24 * 12),
    ]
    context = build_market_context(
        bundle, asset="BTC", horizon="daily", as_of=AS_OF, include_folded_values=True
    )
    sofr = value_by_key(context, "sofr")
    assert sofr["folded"] is True
    assert sofr["availability"] == "ready"
    assert sofr["value"] == D("3.70")
    assert sofr["unit"] == "percent"
    assert sofr["source"] == "fred"
    assert sofr["event_time"] and sofr["available_at"] and sofr["received_at"]


# ---------------------------------------------------------------------------
# 派生值
# ---------------------------------------------------------------------------


def test_net_liquidity_subtracts_legs_on_a_common_usd_base():
    """净流动性 = WALCL − TGA − RRP，三腿按 USD_SCALE 换算到同一基数。"""
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "net_liquidity")
    assert value["availability"] == "ready"
    # 6,500,000 mn − 850,000 mn − 180,000 mn = 5,470,000 mn = 5,470 bn
    assert value["value"] == D("5470")
    assert value["unit"] == "billion_usd"
    derivation = value["derivation"]
    assert derivation["derivation_id"] == NET_LIQUIDITY_DERIVATION_ID
    assert [leg["sign"] for leg in derivation["legs"]] == [1, -1, -1]
    assert [leg["usd_scale"] for leg in derivation["legs"]] == [
        D("1000000"),
        D("1000000"),
        D("1000000000"),
    ]
    # 保守时钟：event_time 取最早腿，available_at 取最晚腿
    legs = derivation["legs"]
    assert value["event_time"] == min(leg["event_time"] for leg in legs)
    assert value["available_at"] == max(leg["available_at"] for leg in legs)


def test_net_liquidity_refuses_partial_subtraction_when_a_leg_is_missing():
    """缺一腿 → missing；绝不把缺失腿当 0 做部分相减。"""
    bundle = [row for row in full_bundle() if row.series != "tga"]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "net_liquidity")
    assert value["availability"] == "missing"
    assert value["value"] is None
    assert value["missing_reason"] == "derived_legs_missing"
    assert "tga" in value["missing_detail"]
    assert "partial_subtraction_refused=True" in value["missing_detail"]
    # 部分相减的数值（6,500,000 − 180,000 = 6,320,000）绝不能出现
    assert context["environment"]["core_value_count"] == 9
    assert "6320" not in str(value)


def test_net_liquidity_rejects_legs_far_apart_in_time():
    bundle = [row for row in full_bundle() if row.series != "reverse_repo"] + [
        reading("reverse_repo", "180", "billion_usd", hours_ago=24 * 30)
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "net_liquidity")
    assert value["availability"] == "missing"
    assert value["missing_reason"] == "derived_legs_time_skew"
    assert value["value"] is None
    assert str(int(DERIVED_MAX_LEG_SKEW_SECONDS / 3600)) in value["missing_detail"]


def test_net_liquidity_rejects_non_usd_leg_unit():
    bundle = [row for row in full_bundle() if row.series != "tga"] + [
        reading("tga", "850", "billion_usd", hours_ago=30)
    ]
    # billion_usd 也是 USD 口径，应当被接受：换一个非 USD 单位来触发拒绝
    ok = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    assert value_by_key(ok, "net_liquidity")["availability"] == "ready"

    bad_bundle = [row for row in full_bundle() if row.series != "tga"] + [
        reading("tga", "850", "percent", hours_ago=30)
    ]
    bad = build_market_context(bad_bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(bad, "net_liquidity")
    assert value["availability"] == "missing"
    assert value["missing_reason"] == "derived_leg_non_usd_unit"


def test_risk_asset_momentum_is_close_to_close_ratio():
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "risk_asset_momentum")
    assert value["availability"] == "ready"
    assert value["unit"] == "ratio"
    # 640 / 610 − 1（20 位精度内）
    assert value["value"].quantize(D("0.000001")) == D("0.049180").quantize(D("0.000001"))
    derivation = value["derivation"]
    assert derivation["derivation_id"] == RISK_ASSET_MOMENTUM_DERIVATION_ID
    assert derivation["lookback_min_days"] == MOMENTUM_MIN_LOOKBACK_DAYS
    assert derivation["lookback"]["value"] == D("610")
    assert derivation["latest"]["value"] == D("640")


def test_risk_asset_momentum_requires_lookback_history_and_never_zero_fills():
    bundle = [row for row in full_bundle() if row.series != "spy"] + [
        reading("spy", "640", "index", hours_ago=10),
        reading("spy", "638", "index", hours_ago=24 * 3),  # 间隔不足 20 天
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "risk_asset_momentum")
    assert value["availability"] == "missing"
    assert value["value"] is None
    assert value["missing_reason"] == "insufficient_lookback_history"
    assert int(MOMENTUM_MIN_LOOKBACK_DAYS) == 20


def test_risk_asset_momentum_refuses_cross_source_splice():
    bundle = [row for row in full_bundle() if row.series != "spy"] + [
        reading("spy", "640", "index", hours_ago=10, source="gateio_rwa"),
        reading("spy", "610", "index", hours_ago=24 * 30, source="fred"),
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "risk_asset_momentum")
    assert value["availability"] == "missing"
    assert value["missing_reason"] == "mixed_source_series"
    assert value["value"] is None


def test_risk_asset_momentum_rejects_non_positive_base():
    bundle = [row for row in full_bundle() if row.series != "spy"] + [
        reading("spy", "640", "index", hours_ago=10),
        reading("spy", "0", "index", hours_ago=24 * 30),
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "risk_asset_momentum")
    assert value["availability"] == "missing"
    assert value["missing_reason"] == "non_positive_base_value"
    assert value["value"] is None


# ---------------------------------------------------------------------------
# 缺失 / 过期（不填零、不冒称当前）
# ---------------------------------------------------------------------------


def test_missing_series_reports_missing_without_zero_fill():
    bundle = [row for row in full_bundle() if row.series not in {"vix", "cpi_yoy"}]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    for key, series in (("vix", "vix"), ("cpi_yoy", "cpi_yoy")):
        value = value_by_key(context, key)
        assert value["availability"] == "missing"
        assert value["value"] is None
        assert value["display_value"] is None
        assert value["missing_reason"] == "no_reading_for_series"
        assert series in value["missing_detail"]
        assert value["source"] is None
        assert value["trigger_eligible"] is False
        # 不含任何"当前值"字段可被误读成 0
        assert value["value"] != 0
        assert "environment_no_reading_for_series" in value["blocked_reasons"]
    assert context["environment"]["status"] == "partial"
    assert set(context["environment"]["missing_or_unavailable_keys"]) == {"vix", "cpi_yoy"}


def test_stale_value_is_kept_as_lkg_but_tightens_permissions():
    bundle = [row for row in full_bundle() if row.series != "vix"] + [
        reading("vix", "17.2", "index", hours_ago=24 * 10)  # 超 4 天预算
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "vix")
    assert value["availability"] == "stale"
    assert value["value"] == D("17.2")  # last-known-good 保留
    assert value["last_known_good"] is True
    assert value["freshness"] == "stale"
    assert value["risk_action"] == "tighten_only"
    assert value["trigger_eligible"] is False
    assert value["blocked_reasons"] == ["environment_value_stale"]
    assert context["environment"]["stale_keys"] == ["vix"]
    assert any("过期" in item for item in context["warnings"])


def test_unit_mismatch_is_missing_not_silently_reinterpreted():
    bundle = [row for row in full_bundle() if row.series != "nfp"] + [
        reading("nfp", "0.119", "million_persons", hours_ago=24 * 12)
    ]
    context = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "nfp")
    assert value["availability"] == "missing"
    assert value["value"] is None
    assert value["missing_reason"] == "unit_mismatch"
    assert "million_persons" in value["missing_detail"]


def test_percent_label_normalization_keeps_the_number():
    """``%`` 与 ``percent`` 是同一数量的两种写法：归一标签、数值不动。"""
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    policy = value_by_key(context, "policy_rate")
    assert policy["value"] == D("3.63")
    assert policy["source_unit"] == "percent"
    assert policy["unit"] == "percent"
    assert policy["unit_conversion"] is None

    # credit_spread 来源配 %（实为百分点）：标签归一为 percentage_point，数值不动
    spread = value_by_key(context, "credit_spread")
    assert spread["value"] == D("3.85")
    assert spread["unit"] == "percentage_point"
    assert spread["unit_conversion"] == {
        "from": "%",
        "to": "percentage_point",
        "factor": "1",
        "kind": "label_normalization",
    }


def test_not_integrated_source_is_unavailable_and_never_ready():
    """MOVE 无结构化通道：恒 unavailable，且即使传了读数也不冒充已接入。"""
    context = build_market_context(
        full_bundle() + [reading("move_index", "95", "index", hours_ago=8)],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        include_folded_values=True,
    )
    value = value_by_key(context, "move_index")
    assert value["availability"] == AvailabilityState.UNAVAILABLE.value
    assert value["value"] is None
    assert value["missing_reason"] == "source_not_integrated"
    assert value["blocked_reasons"] == ["environment_source_not_integrated"]
    assert context["environment"]["source_gaps"][0]["key"] == "move_index"


def test_empty_input_gives_source_unavailable_environment_not_fake_numbers():
    context = build_market_context((), asset="BTC", horizon="weekly", as_of=AS_OF)
    assert context["environment"]["status"] == "source_unavailable"
    assert context["environment"]["ready_keys"] == []
    for group in context["environment"]["groups"]:
        assert group["core_value_count"] == 3
        for item in group["core_values"]:
            assert item["availability"] == "missing"
            assert item["value"] is None
            assert item["missing_reason"] == "no_reading_for_series"
    assert context["event_timeline"]["summary_events"] == []


# ---------------------------------------------------------------------------
# G-D03：as_of 之后可知的一律排除
# ---------------------------------------------------------------------------


def test_future_readings_are_rejected_and_leave_no_value():
    now_visible = reading("vix", "17.2", "index", hours_ago=10)
    future_received = MacroReading(
        series="vix",
        value=D("25.9"),
        unit="index",
        event_time=AS_OF - timedelta(hours=2),
        available_at=AS_OF - timedelta(hours=2),
        received_at=AS_OF + timedelta(hours=1),  # 晚于 as_of 才收到
        source="fred",
    )
    context = build_market_context(
        [now_visible, future_received], asset="BTC", horizon="daily", as_of=AS_OF
    )
    value = value_by_key(context, "vix")
    assert value["value"] == D("17.2")  # 未来读数不得覆盖当时可知值
    assert context["coverage"]["rejected_readings"] == [
        {
            "series": "vix",
            "source": "fred",
            "event_time": future_received.event_time.isoformat(),
            "available_at": future_received.available_at.isoformat(),
            "received_at": future_received.received_at.isoformat(),
            "reason": "reading_received_after_as_of",
        }
    ]
    assert "25.9" not in str(context["environment"]["groups"])


def test_readings_with_future_event_time_are_rejected():
    future_event = MacroReading(
        series="cpi_yoy",
        value=D("9.9"),
        unit="percent",
        event_time=AS_OF + timedelta(days=3),
        available_at=AS_OF + timedelta(days=3),
        received_at=AS_OF + timedelta(days=3),
        source="bls",
    )
    context = build_market_context([future_event], asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "cpi_yoy")
    assert value["value"] is None
    assert value["missing_reason"] == "reading_received_after_as_of"
    assert "9.9" not in str(context["environment"]["groups"])


def test_reading_with_future_event_time_but_known_earlier_is_still_rejected():
    """event_time 在 as_of 之后（即使 available_at 更早）也不得参与当前值。"""
    reading_row = MacroReading(
        series="effr",
        value=D("4.50"),
        unit="percent",
        event_time=AS_OF + timedelta(days=1),
        available_at=AS_OF - timedelta(days=1),  # 排期式"先知道后发生"
        received_at=AS_OF - timedelta(days=1),
        source="fred",
    )
    context = build_market_context([reading_row], asset="BTC", horizon="daily", as_of=AS_OF)
    value = value_by_key(context, "policy_rate")
    assert value["availability"] == "missing"
    assert value["missing_reason"] == "reading_event_time_after_as_of"
    assert value["value"] is None


def test_timeline_excludes_versions_received_after_as_of():
    """修订不回流：as_of 前只看到旧值，as_of 后的新版本不参与当时的时间线。"""
    key = macro_event_key(
        publisher="BLS", subject="US", reference_period="2026-10", metric="us_cpi_yoy"
    )
    scheduled = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-10",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="sched-1",
        role="schedule",
        event_time=AS_OF - timedelta(days=2),
        available_at=AS_OF - timedelta(days=10),
        received_at=AS_OF - timedelta(days=10),
    )
    released = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-10",
        metric="us_cpi_yoy",
        source_id="bls_curated",
        source_record_id="release-1",
        role="release",
        event_time=AS_OF - timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
        unit="percent",
        values={"actual": D("2.8")},
    )
    revised = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-10",
        metric="us_cpi_yoy",
        source_id="bls_curated",
        source_record_id="release-2",
        role="release",
        event_time=AS_OF - timedelta(days=2),
        available_at=AS_OF + timedelta(days=5),
        received_at=AS_OF + timedelta(days=5),
        unit="percent",
        values={"actual": D("2.9")},
        revision_label="nov-revision",
    )
    merged = merge_events([scheduled, released, revised])
    assert merged.find(key) is not None
    # 排期 + 发布值 + 修订 = 3 个内容状态；修订确实存在，只是未到可知时点。
    # revision_count 是「同一阶段被重述的次数」：排期→发布→修订 = 2 次重述。
    assert len(merged.find(key).versions) == 3
    assert merged.find(key).revision_count == 2
    assert merged.find(key).version_at(AS_OF).value("actual") == D("2.8")

    rules = btc_impact_rules()
    context = build_market_context(
        (),
        [scheduled, released, revised],
        asset="BTC",
        horizon="weekly",
        as_of=AS_OF,
        impact_rules=rules,
        include_full_timeline=True,
    )
    entries = context["event_timeline"]["all_events"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["values"]["actual"] == "2.8"
    assert "2.9" not in str(entries)
    assert entry["version"] == 1
    assert entry["event_key"] == key
    assert context["asset_conditionals"]["impacts"][0]["value"] == "2.8"


def test_future_event_outside_forward_window_is_not_in_workspace_timeline():
    far_future = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-12",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="sched-far",
        role="schedule",
        event_time=AS_OF + timedelta(days=60),
        available_at=AS_OF - timedelta(days=1),
        received_at=AS_OF - timedelta(days=1),
    )
    context = build_market_context(
        (),
        [far_future],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    assert context["event_timeline"]["total_window_events"] == 0
    assert context["event_timeline"]["summary_events"] == []
    window = context["event_timeline"]["window"]
    assert window["forward_days"] == HORIZON_WINDOWS["daily"]["forward_days"]


def test_context_digest_is_order_independent_and_stable():
    bundle = full_bundle()
    rules = btc_impact_rules()
    first = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    second = build_market_context(list(reversed(bundle)), asset="BTC", horizon="daily", as_of=AS_OF)
    assert first["context_digest"] == second["context_digest"]
    again = build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF)
    assert again["context_digest"] == first["context_digest"]
    # 参数量不影响数值口径
    assert (
        build_market_context(bundle, asset="BTC", horizon="daily", as_of=AS_OF, impact_rules=rules)[
            "environment"
        ]
        == first["environment"]
    )


# ---------------------------------------------------------------------------
# 事件时间线：预算与过滤
# ---------------------------------------------------------------------------


def _events_for_timeline() -> list:
    """6 条窗口内的宏观排期 + 1 条股票财报 + 1 条窗口外旧事件。"""
    rows = []
    for index, metric in enumerate(
        ["us_cpi_yoy", "us_core_cpi_yoy", "us_nfp", "us_ppi", "us_unemployment", "us_retail"]
    ):
        rows.append(
            macro_event(
                publisher="BLS",
                subject="US",
                reference_period="2026-10",
                metric=metric,
                source_id="ff_calendar",
                source_record_id=f"sched-{index}",
                role="schedule",
                event_time=AS_OF + timedelta(days=index + 1),
                available_at=AS_OF - timedelta(days=5),
                received_at=AS_OF - timedelta(days=5),
            )
        )
    rows.append(
        macro_event(
            publisher="apple",
            subject="AAPL",
            reference_period="2026-Q4",
            metric="quarterly_results",
            source_id="nasdaq_feed",
            source_record_id="earn-1",
            role="schedule",
            event_time=AS_OF + timedelta(days=2),
            available_at=AS_OF - timedelta(days=3),
            received_at=AS_OF - timedelta(days=3),
        )
    )
    rows.append(
        macro_event(
            publisher="BLS",
            subject="US",
            reference_period="2026-01",
            metric="us_cpi_yoy",
            source_id="ff_calendar",
            source_record_id="sched-old",
            role="schedule",
            event_time=AS_OF - timedelta(days=300),
            available_at=AS_OF - timedelta(days=400),
            received_at=AS_OF - timedelta(days=400),
        )
    )
    return rows


def test_event_summary_is_capped_at_three_with_totals_reported():
    context = build_market_context(
        full_bundle(),
        _events_for_timeline(),
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    timeline = context["event_timeline"]
    assert timeline["summary_limit"] == EVENT_SUMMARY_LIMIT
    assert timeline["summary_count"] <= EVENT_SUMMARY_LIMIT
    assert len(timeline["summary_events"]) <= EVENT_SUMMARY_LIMIT
    assert timeline["summary_count"] == 3
    # 总数如实给出（不是"只有 3 条"）
    assert timeline["total_relevant_events"] == 6
    assert timeline["total_window_events"] == 7
    assert timeline["excluded_not_relevant_count"] == 1
    # 默认不下发完整列表
    assert timeline["all_events"] is None
    assert timeline["expanded"] is False


def test_include_full_timeline_expands_but_keeps_summary_budget():
    events = _events_for_timeline()
    default = build_market_context(
        (),
        events,
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    expanded = build_market_context(
        (),
        events,
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
        include_full_timeline=True,
    )
    assert expanded["event_timeline"]["expanded"] is True
    assert len(expanded["event_timeline"]["all_events"]) == 6
    assert len(expanded["event_timeline"]["summary_events"]) <= EVENT_SUMMARY_LIMIT
    assert (
        expanded["event_timeline"]["summary_events"] == default["event_timeline"]["summary_events"]
    )
    # 展开的条目字段集合与摘要条目一致（不删字段）
    assert set(expanded["event_timeline"]["all_events"][0]) == set(
        default["event_timeline"]["summary_events"][0]
    )


def test_timeline_orders_upcoming_before_realized_and_is_deterministic():
    realized = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-09",
        metric="us_cpi_yoy",
        source_id="bls_curated",
        source_record_id="rel-1",
        role="release",
        event_time=AS_OF - timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
        unit="percent",
        values={"actual": D("3.0")},
    )
    upcoming_near = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-11",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="sched-near",
        role="schedule",
        event_time=AS_OF + timedelta(days=1),
        available_at=AS_OF - timedelta(days=1),
        received_at=AS_OF - timedelta(days=1),
    )
    upcoming_far = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-12",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="sched-far",
        role="schedule",
        event_time=AS_OF + timedelta(days=5),
        available_at=AS_OF - timedelta(days=1),
        received_at=AS_OF - timedelta(days=1),
    )
    context = build_market_context(
        (),
        [realized, upcoming_far, upcoming_near],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
        include_full_timeline=True,
    )
    entries = context["event_timeline"]["all_events"]
    assert [entry["reference_period"] for entry in entries] == ["2026-11", "2026-12", "2026-09"]
    assert [entry["timing"] for entry in entries] == ["upcoming", "upcoming", "realized"]
    assert entries[-1]["value_state"] == "actual_values"
    # 同输入重复构建顺序一致
    repeat = build_market_context(
        (),
        [upcoming_near, realized, upcoming_far],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
        include_full_timeline=True,
    )
    assert [entry["event_uid"] for entry in repeat["event_timeline"]["all_events"]] == [
        entry["event_uid"] for entry in entries
    ]


def test_timeline_merges_duplicate_records_from_two_channels():
    """同一事实的日历 + 发布值只有一条时间线条目（身份唯一）。"""
    rows = [
        macro_event(
            publisher="BLS",
            subject="US",
            reference_period="2026-10",
            metric="us_cpi_yoy",
            source_id="forex_factory",
            source_record_id="ff-cpi",
            role="schedule",
            event_time=AS_OF - timedelta(days=1),
            available_at=AS_OF - timedelta(days=9),
            received_at=AS_OF - timedelta(days=9),
        ),
        macro_event(
            publisher="BLS",
            subject="US",
            reference_period="2026-10",
            metric="us_cpi_yoy",
            source_id="bls_curated",
            source_record_id="bls-cpi",
            role="release",
            event_time=AS_OF - timedelta(days=1),
            available_at=AS_OF - timedelta(days=1),
            received_at=AS_OF - timedelta(days=1),
            unit="percent",
            values={"actual": D("2.8")},
        ),
    ]
    context = build_market_context(
        (),
        rows,
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    timeline = context["event_timeline"]
    assert timeline["total_relevant_events"] == 1
    entry = timeline["summary_events"][0]
    assert entry["event_key"] == macro_event_key(
        publisher="BLS", subject="US", reference_period="2026-10", metric="us_cpi_yoy"
    )
    assert entry["values"]["actual"] == "2.8"
    assert entry["value_state"] == "actual_values"
    assert entry["source_ids"] == ["bls_curated"]


def test_pending_release_is_flagged_without_fake_value():
    pending = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-11",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="sched-pending",
        role="schedule",
        event_time=AS_OF - timedelta(hours=1),  # 已到预定时刻
        available_at=AS_OF - timedelta(days=3),
        received_at=AS_OF - timedelta(days=3),
    )
    context = build_market_context(
        (),
        [pending],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    entry = context["event_timeline"]["summary_events"][0]
    assert entry["pending_release"] is True
    assert entry["values"] == {}
    assert entry["value_state"] == "scheduled_only"
    assert any("尚未收到发布值" in item for item in context["warnings"])


# ---------------------------------------------------------------------------
# 逐资产过滤（跨资产结论 0 泄漏）
# ---------------------------------------------------------------------------


def test_btc_does_not_receive_stock_only_conclusions():
    events = _events_for_timeline()
    context = build_market_context(
        (),
        events,
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
        include_full_timeline=True,
    )
    conditionals = context["asset_conditionals"]
    assert conditionals["asset"] == "BTC"
    assert conditionals["aggregate_score"] is None
    channels = {impact["channel"] for impact in conditionals["impacts"]}
    assert "equity_earnings" not in channels
    subjects = {entry["subject"] for entry in context["event_timeline"]["all_events"]}
    assert "AAPL" not in subjects
    assert "AAPL" not in str(context["event_timeline"]["summary_events"])


def test_asset_subject_events_are_relevant_to_the_holding_asset():
    unlock = macro_event(
        publisher="arbitrum",
        subject="ARB",
        reference_period="2026-12",
        metric="team_allocation",
        source_id="token_unlock_feed",
        source_record_id="unlock-1",
        role="schedule",
        event_time=AS_OF + timedelta(days=4),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    cpi = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-11",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="cpi-1",
        role="schedule",
        event_time=AS_OF + timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    no_rules = build_market_context((), [unlock, cpi], asset="ARB", horizon="daily", as_of=AS_OF)
    timeline = no_rules["event_timeline"]
    by_subject = {entry["subject"]: entry for entry in timeline["summary_events"]}
    # 本资产标的（解锁）必须进时间线，且标为 asset_subject
    assert "ARB" in by_subject
    arp_entry = by_subject["ARB"]
    assert arp_entry["relevance"] == "asset_subject"
    assert arp_entry["is_asset_specific"] is True
    # 市场级宏观（GLOBAL 标的）只作背景：在时间线上，但不给这条资产任何条件解释
    assert by_subject["GLOBAL"]["relevance"] == "market_background"
    assert by_subject["GLOBAL"]["impact_channels"] == []
    assert timeline["total_relevant_events"] == 2
    assert timeline["excluded_not_relevant_count"] == 0
    assert no_rules["asset_conditionals"]["impacts"] == []

    with_rules = build_market_context(
        (),
        [unlock, cpi],
        asset="ARB",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    # BTC 规则不会外溢到 ARB：ARB 的 impacts 仍为空
    assert with_rules["asset_conditionals"]["impacts"] == []
    assert {entry["relevance"] for entry in with_rules["event_timeline"]["summary_events"]} == {
        "asset_subject",
        "market_background",
    }


def test_unmapped_event_keys_expose_gap_instead_of_borrowing_conclusions():
    cpi = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-11",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="cpi-gap",
        role="schedule",
        event_time=AS_OF + timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    context = build_market_context((), [cpi], asset="ETH", horizon="daily", as_of=AS_OF)
    conditionals = context["asset_conditionals"]
    # ETH 没有登记任何规则：impacts 为空（不借 BTC/SPY 的结论）
    assert conditionals["impacts"] == []
    assert conditionals["channel_count"] == 0

    # 市场级宏观仍作为背景出现在时间线上（GLOBAL 标的，无逐资产解释）
    timeline = context["event_timeline"]
    assert timeline["total_relevant_events"] == 1
    entry = timeline["summary_events"][0]
    assert entry["relevance"] == "market_background"
    assert entry["impact_channels"] == []
    assert entry["directional_conclusion"] is None
    # 背景事件同样没有为该资产登记规则 → 透明进 unmapped_event_keys（缺口可见）
    assert conditionals["unmapped_event_keys"] == [
        macro_event_key(
            publisher="BLS", subject="US", reference_period="2026-11", metric="us_cpi_yoy"
        )
    ]


def test_stock_earnings_never_enter_btc_workspace_at_all():
    """股票专属事件既不进摘要、也不进全量列表、也不占 unmapped 槽位。"""
    aapl = macro_event(
        publisher="apple",
        subject="AAPL",
        reference_period="2026-Q4",
        metric="quarterly_results",
        source_id="nasdaq_feed",
        source_record_id="aapl-q4",
        role="schedule",
        event_time=AS_OF + timedelta(days=1),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    context = build_market_context(
        (),
        [aapl],
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
        include_full_timeline=True,
    )
    timeline = context["event_timeline"]
    assert timeline["summary_events"] == []
    assert timeline["all_events"] == []
    assert timeline["total_relevant_events"] == 0
    assert timeline["total_window_events"] == 1
    assert timeline["excluded_not_relevant_count"] == 1
    assert context["asset_conditionals"]["impacts"] == []
    # 无关事件不算"本资产相关但未映射"，缺口清单保持干净
    assert context["asset_conditionals"]["unmapped_event_keys"] == []
    assert "AAPL" not in str(context["event_timeline"])


def test_market_background_does_not_create_a_direction_for_any_asset():
    """GLOBAL 宏观背景在所有资产都进时间线，但不产出任何条件解释。"""
    cpi = macro_event(
        publisher="BLS",
        subject="US",
        reference_period="2026-11",
        metric="us_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="cpi-bg",
        role="schedule",
        event_time=AS_OF + timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    for asset in ("BTC", "ETH", "XAUT"):
        context = build_market_context((), [cpi], asset=asset, horizon="daily", as_of=AS_OF)
        entry = context["event_timeline"]["summary_events"][0]
        assert entry["relevance"] == "market_background"
        assert entry["impact_channels"] == []
        assert context["asset_conditionals"]["impacts"] == []
        assert context["asset_conditionals"]["aggregate_score"] is None
        assert context["directional_conclusion"] is None


def test_non_global_macro_subject_is_not_market_background():
    """只有 ``GLOBAL`` 标的的宏观发布算市场级背景；其他国家/标的需显式规则。"""
    cn_cpi = macro_event(
        publisher="NBS",
        subject="CN",
        reference_period="2026-10",
        metric="cn_cpi_yoy",
        source_id="ff_calendar",
        source_record_id="cn-cpi",
        role="schedule",
        event_time=AS_OF + timedelta(days=2),
        available_at=AS_OF - timedelta(days=2),
        received_at=AS_OF - timedelta(days=2),
    )
    context = build_market_context(
        (), [cn_cpi], asset="BTC", horizon="daily", as_of=AS_OF, include_full_timeline=True
    )
    assert context["event_timeline"]["summary_events"] == []
    assert context["event_timeline"]["all_events"] == []
    assert context["asset_conditionals"]["unmapped_event_keys"] == []


def test_calendar_and_macro_are_merged_into_one_timeline_shape():
    """日历事件与发布值走同一条时间线：字段与来源都来自事件身份层。"""
    context = build_market_context(
        full_bundle(),
        _events_for_timeline(),
        asset="BTC",
        horizon="weekly",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    entry = context["event_timeline"]["summary_events"][0]
    for field in (
        "event_uid",
        "event_key",
        "event_type",
        "publisher",
        "subject",
        "reference_period",
        "identity",
        "event_time",
        "available_at",
        "received_at",
        "version",
        "source_ids",
        "relevance",
    ):
        assert field in entry, field
    assert entry["event_type"] == "macro_release"
    assert entry["publisher"] == "bls"
    assert entry["reference_period"] == "2026-10"
    assert entry["directional_conclusion"] is None


# ---------------------------------------------------------------------------
# 参数与守卫
# ---------------------------------------------------------------------------


def test_unknown_horizon_is_rejected():
    with pytest.raises(MarketContextError) as exc:
        build_market_context((), asset="BTC", horizon="2h", as_of=AS_OF)
    assert "market_context_horizon_unknown" in str(exc.value)


def test_naive_as_of_is_rejected():
    with pytest.raises(MarketContextError) as exc:
        build_market_context((), asset="BTC", horizon="daily", as_of=datetime(2026, 11, 17))
    assert "market_context_timezone_required" in str(exc.value)


def test_reading_rejects_float_and_bool_values():
    for bad in (1.5, True, "3.63"):
        with pytest.raises(MarketContextError):
            MacroReading(
                series="effr",
                value=bad,
                unit="percent",
                event_time=AS_OF,
                available_at=AS_OF,
                received_at=AS_OF,
                source="fred",
            )


def test_reading_rejects_naive_clocks_and_received_before_available():
    with pytest.raises(MarketContextError) as exc:
        MacroReading(
            series="effr",
            value=D("3.63"),
            unit="percent",
            event_time=datetime(2026, 11, 17),
            available_at=AS_OF,
            received_at=AS_OF,
            source="fred",
        )
    assert "market_context_timezone_required" in str(exc.value)

    with pytest.raises(MarketContextError) as exc:
        MacroReading(
            series="effr",
            value=D("3.63"),
            unit="percent",
            event_time=AS_OF,
            available_at=AS_OF,
            received_at=AS_OF - timedelta(hours=1),
            source="fred",
        )
    assert "market_context_received_before_available" in str(exc.value)


def test_build_rejects_wrong_input_types():
    with pytest.raises(TypeError):
        build_market_context([{"series": "effr"}], asset="BTC", horizon="daily", as_of=AS_OF)
    with pytest.raises(TypeError):
        build_market_context(
            (),
            asset="BTC",
            horizon="daily",
            as_of=AS_OF,
            impact_rules=[{"channel": "x"}],
        )


def test_event_clock_guard_is_inherited_from_events_module():
    """事件层时钟不变量不被本模块绕过：received_at < available_at 直接 raise。"""
    with pytest.raises(EventClockError):
        macro_event(
            publisher="BLS",
            subject="US",
            reference_period="2026-10",
            metric="us_cpi_yoy",
            source_id="ff_calendar",
            source_record_id="bad-clock",
            role="schedule",
            event_time=AS_OF,
            available_at=AS_OF,
            received_at=AS_OF - timedelta(minutes=1),
        )


def test_payload_declares_no_direction_or_permission_claims():
    context = build_market_context(full_bundle(), asset="BTC", horizon="daily", as_of=AS_OF)
    assert context["context_version"] == MARKET_CONTEXT_VERSION
    assert context["directional_conclusion"] is None
    assert context["trade_permission"] is None
    assert context["non_claims"] == list(NON_CLAIMS)
    assert "global_macro_score" in context["non_claims"]
    assert context["environment"]["directional_conclusion"] is None
    for group in context["environment"]["groups"]:
        assert group["directional_conclusion"] is None
        for item in group["core_values"]:
            assert item["directional_conclusion"] is None
            assert item["asset_scope"] == "global_background"
    assert context["clocks"]["future_versions_excluded"] is True
    assert context["clocks"]["piv_basis"] == "received"


def test_all_horizons_are_supported_and_have_windows():
    for horizon, rule in HORIZON_WINDOWS.items():
        payload = build_market_context(full_bundle(), asset="BTC", horizon=horizon, as_of=AS_OF)
        assert payload["horizon"] == horizon
        assert payload["horizon_rules"] == dict(rule)
        assert payload["event_timeline"]["window"]["lookback_days"] == rule["lookback_days"]
        assert payload["event_timeline"]["window"]["forward_days"] == rule["forward_days"]


def test_coverage_reports_reading_and_event_counts():
    bundle = full_bundle()
    events = _events_for_timeline()
    context = build_market_context(
        bundle,
        events,
        asset="BTC",
        horizon="daily",
        as_of=AS_OF,
        impact_rules=btc_impact_rules(),
    )
    assert context["inputs"]["reading_count"] == len(bundle)
    assert context["inputs"]["accepted_reading_count"] == len(bundle)
    assert context["inputs"]["rejected_reading_count"] == 0
    assert context["inputs"]["event_record_count"] == len(events)
    assert context["coverage"]["relevant_event_count"] == 6
    assert context["coverage"]["window_event_count"] == 7
    assert context["coverage"]["status"] == context["environment"]["status"]
