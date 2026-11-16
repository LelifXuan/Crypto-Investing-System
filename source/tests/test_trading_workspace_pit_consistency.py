"""G-D03：可知时间（PIT）重算一致性门禁（2026-11-17，P0 正确性主张）。

验收矩阵 ``docs/trading-workspace-acceptance-matrix-20261111.md`` §2 G-D03：
「1000 个固定种子截断/追加序列中，历史 as_of 结果哈希一致率 100%；未来事实
混入 0 次」。P11 预检把「G-D03 无测试」列为阻断项，本文件是它的执行证据；
此前只有 ``test_trading_workspace_structure_bridge.py`` 的 600 组局部覆盖。

一、被检验的主张
--------------
历史决策只使用**当时可知**的版本。形式化后是四个可执行的等价式（同一 as_of）：

1. 「先截断再重算」与「先全量再按 as_of 裁剪」的业务内容哈希必须逐位相同
   （``content_fingerprint`` / ``fingerprint()``）——否则同一历史时点在不同时刻
   扫描会得出不同结论，回放与审计就失效。
2. 任何被输出的证据索引（``bar_index`` / ``confirmed_at_index`` /
   ``atr_bar_index`` / ``touch_bar_index`` / ``trigger_bar_index``）都必须
   严格小于截断点，且锚点的确认收盘时刻不得晚于 as_of——「未来事实混入」
   必须是 0 次，而不是「偶尔被下游忽略」。
3. 指标前缀不变性：``f(series[:cut])`` 与 ``f(series)[:cut]`` 必须逐点相等，
   且成熟标记一致（SMA/EMA/ATR-Wilder/RVOL 都是对历史的确定性函数）。
4. 生命周期回放：同一 episode 在「截断后重放」与「全量回放途中取值」下状态、
   迁移、期限时钟与 attempts 必须一致；重复/迟到投递只能新增拒绝记录，
   不得改写既有事实。

二、为什么「全量后裁」必须沿用生产代码
----------------------------------
本文件**不**另写一套裁剪逻辑（那只会测到测试自己的算术）。三条生产路径直接复用：

- ``structure_bridge.build_structure_bridge`` 的 ``as_of`` 裁剪与
  ``StructureBridgeResult.fingerprint()``（其 ``_business_payload`` 已把
  ``dropped``/``frame_id`` 等重建元数据排除在业务指纹之外）；
- ``setups.SetupInputs.usable_window()`` 对 K 线的 ``closed_at <= as_of`` 裁剪；
- ``service.content_fingerprint`` 的业务内容哈希。

唯一被测试侧显式归一化的字段是 ``SetupProvenance.future_bars_ignored``：它记录的
是「调用方这一轮多给了多少根未来 K 线」，属重建元数据而不是 as_of 时点的结论
（与 ``StructureBridgeResult._business_payload`` 排除同名字段的理由一致）。
把它算进比较会让「全量后裁」与「截断重算」必然不同，那正是本门禁要禁止的假差异。

三、样本口径
-----------
全部随机源都来自固定种子（``PIT_SEED``），因此样本可逐次复现、失败可最小复现
（失败消息里带 group/cut/degree）。每层都额外断言样本数与内容非空，防止
「一致但全空」的假绿：

- 第一层 ``evaluate_workspace``（K 线 + 结构）：≥1000 组 cut；
- 第二层 ``build_structure_bridge``：≥1000 组 cut × 3 个级别（local/intermediate/major）；
- 第三层 ``features``：≥1000 个 (cut, 指标) 组合；
- 第四层 ``lifecycle``：≥1000 个 (group, as_of 边界) 边界。

四、边界说明（本门禁不覆盖的时间语义，见文件末尾注释）
----------------------------------------------------
已知不覆盖：``Observation`` 三元组（event_time/available_at/received_at）的
available_at 语义、源修订（同一根 K 线被上游改写后重发）、成交/资金费/借券等
执行侧事实、传统市场日历与 DST、周线 K 线生成（``ResearchSeries`` 只允许 4h/1d）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from random import Random

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_swing import ResearchSwingFrame
from app.schemas.trading_workspace import (
    Direction,
    Instrument,
    Market,
    OpportunityState,
    SetupType,
)
from app.services.research_swing import CausalSwingEngine, build_swing_frame
from app.services.trading_workspace.features import atr_wilder, ema, rvol, sma, true_range
from app.services.trading_workspace.lifecycle import (
    REJECT_DUPLICATE_OR_STALE,
    REJECT_TERMINAL_NO_REVIVAL,
    EpisodeTracker,
    HorizonBar,
    ScanObservation,
    make_observation,
)
from app.services.trading_workspace.profiles import ViewProfile, get_profile
from app.services.trading_workspace.service import (
    build_atr,
    build_bars,
    content_fingerprint,
    evaluate_workspace,
)
from app.services.trading_workspace.setups import (
    Bar,
    LevelKind,
    SetupEvaluation,
    SetupInputs,
    SetupProvenance,
    StructureLevel,
    StructureTrend,
    evaluate_setups,
)
from app.services.trading_workspace.structure_bridge import (
    DEGREES,
    DropReason,
    build_structure_bridge,
)

# ---------------------------------------------------------------------------
# 固定种子与样本规模（可复现：所有随机源都由 PIT_SEED 派生）
# ---------------------------------------------------------------------------

#: 全局种子：改它等于换样本族，必须同步更新 PR 里的证据记录。
PIT_SEED = 20261117
#: 每层的最小样本数（G-D03「1000 个固定种子序列」）。
SAMPLE_FLOOR = 1000
#: 第一/二层：多少个独立序列组，每组多少个随机 cut 点。
WALK_GROUPS = 20
CUTS_PER_GROUP = 50
#: 每组 K 线根数区间（G-D03 要求 ≥300 根）。
MIN_BARS = 300
MAX_BARS = 380
#: cut 下限：留出 ATR14 + 左右各 2 根分形 + 3 根确认时钟的预热余量。
MIN_CUT = 60

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
ORIGIN_MS = int((START - EPOCH).total_seconds()) * 1000

#: 价格带：有界均值回复游走在上下轨反弹，保证样本族既有趋势段也有箱体段。
#: 不反弹的无界游走会让 ATR 相对摆动幅度漂移，实测会出现 0 个锚点的空样本——
#: 本文件用非空断言防止这种假绿。
PRICE_FLOOR = Decimal("70")
PRICE_CAP = Decimal("130")

TIMEFRAME_PROFILE: dict[str, str] = {"1d": "crypto_daily", "4h": "crypto_h4"}

#: ``SetupEvaluation`` 里所有指向 K 线位置的证据字段：它们必须 < cut。
INDEX_FIELDS: tuple[str, ...] = ("atr_bar_index", "touch_bar_index", "trigger_bar_index")


def _ms(value: datetime) -> int:
    """UTC aware datetime → epoch 毫秒（与 structure_bridge._to_ms 同式）。"""
    elapsed = value - EPOCH
    return (elapsed.days * 86_400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def _instrument() -> Instrument:
    return Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("0.01"),
        tick_size=Decimal("0.1"),
        lot_size=Decimal("1"),
        calendar_id="crypto-24x7",
        valid_from=START,
        shortable=True,
    )


# ---------------------------------------------------------------------------
# 固定种子行情族：有界均值回复游走 + 随机影线
# ---------------------------------------------------------------------------


def _price_path(rng: Random, bar_count: int) -> list[Decimal]:
    """有界随机游走：分段上行倾向（20%/50%/80%），触轨反弹。

    只用整数随机源（``randint``/``choice``）派生 Decimal，不引入 float 中间量：
    样本必须逐次逐位可复现，否则「固定种子」就只是口号。
    """
    price = Decimal("100")
    values = [price]
    up_bias = 50
    regime = 0
    for _ in range(bar_count - 1):
        if regime == 0:
            regime = rng.randint(4, 14)
            up_bias = rng.choice((20, 50, 50, 80))
        regime -= 1
        magnitude = Decimal(rng.randint(1, 9)) / Decimal(10)
        bump = magnitude if rng.randint(1, 100) <= up_bias else -magnitude
        candidate = (price + bump).quantize(Decimal("0.01"))
        if not PRICE_FLOOR <= candidate <= PRICE_CAP:
            # 触轨反弹：幅值不变、方向取反（保持随机步长分布）。
            candidate = (price - bump).quantize(Decimal("0.01"))
        price = min(PRICE_CAP, max(PRICE_FLOOR, candidate))
        values.append(price)
    return values


def _candle_rows(
    rng: Random, closes: list[Decimal]
) -> list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal]]:
    """收盘价序列 → (open, high, low, close, volume)；影线/量能随机但种子固定。"""
    opens = [closes[0]] + closes[:-1]
    rows: list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal]] = []
    for index, close in enumerate(closes):
        open_ = opens[index]
        wick = Decimal(rng.randint(1, 6)) / Decimal(10)
        volume = Decimal(rng.randint(0, 5_000)) / Decimal(100)
        rows.append((open_, max(open_, close) + wick, min(open_, close) - wick, close, volume))
    return rows


def _frame_at(engine: CausalSwingEngine, series: ResearchSeries, bar_count: int):
    """在「刚追加完第 bar_count 根」的时点取帧（as_of = 该根收盘）。

    引擎只能对**最后已追加的一根**取帧（更早的 as_of 会因后续 K 线已进入哈希链而
    触发 ``swing_frame_clock_invalid``），因此截断侧必须在追加过程中同步取样。
    ``_assert_captured_frame_matches_fresh_rebuild`` 把这个增量取样与
    ``build_swing_frame`` 的独立重建逐位对齐，避免测试自己造一个「接近」的帧。
    """
    close_at = START + timedelta(microseconds=bar_count * series.duration_ms * 1000)
    return engine.frame(
        source_url="https://www.okx.com/api/v5/market/history-candles",
        source_available_at=close_at,
        as_of=close_at,
        reconstructed_at=close_at + timedelta(milliseconds=series.duration_ms),
    )


def _advance(
    series: ResearchSeries, candles: tuple[ResearchCandle, ...], cuts: tuple[int, ...]
) -> tuple[dict[int, ResearchSwingFrame], ResearchSwingFrame]:
    """逐根追加并在每个 cut 处抓取「当时可知」的帧；返回 (帧表, 全量帧)。"""
    engine = CausalSwingEngine(series)
    pending = set(cuts)
    frames: dict[int, ResearchSwingFrame] = {}
    for bar_count, candle in enumerate(candles, start=1):
        engine.append(candle)
        if bar_count in pending:
            frames[bar_count] = _frame_at(engine, series, bar_count)
    full_frame = _frame_at(engine, series, len(candles))
    return frames, full_frame


@dataclass(frozen=True, slots=True)
class _PitGroup:
    """一个独立序列组：K 线、Bar 投影、随机 cut 点与各 cut 处的摆动帧。"""

    series: ResearchSeries
    candles: tuple[ResearchCandle, ...]
    bars: tuple[Bar, ...]
    cuts: tuple[int, ...]
    frames: dict[int, ResearchSwingFrame]
    full_frame: ResearchSwingFrame
    profile: ViewProfile

    @property
    def bar_count(self) -> int:
        return len(self.candles)


def _group(rng: Random) -> _PitGroup:
    timeframe = rng.choice(("1d", "4h"))
    series = ResearchSeries(asset="BTC", product="SPOT", timeframe=timeframe)
    duration = series.duration_ms
    bar_count = rng.randint(MIN_BARS, MAX_BARS)
    rows = _candle_rows(rng, _price_path(rng, bar_count))
    candles = tuple(
        ResearchCandle(
            ts_open=ORIGIN_MS + index * duration,
            open=row[0],
            high=row[1],
            low=row[2],
            close=row[3],
            volume=row[4],
            quote_volume=row[4] * row[3],
            closed=True,
        )
        for index, row in enumerate(rows)
    )
    bars = tuple(
        Bar(
            index=index,
            open=row[0],
            high=row[1],
            low=row[2],
            close=row[3],
            closed_at=START + timedelta(microseconds=(index + 1) * duration * 1000),
        )
        for index, row in enumerate(rows)
    )
    cuts = tuple(sorted(rng.sample(range(MIN_CUT, bar_count - 1), CUTS_PER_GROUP)))
    frames, full_frame = _advance(series, candles, cuts)
    return _PitGroup(
        series=series,
        candles=candles,
        bars=bars,
        cuts=cuts,
        frames=frames,
        full_frame=full_frame,
        profile=get_profile(TIMEFRAME_PROFILE[timeframe]),
    )


_CORPUS: list[_PitGroup] | None = None


def _corpus() -> list[_PitGroup]:
    """构造一次的固定种子样本族（第一/二层共用，避免重复建帧开销）。"""
    global _CORPUS
    if _CORPUS is None:
        seed_source = Random(PIT_SEED)
        _CORPUS = [_group(Random(seed_source.getrandbits(32))) for _ in range(WALK_GROUPS)]
    return _CORPUS


# ---------------------------------------------------------------------------
# 比较与因果断言工具
# ---------------------------------------------------------------------------


def _normalized(evaluation: SetupEvaluation) -> SetupEvaluation:
    """归一化重建元数据 ``future_bars_ignored``（见模块说明二）。

    只清这一个字段：``bars_used`` 必须两边相等（都等于 cut），那是「用了多少根
    已闭合 K 线」的结论，不是调用方给了多少根的元数据。
    """
    return replace(
        evaluation,
        provenance=replace(evaluation.provenance, future_bars_ignored=0),
    )


def _evaluation_violations(evaluation: SetupEvaluation, cut: int) -> list[str]:
    """``SetupEvaluation`` 中所有 K 线位置证据必须严格早于截断点。"""
    problems: list[str] = []
    tag = f"{evaluation.setup.value}/{evaluation.direction.value}"
    for name in INDEX_FIELDS:
        value = getattr(evaluation, name)
        if value is not None and value >= cut:
            problems.append(f"{tag}:{name}={value}")
    anchor = evaluation.anchor
    if anchor is not None:
        if anchor.bar_index >= cut:
            problems.append(f"{tag}:anchor.bar_index={anchor.bar_index}")
        if anchor.confirmed_at_index >= cut:
            problems.append(f"{tag}:anchor.confirmed_at_index={anchor.confirmed_at_index}")
    if evaluation.provenance.bars_used != cut:
        problems.append(f"{tag}:bars_used={evaluation.provenance.bars_used}")
    return problems


def _bridge_violations(bridge, cut: int, as_of_ms: int) -> list[str]:
    """结构桥的全部位置证据与确认时钟必须停在 as_of 边界内。"""
    problems: list[str] = []
    for level in bridge.levels:
        if level.bar_index >= cut:
            problems.append(f"level.bar_index={level.bar_index}")
        if level.confirmed_at_index >= cut:
            problems.append(f"level.confirmed_at_index={level.confirmed_at_index}")
    for record in bridge.anchors:
        if record.confirmed_close_ms > as_of_ms:
            problems.append(f"anchor.confirmed_close_ms={record.confirmed_close_ms}>as_of")
    for item in bridge.dropped:
        # 被丢弃的锚点必须是「确实不可知」的；否则就是丢错了已知事实。
        if item.confirmed_close_ms <= as_of_ms:
            problems.append(f"dropped_known_anchor={item.anchor_id[:16]}:{item.reason.value}")
    return problems


def _report(kind: str, checked: int, failures: list[str], extra: str = "") -> None:
    """打印分母并断言 100% 一致、样本量达标（不得空跑）。"""
    rate = 100.0 if not failures else 100.0 * (checked - len(failures)) / max(checked, 1)
    print(
        f"G-D03 {kind}: samples={checked} failures={len(failures)} consistency={rate:.2f}%{extra}"
    )
    assert checked >= SAMPLE_FLOOR, f"{kind}: only {checked} samples, need >= {SAMPLE_FLOOR}"
    assert not failures, f"{kind}: {len(failures)} mismatch(es); first 5: {failures[:5]}"


# ---------------------------------------------------------------------------
# 第一层：evaluate_workspace（K 线 + 结构）截断 / 全量后裁
# ---------------------------------------------------------------------------


def test_workspace_recompute_is_pit_stable_over_1000_fixed_seed_cuts():
    """G-D03 核心：1000 组 cut 上哈希一致率 100%、未来事实混入 0 次。

    每个样本做两组 a/b 对比：

    a) 结构侧：``frames[cut]``（摆动帧本身在 cut 处截断重建）vs ``full_frame``
       （全量帧，由桥按 as_of 丢弃晚确认锚点）——两者共用同一段已裁 K 线，
       因为 ``service.build_bars`` 按设计**拒绝**未来 K 线、不会静默裁剪；
    b) K 线侧：``SetupInputs(bars=bars[:cut])`` vs ``SetupInputs(bars=全部,
       as_of=cut)``——后者由 ``usable_window`` 裁剪，是对「全量后裁」的真实覆盖。

    b) 的 ``SetupEvaluation`` 逐字段比较（除 ``future_bars_ignored`` 元数据外），
    并逐条钉住所有 K 线位置证据 < cut。
    """
    failures: list[str] = []
    samples = 0
    level_total = 0
    opportunity_total = 0
    state_total = 0
    candle_clip_checks = 0
    instrument = _instrument()

    for group_index, group in enumerate(_corpus()):
        full_bars = build_bars(group.bars, as_of=group.bars[-1].closed_at)
        full_atr = build_atr(full_bars)
        for cut in group.cuts:
            as_of = group.bars[cut - 1].closed_at
            as_of_ms = _ms(as_of)
            truncated_bars = build_bars(group.bars[:cut], as_of=as_of)
            truncated_atr = build_atr(truncated_bars)
            degree = DEGREES[samples % len(DEGREES)]

            # a) 结构侧：截断重建的帧 vs 全量帧按 as_of 裁剪；同一段已裁 K 线。
            prefix = evaluate_workspace(
                instrument=instrument,
                profile=group.profile,
                as_of=as_of,
                candles=truncated_bars,
                swing_frame=group.frames[cut],
                structure_degree=degree,
            )
            clipped = evaluate_workspace(
                instrument=instrument,
                profile=group.profile,
                as_of=as_of,
                candles=truncated_bars,
                swing_frame=group.full_frame,
                structure_degree=degree,
            )
            label = f"group={group_index} cut={cut} degree={degree} tf={group.series.timeframe}"
            if content_fingerprint(prefix) != content_fingerprint(clipped):
                failures.append(f"workspace_fingerprint {label}")
            if prefix.as_dict() != clipped.as_dict():
                failures.append(f"workspace_payload {label}")
            if prefix.snapshot_id != clipped.snapshot_id:
                failures.append(f"snapshot_id {label}")
            if prefix.structure_source != clipped.structure_source:
                failures.append(f"structure_source {label}")

            # b) K 线侧：截断序列 vs 全量序列 + 早期 as_of（usable_window 裁剪）。
            prefix_bridge = build_structure_bridge(
                group.frames[cut], bars=truncated_bars, as_of=as_of, degree=degree
            )
            clipped_bridge = build_structure_bridge(
                group.full_frame, bars=full_bars, as_of=as_of, degree=degree
            )
            prefix_evals = evaluate_setups(
                SetupInputs(
                    instrument=instrument,
                    profile=group.profile,
                    as_of=as_of,
                    bars=truncated_bars,
                    atr=truncated_atr,
                    structure=prefix_bridge.context,
                )
            )
            clipped_evals = evaluate_setups(
                SetupInputs(
                    instrument=instrument,
                    profile=group.profile,
                    as_of=as_of,
                    bars=full_bars,
                    atr=full_atr,
                    structure=clipped_bridge.context,
                )
            )
            if len(prefix_evals) != len(clipped_evals):
                failures.append(f"candle_clip_count {label}")
            for left, right in zip(prefix_evals, clipped_evals, strict=True):
                candle_clip_checks += 1
                if _normalized(left) != _normalized(right):
                    failures.append(
                        f"candle_clip {label} {left.setup.value}/{left.direction.value}"
                    )

            # 未来事实混入 0 次：位置证据全部 < cut，确认时钟全部 <= as_of。
            for evaluation in (*prefix.evaluations, *clipped.evaluations):
                for problem in _evaluation_violations(evaluation, cut):
                    failures.append(f"future_index {label} {problem}")
            for bridge in (prefix_bridge, clipped_bridge):
                for problem in _bridge_violations(bridge, cut, as_of_ms):
                    failures.append(f"future_level {label} {problem}")

            samples += 1
            level_total += len(prefix_bridge.levels)
            opportunity_total += len(prefix.opportunities)
            state_total += sum(1 for item in prefix.evaluations if item.state is not None)

    _report(
        "workspace+candles",
        samples,
        failures,
        extra=(
            f" candle_clip_evaluations={candle_clip_checks} levels={level_total}"
            f" opportunities={opportunity_total} states={state_total}"
        ),
    )
    # 非空断言：不能靠「全空一致」凑出 100%。
    assert level_total >= samples, f"levels {level_total} < samples {samples}"
    assert opportunity_total > 0, "no opportunity was ever produced; the gate would be vacuous"
    assert state_total > 0, "no evaluation ever reached a state; the gate would be vacuous"


# ---------------------------------------------------------------------------
# 第二层：build_structure_bridge.fingerprint() 截断 / 全量后裁（3 个级别）
# ---------------------------------------------------------------------------


def _assert_captured_frame_matches_fresh_rebuild(
    group: _PitGroup, cut: int, as_of: datetime, label: str, failures: list[str]
) -> None:
    """增量抓取的帧必须等于 ``build_swing_frame`` 的独立重建（a 侧真实性守卫）。"""
    history = ResearchHistory(
        series=group.series,
        candles=group.candles[:cut],
        received_at=as_of,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    rebuilt = build_swing_frame(
        history,
        as_of=as_of,
        reconstructed_at=as_of + timedelta(milliseconds=group.series.duration_ms),
    )
    captured = group.frames[cut]
    if rebuilt.frame_id != captured.frame_id:
        failures.append(f"frame_id_rebuild {label}")
    if rebuilt.model_dump() != captured.model_dump():
        failures.append(f"frame_payload_rebuild {label}")
    if rebuilt.closed_bars != cut:
        failures.append(f"frame_closed_bars {label}")


def test_structure_bridge_fingerprint_is_pit_stable_over_1000_fixed_seed_cuts():
    """G-A03/G-D03：三层结构各 1000 组 cut 逐位一致，未来锚点丢弃 0 次误判。

    除指纹外还比较完整对象（context/evidence/ranges/anchors），把 ``dropped``
    排除在业务身份之外的口径由 ``fingerprint`` 自身承担；这里额外验证
    「截断输入不应丢任何锚点」「全量输入被丢弃的锚点必须确实晚于 as_of」。
    """
    failures: list[str] = []
    samples = 0
    degree_checks = 0
    frame_rebuilds = 0
    dropped_future = 0
    trend_seen: dict[str, int] = {}

    for group_index, group in enumerate(_corpus()):
        for cut_index, cut in enumerate(group.cuts):
            as_of = group.bars[cut - 1].closed_at
            as_of_ms = _ms(as_of)
            for degree in DEGREES:
                prefix = build_structure_bridge(
                    group.frames[cut], bars=group.bars[:cut], as_of=as_of, degree=degree
                )
                clipped = build_structure_bridge(
                    group.full_frame, bars=group.bars, as_of=as_of, degree=degree
                )
                degree_checks += 1
                label = f"group={group_index} cut={cut} degree={degree} tf={group.series.timeframe}"
                if prefix.fingerprint() != clipped.fingerprint():
                    failures.append(f"fingerprint {label}")
                if prefix.context != clipped.context:
                    failures.append(f"context {label}")
                if prefix.evidence != clipped.evidence:
                    failures.append(f"evidence {label}")
                if prefix.ranges != clipped.ranges:
                    failures.append(f"ranges {label}")
                if prefix.anchors != clipped.anchors:
                    failures.append(f"anchors {label}")
                if prefix.trend is not clipped.trend:
                    failures.append(f"trend {label}")

                # 裁剪口径本身：截断输入 0 根未来 K 线、0 个多余丢弃；
                # 全量输入如实统计被忽略的根数。
                if prefix.bars_used != cut or clipped.bars_used != cut:
                    failures.append(f"bars_used {label}")
                if prefix.future_bars_ignored != 0:
                    failures.append(f"prefix_future_bars {label}={prefix.future_bars_ignored}")
                if clipped.future_bars_ignored != group.bar_count - cut:
                    failures.append(f"clipped_future_bars {label}")
                if prefix.ambiguous_bar_count != clipped.ambiguous_bar_count:
                    failures.append(f"ambiguous_count {label}")
                if prefix.dropped:
                    failures.append(f"prefix_dropped {label}={len(prefix.dropped)}")

                # 未来事实混入 0 次（含 dropped 的原因自洽）。
                for problem in _bridge_violations(prefix, cut, as_of_ms):
                    failures.append(f"prefix_level {label} {problem}")
                for problem in _bridge_violations(clipped, cut, as_of_ms):
                    failures.append(f"clipped_level {label} {problem}")
                dropped_future += len(clipped.dropped)
                unexpected = [
                    item.reason.value
                    for item in clipped.dropped
                    if item.reason is not DropReason.CONFIRMATION_AFTER_AS_OF
                ]
                if unexpected:
                    failures.append(f"clipped_drop_reason {label} {unexpected[:3]}")

                trend_seen[prefix.trend.value] = trend_seen.get(prefix.trend.value, 0) + 1

            # 每组的头两个 cut 额外验证「增量抓取的帧 == 独立重建的帧」，
            # 保证 a 侧不是测试自己捏出来的近似帧（取样 40 次，控制耗时）。
            if cut_index < 2:
                _assert_captured_frame_matches_fresh_rebuild(
                    group, cut, as_of, f"group={group_index} cut={cut}", failures
                )
                frame_rebuilds += 1
            samples += 1

    _report(
        "structure_bridge",
        samples,
        failures,
        extra=(
            f" degree_checks={degree_checks} frame_rebuilds={frame_rebuilds}"
            f" dropped_after_as_of={dropped_future} trends={sorted(trend_seen)}"
        ),
    )
    assert degree_checks == samples * len(DEGREES), "every cut must be checked on all degrees"
    assert frame_rebuilds >= WALK_GROUPS * 2
    assert dropped_future > 0, "no anchor was ever dropped after as_of; the gate would be vacuous"
    # 四个趋势结论都必须出现过，否则「一致」只是同一分支的重复。
    expected_trends = {trend.value for trend in StructureTrend}
    assert set(trend_seen) == expected_trends, f"trend coverage {sorted(trend_seen)}"


# ---------------------------------------------------------------------------
# 第三层：features 前缀不变性（sma / ema / atr_wilder / rvol）
# ---------------------------------------------------------------------------


def _feature_inputs(rng: Random, bar_count: int) -> dict[str, list]:
    """构造带缺段的指标输入（6 个随机位置把 high/low/volume 置 None）。"""
    closes = _price_path(rng, bar_count)
    rows = _candle_rows(rng, closes)
    highs: list[Decimal | None] = [row[1] for row in rows]
    lows: list[Decimal | None] = [row[2] for row in rows]
    volumes: list[Decimal | None] = [row[4] for row in rows]
    for index in rng.sample(range(1, bar_count), 6):
        # 缺段必须同时打断 high/low/volume：单侧缺值会让 TR 变成「只有单边影线」，
        # 那是另一种（未被缺段策略覆盖的）输入语义。
        highs[index] = None
        lows[index] = None
        volumes[index] = None
    trs: list[Decimal | None] = [
        true_range(highs[index], lows[index], closes[index - 1] if index else None)
        for index in range(bar_count)
    ]
    return {"closes": closes, "trs": trs, "volumes": volumes}


def test_feature_prefixes_are_point_in_time_invariant_over_1000_cuts():
    """G-D03：``f(series[:cut])`` 与 ``f(series)[:cut]`` 逐点相等（含成熟标记）。

    同一输入前缀用同一公式必然一致——若不一致，说明指标实现读到了序列尾部
    （未来数据）或依赖了未声明的全局状态。这里对每个 (cut, 指标) 组合比较
    **整段前缀**，而不是只比最后一个值：任何一位漂移都会被钉住。
    """
    failures: list[str] = []
    samples = 0
    mature_checks = 0
    immature_checks = 0
    seed_source = Random(PIT_SEED + 1)
    indicators = ("sma20", "sma50", "ema20", "atr14", "rvol20")

    for group_index in range(2):
        rng = Random(seed_source.getrandbits(32))
        bar_count = 320
        inputs = _feature_inputs(rng, bar_count)
        closes = inputs["closes"]
        trs = inputs["trs"]
        volumes = inputs["volumes"]
        full = {
            "sma20": sma(closes, 20),
            "sma50": sma(closes, 50),
            "ema20": ema(closes, 20, seed="sma_n"),
            "atr14": atr_wilder(trs, 14, seed="sma_n"),
            "rvol20": rvol(volumes, 20),
        }
        for cut in range(1, bar_count + 1):
            prefix_series = {
                "sma20": sma(closes[:cut], 20),
                "sma50": sma(closes[:cut], 50),
                "ema20": ema(closes[:cut], 20, seed="sma_n"),
                "atr14": atr_wilder(trs[:cut], 14, seed="sma_n"),
                "rvol20": rvol(volumes[:cut], 20),
            }
            for name in indicators:
                samples += 1
                label = f"group={group_index} cut={cut} {name}"
                if len(prefix_series[name]) != cut:
                    failures.append(f"length {label}")
                    continue
                if prefix_series[name] != full[name][:cut]:
                    failures.append(f"prefix {label}")
                last = prefix_series[name][-1]
                reference = full[name][cut - 1]
                if last.mature != reference.mature or last.value != reference.value:
                    failures.append(f"last_point {label}")
                if reference.mature:
                    mature_checks += 1
                else:
                    immature_checks += 1

    _report(
        "features_prefix",
        samples,
        failures,
        extra=f" mature_points={mature_checks} immature_points={immature_checks}",
    )
    # 样本必须同时覆盖「成熟」与「预热/未定义」两侧，否则只测到了单边。
    assert mature_checks > 0 and immature_checks > 0


# ---------------------------------------------------------------------------
# 第四层：lifecycle 的 as_of 回放（截断重放 vs 全量回放途中取值）
# ---------------------------------------------------------------------------

HORIZON_DURATION: dict[str, timedelta] = {
    "weekly": timedelta(days=7),
    "daily": timedelta(days=1),
    "h4": timedelta(hours=4),
}

#: 生命周期脚本长度区间。每组贡献 bar_count 个边界样本，取 20..30 根
#: 让 50 组稳定超过 1000 个边界（实测约 1250）。
LIFECYCLE_GROUPS = 50
LIFECYCLE_MIN_BARS = 20
LIFECYCLE_MAX_BARS = 30

WATCHING = OpportunityState.WATCHING
ARMED = OpportunityState.ARMED
TRIGGERED = OpportunityState.TRIGGERED
INVALIDATED = OpportunityState.INVALIDATED

#: 快照里参与「历史是否被改写」比较的字段（含拒绝列表本身：它在回放对照中
#: 必须逐条一致，因为拒绝也是 append-only 事实）。
SNAPSHOT_HISTORY_FIELDS: tuple[str, ...] = (
    "state",
    "transitions",
    "rejections",
    "attempts",
    "accumulated_risk",
    "attempt_keys",
    "clock",
    "last_replayed_bar_index",
    "last_as_of",
    "creation_bar_index",
    "entry_deadline_reached",
    "entry_deadline_bar_index",
    "review_reached",
    "review_outcome",
    "observation_window_exhausted",
    "time_exit_condition",
)

#: 重复投递只允许在 ``rejections`` 上追加一条 ``duplicate_or_stale``；其余字段
#: 一个都不许动（拒绝记录是事实，不能被「没有变化」的断言误判成改写）。
DURABLE_FIELDS: tuple[str, ...] = tuple(
    name for name in SNAPSHOT_HISTORY_FIELDS if name != "rejections"
)


@dataclass(frozen=True, slots=True)
class _LifecycleScript:
    """一个 episode 的脚本化扫描序列（只描述状态事实，不重算价格条件）。"""

    horizon: str
    states: tuple[OpportunityState, ...]
    attempts: dict[int, str]
    close_at: int | None


def _lifecycle_script(rng: Random) -> _LifecycleScript:
    horizon = rng.choice(("weekly", "daily", "h4"))
    bar_count = rng.randint(LIFECYCLE_MIN_BARS, LIFECYCLE_MAX_BARS)
    states: list[OpportunityState] = [WATCHING] * bar_count
    shape = rng.choice(("invalidate", "arm_then_invalidate", "trigger", "trigger_then_invalidate"))
    attempts: dict[int, str] = {}

    if shape == "invalidate":
        break_at = rng.randint(1, bar_count - 1)
        for index in range(break_at, bar_count):
            states[index] = INVALIDATED
        attempts = {index: f"retry-{index}" for index in rng.sample(range(bar_count), 2)}
        close_at = None
    elif shape == "arm_then_invalidate":
        arm_at = rng.randint(1, bar_count - 2)
        break_at = rng.randint(arm_at + 1, bar_count - 1)
        for index in range(arm_at, bar_count):
            states[index] = ARMED if index < break_at else INVALIDATED
        attempts = {index: f"retry-{index}" for index in rng.sample(range(bar_count), 3)}
        close_at = None
    else:
        trigger_at = rng.randint(2, bar_count - 2)
        for index in range(trigger_at, bar_count):
            states[index] = TRIGGERED
        attempts = {index: f"retry-{index}" for index in rng.sample(range(bar_count), 2)}
        if shape == "trigger":
            close_at = rng.randint(trigger_at + 1, bar_count - 1)
        else:
            break_at = rng.randint(trigger_at + 1, bar_count - 1)
            for index in range(break_at, bar_count):
                states[index] = INVALIDATED
            close_at = None
    return _LifecycleScript(
        horizon=horizon,
        states=tuple(states),
        attempts=attempts,
        close_at=close_at,
    )


def _lifecycle_evaluation(
    state: OpportunityState,
    as_of: datetime,
    *,
    horizon: str,
    touch: int | None = None,
    trigger: int | None = None,
) -> SetupEvaluation:
    """构造合法 ``SetupEvaluation``（生命周期只读身份/状态/证据根位）。"""
    bar_interval = {"weekly": "1w", "daily": "1d", "h4": "4h"}[horizon]
    return SetupEvaluation(
        setup=SetupType.TREND_PULLBACK,
        direction=Direction.LONG,
        state=state,
        reason=f"scripted:{state.value}",
        provenance=SetupProvenance(
            as_of=as_of,
            market="crypto",
            instrument_id="btc-usdt-perp",
            primary_horizon=horizon,
            bar_interval=bar_interval,
            profile_version=f"crypto-{horizon}-v1",
            bars_used=2,
        ),
        anchor=StructureLevel.of(LevelKind.SUPPORT, Decimal("100"), 1, 2, "HL support"),
        touch_bar_index=touch,
        trigger_bar_index=trigger,
    )


def _lifecycle_observations(script: _LifecycleScript) -> list[ScanObservation]:
    """按脚本构造扫描观察：第 i 根 K 线收盘 = 第 i 次扫描的 as_of。"""
    duration = HORIZON_DURATION[script.horizon]
    bars: list[HorizonBar] = []
    observations: list[ScanObservation] = []
    for index, state in enumerate(script.states):
        close_at = START + duration * (index + 1)
        bars.append(HorizonBar(bar_index=index, opened_at=close_at - duration, closed_at=close_at))
        touch = None
        trigger = None
        if state is TRIGGERED or state is INVALIDATED:
            # 触发证据根位固定为「第 0 根触碰、第 1 根确认」，让 watching→triggered
            # 的中间 armed 步骤在两侧回放里都可证明（否则会被状态机如实拒绝）。
            touch, trigger = 0, 1
        observations.append(
            make_observation(
                evaluation=_lifecycle_evaluation(
                    state, close_at, horizon=script.horizon, touch=touch, trigger=trigger
                ),
                bars=tuple(bars),
            )
        )
    return observations


def _snapshot_history(snapshot) -> tuple[object, ...]:
    return tuple(getattr(snapshot, name) for name in SNAPSHOT_HISTORY_FIELDS)


def _replay(script: _LifecycleScript, observations: list[ScanObservation]) -> list[object]:
    """按观察顺序回放，并在**每一步之后**取快照（= 每个 as_of 处的历史视图）。

    ``close_at`` 是显式出场事实，按其在序列中的位置应用：这样「截断到边界」与
    「全量回放途中取值」在边界跨过 ``close_at`` 时也逐字段可比。
    """
    tracker = EpisodeTracker()
    snapshots: list[object] = []
    episode_id: str | None = None
    for index, observation in enumerate(observations):
        outcome = tracker.observe(observation)
        episode_id = outcome.episode.episode_id
        attempt_key = script.attempts.get(index)
        if attempt_key is not None:
            tracker.register_attempt(
                episode_id,
                at=observation.as_of,
                risk_amount=Decimal("10"),
                attempt_key=attempt_key,
            )
        if script.close_at is not None and index == script.close_at:
            tracker.close_episode(
                episode_id,
                at=observation.as_of,
                fact=f"fill:{index}",
            )
        snapshots.append(tracker.get(episode_id))
    return snapshots


def test_lifecycle_as_of_replay_is_pit_consistent_over_1000_boundaries():
    """G-O02/G-O03 + G-D03：截断重放与「全量回放途中取值」逐字段一致。

    对照组构造：

    - 全量：一个 tracker 走完全部观察，并在每次 observe 后取快照（= 全量回放在
      每个 as_of 的取值）；
    - 截断：每个 as_of 边界用**全新** tracker 只喂该边界之前的观察。

    若追踪器存在任何「读到未来观察」的路径（例如用最终 K 线长度判定期限、把终态
    之后的报价写回历史、按最新 as_of 覆盖到期时刻），两侧必然分叉。此外还验证：

    - 所有迁移时刻/证据根位都早于边界（未来事实 0 次）；
    - ``last_as_of`` 等于边界 as_of，``bars_elapsed == len(clock)``；
    - 逐根回放不越过边界、不回退：活动态必须完全跟上边界；终态按设计冻结在
      终态当时（``is_terminal`` 后不再接受价格证据）；
    - 同一观察的精确重投只追加一条拒绝，durable 事实（状态/迁移/attempts/时钟/
      期限标记）一位不改。落点按 ``_advance`` 的判定顺序分三种：活动态与
      「出生即终态」的立即重投 → ``duplicate_or_stale``；终态冻结回放后重投同一
      状态 → 静默无操作（同一状态不是新证据）；终态收到不同状态 →
      ``terminal_state_no_revival``。三种分支都必须出现在样本里。
    """
    failures: list[str] = []
    samples = 0
    duplicate_checks = 0
    live_duplicates = 0
    terminal_duplicates = 0
    duplicate_codes_seen: set[str] = set()
    states_seen: set[str] = set()
    horizons_seen: set[str] = set()
    rejection_codes: set[str] = set()
    seed_source = Random(PIT_SEED + 2)

    for group_index in range(LIFECYCLE_GROUPS):
        script = _lifecycle_script(Random(seed_source.getrandbits(32)))
        horizons_seen.add(script.horizon)
        observations = _lifecycle_observations(script)
        bar_count = len(observations)
        full_history = _replay(script, observations)

        previous_replayed = -1
        for boundary in range(1, bar_count + 1):
            snapshots = _replay(script, observations[:boundary])
            snapshot = snapshots[-1]
            reference = full_history[boundary - 1]

            samples += 1
            states_seen.add(snapshot.state.value)
            rejection_codes.update(snapshot.rejection_codes())
            label = f"group={group_index} boundary={boundary} horizon={script.horizon}"
            if _snapshot_history(snapshot) != _snapshot_history(reference):
                failures.append(f"history {label} state={snapshot.state.value}")
            if snapshot.last_as_of != observations[boundary - 1].as_of:
                failures.append(f"last_as_of {label}")
            if snapshot.bars_elapsed != len(snapshot.clock):
                failures.append(f"clock_length {label}")
            # 终态 episode 会冻结逐根回放（不再接受价格证据），因此这里只要求
            # 「不越过边界、不回退」；仍是活动态时必须完全跟上边界。
            if snapshot.last_replayed_bar_index > boundary - 1:
                failures.append(f"last_replayed_future {label}")
            if snapshot.last_replayed_bar_index < previous_replayed:
                failures.append(f"last_replayed_regressed {label}")
            if not snapshot.is_terminal and snapshot.last_replayed_bar_index != boundary - 1:
                failures.append(f"last_replayed_lagging {label}")
            previous_replayed = snapshot.last_replayed_bar_index
            for transition in snapshot.transitions:
                if transition.at > snapshot.last_as_of:
                    failures.append(f"transition_future_time {label}")
                if transition.bar_index is not None and transition.bar_index >= boundary:
                    failures.append(f"transition_future_bar {label}")

            # 重复投递（刷新/并发重复）只能追加拒绝，durable 事实一个都不许改。
            tracker = EpisodeTracker()
            episode_id: str | None = None
            for observation in observations[:boundary]:
                episode_id = tracker.observe(observation).episode.episode_id
            assert episode_id is not None
            before = tracker.get(episode_id)
            outcome = tracker.observe(observations[boundary - 1])
            after = tracker.get(episode_id)
            duplicate_checks += 1
            for name in DURABLE_FIELDS:
                if getattr(before, name) != getattr(after, name):
                    failures.append(f"duplicate_rewrote_{name} {label}")
            if after.rejections[: len(before.rejections)] != before.rejections:
                failures.append(f"duplicate_rewrote_rejections {label}")
            appended = after.rejections[len(before.rejections) :]
            # 精确重投的落点由 ``EpisodeTracker._advance`` 的判定顺序决定，三种都合法：
            # 1) as_of 不前进且窗口无更新 K 线 → ``duplicate_or_stale``（活动态与
            #    「刚出生就终态」的情形都走这里）；
            # 2) 终态且报告的状态与自身相同 → **静默不动**（同一状态不是新证据），
            #    ``outcome.rejection is None``；
            # 3) 终态且报告了不同状态 → ``terminal_state_no_revival``（如实登记复活
            #    请求，不静默丢弃）。终态会冻结逐根回放，所以它的重投通常落到 2)/3)。
            # 三种落点都要求 durable 事实一位不改。
            repeated = observations[boundary - 1]
            new_bars = repeated.bars[-1].bar_index > before.last_replayed_bar_index
            if repeated.as_of == before.last_as_of and not new_bars:
                expected: str | None = REJECT_DUPLICATE_OR_STALE
                live_duplicates += 1
            elif before.is_terminal:
                expected = (
                    None
                    if repeated.evaluation.state is before.state
                    else REJECT_TERMINAL_NO_REVIVAL
                )
                terminal_duplicates += 1
            else:
                failures.append(f"duplicate_unexpected_branch {label}")
                expected = None
            observed_codes = tuple(item.code for item in appended)
            wanted = () if expected is None else (expected,)
            if observed_codes != wanted:
                failures.append(f"duplicate_codes {label} expected={expected} got={observed_codes}")
            if outcome.rejection != expected:
                failures.append(f"duplicate_outcome {label} {outcome.rejection}")
            duplicate_codes_seen.update(observed_codes)

    _report(
        "lifecycle_as_of",
        samples,
        failures,
        extra=(
            f" duplicate_deliveries={duplicate_checks}"
            f" live={live_duplicates} terminal={terminal_duplicates}"
            f" states={sorted(states_seen)} horizons={sorted(horizons_seen)}"
            f" rejection_codes={len(rejection_codes)}"
        ),
    )
    assert set(states_seen) >= {"armed", "invalidated", "triggered", "watching"}, (
        f"state coverage {sorted(states_seen)}"
    )
    assert horizons_seen == {"weekly", "daily", "h4"}, f"horizon coverage {sorted(horizons_seen)}"
    # 两条重复分支都真的跑到过，否则只覆盖了其中一侧。
    assert live_duplicates > 0 and terminal_duplicates > 0, (
        f"duplicate coverage live={live_duplicates} terminal={terminal_duplicates}"
    )
    assert duplicate_codes_seen == {REJECT_DUPLICATE_OR_STALE, REJECT_TERMINAL_NO_REVIVAL}, (
        f"duplicate code coverage {sorted(duplicate_codes_seen)}"
    )


# ---------------------------------------------------------------------------
# 本文件不覆盖的时间语义（如实登记，不冒充已覆盖）
# ---------------------------------------------------------------------------
#
# 1. ``Observation`` 三元组（event_time / available_at / received_at）：本文件只
#    驱动 ``evaluate_workspace``/``evaluate_setups``/``build_structure_bridge``，
#    这三层都只有一个 as_of，不读 available_at。宏观排期类「available_at 早于
#    event_time」的语义（验收矩阵 G-D03 注记）不在本文件范围内。
# 2. 源修订（同一根已收盘 K 线被上游改写后重发）：``build_bars`` 只接受
#    ``closed_at`` 严格递增的序列，不建模「同位置值变更」；该分支属发布层 LKG/
#    source_age 门禁（G-D06），此处未覆盖。
# 3. 执行侧事实（成交 fill、资金费、借券、费用折算）：trading_workspace 这几层
#    不消费它们，``close_episode`` 只接受一个字符串事实引用。
# 4. 传统市场日历与 DST：样本只用 4h/1d 固定时长 K 线；加密 24x7，不含 23/25
#    小时交易日。``HorizonBar`` 本身允许非等长 K 线，但本文件未生成这类序列。
# 5. 周线 K 线的摆动结构：``ResearchSeries.timeframe`` 只允许 ``4h``/``1d``，因此
#    第一/二层不含周线序列；周线只在第四层以 ``HorizonBar`` 的时钟口径覆盖。
# 6. 跨重启/checkpoint 的等价性（G-A03 的另一半）由
#    ``test_trading_workspace_structure_bridge.py`` 的 restart 用例覆盖，本文件
#    只验证「同一进程内截断/全量」。未新建 ``pit.py``：四层比较都只需复用生产
#    代码里已有的裁剪与指纹，另写一份辅助反而会掩盖生产口径的漂移。
