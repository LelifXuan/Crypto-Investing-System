"""对外唯一生命周期（T05 断点 3）。

背景：``tw_judgment.state`` 是**发布那一刻**冻结的分析状态（append-only，后台
worker 从不回写），而 ``tw_judgment_tracking`` 记录**发布之后**按已闭合 K 线推进
的结果。两者同时出现在 ``GET /opportunities/{oid}/judgments`` 响应里时，页面标题区
会显示「判断状态：已触发」＋「触及止损」，读起来自相矛盾。

修法不是改写历史，而是在响应里派生一个 ``lifecycle`` 字段，把两个事实合成一句
可用的话，并标明 ``source``。本文件钉住这个派生的每一条分支——尤其是不许把
「追踪读不到」伪装成「仍在观察」。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.api.v1.endpoints import trading_workspace as endpoint
from app.api.v1.endpoints.trading_workspace import _judgment_lifecycle

JUDGMENT_ID = "tw-snap#opp:btc-usdt-perp:daily:breakout_retest:long"


def judgment(**overrides: Any) -> dict[str, Any]:
    row = {"judgment_id": JUDGMENT_ID, "state": "triggered"}
    row.update(overrides)
    return row


def tracked(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"availability": "ready", "tracking": {}}
    row.update(overrides)
    return row


def tracking_row(**overrides: Any) -> dict[str, Any]:
    row = {"status": "idle", "phase": "watching", "terminal_kind": None, "terminal_at": None}
    row.update(overrides)
    return {"tracking": {JUDGMENT_ID: row}}


# ---------------------------------------------------------------- 终态优先


@pytest.mark.parametrize(
    "kind,outcome,label",
    [
        ("path_ambiguous", "path_ambiguous", "路径歧义，先后不明"),
        ("observation_exhausted", "observation_exhausted", "观察窗口用尽"),
        ("target_hit", "target_hit", "已到目标"),
        ("stop_hit", "stop_hit", "已触及止损"),
        ("invalidated", "invalidated", "触发前失效"),
        ("expired_no_trigger", "expired_no_trigger", "到期未触发"),
    ],
)
def test_terminal_tracking_beats_frozen_state(kind: str, outcome: str, label: str) -> None:
    """追踪终态是发布后的权威事实：它必须压过冻结的 ``state``。"""
    result = _judgment_lifecycle(
        judgment(state="triggered"),
        tracked(
            **tracking_row(
                status="terminal",
                phase="terminal",
                terminal_kind=kind,
                terminal_at="2026-11-19T03:07:02Z",
            )
        ),
    )
    assert result["phase"] == "terminal"
    assert result["outcome"] == outcome
    assert result["label"] == label
    assert result["source"] == "tracking"
    assert result["terminal_kind"] == kind
    assert result["terminal_at"] == "2026-11-19T03:07:02Z"
    # 冻结状态保留在字段里，供技术明细追溯——不能被合成时丢掉。
    assert result["frozen_state"] == "triggered"


def test_terminal_without_at_still_reports_terminal() -> None:
    """``terminal_at`` 缺失不影响终态判定（时刻未知 ≠ 没有结论）。"""
    result = _judgment_lifecycle(
        judgment(),
        tracked(**tracking_row(status="terminal", phase="terminal", terminal_kind="stop_hit")),
    )
    assert result["phase"] == "terminal"
    assert result["terminal_at"] is None


# ---------------------------------------------------------------- 推进中


def test_triggered_tracking_reports_progress() -> None:
    result = _judgment_lifecycle(
        judgment(state="watching"),
        tracked(**tracking_row(status="running", phase="triggered")),
    )
    assert result["phase"] == "triggered"
    assert result["outcome"] == "triggered"
    assert result["label"] == "已触发，追踪中"
    assert result["source"] == "tracking"


@pytest.mark.parametrize("status", ["pending", "idle", "running"])
def test_watching_statuses_report_waiting(status: str) -> None:
    result = _judgment_lifecycle(judgment(), tracked(**tracking_row(status=status)))
    assert result["phase"] == "watching"
    assert result["outcome"] is None
    assert result["label"] == "观察中，等待条件"


# ---------------------------------------------------------------- 不可用 / 无游标


def test_paused_is_not_watching():
    row = _judgment_lifecycle(
        judgment(), tracked(**tracking_row(status="paused", phase="watching"))
    )
    assert row["phase"] == "unknown"
    assert "暂停" in row["label"]


def test_unavailable_tracking_is_not_reported_as_watching() -> None:
    """读失败必须显式 unknown：把读失败说成"观察中"是在伪造结论。"""
    result = _judgment_lifecycle(
        judgment(), {"availability": "unavailable", "error": "database is locked", "tracking": {}}
    )
    assert result["phase"] == "unknown"
    assert result["label"] == "追踪结果暂不可读"
    assert result["source"] == "tracked_unavailable"
    assert result["terminal_kind"] is None


def test_missing_tracking_row_falls_back_to_frozen_state_with_source() -> None:
    """升级前留存的行没有游标：回落到冻结状态，并标明来源。"""
    result = _judgment_lifecycle(judgment(state="expired"), tracked(tracking={}))
    assert result["phase"] == "frozen_only"
    assert result["label"] == "expired"
    assert result["source"] == "frozen_state"


def test_missing_everything_is_labelled_not_blank() -> None:
    result = _judgment_lifecycle({"judgment_id": JUDGMENT_ID}, tracked(tracking={}))
    assert result["label"] == "状态未登记"
    assert result["source"] == "frozen_state"


# ---------------------------------------------------------------- 结构契约


def test_lifecycle_always_carries_source_and_judgment_id() -> None:
    """每条分支都要能回答"这句话出自哪里"，否则前端只能猜。"""
    branches = [
        (judgment(), tracked(**tracking_row(status="terminal", terminal_kind="stop_hit"))),
        (judgment(), tracked(**tracking_row(status="running", phase="triggered"))),
        (judgment(), tracked(**tracking_row(status="idle"))),
        (judgment(), {"availability": "unavailable"}),
        (judgment(), tracked(tracking={})),
    ]
    for row, facts in branches:
        result = _judgment_lifecycle(row, facts)
        assert result["judgment_id"] == JUDGMENT_ID
        assert result["source"] in {"tracking", "frozen_state", "tracked_unavailable"}
        assert result["label"]
        assert result["phase"] in {
            "terminal",
            "triggered",
            "watching",
            "unknown",
            "frozen_only",
        }


def test_unknown_terminal_kind_does_not_fake_a_conclusion() -> None:
    """未登记的终态码不许猜成某个结论。"""
    result = _judgment_lifecycle(
        judgment(),
        tracked(**tracking_row(status="terminal", phase="terminal", terminal_kind="something_new")),
    )
    # 既不是匹配到的终态，也不是 watching：走"没有可识别事实"的分支。
    assert result["phase"] not in {"terminal", "triggered", "watching"}
    assert result["outcome"] is None


# ---------------------------------------------------------------- 前端只读一处

VIEW = (
    Path(__file__).resolve().parents[1] / "app/static/pages/trading_workspace/view.js"
).read_text(encoding="utf-8")


def test_view_shows_single_lifecycle_not_raw_state() -> None:
    """页面标题行不得再用原始 ``state`` 当结论（那会和追踪终态打架）。"""
    assert 'factRow("生命周期", stateCell)' in VIEW
    assert 'factRow("判断状态", escapeHtml(judgmentStateLabel(record.state)' not in VIEW


def test_view_keeps_frozen_state_in_technical_detail() -> None:
    """合成不能把 append-only 事实吞掉：冻结状态仍要在技术明细里可追溯。"""
    assert "发布时状态（冻结）" in VIEW
    assert "judgmentStateLabel(lifecycle.frozen_state)" in VIEW


# ---------------------------------------------------------------- 未收盘 K 线


@pytest.mark.asyncio
@pytest.mark.parametrize("forming", [True, False], ids=["unclosed-bar", "no-bars"])
async def test_evolution_only_uses_closed_bars(monkeypatch, forming):
    """A forming daily low below the stop cannot invalidate the judgment."""
    opened = datetime.now(UTC) - timedelta(hours=1)
    row = judgment(
        direction="long",
        as_of=opened.isoformat(),
        trigger_json='{"entry_zone_low":"100","entry_zone_high":"101"}',
        invalidation_json='{"protective_stop":"99"}',
    )

    async def candles(*args):
        if not forming:
            return []
        return [
            dict(
                ts_open=opened, source="gate", created_at=opened, high="102", low="98", close="100"
            )
        ]

    monkeypatch.setattr(endpoint, "_load_candles", candles)
    result = await endpoint._judgment_evolution(
        None, instrument_id="btc-usdt-perp", horizon="daily", judgments=[row]
    )
    assert result == {
        "status": "unknown_no_bars",
        "bars_checked": 0,
        "states": [],
        "derived_only": True,
    }
