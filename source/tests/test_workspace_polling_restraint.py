"""工作区轮询与重渲染守卫（2026-11-20 实测缺陷的回归）。

## 缺陷 A：附属证据把整页钉在重试节拍上

``loadWorkspacePayload`` 把 ``reference_pending``（技术指标 / 结构 bundle 的
预热任务未完成）也算作 ``refresh_pending``。在 ``WORKER_PROFILE=none`` 的实例上
这些任务永远 ``queued``，于是 ``automaticRead`` 每 3s→12s 重试一次整页读：

- 实测 80 秒内 9 次 ``/opportunities`` 请求，间隔稳定 ~12.2s；
- 每轮重试都 ``render()``，而 ``render()`` 会销毁并重建主图句柄
  （``chartHandle.destroy()`` → ``mountPriceChart(root)``）；
- 结果：实测每 ~12s 主图节点被替换一次，**第一次点击缩放被吞掉**
  （220 根 → 点击 → 仍是 220，第二次点击才生效），十字光标也随时丢失。

修复：只有**主发布**（``refresh_job`` queued/running）才触发快进重试；附属证据
缺口由证据区自行标 stale，交给 5 分钟常规节拍追平。

## 缺陷 B：轮询计数按 ticket.token 记

``pollAttempts`` 以 ``ticket.token`` 为键，而每次 ``begin()`` 都会递增 token，
等于每轮归零，20 次上限永远达不到。改为按任务身份（``refresh|<job_id>``）记。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = (ROOT / "app/static/pages/trading_workspace/index.js").read_text(encoding="utf-8")
VIEW = (ROOT / "app/static/pages/trading_workspace/view.js").read_text(encoding="utf-8")


def test_reference_pending_alone_does_not_retrigger_page_reads():
    """附属证据 pending 不得进入 refresh_pending 的判据。"""
    marker = "const refreshJob = loaded.payload.refresh_job;"
    assert marker in WORKSPACE
    tail = WORKSPACE.split(marker, 1)[1]
    # 取到该 if 块结束（下一个 return true;）
    guard = tail.split("return true;", 1)[0]
    assert "loaded.payload.reference_pending" not in guard, (
        "reference_pending 不应单独触发整页快进重试：附属证据缺口只在证据区标 stale"
    )
    assert '["queued", "running"].includes(refreshJob.status)' in guard


def test_refresh_poll_counter_is_keyed_by_job_not_ticket():
    """计数必须按任务身份记，否则每次 begin() 都会把上限归零。"""
    assert "const attemptKey = `refresh|${loaded.payload.job_id}`;" in WORKSPACE
    assert "attempts > WORKSPACE_REFRESH_POLL_MAX" in WORKSPACE
    # 旧实现用 ticket.token 当键
    assert "pollAttempts.get(ticket.token)" not in WORKSPACE
    assert "pollAttempts.delete(ticket.token)" not in WORKSPACE


def test_reference_attempt_counter_excludes_selection_prefix():
    """referenceTaskAttempts 的键不能含 selection 前缀，否则同一任务永不收敛。"""
    assert "const attemptKey = `${kind}|${ref.taskKey}`;" in WORKSPACE
    assert "`${referenceKey}|${kind}|${ref.taskKey}`" not in WORKSPACE


def test_background_poll_reads_do_not_flip_visible_phase():
    """后台节拍重读必须走静默路径，不得插入"正在刷新"横幅。"""
    assert "quiet: Boolean(quiet) && gate.state.hasPayload" in WORKSPACE
    assert "({ signal }) => load({ signal, quiet: true })" in WORKSPACE
    # 静默只压 refreshing，不压失败：失败仍是 stale
    assert "if (quiet && refreshing) return WORKSPACE_PHASES.READY;" in VIEW
    assert "if (refreshFailed) return WORKSPACE_PHASES.STALE;" in VIEW


def test_window_delta_covers_all_four_relations():
    """图窗归属与时间比较（2026-11-21 Codex 复核 T02）。

    三种关系都必须能说清，且不能一律写"滞后"：主图领先时要反过来写，否则
    把领先说成滞后就是错误事实。同日差 4 小时（4h 周期）不能四舍五入成"同日"
    就说没有差异，也不能说成"滞后 0 天"。
    """
    assert "export function windowDelta(" in VIEW
    assert "structureWindowEnd(" in VIEW
    # 四种情形：相同→null、同日数小时、主图领先、跨日滞后
    assert 'relation: later ? "structure_ahead" : "structure_behind"' in VIEW
    assert "if (structureMs === workspaceMs) return null;" in VIEW
    # 时间差按实际毫秒算，不假设"一根=一天"
    assert "function durationLabel(" in VIEW
    assert "hours % 24 === 0" in VIEW
    # 证据可断言：关系写进 dataset，不靠解析中文
    assert "data-ws-window-relation=" in VIEW


def test_unconfirmed_structure_explains_which_kind_of_gap():
    """``unconfirmed`` 必须说清是哪一种未确认（2026-11-21 自验发现）。

    周线的结构链路当前不支持该研究周期（``structure_reason =
    series_timeframe_not_supported``）。旧文案统一写"交易条件尚未确认"，读者会一直
    等一个不会到来的状态；它其实是"这个级别没有结构判定能力"，行情照样可读。
    """
    assert "series_timeframe_not_supported" in VIEW
    assert "该交易级别暂不提供结构确认" in VIEW
    # 不得把内部 reason code 直接铺到页面上
    assert "series_timeframe_not_supported</" not in VIEW

    # 2026-11-21（Codex 复核 T02）：永久限制与临时缺数可以同时成立，必须并列。
    # 旧写法按 sourceUnavailable 短路，周线在附属源缺失时只显示"分析尚未就绪"，
    # 把"这个周期永远不会给结构确认"掩盖成"再等等就好"。
    assert "const permanent = payload?.structure_source" in VIEW
    assert "const temporary = sourceUnavailable" in VIEW
    assert '[permanent, temporary].filter(Boolean).join(" ")' in VIEW
    assert "data-ws-condition-state=" in VIEW
    # 三种终态仍必须各自成句
    assert "分析尚未就绪，交易条件待确认。" in VIEW
    assert "当前级别暂无已发布机会。" in VIEW


def test_workspace_selection_survives_sidebar_roundtrip():
    """从侧栏离开再回来，必须回到刚才的级别（ACCEPTANCE「返回后继续刚才的判断」）。

    侧栏链接是 ``href="/crypto"``，不带查询参数。旧实现直接按 URL 解析，于是回落到
    默认**周线**——用户刚才看的日线判断丢了（2026-11-21 用户路径实测）。
    """
    # 选择记忆用模块级变体，不用 sessionStorage：模块在 SPA 切换后存活，
    # 且 tests/test_trading_workspace_plan_ui_static.py 明确禁止 sessionStorage 缓存。
    assert "let lastSelection = null" in WORKSPACE
    assert "rememberSelection(" in WORKSPACE
    assert "rememberedSelection(" in WORKSPACE
    # 只检查**代码**行：注释里说明「为什么不用 sessionStorage」是正当的。
    code_lines = [line for line in WORKSPACE.splitlines() if not line.lstrip().startswith("//")]
    assert "sessionStorage" not in " ".join(code_lines)
    # 不能用 parseWorkspaceUrlState 的返回值判断"是否显式"——它总会填默认 horizon
    assert 'new URLSearchParams(window.location.search || "")' in WORKSPACE
    assert "parseWorkspaceUrlState" in WORKSPACE
