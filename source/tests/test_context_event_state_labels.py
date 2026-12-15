"""环境页事件状态标签（2026-11-20 实测缺陷的回归守卫）。

## 缺陷现象

``/context`` 的事件日历在 2026-11-20 显示：

    美国 PPI（2026-10）  2026-11-13 13:30 UTC  待发布  bls
    美国 CPI（2026-10）  2026-11-10 13:30 UTC  待发布  bls

事件时刻已经过去一周，却写"待发布"。读者会把这句话理解成"来源还没公布"，
而真实情况是**本机没有收到发布值**（``macro_event_calendar`` 的
``released_at`` / ``available_at`` 全表 0/108 为空，108 条全部 ``status=scheduled``）。

## 为什么这是缺陷而不是文案小事

ACCEPTANCE §1 要求把"必需数据缺失"如实呈现。把本地采集缺口写成来源侧尚未
公布，等于用系统自己的说法掩盖了缺数——用户据此可以得出"数据还会自己到"的
错误期待。三种状态必须分开：

- ``upcoming``            还没到预定时刻 → 「即将公布」
- ``realized`` + 无值     时刻已过、本机没值 → 「尚未收到发布值」
- ``realized`` + 有值     已公布
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = (ROOT / "app/static/pages/market_context/evidence.js").read_text(encoding="utf-8")
CONTEXT_SERVICE = (ROOT / "app/services/trading_workspace/market_context.py").read_text(
    encoding="utf-8"
)


def test_timeline_label_is_a_single_exported_function():
    """标签口径必须集中一处，避免渲染分支里再散落三元表达式。"""
    assert "export function timelineStateLabel(" in EVIDENCE
    body = EVIDENCE.split("export function timelineStateLabel(", 1)[1].split("\n}", 1)[0]
    assert 'return "即将公布";' in body
    assert 'return "尚未收到发布值";' in body
    assert 'return "已公布";' in body


def test_realized_event_without_value_does_not_claim_source_pending():
    """时刻已过但缺值时，不能写"待发布"（那是来源侧语义）。"""
    body = EVIDENCE.split("export function timelineStateLabel(", 1)[1].split("\n}", 1)[0]
    # pending_release 分支必须在 realized 的"已公布"之前被判定
    assert body.index("pending_release") < body.index('return "已公布";')
    assert 'if (event?.pending_release) return "尚未收到发布值";' in body


def test_rendered_row_carries_timing_evidence():
    """行内保留 timing / pending_release 证据，便于门禁断言而不靠猜文案。"""
    assert "data-event-timing=" in EVIDENCE
    assert "data-pending-release=" in EVIDENCE


def test_upcoming_is_decided_before_pending_release():
    """未到时刻的事件即使没值也应是「即将公布」，不是缺数。"""
    body = EVIDENCE.split("export function timelineStateLabel(", 1)[1].split("\n}", 1)[0]
    assert body.index('timing === "upcoming"') < body.index("pending_release")


def test_backend_semantics_unchanged():
    """后端仍按"时刻已过且无发布值"标记 pending_release；这是数据事实，不改写。"""
    assert 'timing = "upcoming" if version.event_time > as_of else "realized"' in CONTEXT_SERVICE
    assert 'pending_release = timing == "realized" and value_state != "actual_values"' in (
        CONTEXT_SERVICE
    )


def test_read_failure_is_not_reported_as_true_empty():
    """读失败 ≠ 确实没有（2026-11-21 自验发现）。

    三路全失败时页面曾写「当前窗口没有已收录的事件排期」——读者会把它当成真实的
    零结果。ACCEPTANCE §2 明确要求「无事件必须是实际查询后的真实零结果」。
    """
    assert "export function timelineHtml(timeline, { failed = false } = {})" in EVIDENCE
    assert "事件日历读取失败，未能确认当前排期" in EVIDENCE
    assert "已读取，当前窗口没有已收录的事件排期。" in EVIDENCE
    rendered = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import {newsHtml} from './app/static/pages/market_context/evidence.js';"
            "console.log(newsHtml([], {failed:true}));",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout
    assert "市场动态读取失败，未能确认当前是否有新闻" in rendered
    assert "窗口内暂无新闻" not in rendered


def test_context_page_passes_failure_flags():
    """失败标记必须由真实请求结果驱动，不能由空数组推断。"""
    index = (ROOT / "app/static/pages/market_context/index.js").read_text(encoding="utf-8")
    assert 'state.errors.has("context")' in index
    assert 'state.errors.has("news")' in index


# ---------------------------------------------------------------------------
# 已公布值但发布时间未知：参考值通道（2026-11-21 Codex 复核）
#
# 归档里 ISM Services（2026-10）有 52.3、status=released，但 released_at /
# available_at 为空。旧实现只产生 role="schedule"（无值），于是页面只能显示
# "尚未收到发布值"——把一个已知数值一起藏掉了。
#
# 修复：值不进 values（PIT 回放安全），另开 reference 通道供现期展示。
# ---------------------------------------------------------------------------


def test_reference_value_is_a_separate_channel_from_values():
    """参考值不得写进 values，否则会污染历史回放。"""
    adapter = (ROOT / "app/services/trading_workspace/context_adapter.py").read_text(
        encoding="utf-8"
    )
    assert '"reference_value": str(actual_value)' in adapter
    assert '"reference_clock": PUBLICATION_CLOCK_UNVERIFIABLE' in adapter
    # 值仍只在 declared 发布时钟可用时才进 values
    guard = "if declared is not None and available_at is not None and available_at <= received_at:"
    assert guard in adapter


def test_timeline_entry_exposes_reference_fields():
    service = (ROOT / "app/services/trading_workspace/market_context.py").read_text(
        encoding="utf-8"
    )
    assert '"reference_value": version.evidence[0].context.get("reference_value")' in service
    assert '"reference_clock": version.evidence[0].context.get("reference_clock")' in service


def test_page_renders_reference_with_pending_clock_label():
    """页面要给出数值 + "发布时间待核"，不能只说"尚未收到发布值"。"""
    assert "function referenceValueCell(" in EVIDENCE
    assert "data-reference-value=" in EVIDENCE
    assert "发布时间待核" in EVIDENCE


def test_news_keeps_source_publication_update_and_local_receipt_distinct():
    script = r"""
    import {newsHtml} from './app/static/pages/market_context/evidence.js';
    const base = {title:'sample', ts_event:'2026-11-20T12:00Z', ts_ingest:'2026-11-20T12:09Z'};
    for (const payload_json of [
      {source_event_time_kind:'updated',source_published_at:'2026-11-19T12:00Z'},
      {source_event_time_kind:'updated'}, {},
    ]) console.log(newsHtml([{...base,payload_json}]).match(/<footer>(.*?)<\/footer>/)[1]);
    """
    output = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.splitlines()
    assert "来源发布 2026-11-19 12:00 UTC · 来源更新 2026-11-20 12:00 UTC" in output[0]
    assert "首次发布时间待核 · 来源更新" in output[1]
    assert "首次发布时间待核 · 记录时间" in output[2]
    assert all("系统接收 2026-11-20 12:09 UTC" in row for row in output)
