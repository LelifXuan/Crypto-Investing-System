"""W2-B3 / P03.2 测试：episode 身份、状态机与期限生命周期（G-O02 / G-O03）。

覆盖任务卡 W2-B-p03.2-episode 的验收项。测试**不重新计算** setups 的价格条件：
构造一个最小 ``SetupEvaluation`` 替身（只有身份、状态、锚点、根位这些生命周期真正
读取的字段），把注意力集中在身份/状态/时间三条链路上。

G-O02「状态机每条合法/非法边覆盖；终态被刷新复活 0 次；同 episode 重复新建 0 次」
G-O03「触发/等待/观察期限边界及下钻归属 100% 正确；没有入场事实推断真实持有 0 次」

分组：
0. 身份键口径（同事件同 id、换锚点换 id、扫描时刻/版本不参与、Decimal 写法归一）
1. 状态机全边（合法边 100% 覆盖、非法边 100% 被拒且记录原因、终态无出边）
2. 终态复活（expired/invalidated/closed × 之后的 watching/armed/triggered 全组合）
3. 重复尝试与累计风险（只增不减、刷新不归零、并发重复去重、上限）
4. 期限参数版本与级别归属（research_only、周/日/4h 数值、未知级别拒绝）
5. 期限边界（n-1/n/n+1、创建于 K 线中途、周末/休市/夏令时、迟到触发）
6. 中断语义（休市/故障只记 blocked、不推进终态、恢复后逐根回放）
7. 迟到消息与并发重复（幂等、不回滚、不重复计数）
8. 同根双触路径未知透传、以及禁止用状态推断真实持仓
"""

from __future__ import annotations

import dataclasses
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import Direction, OpportunityState, SetupType
from app.services.trading_workspace.lifecycle import (
    IDENTITY_VERSION,
    LIFECYCLE_VERSION,
    REJECT_ATTEMPT_AFTER_TERMINAL,
    REJECT_ATTEMPT_LIMIT,
    REJECT_DATA_GAP,
    REJECT_DUPLICATE_ATTEMPT,
    REJECT_DUPLICATE_OR_STALE,
    REJECT_ENTRY_DEADLINE_MISSED,
    REJECT_ILLEGAL_TRANSITION,
    REJECT_INCONSISTENT,
    REJECT_LATE_MESSAGE,
    REJECT_NO_CANDIDATE,
    REJECT_TERMINAL_NO_REVIVAL,
    REVIEW_NO_PROGRESS,
    REVIEW_PROGRESS,
    REVIEW_UNDETERMINED,
    TERMINAL_STATES,
    TIME_EXIT_NO_PROGRESS,
    TIME_EXIT_OBSERVATION,
    TIMELINE_BY_HORIZON,
    TIMELINE_VERSION,
    TRANSITION_TABLE,
    AnchorIdentity,
    AttemptLimitError,
    EntryFactRequiredError,
    EpisodeIdentity,
    EpisodeIdentityError,
    EpisodeNotFoundError,
    EpisodeTracker,
    HorizonBar,
    InterruptionKind,
    LifecycleInputError,
    StateTransitionError,
    TimelineContractError,
    TimelineParameters,
    make_observation,
    observe_scan,
    timeline_parameters_for,
)
from app.services.trading_workspace.lifecycle import ScanObservation as _ScanObservation
from app.services.trading_workspace.setups import (
    LevelKind,
    SetupEvaluation,
    SetupProvenance,
    StructureLevel,
)

D = Decimal

#: 固定的基准时刻：所有派生时间都由它加偏移，避免依赖当前时间。
T0 = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)

WATCHING = OpportunityState.WATCHING
ARMED = OpportunityState.ARMED
TRIGGERED = OpportunityState.TRIGGERED
EXPIRED = OpportunityState.EXPIRED
INVALIDATED = OpportunityState.INVALIDATED
CLOSED = OpportunityState.CLOSED

PULLBACK = SetupType.TREND_PULLBACK
LONG = Direction.LONG

DAY = timedelta(days=1)
HOUR4 = timedelta(hours=4)


# ---------------------------------------------------------------------------
# 构造工具：最小评测替身 + K 线时钟
# ---------------------------------------------------------------------------


def build_evaluation(
    *,
    state: OpportunityState | None = WATCHING,
    as_of: datetime = T0,
    horizon: str = "daily",
    bar_interval: str | None = None,
    instrument_id: str = "btc-usdt-perp",
    anchor: StructureLevel | None = None,
    setup: SetupType = PULLBACK,
    direction: Direction = LONG,
    reason: str = "awaiting_pullback",
    touch_bar_index: int | None = None,
    trigger_bar_index: int | None = None,
    path_uncertain: bool = False,
) -> SetupEvaluation:
    """构造一个合法的 ``SetupEvaluation``（价格条件由 setups 自己的测试负责）。"""
    provenance = SetupProvenance(
        as_of=as_of,
        market="crypto",
        instrument_id=instrument_id,
        primary_horizon=horizon,
        bar_interval=(
            bar_interval
            if bar_interval is not None
            else {"weekly": "1w", "daily": "1d", "h4": "4h"}.get(horizon, "")
        ),
        profile_version="crypto-daily-v1",
        bars_used=6,
    )
    return SetupEvaluation(
        setup=setup,
        direction=direction,
        state=state,
        reason=reason,
        provenance=provenance,
        anchor=anchor if anchor is not None else default_anchor(),
        touch_bar_index=touch_bar_index,
        trigger_bar_index=trigger_bar_index,
        path_uncertain=path_uncertain,
    )


FakeEvaluation = build_evaluation
"""兼容层别名：实际构造**真实的** ``setups.SetupEvaluation``。

生命周期只消费已判定结论（身份 / 状态 / 迁移原因 / 触发根位 / 路径是否未知），
因此这里用 ``build_evaluation`` 造合法评测对象而不是鸭子类型替身——生产代码对
``SetupEvaluation`` 的 isinstance 校验是防止误传任意对象的真门禁，不该为测试放宽。
"""


def default_anchor(
    kind: LevelKind = LevelKind.SUPPORT, price: str = "100", bar_index: int = 1
) -> StructureLevel:
    return StructureLevel.of(kind, price, bar_index, bar_index + 1, "HL support")


def default_identity(**overrides) -> EpisodeIdentity:
    """与 ``FakeEvaluation`` 默认值一致的身份（用于身份键对比测试）。"""
    kwargs = {
        "instrument_id": "btc-usdt-perp",
        "primary_horizon": "daily",
        "setup": PULLBACK,
        "direction": LONG,
        "anchor": AnchorIdentity.from_level(default_anchor()),
    }
    kwargs.update(overrides)
    return EpisodeIdentity(**kwargs)


def bar(index: int, *, close_at: datetime, duration: timedelta = DAY) -> HorizonBar:
    """一根 K 线：``close_at`` 是收盘时刻，开盘按给定实际时长反推。"""
    return HorizonBar(bar_index=index, opened_at=close_at - duration, closed_at=close_at)


def bars(
    start_index: int, count: int, *, first_close: datetime, duration: timedelta = DAY
) -> tuple[HorizonBar, ...]:
    """从 ``start_index`` 起连续 ``count`` 根 K 线，收盘时刻等间隔（按 duration）。"""
    return tuple(
        bar(start_index + offset, close_at=first_close + duration * offset, duration=duration)
        for offset in range(count)
    )


def observe(
    tracker: EpisodeTracker,
    *,
    as_of: datetime,
    window: tuple[HorizonBar, ...],
    state: OpportunityState | None = WATCHING,
    anchor: StructureLevel | None = None,
    horizon: str = "daily",
    instrument_id: str = "btc-usdt-perp",
    setup: SetupType = PULLBACK,
    direction: Direction = LONG,
    interruptions: tuple[InterruptionKind, ...] = (),
    touch_bar_index: int | None = None,
    trigger_bar_index: int | None = None,
    path_uncertain: bool = False,
    reason: str = "awaiting_pullback",
    mfe: Decimal | None = None,
    risk: Decimal | None = None,
):
    evaluation = FakeEvaluation(
        state=state,
        as_of=as_of,
        horizon=horizon,
        instrument_id=instrument_id,
        anchor=anchor,
        setup=setup,
        direction=direction,
        reason=reason,
        touch_bar_index=touch_bar_index,
        trigger_bar_index=trigger_bar_index,
        path_uncertain=path_uncertain,
    )
    return tracker.observe(
        make_observation(
            evaluation=evaluation,
            bars=window,
            interruptions=interruptions,
            favorable_excursion=mfe,
            initial_risk=risk,
        )
    )


def create_watching_daily(tracker: EpisodeTracker | None = None, *, anchor=None):
    """建一个日线 watching episode：创建于第 5 根收盘（bar 5 是创建当根）。"""
    tracker = tracker or EpisodeTracker()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 6,
        window=bars(0, 6, first_close=T0 + DAY),
        anchor=anchor,
    )
    assert outcome.created is True
    assert outcome.episode.state is WATCHING
    return tracker, outcome.episode


# ---------------------------------------------------------------------------
# 0. 身份键口径（G-O02「同 episode 重复新建 0 次」）
# ---------------------------------------------------------------------------


def test_identity_horizon_setup_direction_anchor_all_participate():
    """身份键含 instrument/horizon/setup/direction/锚点结构位身份五要素。"""
    base = default_identity()
    assert base.primary_horizon == "daily"
    assert base.setup is PULLBACK
    assert base.direction is LONG

    variants = {
        "instrument": default_identity(instrument_id="eth-usdt-perp"),
        "horizon": default_identity(primary_horizon="h4"),
        "setup": default_identity(setup=SetupType.BREAKOUT_RETEST),
        "direction": default_identity(direction=Direction.SHORT),
        "anchor_price": default_identity(
            anchor=AnchorIdentity.from_level(default_anchor(price="101"))
        ),
        "anchor_kind": default_identity(
            anchor=AnchorIdentity.from_level(default_anchor(kind=LevelKind.RESISTANCE, price="100"))
        ),
        "anchor_bar": default_identity(
            anchor=AnchorIdentity.from_level(default_anchor(bar_index=2))
        ),
    }
    ids = {name: variant.episode_id for name, variant in variants.items()}
    assert len(set(ids.values()) | {base.episode_id}) == len(ids) + 1
    for name, episode_id in ids.items():
        assert episode_id != base.episode_id, f"{name} must change episode identity"


def test_identity_excludes_scan_time_and_metadata():
    """扫描时刻、attempts、rules/profile 版本等非确定元数据不参与身份哈希。"""
    base = default_identity()
    same = default_identity()
    assert base.episode_id == same.episode_id

    # 同一身份 + 不同 as_of 的评测 → 同一 episode_id
    first = FakeEvaluation(state=WATCHING, as_of=T0)
    later = FakeEvaluation(state=WATCHING, as_of=T0 + DAY * 30)
    from app.services.trading_workspace.lifecycle import identity_from_evaluation

    assert identity_from_evaluation(first).episode_id == identity_from_evaluation(later).episode_id

    # profile/rules 版本变了仍是同一结构事件（否则改版本号就能重置累计额度）
    other_profile = dataclasses.replace(
        first,
        provenance=dataclasses.replace(first.provenance, profile_version="crypto-daily-v2"),
    )
    assert (
        identity_from_evaluation(other_profile).episode_id
        == identity_from_evaluation(first).episode_id
    )


def test_anchor_price_canonicalisation_merges_equal_values():
    """``Decimal("100.0")`` 与 ``Decimal("100")`` 是同一结构位 → 同一身份键。"""
    left = default_identity(anchor=AnchorIdentity.from_level(default_anchor(price="100.0")))
    right = default_identity(anchor=AnchorIdentity.from_level(default_anchor(price="100")))
    assert left.episode_id == right.episode_id
    assert left.anchor.price == right.anchor.price


def test_episode_id_is_stable_and_prefixed():
    """内容寻址：同身份同 id，前缀区分机会与 episode 身份。"""
    identity = default_identity()
    assert identity.episode_id.startswith("tw-ep-")
    assert len(identity.episode_id) == len("tw-ep-") + 32
    assert identity.episode_id == default_identity().episode_id
    assert identity.opportunity_id.startswith("opp-")
    assert identity.opportunity_id != identity.episode_id
    assert identity.identity_version == IDENTITY_VERSION


def test_repeated_scans_reuse_same_episode_and_never_create_duplicates():
    """连续扫描同一结构事件：episode 数恒为 1，created 只在第一次为 True。"""
    tracker, episode = create_watching_daily()
    for offset in range(1, 5):
        outcome = observe(
            tracker,
            as_of=T0 + DAY * (6 + offset),
            window=bars(0, 6 + offset, first_close=T0 + DAY),
        )
        assert outcome.created is False
        assert outcome.episode.episode_id == episode.episode_id
    assert len(tracker.episodes()) == 1
    assert tracker.get(episode.episode_id).episode_id == episode.episode_id


def test_new_anchor_creates_new_episode():
    """换了锚点结构位就是新结构事件 → 新 episode，旧 episode 不受影响。"""
    tracker, first = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        anchor=default_anchor(price="99"),
    )
    assert outcome.created is True
    assert outcome.episode.episode_id != first.episode_id
    assert len(tracker.episodes()) == 2
    # 旧 episode 仍然保留自己的历史（不是被覆盖/复活）
    assert tracker.get(first.episode_id).identity.anchor.price == D("100")


def test_identity_requires_anchor_and_known_horizon():
    """缺锚点 → 身份不成立；未知级别 → 不借用别的级别期限。"""
    from app.services.trading_workspace.lifecycle import identity_from_evaluation

    no_anchor = dataclasses.replace(build_evaluation(state=WATCHING), anchor=None)
    with pytest.raises(EpisodeIdentityError):
        identity_from_evaluation(no_anchor)

    unknown_horizon = FakeEvaluation(state=WATCHING, horizon="1m")
    with pytest.raises(TimelineContractError):
        identity_from_evaluation(FakeEvaluation(state=WATCHING, horizon="1m"))
    assert unknown_horizon.provenance.primary_horizon == "1m"


def test_bar_interval_must_match_horizon():
    """交易级别与 K 线周期串用（scope 变更）必须拒绝，不静默缩放。"""
    from app.services.trading_workspace.lifecycle import identity_from_evaluation

    mismatched = FakeEvaluation(state=WATCHING, horizon="daily", bar_interval="4h")
    with pytest.raises(EpisodeIdentityError):
        identity_from_evaluation(mismatched)


def test_find_looks_up_by_identity_without_creating():
    """``find`` 只查不改：命中返回快照，未命中返回 None 且注册表不变。"""
    tracker, episode = create_watching_daily()
    hit = tracker.find(
        instrument_id="btc-usdt-perp",
        primary_horizon="daily",
        setup=PULLBACK,
        direction=LONG,
        anchor=AnchorIdentity.from_level(default_anchor()),
    )
    assert hit is not None and hit.episode_id == episode.episode_id
    miss = tracker.find(
        instrument_id="btc-usdt-perp",
        primary_horizon="daily",
        setup=PULLBACK,
        direction=LONG,
        anchor=AnchorIdentity.from_level(default_anchor(price="123")),
    )
    assert miss is None
    assert len(tracker.episodes()) == 1


# ---------------------------------------------------------------------------
# 1. 状态机全边（G-O02「每条合法/非法边覆盖」）
# ---------------------------------------------------------------------------

ALL_STATES = tuple(OpportunityState)


def test_transition_table_covers_all_states_and_terminal_states_have_no_edges():
    """边表必须覆盖每个状态；终态无任何出边（连自环都没有）。"""
    assert set(TRANSITION_TABLE) == set(ALL_STATES)
    for state in TERMINAL_STATES:
        assert TRANSITION_TABLE[state] == (), f"{state.value} must have no outgoing edge"
    assert TERMINAL_STATES == {EXPIRED, INVALIDATED, CLOSED}
    # 生命周期主链与规格字面一致
    assert ARMED in TRANSITION_TABLE[WATCHING]
    assert TRIGGERED in TRANSITION_TABLE[ARMED]
    assert {EXPIRED, INVALIDATED} <= set(TRANSITION_TABLE[WATCHING])
    assert {EXPIRED, INVALIDATED} <= set(TRANSITION_TABLE[ARMED])
    assert {CLOSED, INVALIDATED} <= set(TRANSITION_TABLE[TRIGGERED])
    # 触发之后不允许因为「观察期耗尽」变成 expired
    assert EXPIRED not in TRANSITION_TABLE[TRIGGERED]


def _seed_state(tracker: EpisodeTracker, state: OpportunityState):
    """用一次观察把 episode 建到指定初始状态（只允许可用于新建的状态）。"""
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 6,
        window=bars(0, 6, first_close=T0 + DAY),
        state=state,
    )
    return outcome.episode


@pytest.mark.parametrize("source", ALL_STATES)
@pytest.mark.parametrize("target", ALL_STATES)
def test_every_state_pair_behaves_per_table(source, target):
    """全 36 个 (from, to) 组合：合法边迁移成功，非法边被拒且状态不变。"""
    legal = target in TRANSITION_TABLE[source]
    if source in TERMINAL_STATES:
        # 终态只能靠构造注入（真实路径下不可达），用于验证「无出边」。
        tracker = EpisodeTracker()
        episode = _seed_state(tracker, WATCHING)
        record = _force_state(tracker, episode.episode_id, source)
    else:
        tracker = EpisodeTracker()
        record = _seed_state(tracker, source)
    assert record.state is source

    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=target,
        trigger_bar_index=7 if target is TRIGGERED else None,
    )
    final = outcome.episode
    if legal and target is not source:
        assert final.state is target
        assert final.transitions[-1].from_state is source
        assert final.transitions[-1].to_state is target
        assert outcome.rejection is None
    elif legal and target is source:
        # 幂等：同状态不产生迁移记录，只推进时钟
        assert final.state is source
        assert all(
            item.to_state is not source or item.from_state is not source
            for item in final.transitions
        )
        assert outcome.rejection is None
    else:
        assert final.state is source, f"illegal {source.value}->{target.value} must not apply"
        if source in TERMINAL_STATES:
            if target is source:
                # 终态收到同一终态：纯刷新，不产生复活请求记录。
                assert final.rejections == record.rejections
                return
            assert REJECT_TERMINAL_NO_REVIVAL in final.rejection_codes()
        else:
            assert REJECT_ILLEGAL_TRANSITION in final.rejection_codes()
        rejection = final.rejections[-1]
        assert rejection.attempted_from is source
        assert rejection.attempted_to is target
        assert rejection.detail, "非法边必须记录原因"


def _force_state(tracker: EpisodeTracker, episode_id: str, state: OpportunityState):
    """测试专用：把记录直接置为给定状态（仅用于验证终态无出边）。"""
    from dataclasses import replace

    record = replace(tracker.get(episode_id), state=state)
    tracker._episodes[episode_id] = record  # noqa: SLF001 - 测试需要注入终态
    return record


def test_strict_mode_raises_on_illegal_edge():
    """strict=True：非法边立即抛错（开发期暴露上游 bug），不改状态。"""
    tracker = EpisodeTracker(strict=True)
    episode = _seed_state(tracker, WATCHING)
    # 没有 touch/trigger 证据的 watching → triggered 属于跨级跳，strict 下必须抛错
    with pytest.raises(StateTransitionError):
        observe(
            tracker,
            as_of=T0 + DAY * 7,
            window=bars(0, 7, first_close=T0 + DAY),
            state=TRIGGERED,
            trigger_bar_index=6,
        )
    assert tracker.get(episode.episode_id).state is WATCHING


def test_transition_records_reason_and_bar_index():
    """合法迁移保留原因与根位（可审计，不是只有最终状态）。"""
    tracker, episode = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=ARMED,
        reason="armed_awaiting_confirmation",
    )
    transition = outcome.episode.transitions[-1]
    assert transition.from_state is WATCHING
    assert transition.to_state is ARMED
    assert transition.reason == "armed_awaiting_confirmation"
    assert transition.bar_index == 6
    assert outcome.episode.created_at == episode.created_at


def test_single_scan_touch_then_trigger_replays_armed_step_instead_of_jumping():
    """一次扫描同时看到触碰与确认：补录 armed 两步，而不是压成 watching→triggered。

    G-O02 要求每条边可审计；G-O03 要求路径未知不得被吸收成确定结论。这里用
    ``touch_bar_index < trigger_bar_index`` 证明中间那道 armed 真的发生过。
    """
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 9,
        window=bars(0, 9, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=7,
        trigger_bar_index=8,
    )
    assert outcome.episode.state is TRIGGERED
    replayed = outcome.episode.transitions[-2:]
    assert [(item.from_state, item.to_state) for item in replayed] == [
        (WATCHING, ARMED),
        (ARMED, TRIGGERED),
    ]
    assert [item.bar_index for item in replayed] == [7, 8]
    # 边表本身没有被放宽：watching → triggered 仍然不是合法边
    assert TRIGGERED not in TRANSITION_TABLE[WATCHING]


@pytest.mark.parametrize(
    "touch,trigger",
    [(None, 8), (7, None), (8, 8), (9, 8)],
    ids=["no-touch", "no-trigger", "same-bar", "touch-after-trigger"],
)
def test_unprovable_watching_to_triggered_path_is_refused(touch, trigger):
    """证据不全（缺触碰根 / 同根 / 触碰晚于确认）→ 拒绝，不合成跳转。

    ``outcome.rejection`` 只表示「整次扫描未被应用」（as_of 未推进、时钟未动）；
    状态边被拒属于快照里的 ``TransitionRejection``，扫描本身仍然合法推进时钟。
    """
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 9,
        window=bars(0, 9, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=touch,
        trigger_bar_index=trigger,
    )
    assert outcome.episode.state is WATCHING
    assert REJECT_ILLEGAL_TRANSITION in outcome.episode.rejection_codes()
    assert outcome.episode.transitions == ()
    rejection = outcome.episode.rejections[-1]
    assert rejection.attempted_from is WATCHING
    assert rejection.attempted_to is TRIGGERED
    assert rejection.detail, "拒绝必须留下可审计原因"
    # 时钟照常推进：状态没迁移 ≠ 这批已闭合K线没被看过
    assert outcome.episode.bars_elapsed == 3


def test_same_state_scan_does_not_write_transition_but_advances_clock():
    """同状态扫描是幂等刷新：不写迁移记录，但时钟仍前进（刷新不清零）。"""
    tracker, episode = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=WATCHING,
    )
    assert outcome.episode.transitions == ()
    assert outcome.episode.bars_elapsed == episode.bars_elapsed + 1


# ---------------------------------------------------------------------------
# 2. 终态复活（G-O02「终态被刷新复活 0 次」）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES, key=lambda s: s.value))
@pytest.mark.parametrize("revival", [WATCHING, ARMED, TRIGGERED])
def test_terminal_states_never_revive(terminal, revival):
    """expired/invalidated/closed 之后价格恢复也不得回到任何活动态。"""
    tracker = EpisodeTracker()
    episode = _seed_state(tracker, WATCHING)
    record = _force_state(tracker, episode.episode_id, terminal)

    for offset in range(1, 4):
        outcome = observe(
            tracker,
            as_of=T0 + DAY * (6 + offset),
            window=bars(0, 6 + offset, first_close=T0 + DAY),
            state=revival,
            trigger_bar_index=6 + offset if revival is TRIGGERED else None,
        )
        assert outcome.episode.state is terminal
        assert outcome.episode.revival_attempts == offset
    assert tracker.get(episode.episode_id).state is terminal
    assert record.state is terminal


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES, key=lambda s: s.value))
def test_terminal_episode_accepts_no_further_attempts(terminal):
    """终态之后的尝试登记必须被拒（不能靠复活旧事件继续占用额度）。"""
    tracker = EpisodeTracker(max_attempts=5)
    episode = _seed_state(tracker, WATCHING)
    _force_state(tracker, episode.episode_id, terminal)
    updated = tracker.register_attempt(episode.episode_id, at=T0 + DAY * 9, risk_amount=D("10"))
    assert updated.attempts == 0
    assert updated.accumulated_risk == D("0")
    assert REJECT_ATTEMPT_AFTER_TERMINAL in updated.rejection_codes()


def test_expired_episode_does_not_revive_when_scan_reports_watching():
    """真实过期路径（非注入）：过期后同 episode 不会因价格回落重新 watching。"""
    tracker, episode = create_watching_daily()
    # 日线等待 5 根 → 第 5 根收盘过期（创建当根不计）
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 11,
        window=bars(0, 11, first_close=T0 + DAY),
        state=WATCHING,
    )
    assert outcome.episode.state is EXPIRED
    later = observe(
        tracker,
        as_of=T0 + DAY * 12,
        window=bars(0, 12, first_close=T0 + DAY),
        state=WATCHING,
    )
    assert later.episode.state is EXPIRED
    assert later.episode.revival_attempts == 1


# ---------------------------------------------------------------------------
# 3. 重复尝试与累计风险（§16 末段）
# ---------------------------------------------------------------------------


def test_attempts_and_accumulated_risk_only_increase():
    """attempts 与累计风险只增不减，任意多次刷新都不归零。"""
    tracker, episode = create_watching_daily()
    total = D("0")
    for n in range(1, 6):
        updated = tracker.register_attempt(
            episode.episode_id, at=T0 + DAY * (6 + n), risk_amount=D("25")
        )
        total += D("25")
        assert updated.attempts == n
        assert updated.accumulated_risk == total
    # 中间插入扫描（刷新）不得清零
    observe(tracker, as_of=T0 + DAY * 13, window=bars(0, 13, first_close=T0 + DAY))
    refreshed = tracker.get(episode.episode_id)
    assert refreshed.attempts == 5
    assert refreshed.accumulated_risk == D("125")


def test_attempt_limit_is_enforced_and_zero_risk_attempts_still_count():
    """尝试上限生效；risk_amount 缺省按 0 计但仍计一次尝试。"""
    tracker, episode = create_watching_daily()
    tracker = EpisodeTracker(max_attempts=2)
    outcome = observe(tracker, as_of=T0 + DAY * 6, window=bars(0, 6, first_close=T0 + DAY))
    episode_id = outcome.episode.episode_id
    assert tracker.register_attempt(episode_id, at=T0 + DAY * 7).attempts == 1
    assert tracker.get(episode_id).accumulated_risk == D("0")
    tracker.register_attempt(episode_id, at=T0 + DAY * 8)
    blocked = tracker.register_attempt(episode_id, at=T0 + DAY * 9, risk_amount=D("5"))
    assert blocked.attempts == 2
    assert blocked.accumulated_risk == D("0")
    assert REJECT_ATTEMPT_LIMIT in blocked.rejection_codes()


def test_duplicate_attempt_key_is_counted_once():
    """并发/重试提交同一 attempt_key：只记一次，风险不重复累计。"""
    tracker, episode = create_watching_daily()
    first = tracker.register_attempt(
        episode.episode_id, at=T0 + DAY * 7, risk_amount=D("30"), attempt_key="fill-1"
    )
    second = tracker.register_attempt(
        episode.episode_id, at=T0 + DAY * 7, risk_amount=D("30"), attempt_key="fill-1"
    )
    assert first.attempts == second.attempts == 1
    assert second.accumulated_risk == D("30")
    assert REJECT_DUPLICATE_ATTEMPT in second.rejection_codes()


def test_max_attempts_unconfigured_is_reported_as_none_not_invented():
    """未配置尝试上限时如实暴露 None，不发明默认上限（与 budget 层同口径）。"""
    tracker, episode = create_watching_daily()
    assert episode.max_attempts is None
    assert episode.attempt_limit_reached is False
    updated = tracker.register_attempt(episode.episode_id, at=T0 + DAY * 7)
    assert updated.max_attempts is None
    assert updated.attempts == 1


def test_strict_mode_raises_when_attempt_limit_reached():
    """strict=True：越界尝试立即抛 AttemptLimitError。"""
    tracker = EpisodeTracker(max_attempts=1, strict=True)
    outcome = observe(tracker, as_of=T0 + DAY * 6, window=bars(0, 6, first_close=T0 + DAY))
    episode_id = outcome.episode.episode_id
    tracker.register_attempt(episode_id, at=T0 + DAY * 7)
    with pytest.raises(AttemptLimitError):
        tracker.register_attempt(episode_id, at=T0 + DAY * 8)


def test_unknown_episode_id_raises():
    tracker = EpisodeTracker()
    with pytest.raises(EpisodeNotFoundError):
        tracker.get("tw-ep-does-not-exist")


# ---------------------------------------------------------------------------
# 4. 期限参数版本与级别归属（G-O03 归属）
# ---------------------------------------------------------------------------


def test_timeline_parameters_match_a13_candidates_and_are_research_only():
    """周线 2/4/8、日线 5/10/20、4h 6/6/18；全部 research_only。"""
    expected = {"weekly": (2, 4, 8), "daily": (5, 10, 20), "h4": (6, 6, 18)}
    for horizon, (wait, review, observe_) in expected.items():
        params = timeline_parameters_for(horizon)
        assert (params.wait_bars, params.review_bars, params.observe_bars) == (
            wait,
            review,
            observe_,
        )
        assert params.research_only is True
        assert params.timeline_version == TIMELINE_VERSION
        assert params.no_progress_mfe_ratio == D("0.5")
        assert params.as_metadata()["research_only"] == "true"
    assert set(TIMELINE_BY_HORIZON) == set(expected)


def test_timeline_version_and_lifecycle_version_are_explicit():
    assert LIFECYCLE_VERSION == "trading-workspace-lifecycle-v1"
    assert TIMELINE_VERSION == "trading-workspace-timeline-v1"
    metadata = timeline_parameters_for("daily").as_metadata()
    for key in ("timeline_version", "wait_bars", "review_bars", "observe_bars"):
        assert key in metadata


def test_timeline_parameters_reject_inconsistent_bar_counts():
    """复核点早于等待窗口 / 观察上限早于复核点都自相矛盾。"""
    with pytest.raises(TimelineContractError):
        TimelineParameters("daily", wait_bars=5, review_bars=4, observe_bars=10)
    with pytest.raises(TimelineContractError):
        TimelineParameters("daily", wait_bars=5, review_bars=10, observe_bars=9)
    with pytest.raises(TimelineContractError):
        TimelineParameters("daily", wait_bars=0, review_bars=1, observe_bars=2)


def test_unknown_horizon_timeline_is_refused():
    with pytest.raises(TimelineContractError):
        timeline_parameters_for("1m")


def test_horizon_isolation_weekly_daily_h4_have_independent_timers():
    """下钻/跨级别归属：同一标的三个级别是三个 episode，各自按本级别根数计时。"""
    tracker = EpisodeTracker()
    weekly = observe(
        tracker,
        as_of=T0 + timedelta(days=7),
        window=bars(0, 1, first_close=T0 + timedelta(days=7), duration=timedelta(days=7)),
        horizon="weekly",
    ).episode
    daily = observe(
        tracker,
        as_of=T0 + DAY,
        window=bars(0, 1, first_close=T0 + DAY),
        horizon="daily",
    ).episode
    h4 = observe(
        tracker,
        as_of=T0 + HOUR4,
        window=bars(0, 1, first_close=T0 + HOUR4, duration=HOUR4),
        horizon="h4",
    ).episode
    assert len({weekly.episode_id, daily.episode_id, h4.episode_id}) == 3
    assert weekly.entry_deadline_bar == 2
    assert daily.entry_deadline_bar == 5
    assert h4.entry_deadline_bar == 6
    assert weekly.timeline.primary_horizon == "weekly"
    assert h4.timeline.primary_horizon == "h4"


# ---------------------------------------------------------------------------
# 5. 期限边界（G-O03 n-1/n/n+1、K 线中途、休市/夏令时、迟到触发）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("horizon,wait", [("weekly", 2), ("daily", 5), ("h4", 6)])
def test_wait_deadline_boundary_n_minus_1_n_n_plus_1(horizon, wait):
    """等待窗口边界：n-1 仍 watching，n 转 expired，n+1 保持 expired。"""
    duration = {"weekly": timedelta(days=7), "daily": DAY, "h4": HOUR4}[horizon]
    tracker = EpisodeTracker()
    created = observe(
        tracker,
        as_of=T0 + duration,
        window=bars(0, 1, first_close=T0 + duration, duration=duration),
        horizon=horizon,
    ).episode
    assert created.bars_elapsed == 0

    n_minus_1 = observe(
        tracker,
        as_of=T0 + duration * (1 + wait - 1),
        window=bars(0, wait, first_close=T0 + duration, duration=duration),
        horizon=horizon,
    ).episode
    assert n_minus_1.bars_elapsed == wait - 1
    assert n_minus_1.state is WATCHING
    assert n_minus_1.entry_deadline_reached is False
    assert n_minus_1.wait_bars_remaining == 1

    at_n = observe(
        tracker,
        as_of=T0 + duration * (1 + wait),
        window=bars(0, wait + 1, first_close=T0 + duration, duration=duration),
        horizon=horizon,
    ).episode
    assert at_n.bars_elapsed == wait
    assert at_n.state is EXPIRED
    assert at_n.entry_deadline_reached is True
    assert at_n.entry_deadline_bar_index == wait

    beyond = observe(
        tracker,
        as_of=T0 + duration * (2 + wait),
        window=bars(0, wait + 2, first_close=T0 + duration, duration=duration),
        horizon=horizon,
    ).episode
    assert beyond.state is EXPIRED
    assert beyond.entry_deadline_bar_index == wait


def test_entry_deadline_timestamp_is_the_deadline_bar_close_not_scan_time():
    """到期时刻记「期限K线收盘」而不是扫描时刻（否则迟扫一天就顺延一天）。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 40,  # 扫描远晚于第 5 根收盘
        window=bars(0, 11, first_close=T0 + DAY),
    )
    assert outcome.episode.state is EXPIRED
    # 创建于 bar5 收盘（T0+6d），第 5 根计入K线是 bar10，收盘 T0+11d
    assert outcome.episode.entry_deadline_at == T0 + DAY * 11
    assert outcome.episode.entry_deadline_bar_index == 10


def test_bar_created_mid_bar_is_not_counted():
    """机会创建于 K 线中途：当根不完整 → 不计入等待时钟。"""
    tracker = EpisodeTracker()
    # bar0 已在 T0 收盘；bar1 在 T0 开盘、T0+1d 收盘，创建发生在它中途（T0+12h）。
    closed_bar = HorizonBar(bar_index=0, opened_at=T0 - DAY, closed_at=T0)
    created = observe(
        tracker,
        as_of=T0 + timedelta(hours=12),
        window=(closed_bar,),
    )
    assert created.created is True
    assert created.episode.bars_elapsed == 0, "创建当根尚在途中，不得计入等待时钟"
    assert created.episode.creation_bar_index == 0

    # bar1 在创建之前就已开盘（创建时它正在走），也不算「创建之后的完整K线」
    partial_bar = HorizonBar(bar_index=1, opened_at=T0, closed_at=T0 + DAY)
    after_partial = observe(tracker, as_of=T0 + DAY, window=(closed_bar, partial_bar))
    assert after_partial.episode.bars_elapsed == 0
    assert after_partial.episode.last_replayed_bar_index == 1

    # bar2 完全落在创建之后 → 第一根计入的完整K线
    full_bar = HorizonBar(bar_index=2, opened_at=T0 + DAY, closed_at=T0 + DAY * 2)
    outcome = observe(tracker, as_of=T0 + DAY * 2, window=(closed_bar, partial_bar, full_bar))
    assert outcome.episode.bars_elapsed == 1
    assert outcome.episode.clock[0].bar_index == 2


def test_weekend_and_holiday_absence_does_not_consume_wait_bars():
    """周末/休市没有K线 → 自然时间过去很久也不消耗等待额度。"""
    tracker = EpisodeTracker()
    # 4h 级别：周五最后一根，然后周末无K线
    friday_close = datetime(2026, 1, 9, 20, 0, tzinfo=timezone.utc)
    created = observe(
        tracker,
        as_of=friday_close,
        window=bars(0, 1, first_close=friday_close, duration=HOUR4),
        horizon="h4",
    )
    assert created.episode.bars_elapsed == 0
    # 周一开盘前：只有 3 根新K线（周五剩余 + 周一前两根），自然时间过了 3 天
    window = bars(0, 4, first_close=friday_close, duration=HOUR4)
    outcome = observe(tracker, as_of=window[-1].closed_at, window=window, horizon="h4")
    assert outcome.episode.bars_elapsed == 3
    assert outcome.episode.state is WATCHING, "周末不消耗等待额度"


def test_dst_and_early_close_bars_are_counted_as_single_bars():
    """夏令时 23/25 小时交易日、提前休市：一根K线就是一根，不按自然时长折算。"""
    tracker = EpisodeTracker()
    creation_bar = HorizonBar(bar_index=0, opened_at=T0 - DAY, closed_at=T0)
    dst_short_day = HorizonBar(
        bar_index=1, opened_at=T0, closed_at=T0 + timedelta(hours=23)
    )  # 夏令时切换：23 小时交易日
    dst_long_day = HorizonBar(
        bar_index=2,
        opened_at=T0 + timedelta(hours=23),
        closed_at=T0 + timedelta(hours=48),
    )  # 同日回拨：25 小时交易日
    half_day = HorizonBar(
        bar_index=3,
        opened_at=T0 + timedelta(hours=49),
        closed_at=T0 + timedelta(hours=52),
    )  # 提前休市（3 小时）
    created = observe(tracker, as_of=T0, window=(creation_bar,))
    assert created.episode.bars_elapsed == 0
    outcome = observe(
        tracker,
        as_of=half_day.closed_at,
        window=(creation_bar, dst_short_day, dst_long_day, half_day),
    )
    # 三根各自算一根（不管它实际是 23/25/3 小时）
    assert outcome.episode.bars_elapsed == 3
    assert [bar.duration for bar in outcome.episode.clock] == [
        timedelta(hours=23),
        timedelta(hours=25),
        timedelta(hours=3),
    ]


def test_no_progress_review_marks_time_exit_condition_at_review_bar():
    """复核点：达到 review_bars 且 MFE < 0.5×初始风险距离 → 标记时间退出条件。"""
    tracker, _ = create_watching_daily()
    # 日线 review=10：第 10 根计入的K线（bar15）达到复核点
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 16,
        window=bars(0, 16, first_close=T0 + DAY),
        state=ARMED,
        mfe=D("9"),
        risk=D("20"),
    )
    assert outcome.episode.review_reached is True
    assert outcome.episode.review_outcome == REVIEW_NO_PROGRESS
    assert outcome.episode.time_exit_condition == TIME_EXIT_NO_PROGRESS
    assert outcome.episode.no_progress_bar_index == 15


def test_review_with_enough_progress_records_progress_not_exit():
    """MFE >= 0.5×风险距离 → 记为有进展，不产生时间退出条件。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 16,
        window=bars(0, 16, first_close=T0 + DAY),
        state=ARMED,
        mfe=D("10"),
        risk=D("20"),
    )
    assert outcome.episode.review_outcome == REVIEW_PROGRESS
    assert outcome.episode.time_exit_condition is None


def test_review_boundary_is_exact_at_over_half_ratio():
    """0.5 边界含等号：9.999 < 10 无进展；10 == 10 算进展（严格小于）。"""
    tracker, _ = create_watching_daily()
    below = observe(
        tracker,
        as_of=T0 + DAY * 16,
        window=bars(0, 16, first_close=T0 + DAY),
        state=ARMED,
        mfe=D("9.999"),
        risk=D("20"),
    )
    assert below.episode.review_outcome == REVIEW_NO_PROGRESS
    tracker2, _ = create_watching_daily()
    at = observe(
        tracker2,
        as_of=T0 + DAY * 16,
        window=bars(0, 16, first_close=T0 + DAY),
        state=ARMED,
        mfe=D("10"),
        risk=D("20"),
    )
    assert at.episode.review_outcome == REVIEW_PROGRESS


def test_review_without_entry_fact_is_undetermined_not_no_progress():
    """没有模拟入场事实 → undetermined，绝不把「未知」写成「无进展」。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 16,
        window=bars(0, 16, first_close=T0 + DAY),
        state=ARMED,
    )
    assert outcome.episode.review_reached is True
    assert outcome.episode.review_outcome == REVIEW_UNDETERMINED
    assert outcome.episode.time_exit_condition is None


def test_observation_window_exhaustion_never_closes_a_triggered_episode():
    """观察上限耗尽但已触发：只记时间退出条件，不改写成 closed/expired。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=5,
        trigger_bar_index=6,
    )
    assert outcome.episode.state is TRIGGERED
    exhausted = observe(
        tracker,
        as_of=T0 + DAY * 31,
        window=bars(0, 31, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=5,
        trigger_bar_index=6,
    )
    assert exhausted.episode.state is TRIGGERED
    assert exhausted.episode.observation_window_exhausted is True
    assert exhausted.episode.time_exit_condition == TIME_EXIT_OBSERVATION
    assert exhausted.episode.review_outcome == REVIEW_UNDETERMINED


def test_trigger_after_entry_deadline_expires_instead_of_late_entry():
    """确认根落在等待窗口之外：本 episode 过期，迟到确认属于新结构事件。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 12,
        window=bars(0, 12, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=9,
        trigger_bar_index=11,  # 期限根是 bar10
    )
    assert outcome.episode.state is EXPIRED
    assert outcome.episode.entry_deadline_bar_index == 10
    assert REJECT_ENTRY_DEADLINE_MISSED in outcome.episode.rejection_codes()


def test_trigger_inside_wait_window_is_accepted():
    """确认根在等待窗口之内（含最后一根）→ 正常触发，不误判过期。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 11,
        window=bars(0, 11, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=9,
        trigger_bar_index=10,
    )
    assert outcome.episode.state is TRIGGERED
    assert outcome.episode.transitions[-1].to_state is TRIGGERED


def test_h4_wait_equals_review_keeps_review_evidence_before_expiry():
    """4h 的 wait==review==6：同一次扫描先记复核证据，再转 expired（证据不被覆盖）。"""
    tracker = EpisodeTracker()
    created = observe(
        tracker,
        as_of=T0 + HOUR4,
        window=bars(0, 1, first_close=T0 + HOUR4, duration=HOUR4),
        horizon="h4",
    ).episode
    assert created.bars_elapsed == 0
    outcome = observe(
        tracker,
        as_of=T0 + HOUR4 * 7,
        window=bars(0, 7, first_close=T0 + HOUR4, duration=HOUR4),
        horizon="h4",
        mfe=D("1"),
        risk=D("10"),
    )
    assert outcome.episode.bars_elapsed == 6
    assert outcome.episode.review_reached is True
    assert outcome.episode.review_outcome == REVIEW_NO_PROGRESS
    assert outcome.episode.state is EXPIRED
    assert outcome.episode.time_exit_condition == TIME_EXIT_NO_PROGRESS


# ---------------------------------------------------------------------------
# 6. 中断 ≠ 价格条件失败
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [
        InterruptionKind.MARKET_CLOSED,
        InterruptionKind.DATA_OUTAGE,
        InterruptionKind.SOURCE_STALE,
        InterruptionKind.CALENDAR_UNRESOLVED,
    ],
)
def test_interruption_records_blocked_reason_and_never_invalidates(kind):
    """中断只记 blocked_reasons，不得推进为 invalidated/expired。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 20,
        window=(),
        interruptions=(kind,),
    )
    assert outcome.episode.state is WATCHING
    assert kind.value in outcome.episode.blocked_reasons
    assert kind.value in outcome.episode.blocked_history
    assert outcome.episode.transitions == ()
    assert outcome.episode.bars_elapsed == 0


def test_interruption_does_not_advance_deadline_clock():
    """中断期间自然时间再久，只要没有完整K线就不到期。"""
    tracker, _ = create_watching_daily()
    for day in range(1, 6):
        outcome = observe(
            tracker,
            as_of=T0 + DAY * (30 + day),
            window=(),
            interruptions=(InterruptionKind.DATA_OUTAGE,),
        )
        assert outcome.episode.bars_elapsed == 0
        assert outcome.episode.state is WATCHING
    assert outcome.episode.entry_deadline_reached is False


def test_recovery_replays_every_bar_instead_of_jumping_to_latest():
    """恢复后逐根回放：中断期间的每根都计入，缺口之后的K线不会跳过中间失效。"""
    tracker, _ = create_watching_daily()
    observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=(),
        interruptions=(InterruptionKind.MARKET_CLOSED,),
    )
    resumed = observe(
        tracker,
        as_of=T0 + DAY * 12,
        window=bars(0, 12, first_close=T0 + DAY),
    )
    assert resumed.episode.bars_elapsed == 6
    assert resumed.episode.last_replayed_bar_index == 11
    # 日线等待 5 根：恢复回放时第 5 根就已经到期 → 过期而不是继续 watching
    assert resumed.episode.state is EXPIRED


def test_data_gap_freezes_state_and_blocks_until_backfilled():
    """K线空洞：冻结状态、记 data_gap，不跳读空洞之后的最新价。"""
    tracker, _ = create_watching_daily()
    # 跳过 bar7，直接给 bar8..9：不得应用
    gap_outcome = observe(
        tracker,
        as_of=T0 + DAY * 10,
        window=bars(0, 7, first_close=T0 + DAY) + bars(8, 2, first_close=T0 + DAY * 9),
        state=TRIGGERED,
        touch_bar_index=8,
        trigger_bar_index=9,
    )
    assert gap_outcome.rejection == REJECT_DATA_GAP
    assert gap_outcome.episode.state is WATCHING
    assert gap_outcome.episode.bars_elapsed == 1  # 只回放到 bar6→前面没有新根
    assert any(
        item.startswith(f"{REJECT_DATA_GAP}:") for item in gap_outcome.episode.blocked_reasons
    )
    assert gap_outcome.episode.last_replayed_bar_index == 6

    # 补齐 bar7 后按顺序回放，状态才按真实路径推进
    filled = observe(
        tracker,
        as_of=T0 + DAY * 11,
        window=bars(0, 11, first_close=T0 + DAY),
        state=WATCHING,
    )
    assert filled.rejection is None
    assert filled.episode.last_replayed_bar_index == 10
    assert filled.episode.bars_elapsed == 5
    assert filled.episode.blocked_reasons == ()


def test_interruption_with_new_bars_is_inconsistent_and_not_applied():
    """既声明中断又给新K线：输入自相矛盾，不猜权威侧、不推进时钟。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 8,
        window=bars(0, 8, first_close=T0 + DAY),
        interruptions=(InterruptionKind.DATA_OUTAGE,),
        state=TRIGGERED,
        touch_bar_index=6,
        trigger_bar_index=7,
    )
    assert outcome.rejection == REJECT_INCONSISTENT
    assert outcome.episode.state is WATCHING
    assert outcome.episode.bars_elapsed == 0
    assert InterruptionKind.DATA_OUTAGE.value in outcome.episode.blocked_reasons
    # as_of 未推进，修正后可用同一时刻重投
    corrected = observe(
        tracker,
        as_of=T0 + DAY * 8,
        window=bars(0, 8, first_close=T0 + DAY),
    )
    assert corrected.rejection is None
    assert corrected.episode.bars_elapsed == 2


# ---------------------------------------------------------------------------
# 7. 迟到消息与并发重复
# ---------------------------------------------------------------------------


def test_late_message_is_ignored_and_does_not_roll_back():
    """迟到窗口（结尾早于已回放位置）被忽略，状态不回滚。"""
    tracker, _ = create_watching_daily()
    advanced = observe(
        tracker,
        as_of=T0 + DAY * 8,
        window=bars(0, 8, first_close=T0 + DAY),
        state=ARMED,
    )
    assert advanced.episode.state is ARMED
    late = observe(
        tracker,
        as_of=T0 + DAY * 9,
        window=bars(0, 3, first_close=T0 + DAY),
        state=WATCHING,
    )
    assert late.rejection == REJECT_LATE_MESSAGE
    assert late.episode.state is ARMED
    assert late.episode.bars_elapsed == advanced.episode.bars_elapsed
    assert REJECT_LATE_MESSAGE in late.episode.rejection_codes()


def test_duplicate_same_scan_is_idempotent():
    """同一 as_of、同一窗口重投：不重复计数、不重复迁移。"""
    tracker, _ = create_watching_daily()
    first = observe(tracker, as_of=T0 + DAY * 7, window=bars(0, 7, first_close=T0 + DAY))
    second = observe(tracker, as_of=T0 + DAY * 7, window=bars(0, 7, first_close=T0 + DAY))
    assert second.rejection == REJECT_DUPLICATE_OR_STALE
    assert second.episode.bars_elapsed == first.episode.bars_elapsed
    assert len(second.episode.transitions) == len(first.episode.transitions)


def test_concurrent_duplicate_submissions_create_one_episode_and_count_bars_once():
    """并发提交同一观察：只建一个 episode，时钟只推进一次（线程安全）。"""
    tracker, episode = create_watching_daily()
    errors: list[BaseException] = []
    applied: list[int] = []
    lock = threading.Lock()

    def submit() -> None:
        try:
            outcome = observe(
                tracker,
                as_of=T0 + DAY * 8,
                window=bars(0, 8, first_close=T0 + DAY),
            )
            with lock:
                applied.append(outcome.applied_bars)
        except BaseException as exc:  # noqa: BLE001 - 线程内异常要带回主线程
            errors.append(exc)

    threads = [threading.Thread(target=submit) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    final = tracker.get(episode.episode_id)
    assert len(tracker.episodes()) == 1
    # 12 个线程都投同一窗口：只有一次真正回放两根K线，其余 11 次幂等丢弃
    assert sum(applied) == 2
    assert final.bars_elapsed == 2
    assert final.rejection_codes().count(REJECT_DUPLICATE_OR_STALE) == 11


def test_observation_as_of_must_match_evaluation_provenance():
    """评测 as_of 与时钟 as_of 不一致 → 明确拒绝（不把两个时点混成一个状态）。"""
    evaluation = FakeEvaluation(state=WATCHING, as_of=T0 + DAY * 6)
    with pytest.raises(LifecycleInputError):
        _ScanObservation(
            as_of=T0 + DAY * 7,
            bars=bars(0, 7, first_close=T0 + DAY),
            evaluation=evaluation,
        )


def test_future_or_unclosed_bars_are_refused():
    """未闭合K线（收盘晚于 as_of）必须拒绝，不能提前消费。"""
    evaluation = FakeEvaluation(state=WATCHING, as_of=T0 + DAY * 6)
    with pytest.raises(LifecycleInputError):
        _ScanObservation(
            as_of=T0 + DAY * 6,
            bars=bars(0, 7, first_close=T0 + DAY),
            evaluation=evaluation,
        )


def test_no_candidate_scan_does_not_rewrite_existing_state():
    """本轮评测没有候选（state=None）：记录原因，不改写既有状态。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=None,
        reason="structure_not_confirmed",
    )
    assert outcome.episode.state is WATCHING
    assert REJECT_NO_CANDIDATE in outcome.episode.rejection_codes()


def test_new_episode_cannot_be_created_without_candidate():
    """新建 episode 必须有候选状态；state=None 不能凭空出生。"""
    tracker = EpisodeTracker()
    with pytest.raises(EpisodeIdentityError):
        observe(
            tracker,
            as_of=T0 + DAY * 6,
            window=bars(0, 6, first_close=T0 + DAY),
            state=None,
        )
    assert tracker.episodes() == ()


# ---------------------------------------------------------------------------
# 8. 路径未知透传、禁止推断真实持仓、时间口径
# ---------------------------------------------------------------------------


def test_path_uncertain_is_carried_on_the_transition():
    """同根双触（路径不可知）必须透传到迁移记录，不被吸收成确定结论。"""
    tracker, _ = create_watching_daily()
    outcome = observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=INVALIDATED,
        reason="invalidated_protective_touched_on_confirmation_bar",
        path_uncertain=True,
    )
    assert outcome.episode.state is INVALIDATED
    transition = outcome.episode.transitions[-1]
    assert transition.path_uncertain is True
    assert outcome.episode.path_uncertain_transitions == (transition,)


def test_closing_requires_an_explicit_fact():
    """没有出场事实不得 closed；有事实且在 triggered 才允许。"""
    tracker, _ = create_watching_daily()
    observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=5,
        trigger_bar_index=6,
    )
    episode_id = tracker.episodes()[0].episode_id
    with pytest.raises(EntryFactRequiredError):
        tracker.close_episode(episode_id, at=T0 + DAY * 8, fact="  ")

    closed = tracker.close_episode(
        episode_id, at=T0 + DAY * 8, fact="fill:abc123", reason="exit_fact"
    )
    assert closed.state is CLOSED
    assert closed.transitions[-1].reason == "exit_fact:fill:abc123"
    assert closed.is_terminal is True


def test_exit_fact_cannot_close_a_watching_episode():
    """watching 没有入场事实 → 不允许直接 closed（只能 invalidated/expired）。"""
    tracker, episode = create_watching_daily()
    outcome = tracker.close_episode(episode.episode_id, at=T0 + DAY * 8, fact="fill:zzz")
    assert outcome.state is WATCHING
    assert REJECT_ILLEGAL_TRANSITION in outcome.rejection_codes()


def test_closing_twice_is_refused_as_terminal_revival():
    tracker, _ = create_watching_daily()
    observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        state=TRIGGERED,
        touch_bar_index=5,
        trigger_bar_index=6,
    )
    episode_id = tracker.episodes()[0].episode_id
    tracker.close_episode(episode_id, at=T0 + DAY * 8, fact="fill:abc123")
    again = tracker.close_episode(episode_id, at=T0 + DAY * 9, fact="fill:abc123")
    assert again.state is CLOSED
    assert REJECT_TERMINAL_NO_REVIVAL in again.rejection_codes()


def test_naive_timestamps_are_rejected():
    """时间口径统一 UTC：naive datetime 一律拒绝（不静默补时区）。"""
    naive = datetime(2026, 1, 6, 0, 0)
    with pytest.raises(LifecycleInputError):
        HorizonBar(bar_index=0, opened_at=naive, closed_at=naive + DAY)
    tracker = EpisodeTracker()
    with pytest.raises(LifecycleInputError):
        tracker.register_attempt("tw-ep-x", at=naive)


def test_bars_must_be_strictly_increasing():
    """窗口内 bar_index 必须严格递增（乱序会让逐根回放失去意义）。"""
    window = bars(0, 3, first_close=T0 + DAY)
    evaluation = FakeEvaluation(state=WATCHING, as_of=T0 + DAY * 3)
    with pytest.raises(LifecycleInputError):
        _ScanObservation(
            as_of=T0 + DAY * 3,
            bars=(window[1], window[0], window[2]),
            evaluation=evaluation,
        )


def test_mfe_and_initial_risk_must_come_together():
    """MFE 与初始风险距离必须成对给出（否则无法判定进展，也不能只给一半）。"""
    evaluation = FakeEvaluation(state=WATCHING, as_of=T0 + DAY * 3)
    with pytest.raises(LifecycleInputError):
        _ScanObservation(
            as_of=T0 + DAY * 3,
            bars=bars(0, 3, first_close=T0 + DAY),
            evaluation=evaluation,
            favorable_excursion=D("5"),
        )


def test_snapshot_as_dict_is_json_safe_and_decimal_is_string():
    """快照导出用于审计：Decimal 落字符串，时间为 ISO，不含 float。"""
    tracker, episode = create_watching_daily()
    payload = episode.as_dict()
    assert payload["bars_elapsed"] == 0
    assert payload["accumulated_risk"] == "0"
    assert payload["state"] == "watching"
    assert payload["episode_id"] == episode.episode_id
    assert payload["identity"]["anchor"]["price"] == "100"
    assert payload["timeline"]["research_only"] == "true"
    assert payload["timeline"]["wait_bars"] == "5"
    assert payload["created_at"] == (T0 + DAY * 6).isoformat()
    assert isinstance(payload["rejections"], list)


def test_active_episodes_exclude_terminal_ones():
    """终态不进入「当前可用列表」，但仍留在注册表里防复活。"""
    tracker, first = create_watching_daily()
    observe(
        tracker,
        as_of=T0 + DAY * 7,
        window=bars(0, 7, first_close=T0 + DAY),
        anchor=default_anchor(price="99"),
    )
    observe(
        tracker,
        as_of=T0 + DAY * 12,
        window=bars(0, 12, first_close=T0 + DAY),
        anchor=default_anchor(price="98"),
    )
    expired = observe(
        tracker,
        as_of=T0 + DAY * 12,
        window=bars(0, 12, first_close=T0 + DAY),
    ).episode
    assert expired.state is EXPIRED
    assert len(tracker.episodes()) == 3
    assert first.episode_id not in {item.episode_id for item in tracker.active_episodes()}


# ---------------------------------------------------------------------------
# 9. 服务层编排入口：一次扫描多条评测
# ---------------------------------------------------------------------------


def test_observe_scan_skips_candidates_less_evaluations():
    """一轮扫描里「没有候选」的组合是正常结果：跳过而不报错，其余照常落库。"""
    tracker = EpisodeTracker()
    scan_as_of = T0 + DAY * 6
    window = bars(0, 6, first_close=T0 + DAY)
    no_candidate = build_evaluation(state=None, as_of=scan_as_of, reason="structure_not_confirmed")
    with_candidate = build_evaluation(
        state=WATCHING, as_of=scan_as_of, setup=SetupType.BREAKOUT_RETEST
    )
    with_short = build_evaluation(state=WATCHING, as_of=scan_as_of, direction=Direction.SHORT)

    outcomes = observe_scan(
        tracker,
        evaluations=(no_candidate, with_candidate, with_short),
        bars=window,
        as_of=scan_as_of,
    )
    assert len(outcomes) == 2
    assert all(item.created for item in outcomes)
    assert len(tracker.episodes()) == 2
    assert {item.episode.identity.setup for item in outcomes} == {
        SetupType.TREND_PULLBACK,
        SetupType.BREAKOUT_RETEST,
    }


def test_observe_scan_feeds_excursion_evidence_by_setup_and_direction():
    """复核点的 MFE/初始风险按 (setup, direction) 注入；缺项保持 undetermined。"""
    tracker = EpisodeTracker()
    tracker.observe(
        make_observation(
            evaluation=build_evaluation(state=WATCHING, as_of=T0 + DAY * 6),
            bars=bars(0, 6, first_close=T0 + DAY),
        )
    )
    outcomes = observe_scan(
        tracker,
        evaluations=(build_evaluation(state=WATCHING, as_of=T0 + DAY * 16),),
        bars=bars(0, 16, first_close=T0 + DAY),
        as_of=T0 + DAY * 16,
        excursion_by_key={(PULLBACK, LONG): (D("1"), D("100"))},
    )
    episode = outcomes[0].episode
    assert episode.review_reached is True
    assert episode.review_outcome == REVIEW_NO_PROGRESS
