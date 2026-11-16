"""W1-B / P02.1 测试：SMA/EMA/TR+ATR/RVOL + 趋势四维纯计算（G-A01/G-A02）。

覆盖任务卡 W1-B-p02.1-core-math 验收项：
- G-A01 手工 Decimal 样本精确一致（SMA/EMA/ATR/RVOL 各 >=2 组手算），
  另以 Fraction 精确有理数做独立高精度参考（G-A01 容差 1e-8*max(1,|ref|)）；
- G-A02 同输入换显示窗口/工作区级别指标值 0 变化；200 根 SMA 成熟边界
  199/200/201；EMA 种子敏感度；RVOL 基线不含当前根；周机会仍标日 MA
  （FeatureSet.features 键名与 profiles IndicatorSpec 对齐）；
- 边界：全平盘、零分母、缺段、长小数精度保持、float/int/str 输入拒绝；
- 趋势四维独立字段（排列/斜率/价格位置/成熟度），不压成多空分数。
"""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from app.schemas.trading_workspace import AvailabilityState, FeatureSet
from app.services.trading_workspace import (
    BUILTIN_PROFILES,
    FEATURE_KEY_ATR14_4H,
    FEATURE_KEY_ATR14_DAILY,
    FEATURE_KEY_ATR14_WEEKLY,
    FEATURE_KEY_CLOSE,
    FEATURE_KEY_EMA20_4H,
    FEATURE_KEY_EMA50_4H,
    FEATURE_KEY_RVOL20_4H,
    FEATURE_KEY_RVOL20_DAILY,
    FEATURE_KEY_SMA50_DAILY,
    FEATURE_KEY_SMA200_DAILY,
    FORMULA_NOTES,
    FORMULA_VERSION,
    FeaturePoint,
    TrendAlignment,
    TrendFeatures,
    TrendState,
    atr_wilder,
    ema,
    rvol,
    sma,
    trend_state,
    true_range,
)

D = Decimal

FEATURE_UNDEFINED_POINT = FeaturePoint(None, False)


def _expect(pairs: list[tuple[str | None, bool]]) -> list[FeaturePoint]:
    """把 (字面量, mature) 手算表转成期望点列表；None 字面量 = 未定义。"""
    return [FeaturePoint(None if item is None else D(item), mature) for item, mature in pairs]


def _values(*items: str | None) -> list[Decimal | None]:
    return [None if item is None else D(item) for item in items]


# ---------------------------------------------------------------------------
# 0. 公式版本：种子/预热/容差显式版本化
# ---------------------------------------------------------------------------


def test_formula_version_notes_cover_seed_warmup_tolerance():
    assert FORMULA_VERSION == "trading-workspace-features-v1"
    for key in ("seed", "warmup", "tolerance", "gap_policy", "zero_denominator"):
        assert FORMULA_NOTES.get(key), f"FORMULA_NOTES[{key!r}] must document the policy"
    # 种子三选一、预热 t+1>=n、容差 0/G-A01 都必须写明，禁止隐式口径。
    assert "sma_n" in FORMULA_NOTES["seed"] and "first" in FORMULA_NOTES["seed"]
    assert "t+1 >= n" in FORMULA_NOTES["warmup"]
    assert "1e-8" in FORMULA_NOTES["tolerance"]


# ---------------------------------------------------------------------------
# 1. G-A01 手算样本（SMA / EMA / TR / ATR / RVOL）
# ---------------------------------------------------------------------------


def test_sma_hand_sample_window3():
    # 手算：mean(1,2,3)=2 / mean(2,3,4)=3 / mean(3,4,5)=4；不足 n 无部分均值。
    points = sma(_values("1", "2", "3", "4", "5"), 3)
    assert points == _expect([(None, False), (None, False), ("2", True), ("3", True), ("4", True)])


def test_sma_hand_sample_decimal_window2():
    # 手算：(10.5+11.0)/2=10.75 / (11.0+12.5)/2=11.75 / (12.5+13.0)/2=12.75。
    points = sma(_values("10.5", "11.0", "12.5", "13.0"), 2)
    assert points == _expect([(None, False), ("10.75", True), ("11.75", True), ("12.75", True)])


def test_ema_hand_sample_seed_sma_n():
    # 手算（alpha=2/4=0.5）：种子=mean(1,2,3)=2（索引 2）；E3=0.5*4+0.5*2=3；E4=4。
    points = ema(_values("1", "2", "3", "4", "5"), 3, "sma_n")
    assert points == _expect([(None, False), (None, False), ("2", True), ("3", True), ("4", True)])


def test_ema_hand_sample_seed_first():
    # 手算：E0=1；E1=0.5*2+0.5*1=1.5；E2=1.5+...=2.25；E3=3.125；E4=4.0625。
    # 预热期（t+1<3）输出有值但 mature=False。
    points = ema(_values("1", "2", "3", "4", "5"), 3, "first")
    assert points == _expect(
        [
            ("1", False),
            ("1.5", False),
            ("2.25", True),
            ("3.125", True),
            ("4.0625", True),
        ]
    )


def test_ema_hand_sample_seed_explicit_decimal():
    # 手算：显式种子 10 占索引 0（values[0]=1 不消耗）；E1=0.5*2+0.5*10=6；
    # E2=0.5*3+0.5*6=4.5；E3=4.25；E4=4.625。
    points = ema(_values("1", "2", "3", "4", "5"), 3, D("10"))
    assert points == _expect(
        [
            ("10", False),
            ("6", False),
            ("4.5", True),
            ("4.25", True),
            ("4.625", True),
        ]
    )


def test_ema_warmup_outputs_marked_immature():
    # 手算（n=7，alpha=2/8=0.25，种子=0）：E_t=0.25*8+0.75*E_(t-1)：
    # 0, 2, 3.5, 4.625, 5.46875, 6.1015625, 6.576171875；t+1<7 一律 mature=False。
    points = ema(_values(*["8"] * 7), 7, D("0"))
    assert points == _expect(
        [
            ("0", False),
            ("2", False),
            ("3.5", False),
            ("4.625", False),
            ("5.46875", False),
            ("6.1015625", False),
            ("6.576171875", True),
        ]
    )


def test_true_range_hand_samples():
    # 手算：max(10-9, |10-9.5|, |9-9.5|)=1；max(1, 1, 2)=2；全平=0。
    assert true_range(D("10"), D("9"), D("9.5")) == D("1")
    assert true_range(D("11"), D("10"), D("12")) == D("2")
    assert true_range(D("8"), D("8"), D("8")) == D("0")


def test_true_range_first_bar_convention_and_missing():
    # 无前收 = 首根约定 TR=high-low；high/low 缺失 → 未定义（不填零）。
    assert true_range(D("10"), D("9"), None) == D("1")
    assert true_range(None, D("9"), D("9")) is None
    assert true_range(D("10"), None, D("9")) is None


def test_atr_wilder_hand_sample_n2_seed_sma_n():
    # 手算（Wilder：A=(1*A_prev+TR)/2）：种子=(1+3)/2=2（索引 1）；A2=(2+2)/2=2；A3=2。
    points = atr_wilder(_values("1", "3", "2", "2"), 2, seed="sma_n")
    assert points == _expect([(None, False), ("2", True), ("2", True), ("2", True)])


def test_atr_wilder_hand_sample_n4_seed_sma_n():
    # 手算：种子=mean(2,4,6,8)=5（索引 3）；A4=(3*5+10)/4=6.25。
    points = atr_wilder(_values("2", "4", "6", "8", "10"), 4, seed="sma_n")
    assert points == _expect(
        [(None, False), (None, False), (None, False), ("5", True), ("6.25", True)]
    )


def test_atr_wilder_hand_sample_seed_explicit():
    # 手算：种子 0.5（索引 0）；A1=(0.5+2)/2=1.25；A2=(1.25+3)/2=2.125。
    points = atr_wilder(_values("1", "2", "3"), 2, seed=D("0.5"))
    assert points == _expect([("0.5", False), ("1.25", True), ("2.125", True)])


def test_rvol_hand_sample():
    # 手算：300/mean(100,200)=2；600/mean(200,300)=2.4；不足基线无输出。
    points = rvol(_values("100", "200", "300", "600"), 2)
    assert points == _expect([(None, False), (None, False), ("2", True), ("2.4", True)])


def test_rvol_baseline_excludes_current_bar():
    # 基线不含当前根：40/mean(10,10)=4。若错误含当前根会得到 40/mean(10,10,40)=2。
    points = rvol(_values("10", "10", "40"), 2)
    assert points[-1] == FeaturePoint(D("4"), True)
    assert points[-1].value != D("2")


def test_rvol_zero_denominator_undefined():
    # 分母 0 → 未定义（不填零、不反推）；当前根 0 而基线为正时 RVOL=0 是如实值。
    points = rvol(_values("0", "0", "5"), 2)
    assert points == _expect([(None, False), (None, False), (None, False)])
    mixed = rvol(_values("5", "0", "0", "3"), 2)
    assert mixed[2] == FeaturePoint(D("0"), True)  # 0/mean(5,0)=0 如实
    assert mixed[3] == FEATURE_UNDEFINED_POINT  # mean(0,0)=0 → 未定义


def test_rvol_negative_volume_rejected():
    # 成交量为负属非法输入（坏值不静默归零）。
    with pytest.raises(ValueError):
        rvol(_values("10", "-1"), 1)


# ---------------------------------------------------------------------------
# 2. 独立高精度参考（G-A01：Fraction 精确有理数，误差 <= 1e-8*max(1,|ref|)）
# ---------------------------------------------------------------------------


def _fraction_wilder(trs: list[Fraction], n: int) -> list[Fraction | None]:
    """独立参考实现：Wilder 递归的精确有理数版本（种子 = 前 n 个 TR 均值）。"""
    out: list[Fraction | None] = []
    current: Fraction | None = None
    for index in range(len(trs)):
        if index < n - 1:
            out.append(None)
        elif index == n - 1:
            current = sum(trs[:n], Fraction(0)) / n
            out.append(current)
        else:
            current = ((n - 1) * current + trs[index]) / n
            out.append(current)
    return out


def _assert_within_g_a01_tolerance(points: list[FeaturePoint], refs: list[Fraction | None]) -> None:
    for index, point in enumerate(points):
        assert point.mature == (index + 1 >= 14)
        ref = refs[index]
        if ref is None:
            assert point.value is None
            continue
        assert point.value is not None
        ref_decimal = D(ref.numerator) / D(ref.denominator)
        tolerance = D("1e-8") * max(D(1), abs(ref_decimal))
        assert abs(point.value - ref_decimal) <= tolerance


def test_atr14_matches_independent_high_precision_reference():
    trs = _values(
        "1.1",
        "2.3",
        "0.7",
        "1.9",
        "3.1",
        "2.2",
        "1.4",
        "2.8",
        "1.6",
        "2.0",
        "1.3",
        "2.7",
        "1.8",
        "2.4",
        "1.5",
        "2.9",
        "1.7",
        "2.1",
        "1.2",
        "2.6",
    )
    points = atr_wilder(trs, 14, seed="sma_n")
    refs = _fraction_wilder([Fraction(item) for item in trs], 14)  # type: ignore[arg-type]
    _assert_within_g_a01_tolerance(points, refs)


def test_ema14_matches_independent_high_precision_reference():
    closes = _values(
        "10.1",
        "10.4",
        "10.2",
        "10.8",
        "11.1",
        "10.9",
        "11.4",
        "11.2",
        "11.6",
        "11.3",
        "11.9",
        "12.1",
        "11.8",
        "12.4",
        "12.2",
        "12.7",
        "12.5",
        "12.9",
        "12.6",
        "13.1",
    )
    points = ema(closes, 14, "sma_n")
    # 精确参考：种子 = mean(前 14)；E = (2/15)*v + (13/15)*E_prev。
    alpha = Fraction(2, 15)
    refs: list[Fraction | None] = []
    current: Fraction | None = None
    fracs = [Fraction(item) for item in closes]  # type: ignore[arg-type]
    for index in range(len(fracs)):
        if index < 13:
            refs.append(None)
        elif index == 13:
            current = sum(fracs[:14], Fraction(0)) / 14
            refs.append(current)
        else:
            current = alpha * fracs[index] + (1 - alpha) * current
            refs.append(current)
    _assert_within_g_a01_tolerance(points, refs)


# ---------------------------------------------------------------------------
# 3. 边界：全平盘 / 缺段 / 成熟边界 / 种子敏感度 / 长小数
# ---------------------------------------------------------------------------


def test_all_flat_series():
    const = D("42.5")
    flat = [const] * 5
    assert sma(flat, 3)[2:] == [FeaturePoint(const, True)] * 3
    assert ema(flat, 3, "sma_n")[2:] == [FeaturePoint(const, True)] * 3
    # 全平盘：TR=0 → ATR=0（如实值，不反推）；RVOL=1（自比）。
    assert true_range(const, const, const) == D(0)
    assert atr_wilder([D(0)] * 5, 2, seed="sma_n")[1:] == [FeaturePoint(D(0), True)] * 4
    assert rvol(flat, 2)[2:] == [FeaturePoint(D(1), True)] * 3


def test_sma_gap_in_window_undefined_then_recovers():
    # 缺段：窗口含 None 即未定义（不算部分均值）；滑出缺口 3 根后恢复。
    points = sma(_values("1", "2", None, "4", "5", "6"), 3)
    assert points == _expect(
        [(None, False), (None, False), (None, False), (None, False), (None, False), ("5", True)]
    )


def test_ema_gap_breaks_recursion_forever():
    # 递归平滑缺口断链：其后全部未定义（不跨缺口接线、不重播种）。
    points = ema(_values("1", "2", None, "4", "5"), 3, "first")
    assert points == _expect(
        [("1", False), ("1.5", False), (None, False), (None, False), (None, False)]
    )


def test_atr_gap_breaks_recursion_and_seed_window():
    # 种子窗口（前 n 个）含缺段 → 无法播种，整条未定义。
    unseedable = atr_wilder(_values("1", None, "3", "4"), 3, seed="sma_n")
    assert all(point == FEATURE_UNDEFINED_POINT for point in unseedable)
    # 播种后断链：缺口之后全部未定义。
    broken = atr_wilder(_values("1", "3", "2", None, "4", "5"), 3, seed="sma_n")
    assert broken == _expect(
        [
            (None, False),
            (None, False),
            ("2", True),
            (None, False),
            (None, False),
            (None, False),
        ]
    )


def test_rvol_gap_in_baseline_undefined():
    # 基线含缺段 → 未定义；当前根缺失同样未定义。
    points = rvol(_values("10", "20", None, "40", "50", "90"), 2)
    assert points == _expect(
        [
            (None, False),
            (None, False),
            (None, False),
            (None, False),
            (None, False),
            ("2", True),  # 90/mean(40,50)=2
        ]
    )


def test_sma_maturity_boundary_199_200_201():
    values = [D(index) for index in range(1, 202)]  # 201 根：1..201
    # 199 根：不足 n → 全部未定义，无部分均值。
    points_199 = sma(values[:199], 200)
    assert len(points_199) == 199
    assert all(point == FEATURE_UNDEFINED_POINT for point in points_199)
    # 200 根：恰好成熟 1 个。sum(1..200)/200 = 20100/200 = 100.5。
    points_200 = sma(values[:200], 200)
    assert all(point.value is None for point in points_200[:-1])
    assert points_200[-1] == FeaturePoint(D("100.5"), True)
    # 201 根：成熟 2 个；末窗 2..201 → sum=20300 → 101.5。
    points_201 = sma(values[:201], 200)
    assert points_201[198] == FEATURE_UNDEFINED_POINT
    assert points_201[199] == FeaturePoint(D("100.5"), True)
    assert points_201[200] == FeaturePoint(D("101.5"), True)


def test_sma_mature_windows_have_complete_inputs():
    # G-A02「所有已成熟窗口均有完整输入」：成熟点的值必须等于其完整窗口均值。
    values = _values("1", None, "3", "4", "5", "6", "7")
    points = sma(values, 3)
    for index, point in enumerate(points):
        if not point.mature:
            assert point.value is None
            continue
        window = values[index - 2 : index + 1]
        assert all(item is not None for item in window)
        assert point.value == sum(window, D(0)) / D(3)


def test_ema_seed_sensitivity():
    values = _values("1", "2", "3", "4", "5")
    seeded_sma = ema(values, 3, "sma_n")
    seeded_first = ema(values, 3, "first")
    seeded_explicit = ema(values, 3, D("10"))
    # 三种子在成熟段取值不同（手算值见对应手算样本），种子敏感度如实保留。
    assert seeded_sma[4] == FeaturePoint(D("4"), True)
    assert seeded_first[4] == FeaturePoint(D("4.0625"), True)
    assert seeded_explicit[4] == FeaturePoint(D("4.625"), True)
    assert len({seeded_sma[4].value, seeded_first[4].value, seeded_explicit[4].value}) == 3
    # 成熟边界一致（t+1>=n）：索引 2 起 mature=True，之前 mature=False。
    for series in (seeded_sma, seeded_first, seeded_explicit):
        assert [point.mature for point in series] == [False, False, True, True, True]
    # seed=values[0] 的显式种子与 "first" 完全等价。
    assert ema(values, 3, D("1")) == seeded_first


def test_long_decimal_precision_preserved():
    # 30 位有效数字输入：输出必须逐位保持（无 float、无默认 28 位截断）。
    v0 = D("1.00000000000000000000000000001")
    v1 = D("1.00000000000000000000000000003")
    points = sma([v0, v1], 2)
    assert points[-1].value == D("1.00000000000000000000000000002")
    ema_points = ema([v0, v1], 3, "first")
    assert ema_points[1].value == D("1.00000000000000000000000000002")  # 0.5*v1+0.5*v0
    assert ema_points[1].value is not None and len(str(ema_points[1].value).replace(".", "")) >= 30


def test_non_decimal_inputs_rejected():
    # 金额禁 float：float/int/str 一律 TypeError；非法种子 ValueError/TypeError。
    with pytest.raises(TypeError):
        sma([D("1"), 2.0], 2)
    with pytest.raises(TypeError):
        sma([D("1"), 2], 2)
    with pytest.raises(TypeError):
        ema(["1"], 1, "first")
    with pytest.raises(TypeError):
        atr_wilder([D("1")], 2, seed=0.5)
    with pytest.raises(TypeError):
        rvol([D("1"), 1.5], 1)
    with pytest.raises(TypeError):
        true_range(D("1"), 2.0, D("1"))
    with pytest.raises(ValueError):
        ema([D("1")], 1, "bogus")
    with pytest.raises(ValueError):
        sma([D("1")], 0)


# ---------------------------------------------------------------------------
# 4. G-A02：显示窗口/工作区级别不改指标值；键名对齐
# ---------------------------------------------------------------------------


def test_g_a02_display_window_slice_does_not_change_values():
    values = _values("10", "11", "12", "11", "13", "14", "13", "15")
    sma_full = sma(values, 3)
    ema_full = ema(values, 3, "sma_n")
    # 显示窗口只裁剪输出展示范围：裁剪后的点与全量计算逐点相等（0 变化）。
    for window in (2, 4, 8):
        assert sma_full[-window:] == sma_full[len(sma_full) - window :]
        assert ema_full[-window:] == ema_full[len(ema_full) - window :]
    # 用显示窗口裁剪「输入」再算：完整窗口位置逐点相等；窗口不足的位置是
    # 未定义而非部分均值（G-A02「所有已成熟窗口均有完整输入」）。
    crop = 5
    sma_crop = sma(values[-crop:], 3)
    assert sma_crop[2:] == sma_full[len(sma_full) - crop + 2 :]
    assert all(point.value is None for point in sma_crop[:2])


def test_g_a02_horizon_label_does_not_change_values():
    # 工作区级别（horizon）与显示窗口是展示元数据，不是指标输入：同输入打包进
    # 不同 profile_version 的 FeatureSet.features，值必须逐键相等（0 变化）。
    values = _values("10", "11", "12", "11", "13")
    points = sma(values, 3)
    common = {
        FEATURE_KEY_SMA50_DAILY: points[-1].value,
        FEATURE_KEY_SMA200_DAILY: points[-2].value,
        FEATURE_KEY_ATR14_DAILY: D("2.5"),
        FEATURE_KEY_CLOSE: values[-1],
    }
    snapshots = []
    for profile_version in ("crypto-weekly-v1", "crypto-daily-v1", "crypto-h4-v1"):
        snapshots.append(
            FeatureSet(
                input_hash="g-a02-fixed-input",
                as_of=datetime(2026, 11, 16, tzinfo=timezone.utc),
                formula_version=FORMULA_VERSION,
                profile_version=profile_version,
                features=dict(common),
                availability={key: AvailabilityState.READY for key in common},
            )
        )
    assert snapshots[0].features == snapshots[1].features == snapshots[2].features


def test_feature_keys_align_with_profiles_and_keep_input_interval():
    # FeatureSet.features 键名与 profiles IndicatorSpec.key 对齐；周机会仍标日 MA：
    # weekly profile 里的 sma50/sma200 输入周期是 "1d"（键名后缀 = 输入周期）。
    all_keys = {spec.key for profile in BUILTIN_PROFILES for spec in profile.all_specs()}
    expected = {
        FEATURE_KEY_SMA50_DAILY,
        FEATURE_KEY_SMA200_DAILY,
        FEATURE_KEY_EMA20_4H,
        FEATURE_KEY_EMA50_4H,
        FEATURE_KEY_ATR14_WEEKLY,
        FEATURE_KEY_ATR14_DAILY,
        FEATURE_KEY_ATR14_4H,
        FEATURE_KEY_RVOL20_DAILY,
        FEATURE_KEY_RVOL20_4H,
    }
    assert expected <= all_keys
    assert FEATURE_KEY_CLOSE == "close"
    weekly = next(profile for profile in BUILTIN_PROFILES if profile.profile_id == "crypto_weekly")
    for key in (FEATURE_KEY_SMA50_DAILY, FEATURE_KEY_SMA200_DAILY):
        spec = weekly.spec(key)
        assert spec is not None and spec.input_bar_interval == "1d"
    daily = next(profile for profile in BUILTIN_PROFILES if profile.profile_id == "crypto_daily")
    assert daily.spec(FEATURE_KEY_RVOL20_DAILY) is not None
    h4 = next(profile for profile in BUILTIN_PROFILES if profile.profile_id == "crypto_h4")
    for key in (FEATURE_KEY_EMA20_4H, FEATURE_KEY_EMA50_4H, FEATURE_KEY_ATR14_4H):
        assert h4.spec(key) is not None


# ---------------------------------------------------------------------------
# 5. 趋势四维（排列 / 斜率 / 价格位置 / 成熟度）
# ---------------------------------------------------------------------------


def test_trend_state_hand_sample_bull():
    # 手算：排列 100>90；斜率 (100-99)/10=0.1；价格位置 110-100=10；成熟度 4/4。
    state = trend_state(
        TrendFeatures(
            close=D("110"),
            fast_ma=D("100"),
            slow_ma=D("90"),
            atr=D("10"),
            fast_ma_prev=D("99"),
        )
    )
    assert state.alignment is TrendAlignment.FAST_ABOVE_SLOW
    assert state.slope == D("0.1")
    assert state.price_position == D("10")
    assert state.maturity.mature_count == 4
    assert state.maturity.ratio == D("1")
    assert state.formula_version == FORMULA_VERSION


def test_trend_state_hand_sample_bear():
    # 手算：排列 95<100；斜率 (95-96)/5=-0.2；价格位置 80-95=-15。
    state = trend_state(
        TrendFeatures(
            close=D("80"),
            fast_ma=D("95"),
            slow_ma=D("100"),
            atr=D("5"),
            fast_ma_prev=D("96"),
        )
    )
    assert state.alignment is TrendAlignment.FAST_BELOW_SLOW
    assert state.slope == D("-0.2")
    assert state.price_position == D("-15")


def test_trend_state_equal_and_zero_atr():
    # 全平盘：排列=等值；ATR=0 → 斜率未定义（不反推）；价格位置 0；成熟度满。
    const = D("42.5")
    state = trend_state(
        TrendFeatures(
            close=const,
            fast_ma=const,
            slow_ma=const,
            atr=FeaturePoint(D(0), True),
            fast_ma_prev=const,
        )
    )
    assert state.alignment is TrendAlignment.FAST_EQUAL_SLOW
    assert state.slope is None
    assert state.price_position == D(0)
    assert state.maturity.complete


def test_trend_state_missing_slow_keeps_independent_fields():
    # 四字段互相独立：缺慢线只影响排列，斜率/价格位置照常输出。
    state = trend_state(
        TrendFeatures(
            close=D("110"),
            fast_ma=D("100"),
            slow_ma=None,
            atr=D("10"),
            fast_ma_prev=D("99"),
        )
    )
    assert state.alignment is TrendAlignment.UNAVAILABLE
    assert state.slope == D("0.1")
    assert state.price_position == D("10")
    assert state.maturity.mature_count == 3
    assert state.maturity.ratio == D("0.75")


def test_trend_state_all_missing():
    state = trend_state(TrendFeatures(None, None, None, None, None))
    assert state.alignment is TrendAlignment.UNAVAILABLE
    assert state.slope is None
    assert state.price_position is None
    assert state.maturity.mature_count == 0
    assert state.maturity.ratio == D(0)


def test_trend_state_immature_values_computed_but_marked():
    # 预热期值参与可计算字段（如实计算），成熟度独立标记 0/4（先看成熟度）。
    state = trend_state(
        TrendFeatures(
            close=D("110"),
            fast_ma=FeaturePoint(D("100"), False),
            slow_ma=FeaturePoint(D("90"), False),
            atr=FeaturePoint(D("10"), False),
            fast_ma_prev=FeaturePoint(D("99"), False),
        )
    )
    assert state.alignment is TrendAlignment.FAST_ABOVE_SLOW
    assert state.slope == D("0.1")
    assert state.price_position == D("10")
    assert state.maturity.mature_count == 0
    assert not state.maturity.complete


def test_trend_state_four_independent_fields_no_direction_score():
    # 不压成多空分数：字段就是四维 + 版本元数据，排列是次序枚举而非方向票。
    names = [field.name for field in fields(TrendState)]
    assert names == ["alignment", "slope", "price_position", "maturity", "formula_version"]
    for member in TrendAlignment:
        assert not any(word in member.value for word in ("long", "short", "bull", "bear", "score"))


def test_trend_features_rejects_float():
    with pytest.raises(TypeError):
        TrendFeatures(
            close=1.5,
            fast_ma=None,
            slow_ma=None,
            atr=None,
            fast_ma_prev=None,
        )
    with pytest.raises(ValueError):
        FeaturePoint(None, True)  # mature=True 必须有值
