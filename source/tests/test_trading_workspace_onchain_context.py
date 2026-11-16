"""W3-D / P07.2 测试：A08 BTC 持币成本与链上背景（G-D03 / G-A08）。

覆盖任务卡 W3-D-p07.2 的每一项硬约束，每个反例都以"不得伪造"为断言方向：

G-D03（可知时间 / 未来事实混入 0 次）
- ``received_at < available_at`` 或 ``event_time > available_at`` 在构造期被拒绝；
- ``first_observed`` 声明强制 ``available_at == received_at``（不把事后补录说成当时可知）；
- ``as_of`` 之前的观测才参与：``received_at > as_of`` / ``event_time > as_of`` 进
  ``rejected_observations``，金额与状态均不出现；
- 同键不同值（``conflicting_duplicate``）整对拒绝，不选边；
- 同一输入不同顺序 → ``context_digest`` 一致（可回放比对）。

G-A08（定义 / 资产 / 过期）
- 多个提供商同时给同一指标且未显式选择 → ``definition_mismatch``，``value=None``，绝不择一；
- 显式 ``provider`` 时只取该家，其余进 ``ignored_providers`` 并标 ``explicit_provider_selection``；
- 群体定义/供应范围/频率/单位/实体调整变化 → ``series_continuous=False`` 且 ``change=None``；
- 指标与定义自相矛盾（LTH 挂 STH 指标、SOPR 声明 USD、SOPR 声明周频、
  ``entity_adjustment="unknown"``、``4h`` 频率）→ ``definition_mismatch`` / 构造期拒绝；
- 成本距离分母 0 / 负数 / 缺失 → 三个不同状态，``value=None``（不返回 0 或负值当有效）；
- 成本线不是止损价：``is_holder_stop_loss`` / ``is_execution_level`` 恒 False，
  措辞门禁 ``STOP_LOSS_CLAIM_TERMS`` 不出现在任何 note/警告里；
- 派生 NUPL ``1 - 1/MVRV`` 手算一致且 ``derived=True``、
  ``equivalent_to_provider_entity_adjusted_nupl=False``；不同供应范围 cap 快照被拒；
- 延迟一周的观测 → ``state="stale_revalidating"``、``last_known_good=True``、
  ``trigger_eligible=False``、``risk_action="tighten_only"``；
- 资产切换 0 泄漏：ETH 上下文里 BTC 观测被 ``asset_scope_rejected``、群体指标
  ``not_applicable``、成本距离 ``value=None``；BTC cap 快照不能给 ETH 派生；
- 4h 视图继承背景且 ``intraday_onchain_supported=False``、``fabricated_intraday_update=False``；
- 来源能力表如实上报 BGeometrics 未接入 / Coin Metrics 仅部分接入。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.services.trading_workspace.onchain_context import (
    COST_DISTANCE_FORMULA,
    COST_LINE_NOTE,
    DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS,
    HORIZON_RULES,
    METRIC_LTH_REALIZED_PRICE,
    METRIC_NUPL,
    METRIC_SPECS,
    METRIC_STH_REALIZED_PRICE,
    METRIC_STH_SOPR,
    ONCHAIN_CONTEXT_VERSION,
    STOP_LOSS_CLAIM_TERMS,
    CapitalizationSnapshot,
    OnchainContextError,
    OnchainDefinition,
    OnchainObservation,
    build_onchain_context,
    cost_distance,
    derive_mvrv,
    derive_nupl_from_mvrv,
    forbidden_claim_hits,
    metric_caliber_table,
    source_capabilities,
)

D = Decimal
AS_OF = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
PRICE = D("95000")


# ---------------------------------------------------------------------------
# fixture 构造
# ---------------------------------------------------------------------------


def definition(
    metric: str = METRIC_STH_REALIZED_PRICE,
    *,
    provider: str = "bgeometrics",
    cohort: str | None = None,
    cohort_definition: str | None = None,
    supply_scope: str = "circulating_supply",
    frequency: str = "1d",
    revision_policy: str = "retroactive_revision",
    unit: str | None = None,
    entity_adjustment: str = "none",
) -> OnchainDefinition:
    """默认口径：STH Realized Price / 日频 / 流通供应 / 运行时修订。"""
    defaults = {
        METRIC_STH_REALIZED_PRICE: ("STH", "utxo_age_lt_155d", "USD"),
        METRIC_LTH_REALIZED_PRICE: ("LTH", "utxo_age_ge_155d", "USD"),
        METRIC_STH_SOPR: ("STH", "utxo_age_lt_155d", "ratio"),
        METRIC_NUPL: ("ALL", "all_supply", "ratio"),
    }
    default_cohort, default_boundary, default_unit = defaults.get(
        metric, ("STH", "utxo_age_lt_155d", "ratio")
    )
    return OnchainDefinition(
        provider=provider,
        metric=metric,
        cohort=cohort or default_cohort,
        cohort_definition=cohort_definition or default_boundary,
        cohort_definition_text="测试用群体边界",
        supply_scope=supply_scope,
        frequency=frequency,
        revision_policy=revision_policy,
        unit=unit or default_unit,
        entity_adjustment=entity_adjustment,
    )


def observation(
    metric: str = METRIC_STH_REALIZED_PRICE,
    value: Decimal | None = D("80000"),
    *,
    asset: str = "BTC",
    event_time: datetime | None = None,
    available_at: datetime | None = None,
    received_at: datetime | None = None,
    revision: str = "r1",
    availability_basis: str = "provider_published_at",
    definition_kwargs: dict | None = None,
) -> OnchainObservation:
    """默认：昨天 00:00 UTC 的事件，同日 01:00 可知，01:05 收到。"""
    event = event_time or datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    available = available_at or event + timedelta(hours=1)
    received = received_at or available + timedelta(minutes=5)
    return OnchainObservation(
        asset=asset,
        metric=metric,
        value=value,
        definition=definition(metric, **(definition_kwargs or {})),
        event_time=event,
        available_at=available,
        received_at=received,
        source_revision=revision,
        availability_basis=availability_basis,
    )


def series(
    metric: str,
    values: list[Decimal],
    *,
    end: datetime = datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc),
    revision: str = "r",
    definition_kwargs: dict | None = None,
) -> list[OnchainObservation]:
    """连续日频观测（最后一根落在 ``end``）：当天 00:00 事件、01:00 可知、01:05 收到。"""
    start = end - timedelta(days=len(values) - 1)
    return [
        observation(
            metric,
            value,
            event_time=start + timedelta(days=index),
            available_at=start + timedelta(days=index, hours=1),
            received_at=start + timedelta(days=index, hours=1, minutes=5),
            revision=f"{revision}{index}",
            definition_kwargs=definition_kwargs,
        )
        for index, value in enumerate(values)
    ]


def caps(
    *,
    asset: str = "BTC",
    market_cap: Decimal | None = D("1900000000000"),
    realized_cap: Decimal | None = D("1000000000000"),
    event_time: datetime | None = None,
    market_scope: str = "circulating_supply",
    realized_scope: str = "circulating_supply",
    entity_adjustment: str = "none",
) -> CapitalizationSnapshot:
    event = event_time or datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    return CapitalizationSnapshot(
        asset=asset,
        market_cap=market_cap,
        realized_cap=realized_cap,
        provider="coinmetrics",
        event_time=event,
        available_at=event + timedelta(hours=6),
        received_at=event + timedelta(hours=6, minutes=1),
        source_revision="caps-r1",
        market_cap_scope=market_scope,
        realized_cap_scope=realized_scope,
        entity_adjustment=entity_adjustment,
    )


def exact(numerator: Decimal, denominator: Decimal) -> Decimal:
    """测试侧按模块的 50 位工作精度复算，避免默认 28 位上下文造成假差异。"""
    from decimal import localcontext

    with localcontext() as context:
        context.prec = 50
        return numerator / denominator


def exact_cost(price: Decimal, realized: Decimal) -> Decimal:
    """``price / realized - 1`` 全程按 50 位复算（减法也在同一上下文内）。"""
    from decimal import localcontext

    with localcontext() as context:
        context.prec = 50
        return price / realized - D("1")


def exact_nupl(market_cap: Decimal, realized_cap: Decimal) -> Decimal:
    """``1 - 1/MVRV`` 全程按 50 位复算。"""
    from decimal import localcontext

    with localcontext() as context:
        context.prec = 50
        return D("1") - D("1") / (market_cap / realized_cap)


def build(observations=(), *, asset="BTC", horizon="daily", price=PRICE, **kwargs):
    return build_onchain_context(
        observations, asset=asset, horizon=horizon, as_of=AS_OF, price=price, **kwargs
    )


# ---------------------------------------------------------------------------
# 1. 口径表 / 版本 / 首版指标集合
# ---------------------------------------------------------------------------


def test_context_version_is_pinned():
    assert ONCHAIN_CONTEXT_VERSION == "trading-workspace-onchain-context-v1"


def test_first_release_metric_set_is_exactly_sth_lth_sopr_nupl():
    assert {spec.metric for spec in METRIC_SPECS} == {
        METRIC_STH_REALIZED_PRICE,
        METRIC_LTH_REALIZED_PRICE,
        METRIC_STH_SOPR,
        METRIC_NUPL,
    }


def test_caliber_table_carries_definition_unit_frequency_and_derived_flag():
    rows = {row["metric"]: row for row in metric_caliber_table()}
    # 首版三个来源指标 + NUPL 都在表内且未标派生。
    for metric in (
        METRIC_STH_REALIZED_PRICE,
        METRIC_LTH_REALIZED_PRICE,
        METRIC_STH_SOPR,
        METRIC_NUPL,
    ):
        assert rows[metric]["derived"] is False
        assert rows[metric]["unit"] in {"USD", "ratio"}
        assert rows[metric]["frequency"]
        assert rows[metric]["definition"]
    # 派生指标（MVRV / NUPL-from-MVRV / 成本距离）必须标 derived=True。
    assert rows["mvrv"]["derived"] is True
    assert rows["nupl_from_mvrv"]["derived"] is True
    assert rows["sth_cost_distance"]["derived"] is True
    assert rows["lth_cost_distance"]["derived"] is True
    assert rows["sth_cost_distance"]["definition"] == COST_DISTANCE_FORMULA


def test_source_capabilities_do_not_claim_unconnected_providers():
    bgeometrics = source_capabilities(METRIC_STH_SOPR)
    assert bgeometrics
    assert all(row["provider"] == "bgeometrics" for row in bgeometrics)
    assert bgeometrics[0]["integration_state"] == "not_integrated"
    assert bgeometrics[0]["auth_required"] is True

    coinmetrics = source_capabilities("mvrv")
    assert coinmetrics[0]["integration_state"] == "adapter_partial"
    assert "CapMrktCurUSD" in coinmetrics[0]["reason"]


# ---------------------------------------------------------------------------
# 2. 可知时钟（G-D03）
# ---------------------------------------------------------------------------


def test_received_before_available_is_rejected_at_construction():
    with pytest.raises(OnchainContextError) as error:
        observation(
            available_at=datetime(2026, 11, 15, 2, 0, tzinfo=timezone.utc),
            received_at=datetime(2026, 11, 15, 1, 0, tzinfo=timezone.utc),
        )
    assert error.value.code == "onchain_received_before_available"


def test_naive_event_time_is_rejected():
    with pytest.raises(OnchainContextError) as error:
        observation(event_time=datetime(2026, 11, 15, 0, 0))
    assert error.value.code == "onchain_timezone_required"


def test_event_time_after_available_time_is_rejected():
    with pytest.raises(OnchainContextError) as error:
        observation(
            event_time=datetime(2026, 11, 15, 3, 0, tzinfo=timezone.utc),
            available_at=datetime(2026, 11, 15, 2, 0, tzinfo=timezone.utc),
            received_at=datetime(2026, 11, 15, 2, 5, tzinfo=timezone.utc),
        )
    assert error.value.code == "onchain_event_after_available"


def test_first_observed_basis_must_not_backdate_availability():
    """来源没公布发布时刻时，不得把"我们后来才收到"写成"当时就知道"。"""
    event = datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(OnchainContextError) as error:
        observation(
            event_time=event,
            available_at=event + timedelta(hours=1),
            received_at=event + timedelta(days=2),
            availability_basis="first_observed",
        )
    assert error.value.code == "onchain_first_observed_requires_equal_clocks"


def test_observation_received_after_as_of_is_excluded_and_reported():
    late = observation(
        event_time=datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc),
        received_at=datetime(2026, 11, 16, 18, 0, tzinfo=timezone.utc),
    )
    payload = build([late])
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "source_unavailable"
    assert metric["value"] is None
    reasons = [row["reason"] for row in payload["coverage"]["rejected_observations"]]
    assert "received_after_as_of" in reasons
    assert payload["inputs"]["accepted_observation_count"] == 0


def test_future_event_time_is_excluded_even_if_received_earlier():
    """event_time 超过 as_of 的观测不可能属于已经发生的事实。"""
    future = observation(
        event_time=datetime(2026, 11, 17, 0, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc),
        received_at=datetime(2026, 11, 17, 1, 5, tzinfo=timezone.utc),
    )
    payload = build([future])
    reasons = [row["reason"] for row in payload["coverage"]["rejected_observations"]]
    assert "event_time_after_as_of" in reasons
    assert payload["metrics"][METRIC_STH_REALIZED_PRICE]["value"] is None


def test_conflicting_duplicate_key_is_rejected_not_overwritten():
    base = observation(value=D("80000"))
    conflicting = OnchainObservation(
        asset=base.asset,
        metric=base.metric,
        value=D("70000"),
        definition=base.definition,
        event_time=base.event_time,
        available_at=base.available_at,
        received_at=base.received_at,
        source_revision=base.source_revision,
    )
    payload = build([base, conflicting])
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["value"] is None
    reasons = [row["reason"] for row in payload["coverage"]["rejected_observations"]]
    assert "conflicting_duplicate" in reasons


def test_identical_duplicate_is_deduped_without_changing_value():
    row = observation(value=D("80000"))
    payload = build([row, row])
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["value"] == D("80000")
    reasons = [item["reason"] for item in payload["coverage"]["rejected_observations"]]
    assert "duplicate_observation" in reasons


def test_input_order_does_not_change_context_digest():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    forward = build(rows)["context_digest"]
    backward = build(list(reversed(rows)))["context_digest"]
    assert forward == backward


def test_same_input_replays_to_identical_digest():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    first = build(rows, capitalization=caps())
    second = build(rows, capitalization=caps())
    assert first["context_digest"] == second["context_digest"]
    assert json.dumps(first, sort_keys=True, default=str) == json.dumps(
        second, sort_keys=True, default=str
    )


def test_revision_is_replayed_by_available_at_not_overwritten():
    """同一事件时刻的两个修订版本：as_of 决定看到哪一版，旧版不被覆盖也不提前可知。"""
    event = datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    first_print = observation(
        value=D("80000"),
        event_time=event,
        available_at=event + timedelta(hours=1),
        received_at=event + timedelta(hours=1),
        revision="r1",
    )
    revised = observation(
        value=D("80500"),
        event_time=event,
        available_at=event + timedelta(days=1),
        received_at=event + timedelta(days=1),
        revision="r2",
    )
    rows = [first_print, revised]
    before = build_onchain_context(
        rows,
        horizon="weekly",
        as_of=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc),
    )["metrics"][METRIC_STH_REALIZED_PRICE]
    after = build_onchain_context(
        rows,
        horizon="weekly",
        as_of=datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc),
    )["metrics"][METRIC_STH_REALIZED_PRICE]
    assert (before["value"], before["source_revision"]) == (D("80000"), "r1")
    assert (after["value"], after["source_revision"]) == (D("80500"), "r2")
    # 修订版本比 as_of 晚到时不参与（未来事实混入 0 次）。
    assert before["value"] != revised.value


# ---------------------------------------------------------------------------
# 3. 来源定义不可假定等同（G-A08「不兼容定义拼接 0 次」）
# ---------------------------------------------------------------------------


def test_two_providers_without_explicit_selection_report_definition_mismatch():
    first = observation(value=D("80000"), definition_kwargs={"provider": "bgeometrics"})
    second = observation(
        value=D("81000"),
        revision="r2",
        definition_kwargs={
            "provider": "glassnode",
            "cohort_definition": "utxo_age_lt_150d",
            "supply_scope": "entity_adjusted_supply",
        },
    )
    payload = build([first, second])
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "definition_mismatch"
    assert metric["conflict_scope"] == "cross_provider"
    assert metric["conflict_reason"] == "provider_definitions_not_assumed_equal"
    assert metric["value"] is None
    # 两家定义都如实列出，没有择一。
    providers = {row["provider"] for row in metric["conflicts"]}
    assert providers == {"bgeometrics", "glassnode"}


def test_explicit_provider_selection_takes_only_that_provider():
    first = observation(value=D("80000"), definition_kwargs={"provider": "bgeometrics"})
    second = observation(
        value=D("81000"),
        revision="r2",
        definition_kwargs={"provider": "glassnode"},
    )
    payload = build([first, second], provider="glassnode")
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["value"] == D("81000")
    assert metric["provider"] == "glassnode"
    assert metric["explicit_provider_selection"] is True
    assert metric["ignored_providers"] == ["bgeometrics"]


def test_explicit_provider_absent_reports_source_unavailable():
    row = observation(definition_kwargs={"provider": "bgeometrics"})
    payload = build([row], provider="glassnode")
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "source_unavailable"
    assert metric["conflict_reason"] == "selected_provider_absent"


def test_cohort_boundary_change_breaks_series_continuity_and_suppresses_change():
    older = observation(
        value=D("79000"),
        event_time=datetime(2026, 11, 14, 0, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 14, 1, 0, tzinfo=timezone.utc),
        received_at=datetime(2026, 11, 14, 1, 5, tzinfo=timezone.utc),
        revision="a",
    )
    newer = observation(
        value=D("80000"),
        event_time=datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 15, 1, 0, tzinfo=timezone.utc),
        received_at=datetime(2026, 11, 15, 1, 5, tzinfo=timezone.utc),
        revision="b",
        definition_kwargs={"cohort_definition": "utxo_age_lt_150d"},
    )
    payload = build([older, newer])
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["series_continuous"] is False
    assert metric["series_definition_changed"] is True
    assert metric["change"] is None
    assert metric["change_status"] == "definition_mismatch"
    # 水平值只来自最新一条观测，明确标"未拼接历史"。
    assert metric["level_basis"] == "latest_observation_only_no_history_splice"
    assert metric["value"] == D("80000")


def test_supply_scope_change_also_breaks_continuity():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    rows[1] = observation(
        METRIC_STH_REALIZED_PRICE,
        D("80000"),
        event_time=rows[1].event_time,
        available_at=rows[1].available_at,
        received_at=rows[1].received_at,
        revision="r2",
        definition_kwargs={"supply_scope": "entity_adjusted_supply"},
    )
    metric = build(rows)["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["series_continuous"] is False
    assert metric["change_status"] == "definition_mismatch"


def test_frequency_change_breaks_continuity():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    rows[1] = observation(
        METRIC_STH_REALIZED_PRICE,
        D("80000"),
        event_time=rows[1].event_time,
        available_at=rows[1].available_at,
        received_at=rows[1].received_at,
        revision="r2",
        definition_kwargs={"frequency": "1w"},
    )
    metric = build(rows)["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["series_continuous"] is False
    assert metric["frequency"] == "1w"


def test_entity_adjustment_change_breaks_continuity():
    older = observation()
    newer = observation(
        value=D("80000"),
        event_time=datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 15, 1, 0, tzinfo=timezone.utc),
        received_at=datetime(2026, 11, 15, 1, 5, tzinfo=timezone.utc),
        revision="r9",
        definition_kwargs={"entity_adjustment": "entity_adjusted"},
    )
    metric = build([older, newer])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["series_continuous"] is False


def test_lth_metric_with_sth_cohort_is_definition_mismatch():
    row = observation(
        METRIC_STH_REALIZED_PRICE,
        D("80000"),
        definition_kwargs={"cohort": "LTH", "cohort_definition": "utxo_age_ge_155d"},
    )
    metric = build([row])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "definition_mismatch"
    assert metric["conflict_reason"] == "cohort_metric_mismatch"
    assert metric["value"] is None


def test_sopr_declared_in_usd_is_definition_mismatch():
    row = observation(METRIC_STH_SOPR, D("1.02"), definition_kwargs={"unit": "USD"})
    metric = build([row], price=None)["metrics"][METRIC_STH_SOPR]
    assert metric["state"] == "definition_mismatch"
    assert metric["conflict_reason"] == "unit_mismatch"


def test_sopr_declared_weekly_is_definition_mismatch():
    row = observation(METRIC_STH_SOPR, D("1.02"), definition_kwargs={"frequency": "1w"})
    metric = build([row], price=None)["metrics"][METRIC_STH_SOPR]
    assert metric["state"] == "definition_mismatch"
    assert metric["conflict_reason"] == "unsupported_frequency"


def test_unknown_entity_adjustment_is_definition_mismatch():
    row = observation(definition_kwargs={"entity_adjustment": "unknown"})
    metric = build([row])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "definition_mismatch"
    assert metric["conflict_reason"] == "entity_adjustment_unknown"


def test_unknown_revision_policy_is_rejected_at_construction():
    with pytest.raises(OnchainContextError) as error:
        definition(revision_policy="unknown")
    assert error.value.code == "onchain_revision_policy_unknown"


def test_four_hour_onchain_frequency_is_rejected_at_construction():
    """链上不存在可信 4h 更新：构造期拒绝，而不是在 4h 视图里"补一根"。"""
    with pytest.raises(OnchainContextError) as error:
        definition(frequency="4h")
    assert error.value.code == "onchain_frequency_unsupported"


def test_unknown_metric_and_cohort_are_rejected():
    with pytest.raises(OnchainContextError) as metric_error:
        definition(metric="sth_sopr_x")
    assert metric_error.value.code == "onchain_metric_unknown"
    with pytest.raises(OnchainContextError) as cohort_error:
        definition(cohort="MEDIUM")
    assert cohort_error.value.code == "onchain_cohort_unknown"


def test_definition_metric_must_match_observation_metric():
    with pytest.raises(OnchainContextError) as error:
        OnchainObservation(
            asset="BTC",
            metric=METRIC_LTH_REALIZED_PRICE,
            value=D("1"),
            definition=definition(METRIC_STH_REALIZED_PRICE),
            event_time=datetime(2026, 11, 15, tzinfo=timezone.utc),
            available_at=datetime(2026, 11, 15, 1, tzinfo=timezone.utc),
            received_at=datetime(2026, 11, 15, 1, tzinfo=timezone.utc),
            source_revision="r1",
        )
    assert error.value.code == "onchain_definition_metric_mismatch"


# ---------------------------------------------------------------------------
# 4. 成本距离：分母非正不可用 + 措辞门禁
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "realized", "status"),
    [
        (D("95000"), D("0"), "realized_price_zero"),
        (D("95000"), D("-1"), "realized_price_negative"),
        (D("95000"), None, "realized_price_unavailable"),
        (None, D("80000"), "price_unavailable"),
        (D("0"), D("80000"), "price_non_positive"),
    ],
)
def test_cost_distance_with_invalid_denominator_or_price_is_unavailable(price, realized, status):
    result = cost_distance(price, realized)
    assert result["status"] == status
    assert result["value"] is None
    assert result["is_holder_stop_loss"] is False
    assert result["is_execution_level"] is False


def test_cost_distance_is_exact_decimal_arithmetic():
    result = cost_distance(D("95000"), D("80000"))
    assert result["status"] == "available"
    assert result["value"] == D("0.1875")
    assert result["formula"] == COST_DISTANCE_FORMULA
    assert isinstance(result["value"], Decimal)


def test_cost_distance_rejects_float_input():
    with pytest.raises(OnchainContextError) as error:
        cost_distance(95000.0, D("80000"))
    assert error.value.code == "onchain_decimal_required"


def test_cost_distance_block_is_background_only_and_never_a_stop_loss():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    payload = build(rows)
    entry = payload["cost_distance"]["STH"]
    assert entry["value"] == exact_cost(D("95000"), D("80000"))
    assert entry["is_holder_stop_loss"] is False
    assert entry["is_execution_level"] is False
    assert entry["trigger_eligible"] is False
    assert entry["derived"] is True
    assert entry["note"] == COST_LINE_NOTE


def test_two_cost_lines_are_separate_objects_with_their_own_cohort():
    rows = [
        *series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")]),
        *series(METRIC_LTH_REALIZED_PRICE, [D("45000"), D("46000")]),
    ]
    payload = build(rows)
    assert payload["cost_distance"]["STH"]["value"] == exact_cost(D("95000"), D("80000"))
    assert payload["cost_distance"]["LTH"]["value"] == exact_cost(D("95000"), D("46000"))
    assert payload["cost_distance"]["STH"]["cohort"] == "STH"
    assert payload["cost_distance"]["LTH"]["cohort"] == "LTH"


def test_cost_distance_not_computed_when_definition_conflicts():
    first = observation(definition_kwargs={"provider": "bgeometrics"})
    second = observation(
        value=D("81000"), revision="r2", definition_kwargs={"provider": "glassnode"}
    )
    entry = build([first, second])["cost_distance"]["STH"]
    assert entry["status"] == "definition_mismatch"
    assert entry["value"] is None


def test_cost_line_wording_forbids_stop_loss_claims():
    """措辞门禁：可以否认（"不是止损价"），但不能断言成本线就是止损价。"""
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")]))
    texts = [
        COST_LINE_NOTE,
        json.dumps(payload["cost_distance"], ensure_ascii=False, default=str),
        " ".join(payload["warnings"]),
    ]
    for text in texts:
        assert forbidden_claim_hits(text) == [], text
    # 免责声明本身必须是否定式，这是允许出现的唯一形式。
    assert "不是持有人实际止损价" in COST_LINE_NOTE
    # 断言式用法必须被抓住。
    assert forbidden_claim_hits("成本线就是止损价，跌破可加仓") == ["止损价"]
    assert forbidden_claim_hits("该价位是强支撑位") == ["支撑位"]
    assert forbidden_claim_hits("这里是必涨结构") == ["必涨"]
    assert "止损价" in STOP_LOSS_CLAIM_TERMS


# ---------------------------------------------------------------------------
# 5. 同口径派生 NUPL（MVRV）
# ---------------------------------------------------------------------------


def test_mvrv_and_derived_nupl_match_hand_calculation():
    result = derive_mvrv(D("1900000000000"), D("1000000000000"))
    assert result["value"] == D("1.9")
    assert result["status"] == "available"
    derived = derive_nupl_from_mvrv(D("1900000000000"), D("1000000000000"))
    # 1 - 1/1.9 = 0.473684210526...
    assert derived["value"] == exact_nupl(D("1900000000000"), D("1000000000000"))
    assert derived["mvrv"] == D("1.9")


def test_derived_nupl_is_labelled_derived_and_not_provider_equivalent():
    derived = derive_nupl_from_mvrv(D("1900000000000"), D("1000000000000"))
    assert derived["derived"] is True
    assert derived["derivation_id"] == "nupl_from_mvrv_v1"
    assert derived["equivalent_to_provider_entity_adjusted_nupl"] is False
    assert derived["declared_equivalent"] is False
    assert "不宣称等价" in derived["note"]


@pytest.mark.parametrize(
    ("market", "realized", "status"),
    [
        (D("1"), D("0"), "realized_cap_non_positive"),
        (D("1"), D("-5"), "realized_cap_non_positive"),
        (None, D("1"), "market_cap_unavailable"),
        (D("0"), D("1"), "market_cap_non_positive"),
        (D("1"), None, "realized_cap_unavailable"),
    ],
)
def test_mvrv_with_invalid_caps_is_unavailable(market, realized, status):
    mvrv = derive_mvrv(market, realized)
    nupl = derive_nupl_from_mvrv(market, realized)
    assert mvrv["status"] == status and mvrv["value"] is None
    assert nupl["status"] == status and nupl["value"] is None


def test_derived_block_changes_state_when_scopes_differ():
    snapshot = caps(market_scope="circulating_supply", realized_scope="entity_adjusted_supply")
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("80000")]), capitalization=snapshot)
    derived = payload["derived"]
    assert derived["mvrv"]["state"] == "definition_mismatch"
    assert derived["mvrv"]["reason"] == "market_and_realized_cap_scope_mismatch"
    assert derived["mvrv"]["value"] is None
    assert derived["nupl_from_mvrv"]["value"] is None


def test_derived_block_is_published_when_scope_and_clock_are_clean():
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("80000")]), capitalization=caps())
    derived = payload["derived"]
    assert derived["mvrv"]["value"] == D("1.9")
    assert derived["nupl_from_mvrv"]["value"] == exact_nupl(D("1900000000000"), D("1000000000000"))
    assert derived["nupl_from_mvrv"]["derived"] is True
    assert derived["nupl_from_mvrv"]["equivalent_to_provider_entity_adjusted_nupl"] is False
    # 背景比值永不进入实时触发。
    assert derived["mvrv"]["trigger_eligible"] is False


def test_derived_nupl_does_not_replace_provider_nupl_series():
    """提供商 NUPL 与派生 NUPL 是两个字段，派生值不顶替来源值。"""
    rows = series(METRIC_NUPL, [D("0.44"), D("0.45")])
    payload = build(rows, capitalization=caps())
    assert payload["metrics"][METRIC_NUPL]["value"] == D("0.45")
    assert payload["metrics"][METRIC_NUPL]["derived"] is False
    assert payload["derived"]["nupl_from_mvrv"]["derived"] is True
    assert payload["derived"]["nupl_from_mvrv"]["value"] == exact_nupl(
        D("1900000000000"), D("1000000000000")
    )


# ---------------------------------------------------------------------------
# 6. 三级时钟语义（周线 / 日线 / 4h）
# ---------------------------------------------------------------------------


def test_weekly_uses_latest_known_level_and_age_not_a_fabricated_change():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    metric = build(rows, horizon="weekly")["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["value"] == D("80000")
    assert metric["change"] is None
    assert metric["change_status"] == "latest_known_level_only"
    assert metric["source_age_seconds"] == pytest.approx(12 * 3600)


def test_daily_uses_newly_published_change():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    metric = build(rows, horizon="daily")["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["change_status"] == "newly_published"
    assert metric["change"]["value"] == D("1000")
    assert metric["change"]["basis"] == "new_publication_vs_previous_known"
    assert metric["change_usable"] is True


def test_daily_without_new_publication_does_not_reuse_old_difference():
    """最新值一周前发布：不得把它当"今日变化"，只是旧水平值。"""
    rows = series(
        METRIC_STH_REALIZED_PRICE,
        [D("78000"), D("79000")],
        end=datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc),
    )
    metric = build(rows, horizon="daily", max_age_seconds=30 * 86400)["metrics"][
        METRIC_STH_REALIZED_PRICE
    ]
    assert metric["change"] is None
    assert metric["change_status"] == "no_new_publication"
    assert metric["trigger_eligible"] is False


def test_weekly_frequency_series_never_produces_daily_change():
    rows = series(
        METRIC_STH_REALIZED_PRICE,
        [D("79000"), D("80000")],
        definition_kwargs={"frequency": "1w"},
    )
    metric = build(rows, horizon="daily")["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["change"] is None
    assert metric["change_status"] == "frequency_not_supported_for_daily"


def test_h4_inherits_background_and_fabricates_no_intraday_update():
    rows = series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")])
    payload = build(rows, horizon="h4")
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["value"] == D("80000")
    assert metric["change"] is None
    assert metric["change_status"] == "inherited_background_only"
    assert metric["trigger_eligible"] is False
    assert metric["trigger_block_reason"] == "inherited_background_only"
    assert payload["clocks"]["intraday_onchain_supported"] is False
    assert payload["clocks"]["fabricated_intraday_update"] is False
    assert payload["horizon_rules"] == HORIZON_RULES["h4"]
    assert payload["realtime_trigger"] is False


def test_unknown_horizon_is_rejected():
    with pytest.raises(OnchainContextError) as error:
        build(horizon="1d")
    assert error.value.code == "onchain_horizon_unknown"


# ---------------------------------------------------------------------------
# 7. 过期数据（stale_revalidating）
# ---------------------------------------------------------------------------


def test_observation_delayed_one_week_is_stale_and_never_trigger_eligible():
    """发布晚了一周：值保留为 LKG，但绝不获得实时触发资格。"""
    event = datetime(2026, 11, 9, 0, 0, tzinfo=timezone.utc)
    row = observation(
        value=D("80000"),
        event_time=event,
        available_at=event + timedelta(days=7),
        received_at=event + timedelta(days=7, minutes=1),
    )
    payload = build([row], horizon="weekly")
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "stale_revalidating"
    assert metric["value"] == D("80000")
    assert metric["last_known_good"] is True
    assert metric["trigger_eligible"] is False
    assert metric["risk_action"] == "tighten_only"
    assert "onchain_source_stale" in metric["blocked_reasons"]
    assert metric["source_age_seconds"] == pytest.approx(7.5 * 86400)
    # 发布年龄与源年龄分开：这里两者接近但语义不同。
    assert metric["publication_age_seconds"] == pytest.approx(0.5 * 86400)
    assert payload["coverage"]["stale_revalidating"] == [METRIC_STH_REALIZED_PRICE]


def test_stale_cost_distance_is_lkg_and_never_eligible():
    event = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    row = observation(
        value=D("80000"),
        event_time=event,
        available_at=event + timedelta(days=1),
        received_at=event + timedelta(days=1),
    )
    entry = build([row])["cost_distance"]["STH"]
    assert entry["status"] == "available"
    assert entry["value"] == exact_cost(D("95000"), D("80000"))
    assert entry["last_known_good"] is True
    assert entry["risk_action"] == "tighten_only"
    assert entry["trigger_eligible"] is False


def test_stale_capitalization_snapshot_keeps_lkg_but_blocks_trigger():
    old = datetime(2026, 10, 20, 0, 0, tzinfo=timezone.utc)
    payload = build(
        series(METRIC_STH_REALIZED_PRICE, [D("80000")]),
        capitalization=caps(event_time=old),
    )
    mvrv = payload["derived"]["mvrv"]
    assert mvrv["state"] == "stale_revalidating"
    assert mvrv["value"] == D("1.9")
    assert mvrv["last_known_good"] is True
    assert mvrv["trigger_eligible"] is False
    assert mvrv["risk_action"] == "tighten_only"


def test_capitalization_received_after_as_of_is_not_known_yet():
    event = datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    snapshot = CapitalizationSnapshot(
        asset="BTC",
        market_cap=D("1900000000000"),
        realized_cap=D("1000000000000"),
        provider="coinmetrics",
        event_time=event,
        available_at=event + timedelta(hours=6),
        received_at=datetime(2026, 11, 16, 20, 0, tzinfo=timezone.utc),
        source_revision="late",
    )
    mvrv = build(capitalization=snapshot)["derived"]["mvrv"]
    assert mvrv["state"] == "unavailable"
    assert mvrv["reason"] == "capitalization_not_known_at_as_of"
    assert mvrv["value"] is None


def test_custom_max_age_override_is_respected_and_reported():
    event = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)
    row = observation(
        value=D("80000"),
        event_time=event,
        available_at=event + timedelta(hours=1),
        received_at=event + timedelta(hours=1),
    )
    payload = build([row], max_age_seconds=3600)
    metric = payload["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "stale_revalidating"
    assert metric["max_age_seconds"] == 3600


# ---------------------------------------------------------------------------
# 8. 资产隔离（G-A08：BTC 专属结论 0 泄漏）
# ---------------------------------------------------------------------------


def test_eth_context_marks_cohort_metrics_not_applicable_and_rejects_btc_rows():
    btc_row = observation(value=D("80000"))
    payload = build([btc_row], asset="ETH", price=D("3000"))
    for metric in (
        METRIC_STH_REALIZED_PRICE,
        METRIC_LTH_REALIZED_PRICE,
        METRIC_STH_SOPR,
    ):
        assert payload["metrics"][metric]["state"] == "not_applicable"
        assert payload["metrics"][metric]["value"] is None
        assert payload["metrics"][metric]["level_usable"] is False
    reasons = {row["reason"] for row in payload["coverage"]["rejected_observations"]}
    assert "asset_scope_rejected" in reasons
    assert "cohort_metric_unverified_for_asset" in reasons
    assert payload["cost_distance"]["STH"]["status"] == "not_applicable"
    assert payload["cost_distance"]["STH"]["value"] is None
    assert payload["cost_distance"]["LTH"]["value"] is None
    assert payload["applicability"]["cross_asset_reuse"] is False


def test_btc_rows_never_reach_another_asset_values():
    """同一批输入切换到 ETH 后，任何字段都不含 BTC 的数值。"""
    rows = [
        *series(METRIC_STH_REALIZED_PRICE, [D("79000"), D("80000")]),
        *series(METRIC_LTH_REALIZED_PRICE, [D("45000"), D("46000")]),
        *series(METRIC_STH_SOPR, [D("1.01"), D("1.02")]),
    ]
    btc = build(rows, horizon="weekly")
    eth = build(rows, asset="ETH", horizon="weekly", price=D("3000"))
    for cohort in ("STH", "LTH"):
        assert btc["cost_distance"][cohort]["value"] is not None
        assert eth["cost_distance"][cohort]["value"] is None
    for metric in (METRIC_STH_REALIZED_PRICE, METRIC_LTH_REALIZED_PRICE, METRIC_STH_SOPR):
        assert btc["metrics"][metric]["value"] is not None
        assert eth["metrics"][metric]["value"] is None
        assert eth["metrics"][metric]["state"] == "not_applicable"
    # ETH 只剩 NUPL 适用且未提供 → 整个覆盖是 source_unavailable，但群体指标仍是
    # not_applicable（"不适用"和"没数据"是两件事）。
    assert eth["coverage"]["status"] == "source_unavailable"
    assert set(eth["coverage"]["not_applicable"]) == {
        METRIC_STH_REALIZED_PRICE,
        METRIC_LTH_REALIZED_PRICE,
        METRIC_STH_SOPR,
    }
    # BTC 侧数值不得以任何形式出现在 ETH 负载里。
    eth_blob = json.dumps(eth, ensure_ascii=False, default=str)
    for btc_only_value in ("79000", "80000", "45000", "46000", "95000"):
        assert btc_only_value not in eth_blob, btc_only_value


def test_eth_can_use_its_own_nupl_definition_without_btc_thresholds():
    eth_nupl = observation(
        METRIC_NUPL,
        D("0.20"),
        asset="ETH",
        definition_kwargs={"supply_scope": "eth_circulating_supply"},
    )
    payload = build([eth_nupl], asset="ETH", horizon="weekly", price=D("3000"))
    metric = payload["metrics"][METRIC_NUPL]
    assert metric["value"] == D("0.20")
    assert metric["state"] == "ready"
    # 群体成本指标仍然 not_applicable，不会被 ETH NUPL 的可用性带着一起"上线"。
    assert payload["metrics"][METRIC_STH_REALIZED_PRICE]["state"] == "not_applicable"
    assert payload["cost_distance"]["STH"]["value"] is None


def test_btc_capitalization_snapshot_cannot_derive_eth_nupl():
    payload = build(
        [observation(METRIC_NUPL, D("0.2"), asset="ETH")],
        asset="ETH",
        capitalization=caps(asset="BTC"),
    )
    mvrv = payload["derived"]["mvrv"]
    assert mvrv["state"] == "asset_scope_rejected"
    assert mvrv["reason"] == "capitalization_asset_mismatch"
    assert mvrv["value"] is None


def test_eth_capitalization_snapshot_derives_only_for_eth():
    snapshot = caps(asset="ETH", market_cap=D("400000000000"), realized_cap=D("200000000000"))
    payload = build(asset="ETH", capitalization=snapshot)
    assert payload["asset"] == "ETH"
    assert payload["derived"]["mvrv"]["value"] == D("2")
    assert payload["derived"]["mvrv"]["asset"] == "ETH"


def test_applicability_block_declares_btc_only_scope():
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("80000")]))
    applicability = payload["applicability"]
    assert applicability["asset"] == "BTC"
    assert METRIC_STH_REALIZED_PRICE in applicability["btc_only_metrics"]
    assert applicability["asset_scope_enforced"] is True
    assert applicability["provider_definition_equivalence_assumed"] is False


# ---------------------------------------------------------------------------
# 9. 空输入 / 能力缺口（source_unavailable，不伪造）
# ---------------------------------------------------------------------------


def test_empty_input_reports_source_unavailable_for_every_metric():
    payload = build([])
    for metric in (
        METRIC_STH_REALIZED_PRICE,
        METRIC_LTH_REALIZED_PRICE,
        METRIC_STH_SOPR,
        METRIC_NUPL,
    ):
        assert payload["metrics"][metric]["state"] == "source_unavailable"
        assert payload["metrics"][metric]["value"] is None
        assert payload["metrics"][metric]["trigger_eligible"] is False
    assert payload["coverage"]["status"] == "source_unavailable"
    assert payload["derived"]["mvrv"]["state"] == "not_supplied"
    assert payload["derived"]["nupl_from_mvrv"]["value"] is None
    assert payload["directional_conclusion"] is None


def test_missing_value_is_not_zero():
    row = observation(value=None)
    metric = build([row])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "missing"
    assert metric["value"] is None
    assert metric["raw_value"] is None
    assert metric["level_status"] == "missing_value"
    assert metric["trigger_eligible"] is False


def test_zero_realized_price_is_invalid_not_cheap():
    row = observation(value=D("0"))
    metric = build([row])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "invalid_source_value"
    assert metric["level_status"] == "realized_price_zero"
    assert metric["value"] is None
    assert metric["risk_action"] == "tighten_only"


def test_negative_realized_price_is_invalid():
    row = observation(value=D("-1"))
    metric = build([row])["metrics"][METRIC_STH_REALIZED_PRICE]
    assert metric["state"] == "invalid_source_value"
    assert metric["level_status"] == "non_positive_realized_price"
    assert metric["value"] is None


def test_float_value_is_rejected():
    with pytest.raises(OnchainContextError) as error:
        observation(value=80000.0)
    assert error.value.code == "onchain_decimal_required"


def test_negative_price_makes_cost_distance_unavailable():
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("80000")]), price=D("-1"))
    entry = payload["cost_distance"]["STH"]
    assert entry["status"] == "price_non_positive"
    assert entry["value"] is None
    assert payload["price"]["status"] == "unavailable"


def test_provider_integration_block_is_published_with_capabilities():
    payload = build([])
    rows = {row["provider"]: row for row in payload["provider_integration"]}
    assert rows["bgeometrics"]["integration_state"] == "not_integrated"
    assert rows["coinmetrics"]["integration_state"] == "adapter_partial"


def test_non_claims_are_published_and_directional_conclusion_is_none():
    payload = build(series(METRIC_STH_REALIZED_PRICE, [D("80000")]))
    assert payload["directional_conclusion"] is None
    assert payload["realtime_trigger"] is False
    assert "provider_definition_equivalence" in payload["non_claims"]
    assert "holder_actual_stop_loss_price" in payload["non_claims"]


def test_observations_must_be_onchain_observation_instances():
    with pytest.raises(OnchainContextError) as error:
        build([{"metric": METRIC_STH_REALIZED_PRICE, "value": "80000"}])
    assert error.value.code == "onchain_observation_required"


def test_as_of_requires_timezone():
    with pytest.raises(OnchainContextError) as error:
        build_onchain_context([], horizon="daily", as_of=datetime(2026, 11, 16, 12, 0))
    assert error.value.code == "onchain_timezone_required"


def test_daily_publication_window_constant_matches_documented_hours():
    assert DAILY_NEW_PUBLICATION_MAX_AGE_SECONDS == 26 * 3600
