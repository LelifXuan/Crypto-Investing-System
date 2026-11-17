"""P03.4 影子对照测试（G-V01：新旧结果对照，差异可解释、不可比单列）。

对应路线图 §8 P03.4 与验收矩阵 G-V01：

- **G-V01 哈希一致 100%**：相同冻结输入/参数/版本 → 新侧业务哈希稳定，
  且两侧业务内容一致时哈希相同；改一个价位即改哈希（不是恒等函数）。
- **四类差异各有正例**：correction / strategy_change / source_diff / unexplained
  各用一个最小场景钉住判定依据（basis），且互斥。
- **不可比输入不产出差异**：来源/标的不同时判 INCOMPARABLE，``differences`` 为空。
- **unexplained > 0 时门禁为 False**；覆盖不足时门禁也为 False。
- **报告可序列化且数字自洽**：JSON 往返成功，计数分区之和 = total。

断言只锁定规格能逐字核对的事实（四类语义、basis、门禁条件、计数恒等式），
不复制实现细节；期望价位全部手写在 fixture 里，不由被测模块反推。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import Direction, Instrument, Market
from app.services.trading_workspace import shadow_compare as sc
from app.services.trading_workspace.profiles import get_profile
from app.services.trading_workspace.setups import (
    SETUP_RULES_VERSION,
    Bar,
    SetupInputs,
    StructureContext,
    StructureLevel,
    StructureTrend,
    evaluate_setups,
)

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
AS_OF = T0 + timedelta(days=7)
PROFILE = get_profile("crypto_daily")
INSTRUMENT_ID = "BTC-USDT-PERP"
HORIZON = "daily"
BAR_INTERVAL = "1d"
PROFILE_VERSION = "crypto-daily-v1"
SOURCE = "okx-candles"
LEGACY_RULES = "unified-signal-v17"
LEGACY_PIPELINE = "strategy-unified-v3"


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------


def _bars(specs: list[tuple[str, str, str, str]]) -> tuple[Bar, ...]:
    return tuple(
        Bar.from_ohlc(index, open_, high, low, close, T0 + timedelta(days=index + 1))
        for index, (open_, high, low, close) in enumerate(specs)
    )


def _instrument(
    *, instrument_id: str = INSTRUMENT_ID, market: Market = Market.CRYPTO
) -> Instrument:
    return Instrument(
        instrument_id=instrument_id,
        market=market,
        asset="BTC",
        venue="OKX",
        product="perp",
        quote_currency="USD",
        settle_currency="USD",
        multiplier=D("1"),
        tick_size=D("0.1"),
        lot_size=D("0.001"),
        calendar_id="crypto-24x7",
        valid_from=T0,
        shortable=True,
    )


#: 规则一多头基准（与 setups 测试同一几何：区域 99.5—100.5、止损 99.0、
#: 目标 110、追价 103.5、ATR 平直 2、tick 0.1）。新侧真值手算写死在下表。
PULLBACK_LONG_BARS = _bars(
    [
        ("104", "110.5", "103", "105"),
        ("105", "106", "99.5", "104"),
        ("104", "107", "103", "106.5"),
        ("106.5", "109", "105", "108"),
        ("108", "108.5", "100", "101"),
        ("101", "103", "100.8", "102.5"),
    ]
)
PULLBACK_LONG_LEVELS = (
    StructureLevel.of("resistance", "110", 0, 1, "swing high above"),
    StructureLevel.of("support", "100", 1, 3, "HL support"),
)


def _sample(
    *,
    label: str = "btc-daily",
    source_id: str = SOURCE,
    instrument_id: str = INSTRUMENT_ID,
    as_of: datetime = AS_OF,
) -> sc.ShadowInputs:
    inputs = SetupInputs(
        instrument=_instrument(instrument_id=instrument_id),
        profile=PROFILE,
        as_of=as_of,
        bars=PULLBACK_LONG_BARS,
        atr=[D("2")] * len(PULLBACK_LONG_BARS),
        structure=StructureContext(StructureTrend.UP, PULLBACK_LONG_LEVELS),
    )
    return sc.ShadowInputs(inputs=inputs, source_id=source_id, label=label)


def _provenance(sample: sc.ShadowInputs, **overrides: object) -> sc.LegacyProvenance:
    fields: dict[str, object] = {
        "pipeline_version": LEGACY_PIPELINE,
        "rules_version": LEGACY_RULES,
        "source_id": sample.source_id,
        "input_hash": sample.frozen_input_hash(),
        "instrument_id": sample.instrument_id,
        "primary_horizon": HORIZON,
        "bar_interval": BAR_INTERVAL,
        "profile_version": PROFILE_VERSION,
        "as_of": sample.as_of,
    }
    fields.update(overrides)
    return sc.LegacyProvenance(**fields)  # type: ignore[arg-type]


def _new_records(sample: sc.ShadowInputs) -> dict[str, sc.NewSideRecord]:
    records = [sc.NewSideRecord.from_evaluation(item) for item in evaluate_setups(sample.inputs)]
    return {record.key().as_text(): record for record in records}


#: 与新侧完全一致的四条旧记录（真值取自 fixtures 的手算几何，不含未产生候选的组合）。
EXPECTED_MATCH_STATES: dict[str, str | None] = {
    "trend_pullback:long": "triggered",
    "trend_pullback:short": None,
    "breakout_retest:long": "watching",
    "breakout_retest:short": "watching",
}


def _matching_records(sample: sc.ShadowInputs) -> tuple[sc.LegacyRecord, ...]:
    """按新侧真值构造「旧侧恰好相同」的记录集合（用于哈希一致正例）。"""
    new = _new_records(sample)
    records: list[sc.LegacyRecord] = []
    for key, record in new.items():
        assert record.state == EXPECTED_MATCH_STATES[key], key
        records.append(
            sc.LegacyRecord(
                setup_key=record.setup_key,
                direction=record.direction,
                rule_family="legacy_vote",
                state=record.state,
                entry_zone_low=record.entry_zone_low,
                entry_zone_high=record.entry_zone_high,
                protective_stop=record.protective_stop,
                target=record.target,
                chase_limit=record.chase_limit,
                rr_screen=record.rr_screen,
            )
        )
    return tuple(records)


def _runner(result: sc.LegacyResultSet) -> sc.LegacyRunner:
    """固定回执的旧管线替身（本模块只要求可调用，不要求真实旧 service）。"""

    def run(_sample: sc.ShadowInputs) -> sc.LegacyResultSet:
        return result

    return run


def _compare(
    result: sc.LegacyResultSet,
    *,
    samples: tuple[sc.ShadowInputs, ...] | None = None,
    **kwargs: object,
) -> sc.ShadowReport:
    prepared = samples or (_sample(),)
    options: dict[str, object] = {
        "expected_legacy_rules_version": LEGACY_RULES,
        "min_compared_units": 1,
    }
    options.update(kwargs)
    return sc.compare_shadow(prepared, _runner(result), **options)  # type: ignore[arg-type]


def _phase1_records() -> tuple[sc.LegacyRecord, ...]:
    """P00 盘点口径的旧规则族：price_breakout / compression_breakout / left_trial。

    旧规则族**没有** trend_pullback / breakout_retest 的对应规则，因此这组记录
    只用于说明「旧结果仍在、新规则另立」，不用于伪造同名对照。
    """
    return (
        sc.LegacyRecord(
            setup_key="price_breakout",
            direction=Direction.LONG,
            rule_family="price_breakout",
            state="triggered",
        ),
        sc.LegacyRecord(
            setup_key="compression_breakout",
            direction=Direction.LONG,
            rule_family="compression_breakout",
            state="watching",
        ),
        sc.LegacyRecord(
            setup_key="left_trial",
            direction=Direction.SHORT,
            rule_family="left_trial",
            state=None,
        ),
    )


#: 旧规则族对新两类规则「没有对应规则」的显式声明。
NEW_KEYS_DECLARED_ABSENT: tuple[sc.ComparisonKey, ...] = (
    sc.ComparisonKey("trend_pullback", Direction.LONG),
    sc.ComparisonKey("trend_pullback", Direction.SHORT),
    sc.ComparisonKey("breakout_retest", Direction.LONG),
    sc.ComparisonKey("breakout_retest", Direction.SHORT),
)


# ---------------------------------------------------------------------------
# 1. G-V01：同输入同版本哈希一致 100%
# ---------------------------------------------------------------------------


def test_same_frozen_input_yields_identical_hash_and_records():
    """同一冻结输入两次构造：输入哈希、业务哈希、字段值全部一致。"""
    first = _sample(label="btc-daily")
    second = _sample(label="btc-daily")
    assert first.frozen_input_hash() == second.frozen_input_hash()

    records_a = _matching_records(first)
    records_b = _matching_records(second)
    assert sc.legacy_business_hash(records_a) == sc.legacy_business_hash(records_b)
    assert sc.new_side_business_hash(
        [sc.NewSideRecord.from_evaluation(item) for item in evaluate_setups(first.inputs)]
    ) == sc.new_side_business_hash(
        [sc.NewSideRecord.from_evaluation(item) for item in evaluate_setups(second.inputs)]
    )


def test_matching_legacy_result_produces_identical_business_hash():
    """旧侧与新侧业务内容一致时，两侧哈希必须相同（哈希不是恒等函数）。"""
    sample = _sample()
    records = _matching_records(sample)
    report = _compare(sc.LegacyResultSet(_provenance(sample), records))
    comparison = report.samples[0]
    assert comparison.business_hash_consistent is True
    assert comparison.new_business_hash == comparison.legacy_business_hash
    assert report.business_hash_checked_samples == 1
    assert report.business_hash_consistent_samples == 1
    assert report.matched_count == report.total == 4
    assert report.unexplained_count == 0


def test_changed_price_changes_business_hash():
    """改动一个价位就必须改哈希：证明哈希反映内容而不是固定常量。"""
    sample = _sample()
    records = list(_matching_records(sample))
    baseline = sc.legacy_business_hash(records)
    records[0] = sc.LegacyRecord(
        setup_key=records[0].setup_key,
        direction=records[0].direction,
        rule_family=records[0].rule_family,
        state=records[0].state,
        entry_zone_low=records[0].entry_zone_low,
        entry_zone_high=records[0].entry_zone_high,
        protective_stop=records[0].protective_stop,
        target=D("109"),  # 只有一个字段变了
        chase_limit=records[0].chase_limit,
        rr_screen=records[0].rr_screen,
    )
    assert sc.legacy_business_hash(records) != baseline


def test_missing_value_and_empty_string_do_not_collide_in_hash():
    """``None`` 与空串必须哈希不同（否则缺失会被当成空值静默相等）。"""
    absent_state = sc.LegacyRecord("trend_pullback", "long", "legacy_vote", state=None)
    empty_state = sc.LegacyRecord("trend_pullback", "long", "legacy_vote", state="")
    absent_screen = sc.LegacyRecord(
        "trend_pullback", "long", "legacy_vote", state="watching", rr_screen=None
    )
    empty_screen = sc.LegacyRecord(
        "trend_pullback", "long", "legacy_vote", state="watching", rr_screen=""
    )
    assert sc.legacy_business_hash([absent_state]) != sc.legacy_business_hash([empty_state])
    assert sc.legacy_business_hash([absent_screen]) != sc.legacy_business_hash([empty_screen])


def test_legacy_price_rejects_empty_string_and_float():
    """旧侧价格字段必须是精确数值：空串和 float 都不得充当「缺失/近似值」。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyRecord("trend_pullback", "long", "legacy_vote", target="")
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyRecord("trend_pullback", "long", "legacy_vote", target=1.5)


def test_frozen_input_hash_ignores_source_identity():
    """来源是身份、内容是事实：同内容不同 source_id 仍得同一内容哈希。"""
    assert (
        _sample(label="a", source_id="okx-candles").frozen_input_hash()
        == _sample(label="b", source_id="binance-candles").frozen_input_hash()
    )


def test_frozen_input_hash_changes_with_content():
    """内容变化（不同 as_of 裁剪）必须改变输入哈希。"""
    baseline = _sample().frozen_input_hash()
    assert _sample(as_of=AS_OF - timedelta(days=1)).frozen_input_hash() != baseline


# ---------------------------------------------------------------------------
# 2. 四类差异各有正例
# ---------------------------------------------------------------------------


def test_correction_when_legacy_geometry_is_invalid():
    """旧结果把止损放进入场区：几何违反 → correction，并给出不变量依据。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("100.2"),  # 落进入场区内部
        target=D("110"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    assert report.correction_count == 1
    assert report.unexplained_count == 0
    unit = next(item for item in report.units if item.verdict is sc.ShadowVerdict.CORRECTION)
    assert unit.key.as_text() == "trend_pullback:long"
    assert unit.basis == sc.BASIS_LEGACY_INVARIANT
    assert sc.INVARIANT_PROTECTIVE_OUTSIDE_ZONE in unit.explanation
    evidence = next(item for item in unit.differences if item.path == "protective_stop")
    # 证据必须显示双方的真实值，而不是「两边都一样」的字段。
    assert evidence.legacy_value == "100.2"
    assert evidence.new_value == "99"


@pytest.mark.parametrize(
    ("overrides", "invariant"),
    [
        ({"entry_zone_low": D("101"), "entry_zone_high": D("100")}, sc.INVARIANT_ZONE_ORDER),
        ({"entry_zone_low": D("0"), "entry_zone_high": D("0")}, sc.INVARIANT_ZONE_POSITIVE),
        ({"protective_stop": D("100.5")}, sc.INVARIANT_PROTECTIVE_OUTSIDE_ZONE),
        ({"target": D("99")}, sc.INVARIANT_TARGET_BEYOND_ZONE),
        ({"chase_limit": D("99")}, sc.INVARIANT_CHASE_LIMIT_REACHABLE),
    ],
)
def test_correction_covers_each_geometry_invariant(overrides: dict, invariant: str):
    """每条几何不变量都能单独把旧结果判成 correction（判定依据可核对）。"""
    sample = _sample()
    records = list(_matching_records(sample))
    fields: dict[str, object] = {
        "setup_key": "trend_pullback",
        "direction": "long",
        "rule_family": "legacy_vote",
        "state": "triggered",
        "entry_zone_low": D("99.5"),
        "entry_zone_high": D("100.5"),
        "protective_stop": D("99"),
        "target": D("110"),
        "chase_limit": D("103.5"),
        "rr_screen": "pass",
    }
    fields.update(overrides)
    records[0] = sc.LegacyRecord(**fields)  # type: ignore[arg-type]
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    unit = next(item for item in report.units if item.key.as_text() == "trend_pullback:long")
    assert unit.verdict is sc.ShadowVerdict.CORRECTION, unit.explanation
    assert invariant in unit.explanation


def test_correction_covers_legacy_arithmetic_contradiction():
    """旧侧自报净收益/净风险/比率互相矛盾 → correction（不是策略变化）。"""
    violations = sc.check_geometry_invariants(
        direction=Direction.LONG,
        net_reward=D("9.2895"),
        net_risk=D("1.6995"),
        net_reward_risk=D("99"),
    )
    assert [item.invariant for item in violations] == [sc.INVARIANT_RR_CONSISTENT]
    zero_risk = sc.check_geometry_invariants(
        direction=Direction.LONG, net_reward=D("1"), net_risk=D("0")
    )
    assert [item.invariant for item in zero_risk] == [sc.INVARIANT_RISK_POSITIVE]


def test_strategy_change_when_delta_is_registered():
    """目标价不同 + 已登记规则差异 → strategy_change（附原因，不进 unexplained）。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("109"),  # 旧规则取更近的目标
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    delta = sc.StrategyDelta(
        "target",
        "new rule anchors the target on the nearest confirmed swing; "
        "legacy used a fixed R multiple",
        setup_key="trend_pullback",
        direction="long",
    )
    report = _compare(
        sc.LegacyResultSet(_provenance(sample), tuple(records)),
        strategy_deltas=(delta,),
    )
    assert report.strategy_change_count == 1
    assert report.unexplained_count == 0
    unit = next(item for item in report.units if item.verdict is sc.ShadowVerdict.STRATEGY_CHANGE)
    assert unit.basis == sc.BASIS_DECLARED_DELTA
    assert delta.reason in unit.explanation
    evidence = next(item for item in unit.differences if item.path == "target")
    assert (evidence.legacy_value, evidence.new_value) == ("109", "110")
    assert evidence.basis == sc.BASIS_DECLARED_DELTA
    assert evidence.explanation == delta.reason


def test_strategy_change_when_legacy_declares_field_not_produced():
    """旧规则族声明不产出追价上限 → strategy_change（not_produced 依据）。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("110"),
        chase_limit=None,
        rr_screen="pass",
        not_produced=("chase_limit",),
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    assert report.strategy_change_count == 1
    assert report.unexplained_count == 0
    unit = next(item for item in report.units if item.verdict is sc.ShadowVerdict.STRATEGY_CHANGE)
    evidence = next(item for item in unit.differences if item.path == "chase_limit")
    assert evidence.basis == sc.BASIS_NOT_PRODUCED


def test_strategy_change_when_legacy_rule_family_has_no_counterpart():
    """旧规则族（price_breakout 等）没有新规则对应项 → strategy_change，不改名称。"""
    sample = _sample()
    legacy = sc.LegacyResultSet(
        _provenance(sample), _phase1_records(), absent_keys=NEW_KEYS_DECLARED_ABSENT
    )
    report = _compare(legacy)
    assert report.unexplained_count == 0
    # 旧 3 条规则 + 新 4 条规则，全部归为策略变化/缺席，而非被改成新规则业绩。
    assert report.strategy_change_count == 7
    bases = {unit.basis for unit in report.units}
    assert sc.BASIS_LEGACY_RULE_ABSENT in bases
    assert sc.BASIS_NEW_RULE_ABSENT in bases
    # 缺席单位不算真实逐字段覆盖（否则用未迁移规则凑样本）。
    assert report.field_compared_count == 0


def test_undeclared_absent_keys_become_unexplained():
    """旧侧既不提供记录也不声明缺席 → 不得静默算作策略变化，必须是 unexplained。"""
    sample = _sample()
    legacy = sc.LegacyResultSet(_provenance(sample), _phase1_records())
    report = _compare(legacy)
    assert report.unexplained_count == 4
    assert all(unit.basis == sc.BASIS_MISSING_LEGACY for unit in report.unexplained_units)
    assert sc.can_switch_to_new(report, min_compared_units=0) is False


def test_unexplained_when_field_differs_without_reason():
    """字段不同且没有任何解释 → unexplained，并列出字段路径与双方值。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("109"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    assert report.unexplained_count == 1
    assert report.strategy_change_count == 0
    unit = report.unexplained_units[0]
    assert unit.key.as_text() == "trend_pullback:long"
    assert unit.basis == sc.BASIS_NO_EXPLANATION
    assert [(item.path, item.legacy_value, item.new_value) for item in unit.differences] == [
        ("target", "109", "110")
    ]
    # 未解释证据不得携带「已解决」解释。
    assert unit.differences[0].explanation is None


def test_unexplained_when_legacy_record_is_missing_without_declaration():
    """旧侧既没记录也没声明缺席 → unexplained（缺证据不等于可解释）。"""
    sample = _sample()
    records = [
        record
        for record in _matching_records(sample)
        if record.key().as_text() != "breakout_retest:short"
    ]
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    unit = next(item for item in report.unexplained_units)
    assert unit.basis == sc.BASIS_MISSING_LEGACY
    assert report.unexplained_count == 1


def test_source_diff_is_incomparable_and_emits_no_field_differences():
    """来源身份不同 → source_diff 记为不可比，且不产出任何字段差异。"""
    sample = _sample(source_id="okx-candles")
    legacy = sc.LegacyResultSet(
        _provenance(sample, source_id="binance-candles"), _matching_records(sample)
    )
    report = _compare(legacy)
    assert report.source_diff_count == report.incomparable_count == 4
    assert report.unexplained_count == 0
    assert report.compared_count == 0
    assert all(unit.differences == () for unit in report.units)
    assert all(unit.verdict is sc.ShadowVerdict.INCOMPARABLE for unit in report.units)
    assert all(
        unit.incomparable_reason is sc.IncomparableReason.SOURCE_IDENTITY for unit in report.units
    )
    # 不可比样本不比较业务哈希（跨输入比哈希会误报不一致）。
    assert report.samples[0].business_hash_consistent is None


# ---------------------------------------------------------------------------
# 3. 不可比判定（不强行比较）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"instrument_id": "ETH-USDT-PERP"}, sc.IncomparableReason.INSTRUMENT),
        ({"primary_horizon": "weekly"}, sc.IncomparableReason.HORIZON),
        ({"bar_interval": "1w"}, sc.IncomparableReason.HORIZON),
        ({"profile_version": "crypto-daily-v2"}, sc.IncomparableReason.PROFILE_VERSION),
        ({"as_of": AS_OF - timedelta(days=3)}, sc.IncomparableReason.AS_OF),
        ({"rules_version": "unified-signal-v16"}, sc.IncomparableReason.PARAM_VERSION),
        ({"input_hash": "0" * 64}, sc.IncomparableReason.INPUT_HASH),
    ],
)
def test_incomparable_reasons(overrides: dict, reason: sc.IncomparableReason):
    """任一身份/参数/内容不一致都必须判不可比，而不是当成字段差异。"""
    sample = _sample()
    report = _compare(
        sc.LegacyResultSet(_provenance(sample, **overrides), _matching_records(sample))
    )
    assert report.incomparable_count == report.total
    assert report.unexplained_count == 0
    assert report.correction_count == 0
    assert report.strategy_change_count == 0
    assert report.source_diff_count == 0
    assert all(unit.incomparable_reason is reason for unit in report.units)
    assert all(unit.differences == () for unit in report.units)


def test_incomparable_identity_wins_over_input_hash():
    """身份不同优先归因为身份，而不是内容哈希（解释顺序固定）。"""
    sample = _sample()
    provenance = _provenance(sample, instrument_id="ETH-USDT-PERP", input_hash="0" * 64)
    report = _compare(sc.LegacyResultSet(provenance, _matching_records(sample)))
    assert all(
        unit.incomparable_reason is sc.IncomparableReason.INSTRUMENT for unit in report.units
    )


def test_incomparable_source_identity_wins_over_param_version():
    """来源不同时归因为 source_diff（不是参数版本）。"""
    sample = _sample()
    provenance = _provenance(sample, source_id="binance-candles", rules_version="other-v1")
    report = _compare(sc.LegacyResultSet(provenance, _matching_records(sample)))
    assert report.source_diff_count == report.total


# ---------------------------------------------------------------------------
# 4. 切换门禁
# ---------------------------------------------------------------------------


def test_gate_open_only_when_everything_clean():
    """未解释 0、不可比 0、覆盖达标 → 允许切换。"""
    sample = _sample()
    report = _compare(sc.LegacyResultSet(_provenance(sample), _matching_records(sample)))
    assert sc.switch_blockers(report) == ()
    assert sc.can_switch_to_new(report) is True


def test_gate_closed_when_unexplained_positive():
    """unexplained > 0 → 门禁必须为 False（路线图「未解释关键字段差异为 0 才切换」）。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("109"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    assert report.unexplained_count == 1
    assert sc.can_switch_to_new(report) is False
    assert any(blocker.startswith("unexplained=") for blocker in sc.switch_blockers(report))


def test_gate_closed_when_incomparable_positive():
    """存在不可比样本 → 门禁为 False（不可比不能当作「一致」）。"""
    sample = _sample()
    provenance = _provenance(sample, instrument_id="ETH-USDT-PERP")
    report = _compare(sc.LegacyResultSet(provenance, _matching_records(sample)))
    assert report.unexplained_count == 0
    assert report.incomparable_count > 0
    assert sc.can_switch_to_new(report) is False
    assert any(blocker.startswith("incomparable=") for blocker in sc.switch_blockers(report))


def test_gate_closed_when_sample_coverage_below_threshold():
    """默认阈值 100：单样本即使完全一致也不得直接切换。"""
    sample = _sample()
    report = sc.compare_shadow(
        (sample,),
        _runner(sc.LegacyResultSet(_provenance(sample), _matching_records(sample))),
        expected_legacy_rules_version=LEGACY_RULES,
    )
    assert report.min_compared_units == sc.DEFAULT_MIN_COMPARED_UNITS == 100
    assert report.field_compared_count == 4
    assert sc.can_switch_to_new(report) is False
    assert any(
        blocker.startswith("insufficient_coverage=4/100") for blocker in sc.switch_blockers(report)
    )
    # 显式下调阈值时可以放行，且下调值写进报告（不被隐藏）。
    assert sc.can_switch_to_new(report, min_compared_units=4) is True
    assert sc.can_switch_to_new(report, min_compared_units=5) is False


def test_threshold_override_is_recorded_in_report():
    """调用方下调阈值必须落在报告里，供审计核对。"""
    sample = _sample()
    report = _compare(
        sc.LegacyResultSet(_provenance(sample), _matching_records(sample)),
        min_compared_units=4,
    )
    assert report.min_compared_units == 4
    assert report.as_dict()["min_compared_units"] == 4


def test_absent_units_do_not_satisfy_coverage_threshold():
    """只有旧规则缺席（无真实逐字段比对）时，覆盖计数必须为 0。"""
    sample = _sample()
    report = _compare(
        sc.LegacyResultSet(
            _provenance(sample), _phase1_records(), absent_keys=NEW_KEYS_DECLARED_ABSENT
        ),
        min_compared_units=0,
    )
    assert report.field_compared_count == 0
    assert report.coverage_ratio == D("0")
    assert sc.switch_blockers(report) == ()  # 阈值为 0 且无未解释/不可比时不阻断
    assert sc.can_switch_to_new(report, min_compared_units=1) is False


def test_gate_closed_when_report_mixes_legacy_rules_versions():
    """一个报告混多个旧规则版本 → 口径不统一，门禁关闭但仍可存档。"""
    first = _sample(label="btc-daily")
    second = _sample(label="btc-daily-prev", as_of=AS_OF - timedelta(days=1))
    report = sc.ShadowReport(
        samples=(
            sc.SampleComparison(
                sample_id="s1",
                instrument_id=first.instrument_id,
                primary_horizon=HORIZON,
                profile_version=PROFILE_VERSION,
                as_of=first.as_of,
                source_id=first.source_id,
                input_hash=first.frozen_input_hash(),
                new_business_hash="a" * 64,
                legacy_rules_version="unified-signal-v16",
                units=(
                    sc.UnitComparison(
                        key=sc.ComparisonKey("trend_pullback", Direction.LONG),
                        verdict=sc.ShadowVerdict.MATCH,
                        basis=sc.BASIS_FIELDS_IDENTICAL,
                    ),
                ),
            ),
            sc.SampleComparison(
                sample_id="s2",
                instrument_id=second.instrument_id,
                primary_horizon=HORIZON,
                profile_version=PROFILE_VERSION,
                as_of=second.as_of,
                source_id=second.source_id,
                input_hash=second.frozen_input_hash(),
                new_business_hash="b" * 64,
                legacy_rules_version="unified-signal-v17",
                units=(
                    sc.UnitComparison(
                        key=sc.ComparisonKey("trend_pullback", Direction.LONG),
                        verdict=sc.ShadowVerdict.MATCH,
                        basis=sc.BASIS_FIELDS_IDENTICAL,
                    ),
                ),
            ),
        ),
        min_compared_units=0,
    )
    assert report.mixed_legacy_rules_versions is True
    assert report.legacy_rules_version is None
    assert report.legacy_rules_versions == ("unified-signal-v16", "unified-signal-v17")
    assert sc.can_switch_to_new(report) is False
    assert any(
        blocker.startswith("mixed_legacy_versions=") for blocker in sc.switch_blockers(report)
    )
    # 仍是可序列化的有效存档（每样本各自记录了版本）。
    payload = report.as_dict()
    assert payload["mixed_legacy_rules_versions"] is True
    json.dumps(payload)


def test_not_produced_field_cannot_also_carry_a_value():
    """既声明「不产出」又同时给值 → 自相矛盾，必须拒绝而不是悄悄采信一方。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyRecord(
            "trend_pullback",
            "long",
            "legacy_vote",
            chase_limit=D("103.5"),
            not_produced=("chase_limit",),
        )


# ---------------------------------------------------------------------------
# 5. 报告结构与自洽
# ---------------------------------------------------------------------------


def test_report_counts_partition_to_total():
    """计数分区之和 = total；compared + incomparable = total。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("109"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    assert report.partition_sums_to_total is True
    assert (
        report.matched_count
        + report.correction_count
        + report.strategy_change_count
        + report.unexplained_count
        + report.incomparable_count
        == report.total
    )
    assert report.compared_count + report.incomparable_count == report.total
    assert report.source_diff_count <= report.incomparable_count
    assert report.field_compared_count <= report.compared_count


def test_report_is_json_serializable_and_roundtrips():
    """报告可序列化：Decimal 已字符串化、时间是 ISO，往返后数字不变。"""
    sample = _sample()
    records = list(_matching_records(sample))
    records[0] = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("109"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    report = _compare(sc.LegacyResultSet(_provenance(sample), tuple(records)))
    payload = report.as_dict()
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    restored = json.loads(text)
    assert restored["counts"] == payload["counts"]
    assert restored["report_version"] == sc.SHADOW_REPORT_VERSION
    assert restored["new_rules_version"] == SETUP_RULES_VERSION
    assert restored["new_research_only"] is True
    assert restored["legacy_rules_version"] == LEGACY_RULES
    counts = restored["counts"]
    assert counts["total"] == counts["compared"] + counts["incomparable"]
    assert (
        counts["matched"] + counts["correction"] + counts["strategy_change"] + counts["unexplained"]
        == counts["compared"]
    )
    unexplained_units = [
        unit
        for unit in restored["samples"][0]["units"]
        if unit["verdict"] == sc.ShadowVerdict.UNEXPLAINED.value
    ]
    assert unexplained_units[0]["differences"][0]["path"] == "target"
    assert unexplained_units[0]["differences"][0]["legacy_value"] == "109"
    assert unexplained_units[0]["differences"][0]["new_value"] == "110"


def test_report_records_new_side_version_and_research_only():
    """报告必须如实记录新侧规则版本与 research_only（不得把试验参数包装成已验证）。"""
    sample = _sample()
    report = _compare(sc.LegacyResultSet(_provenance(sample), _matching_records(sample)))
    assert report.new_rules_version == SETUP_RULES_VERSION
    assert report.new_research_only is True
    assert report.report_version == sc.SHADOW_REPORT_VERSION


# ---------------------------------------------------------------------------
# 6. 结构性约束（不变量与输入校验）
# ---------------------------------------------------------------------------


def test_unexplained_unit_rejects_resolved_explanation():
    """未解释证据不得携带已解决解释（结构上防止「假已解释」）。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.UnitComparison(
            key=sc.ComparisonKey("trend_pullback", Direction.LONG),
            verdict=sc.ShadowVerdict.UNEXPLAINED,
            basis=sc.BASIS_NO_EXPLANATION,
            differences=(
                sc.FieldDifference(
                    path="target",
                    legacy_value="109",
                    new_value="110",
                    basis=sc.BASIS_NO_EXPLANATION,
                    explanation="pretend this is explained",
                ),
            ),
        )


def test_incomparable_unit_rejects_field_differences():
    """不可比单位不得带差异（不可比 ≠ 差异）。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.UnitComparison(
            key=sc.ComparisonKey("trend_pullback", Direction.LONG),
            verdict=sc.ShadowVerdict.INCOMPARABLE,
            basis=sc.IncomparableReason.SOURCE_IDENTITY.value,
            incomparable_reason=sc.IncomparableReason.SOURCE_IDENTITY,
            differences=(
                sc.FieldDifference(path="target", legacy_value="109", new_value="110", basis="x"),
            ),
        )


def test_strategy_change_requires_explanation():
    """strategy_change 必须给原因（无原因就是未解释）。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.UnitComparison(
            key=sc.ComparisonKey("trend_pullback", Direction.LONG),
            verdict=sc.ShadowVerdict.STRATEGY_CHANGE,
            basis=sc.BASIS_DECLARED_DELTA,
            explanation="   ",
        )


def test_strategy_delta_requires_reason_and_known_field():
    """登记差异必须有原因，且字段必须是被对照字段（不允许用任意字段洗差异）。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.StrategyDelta("target", "")
    with pytest.raises(sc.ShadowCompareError):
        sc.StrategyDelta("net_reward", "not a compared field")


def test_legacy_record_rejects_float_and_unknown_not_produced():
    """旧侧价格禁止 float；not_produced 只能用被对照字段名。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyRecord("trend_pullback", "long", "legacy_vote", target=1.5)  # type: ignore[arg-type]
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyRecord("trend_pullback", "long", "legacy_vote", not_produced=("net_reward",))


def test_duplicate_legacy_records_are_rejected():
    """同一 key 两条旧记录会重复计数，必须拒绝。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyResultSet(
            _provenance(_sample()),
            (
                sc.LegacyRecord("trend_pullback", "long", "a"),
                sc.LegacyRecord("trend_pullback", "long", "b"),
            ),
        )


def test_record_both_provided_and_absent_is_rejected():
    """既提供记录又声明缺席 = 自相矛盾。"""
    sample = _sample()
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyResultSet(
            _provenance(sample),
            (sc.LegacyRecord("trend_pullback", "long", "a"),),
            absent_keys=(sc.ComparisonKey("trend_pullback", Direction.LONG),),
        )


def test_duplicate_samples_are_rejected():
    """同一样本重复提交会重复计数，必须拒绝。"""
    sample = _sample()
    with pytest.raises(sc.ShadowCompareError):
        sc.compare_shadow(
            (sample, sample),
            _runner(sc.LegacyResultSet(_provenance(sample), _matching_records(sample))),
            min_compared_units=1,
        )


def test_expected_new_version_mismatch_is_rejected():
    """调用方登记的版本与本次构建不一致时拒绝（不得冒充别的版本结果）。"""
    sample = _sample()
    with pytest.raises(sc.ShadowCompareError):
        sc.compare_shadow(
            (sample,),
            _runner(sc.LegacyResultSet(_provenance(sample), _matching_records(sample))),
            expected_new_rules_version="trading-workspace-setups-v2",
        )


def test_runner_must_return_legacy_result_set():
    """旧管线替身返回错误类型时明确报错，不静默当成「无记录」。"""
    sample = _sample()
    with pytest.raises(sc.ShadowCompareError):
        sc.compare_shadow((sample,), lambda _s: {"records": []})  # type: ignore[arg-type]


def test_new_side_invariant_violation_is_not_reported_as_correction():
    """新侧自身违反几何时记为 unexplained，绝不记成「修正了旧结果」。"""
    new = sc.NewSideRecord(
        setup_key="trend_pullback",
        direction=Direction.LONG,
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("100.2"),  # 新侧几何自身非法
        target=D("110"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    legacy = sc.LegacyRecord(
        setup_key="trend_pullback",
        direction="long",
        rule_family="legacy_vote",
        state="triggered",
        entry_zone_low=D("99.5"),
        entry_zone_high=D("100.5"),
        protective_stop=D("99"),
        target=D("110"),
        chase_limit=D("103.5"),
        rr_screen="pass",
    )
    unit = sc.classify_unit(new, legacy)
    assert unit.verdict is sc.ShadowVerdict.UNEXPLAINED
    assert unit.basis == sc.BASIS_NEW_INVARIANT


def test_classify_rejects_mismatched_units():
    """不同 key 的单位不能直接对照（防止串标的/串方向比较）。"""
    new = sc.NewSideRecord("trend_pullback", Direction.LONG, state="triggered")
    legacy = sc.LegacyRecord("breakout_retest", "long", "legacy_vote", state="triggered")
    with pytest.raises(sc.ShadowCompareError):
        sc.classify_unit(new, legacy)


def test_naive_as_of_is_rejected():
    """naive 时间必须拒绝（UTC-only 合同）。"""
    with pytest.raises(sc.ShadowCompareError):
        sc.LegacyProvenance(
            pipeline_version=LEGACY_PIPELINE,
            rules_version=LEGACY_RULES,
            source_id=SOURCE,
            input_hash="0" * 64,
            instrument_id=INSTRUMENT_ID,
            primary_horizon=HORIZON,
            bar_interval=BAR_INTERVAL,
            profile_version=PROFILE_VERSION,
            as_of=datetime(2026, 1, 8),  # noqa: DTZ001 - 故意构造 naive 反例
        )
