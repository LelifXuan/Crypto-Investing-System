"""J1 信号记录与复盘前端守卫（P058「零手填复盘界面」，C67）。

锁定的是**合同行为**，不是实现细节：

1. 四件事都必须能看见：原始判断（冻结条件）、修订链、后台追踪事实（权威）、
   只读重算（必须明确标注"派生、非落库"）。
2. `path_ambiguous` 是独立视觉态：既不落到「到达目标」，也不落到「触及止损」，
   必须给出该根 K 线区间与 detail_json 里的止损/目标两个价位，并说明"同一根内
   同时触及止损与目标，先后顺序不可知"。
3. `sizing_json.complete=false` / `cost_assumptions_json.complete=false` ⇒ 显示
   「未冻结数量/成本口径」，不产出任何净收益/收益率。
4. `tracked.availability === "unavailable"` ⇒ 显示「跟踪状态未知」+ error，
   绝不渲染成"没有结果事实"。
5. **零手填**：区块内没有任何输入控件（系统已知的方向/价位/时间/原因/结果
   一律由系统记录）。
6. 空态必须解释为什么（未发布 / 暂停原因），不是裸「暂无数据」。
7. 设计语言与生命周期沿用既有口径：无 emoji/文本箭头、无原生 `<select`、
   `workspace.css` 只用语义令牌且字号 >= 11px、`view.js` 不做数值化改写、
   请求可中断、监听器成对。

静态断言 + Node 行为校验（可用时）。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL_DIR = ROOT / "app" / "static" / "pages" / "trading_workspace"
INDEX_JS = SHELL_DIR / "index.js"
VIEW_JS = SHELL_DIR / "view.js"
JUDGMENTS_JS = SHELL_DIR / "judgments.js"
WORKSPACE_CSS = SHELL_DIR / "workspace.css"

FILES = (INDEX_JS, VIEW_JS, JUDGMENTS_JS, WORKSPACE_CSS)

#: 后端 ``JUDGMENT_TRACK_KINDS`` 的冻结词表；新增 kind 必须同时更新前端映射。
TRACK_KINDS = (
    "triggered",
    "expired_no_trigger",
    "invalidated",
    "target_hit",
    "stop_hit",
    "path_ambiguous",
    "observation_exhausted",
)

#: 后端 ``JUDGMENT_STATUS_*``（pending / idle / running / terminal / paused）。
TRACKING_STATUSES = ("pending", "idle", "running", "terminal", "paused")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_js_comments(source: str) -> str:
    """去掉 // 与 /* */ 注释：注释里的说明文字不应命中代码断言。"""
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", no_block)


@pytest.fixture(scope="module")
def view_src() -> str:
    return _read(VIEW_JS)


@pytest.fixture(scope="module")
def index_src() -> str:
    return _read(INDEX_JS)


@pytest.fixture(scope="module")
def judgments_src() -> str:
    return _read(JUDGMENTS_JS)


@pytest.fixture(scope="module")
def css_src() -> str:
    return _read(WORKSPACE_CSS)


# ---------------------------------------------------------------------------
# 0. 交付物
# ---------------------------------------------------------------------------


def test_judgment_files_exist_and_nonempty():
    for path in FILES:
        assert path.exists(), f"缺少交付文件: {path}"
        assert path.stat().st_size > 0, f"交付文件为空: {path}"


# ---------------------------------------------------------------------------
# 1. 四件事都必须能渲染
# ---------------------------------------------------------------------------


def test_section_renders_original_chain_tracked_and_evolution(view_src: str):
    # 从可读入口一直扫到文件末尾：四个子块由 renderJudgmentReady 装配，
    # 只切 renderJudgmentSection 会漏掉它们（分块只是为了可读性）。
    block = view_src[view_src.index("function judgmentLoadButton(") :]
    keys = (
        "renderJudgmentFacts",  # 原始判断（冻结条件）
        "renderChainBlock",  # 修订链
        "renderTrackedBlock",  # 后台追踪事实（权威）
        "renderEvolutionBlock",  # 只读重算
    )
    for name in keys:
        assert name in block, f"信号记录区块缺少 {name}"
    for marker in (
        "data-ws-judgment-section",
        "data-ws-judgment-facts",
        "data-ws-judgment-chain",
        "data-ws-judgment-tracked",
        "data-ws-judgment-evolution",
    ):
        assert marker in view_src, f"缺少渲染标记 {marker}"
    for title in (
        "原始判断（发布时冻结，不可改写）",
        "修订链",
        "后台追踪事实（权威）",
        "只读重算（非落库事实）",
    ):
        assert title in view_src, f"缺少分区标题：{title}"


def test_evolution_is_explicitly_derived_only(view_src: str, judgments_src: str):
    assert "derived_only" in view_src, "只读重算必须标出 derived_only"
    assert "data-ws-judgment-derived" in view_src
    block = view_src[view_src.index("function renderEvolutionBlock(") :]
    block = block[: block.index("function renderJudgmentRecord(")]
    assert "非落库事实" in block
    assert "不推进追踪状态" in block
    assert "不能替代上方的后台追踪事实" in block
    # 后端漏标记 derived_only 时，前端更要明说不能当事实（保守不放松）。
    assert "未标记 derived_only" in block
    # 模型层从响应里读 derived_only，而不是自己假设为真。
    assert "row.derived_only === true" in judgments_src


def test_chain_rows_carry_revision_kind_and_prior_link(judgments_src: str):
    block = judgments_src[judgments_src.index("export function buildChainRows(") :]
    block = block[: block.index("// 后台追踪事实")]
    assert "revision_kind" in block
    assert "prior_judgment_id" in block
    for kind in ("initial", "substantive", "republished"):
        assert kind in judgments_src, f"修订性质词表缺少 {kind}"
    assert "条件发生了变化" in judgments_src, "实质修订必须说明旧条件不能套用"


# ---------------------------------------------------------------------------
# 2. path_ambiguous 独立成态，且绝不渲染成胜
# ---------------------------------------------------------------------------


def test_path_ambiguous_has_its_own_state(view_src: str, judgments_src: str):
    assert "path_ambiguous" in judgments_src, "追踪词表必须登记 path_ambiguous"
    block = view_src[view_src.index("function renderAmbiguousEvent(") :]
    block = block[: block.index("function renderTrackedEvent(")]
    assert 'data-ws-judgment-event="path_ambiguous"' in block
    assert 'data-ws-judgment-ambiguous="true"' in block
    assert "同一根内同时触及止损与目标，先后顺序不可知" in block
    assert "不计入胜负" in block
    # 该根区间 + 两个价位（来自 detail_json）
    assert "data-ws-judgment-bar-window" in block
    assert "止损价" in block and "目标价" in block
    assert "消歧需要更低周期数据" in block


def test_path_ambiguous_is_routed_before_generic_event(view_src: str):
    """歧义必须先被分流：泛型事件分支不得先吃掉它。"""
    block = view_src[view_src.index("function renderTrackedEvent(") :]
    block = block[: block.index("function renderTrackedBlock(")]
    assert block.index("if (event.ambiguous) return renderAmbiguousEvent(event);") < block.index(
        "后台追踪事实"
    ), "歧义判定必须在泛型渲染之前"


def test_ambiguous_is_not_counted_as_win_or_loss(judgments_src: str):
    """歧义既不进到达目标、也不进触及止损的计数（不编造先后顺序）。"""
    block = judgments_src[judgments_src.index("export function summariseTrackedEvents(") :]
    block = block[: block.index("export function describeTrackingEntry(")]
    assert 'counts.get("path_ambiguous")' in block
    assert "ambigousCount" not in block  # 防拼写漂移把字段名写错后静默为 0
    assert "targetCount" in block and "stopCount" in block
    # 不做胜率：明显禁止的展示词不得出现在计数口径里。
    for forbidden in ("win_rate", "winRate", "胜率"):
        assert forbidden not in block, f"结果事实不得被折算成 {forbidden}"


def test_ambiguous_never_uses_direction_colors():
    """歧义是"结论未定"，不是"看涨/看跌"：不得借用方向色。"""
    css = _read(WORKSPACE_CSS)
    block = css[css.index(".tws-judgment-event--ambiguous {") :]
    block = block[: block.index("\n}")]
    assert "var(--warning)" in block
    assert "bullish" not in block and "bearish" not in block, "歧义态不得使用多空方向色"


# ---------------------------------------------------------------------------
# 3. 未知口径：显示「未冻结」，不编造净收益
# ---------------------------------------------------------------------------


def test_unknown_sizing_and_costs_show_frozen_absent(view_src: str, judgments_src: str):
    assert "未冻结数量/成本口径" in view_src
    assert "data-ws-judgment-frozen-absent" in view_src
    assert "data-ws-judgment-frozen" in view_src
    block = judgments_src[judgments_src.index("export function describeFrozenAssumptions(") :]
    block = block[: block.index("// 原始判断（冻结条件）")]
    # complete 不是 true 一律按未冻结（含坏 JSON / 老库 NULL）。
    assert "sizing.complete === true" in block
    assert "costs.complete === true" in block
    # 未冻结时不得产出任何金额行。
    assert "sizingRows: sizingComplete ?" in block
    assert "costRows: costsComplete ?" in block


def test_no_fabricated_return_in_judgment_section(view_src: str):
    block = view_src[view_src.index("export function renderJudgmentSection(") :]
    for forbidden in ("净收益", "收益率", "盈亏金额"):
        # 这些词只允许出现在"不输出"的否定句里。
        for match in re.finditer(re.escape(forbidden), block):
            context = block[max(0, match.start() - 40) : match.end() + 10]
            assert "不输出" in context or "编造" in context, (
                f"「{forbidden}」只能出现在否定说明里，实际上下文：{context!r}"
            )
    for forbidden in ("pnl", "PnL", "return_rate", "net_return"):
        assert forbidden not in block, f"信号记录区块不得渲染金额口径字段 {forbidden}"


def test_unknown_reason_codes_are_translated_not_echoed(judgments_src: str):
    for code in (
        "targets_unknown",
        "expiry_unknown",
        "sizing_unknown",
        "costs_unknown",
        "slippage_unknown",
    ):
        assert f"{code}:" in judgments_src, f"未知原因码 {code} 缺少业务文案"
    block = judgments_src[judgments_src.index("export function unknownReasonText(") :]
    block = block[: block.index("// 数量 / 成本口径")]
    assert "JUDGMENT_UNKNOWN_REASON_FALLBACK" in block
    assert "return raw" not in block, "不得把机器码原样返回给用户"


# ---------------------------------------------------------------------------
# 4. tracking unavailable 分支
# ---------------------------------------------------------------------------


def test_tracking_unavailable_branch_exists(view_src: str):
    block = view_src[view_src.index("function renderTrackedBlock(") :]
    block = block[: block.index("function renderChainBlock(")]
    assert 'tracked.availability === "unavailable"' in block
    unavailable = block[: block.index("const events = buildEventRows(")]
    assert 'data-ws-judgment-tracked="unavailable"' in unavailable
    assert "跟踪状态未知" in unavailable
    assert "tracked.error" in unavailable, "读失败必须把 error 显示出来"
    # 不得在同一分支里渲染"没有结果事实"。
    assert "暂时没有落库的结果事实" not in unavailable
    assert "既不能说「没有结果」" in unavailable


def test_missing_tracked_block_is_unknown_not_empty(view_src: str):
    block = view_src[view_src.index("function renderTrackedBlock(") :]
    block = block[: block.index("const events = buildEventRows(")]
    assert 'data-ws-judgment-tracked="absent"' in block
    assert "跟踪状态未知" in block


def test_empty_events_explains_backlog_not_conclusion(view_src: str):
    block = view_src[view_src.index("function renderTrackedBlock(") :]
    block = block[: block.index("function renderChainBlock(")]
    assert 'data-ws-judgment-events="none"' in block
    assert "data-ws-judgment-backlog" in block
    assert "这不是「没有触发」" not in block


def test_paused_status_shows_reason(view_src: str, judgments_src: str):
    """paused 是"缺可判定输入"，必须给原因，不是"没结论"。"""
    for status in TRACKING_STATUSES:
        assert f"{status}:" in judgments_src, f"追踪状态词表缺少 {status}"
    block = judgments_src[judgments_src.index("export function describePausedReason(") :]
    block = block[: block.index("// 未知原因码（后端")]
    assert "entry_zone_not_frozen" in block
    assert "direction_unknown" in block
    assert "暂停追踪" in block
    assert "这不是市场结论" in block
    body = judgments_src[judgments_src.index("export function describeTrackingEntry(") :]
    body = body[: body.index("// 只读演变")]
    assert 'status.code === "paused"' in body
    assert "describePausedReason(judgment)" in body


# ---------------------------------------------------------------------------
# 5. 零手填：区块内没有任何输入控件
# ---------------------------------------------------------------------------


def test_judgment_section_has_no_input_controls(view_src: str):
    """系统已知的值一律展示，不让用户填；未知值给原因而不是输入框。"""
    block = view_src[view_src.index("function judgmentLoadButton(") :]
    for forbidden in ("<input", "<textarea", "<select", "contenteditable"):
        assert forbidden not in block, f"信号记录区块不得出现输入控件：{forbidden}"
    # 唯一可交互元素是"读取/重试"按钮（只读动作）。
    actions = re.findall(r'data-ws-judgment-action="([^"]+)"', block)
    assert actions, "必须提供读取入口"
    assert set(actions) <= {"load"}, f"只读区块不应有其他动作：{sorted(set(actions))}"


def test_section_is_lazy_loaded(view_src: str, index_src: str):
    """进入页面不发 judgments 请求：只有点开才读（避免每次加载多打一次）。"""
    default_block = view_src[view_src.index("function renderJudgmentIdle(") :]
    default_block = default_block[: default_block.index("function renderJudgmentEmpty(")]
    assert 'data-ws-judgment-empty="idle"' in default_block
    assert "读取信号记录" in default_block
    handler = index_src[index_src.index("const onRootClick = (event) =>") :]
    handler = handler[: handler.index("const onPopState")]
    assert "runJudgmentLoad" in handler
    assert "data-ws-judgment-action" in handler
    # 点读取不得触发工作区整页重读。
    judgment_branch = handler[: handler.index("[data-ws-plan-action]")]
    assert "void load()" not in judgment_branch, "读取信号记录不得触发工作区重读"


# ---------------------------------------------------------------------------
# 6. 空态解释原因
# ---------------------------------------------------------------------------


def test_empty_state_explains_why(view_src: str):
    block = view_src[view_src.index("function renderJudgmentEmpty(") :]
    block = block[: block.index("function renderJudgmentError(")]
    assert "judgment_not_found" in block
    assert "no_opportunity" in block
    assert "发布成功时自动留存" in block
    assert "这不是「没有结果」" not in block
    assert "data-ws-judgment-empty" in block


# ---------------------------------------------------------------------------
# 7. 数值口径：view.js 不解析小数
# ---------------------------------------------------------------------------


def test_no_decimal_numeric_parsing_in_view(view_src: str):
    for forbidden in ("Number(", "parseFloat", "parseInt("):
        assert forbidden not in view_src, f"view.js 不得数值化改写合同小数：{forbidden}"


def test_judgment_model_keeps_decimals_as_strings(judgments_src: str):
    for forbidden in ("parseFloat", "Number(", "parseInt("):
        assert forbidden not in judgments_src, f"judgments.js 不得数值化改写合同小数：{forbidden}"
    # 观测到的价格一律以字符串原样带出（value: shown / text(...)），不四舍五入。
    assert "String(value)" in judgments_src
    assert "toFixed" not in judgments_src, "不得对合同价格做显示层四舍五入"


def test_judgment_model_has_no_dom_access(judgments_src: str):
    """纯模型：Node 可直接导入做行为校验，不触碰 DOM/网络/计时器。"""
    code = _strip_js_comments(judgments_src)
    for forbidden in ("document.", "window.", "fetch(", "setTimeout", "setInterval"):
        assert forbidden not in code, f"judgments.js 必须是纯函数模块：{forbidden}"


# ---------------------------------------------------------------------------
# 8. 设计语言守卫（沿用骨架/计划测试口径）
# ---------------------------------------------------------------------------

EMOJI_OR_TEXT_ARROW = re.compile("[\U0001f000-\U0001faff←-⇿↑-⇩➔-⟿]")


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_no_emoji_and_no_text_arrows(path: Path):
    match = EMOJI_OR_TEXT_ARROW.search(_read(path))
    assert match is None, f"{path.name} 含 emoji/文本箭头 {match.group(0)!r}（须用内嵌 SVG）"


@pytest.mark.parametrize(
    "path", (VIEW_JS, INDEX_JS, JUDGMENTS_JS), ids=["view", "index", "judgment"]
)
def test_no_native_select(path: Path):
    text = _read(path)
    cleaned = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert "<select " not in cleaned and "<select>" not in cleaned, (
        f"{path.name} 使用了原生 <select>; 下拉必须走 ui/dropdown.js"
    )


def test_css_tokens_only_and_font_floor(css_src: str):
    hex_color = re.search(r"#[0-9a-fA-F]{3,8}\b", css_src)
    assert hex_color is None, f"workspace.css 不得新增十六进制颜色：{hex_color.group(0)!r}"
    assert "transition: all" not in css_src
    sizes = re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", css_src)
    assert sizes
    too_small = [size for size in sizes if float(size) < 11]
    assert not too_small, f"字号低于可读性下限 11px：{too_small}"


def test_judgment_styles_are_wired(css_src: str):
    for selector in (
        ".tws-judgment",
        ".tws-judgment-record",
        ".tws-judgment-event",
        ".tws-judgment-event--ambiguous",
        ".tws-judgment-evolution",
        ".tws-judgment-unavailable",
        ".tws-judgment-missing",
        ".tws-judgment-chain",
    ):
        assert selector in css_src, f"缺少信号记录样式 {selector}"
    block = css_src[css_src.index(".tws-judgment {") :]
    block = block[: block.index("\n}")]
    assert "var(--" in block
    assert "#" not in block


# ---------------------------------------------------------------------------
# 9. 页面高度预算：长列表只给最近 N 条，其余折叠
# ---------------------------------------------------------------------------


def test_long_event_history_is_folded(view_src: str, judgments_src: str):
    assert "JUDGMENT_EVENT_PREVIEW_LIMIT" in judgments_src, "必须声明追踪事实的预览上限"
    block = view_src[view_src.index("function renderTrackedBlock(") :]
    block = block[: block.index("function renderChainBlock(")]
    assert "JUDGMENT_EVENT_PREVIEW_LIMIT" in block
    assert 'data-ws-judgment-fold="events"' in block
    assert "tws-evidence-list--folded" in block, "折叠体沿用既有 content-visibility 优化"


def test_older_judgments_are_folded(view_src: str):
    block = view_src[view_src.index("function renderJudgmentReady(") :]
    block = block[: block.index("function renderJudgmentSection(")]
    assert 'data-ws-judgment-fold="records"' in block
    assert "展开更早的" in block


# ---------------------------------------------------------------------------
# 10. 生命周期：请求可中断、监听器成对、无自建计时器
# ---------------------------------------------------------------------------


def test_judgment_request_is_abortable(index_src: str):
    assert "export const JUDGMENTS_API_ROOT" in index_src
    assert "export function buildJudgmentsApiUrl" in index_src
    assert "judgmentAbort" in index_src
    assert "new AbortController()" in index_src
    block = index_src[index_src.index("const runJudgmentLoad = async () => {") :]
    block = block[: block.index("const runPlanPreview")]
    assert "judgmentAbort.abort()" in block, "新读取必须先中断上一次在途读取"
    assert "signal.aborted" in block, "迟到响应必须被丢弃"
    teardown = index_src[index_src.index("const teardown = () =>") :]
    teardown = teardown[: teardown.index("const root = render()")]
    assert "judgmentAbort.abort()" in teardown, "离页必须中断在途判断读取"


def test_selection_change_cancels_judgment_read(index_src: str):
    """切标的后旧记录必须作废：上一标的的追踪事实不得留在页面上（G-U02）。"""
    block = index_src[index_src.index("const withPlanUi = (selection) =>") :]
    block = block[: block.index("const render = () =>")]
    assert "judgmentContextFor(selection)" in block
    assert "resetJudgmentUi(" in block
    assert "judgmentAbort.abort()" in block


def test_judgment_listeners_are_paired(index_src: str):
    for event in ("click", "input", "change"):
        assert f'root.addEventListener("{event}"' in index_src
        assert f'root.removeEventListener("{event}"' in index_src


def test_no_page_owned_timers_in_judgment_path(index_src: str, view_src: str, judgments_src: str):
    sources = (("index.js", index_src), ("view.js", view_src), ("judgments.js", judgments_src))
    for name, source in sources:
        code = _strip_js_comments(source)
        for timer in ("setTimeout", "setInterval", "requestIdleCallback"):
            assert timer not in code, f"{name} 不得自建 {timer}（轮询交给 ui/automaticRead.js）"


def test_404_is_an_honest_empty_state(index_src: str):
    block = index_src[index_src.index("const describeJudgmentError = (result) => {") :]
    block = block[: block.index("const judgmentRequest = async (target, signal) => {")]
    assert 'String(status) === "404"' in block
    assert "judgment_not_found" in block
    assert "empty: true" in block, "404 是空态而不是错误：不得渲染成读取失败"


def test_judgment_request_does_not_double_the_opportunities_prefix(index_src: str):
    """路径拼接必须只用端点根一次；重复前缀会恒 404。"""
    assert (
        'export const JUDGMENTS_API_ROOT = "/api/v1/trading-workspace/opportunities"' in index_src
    )
    assert "/opportunities/${encodeURIComponent" not in index_src, (
        "构造地址不得再拼一次 /opportunities 前缀"
    )
    block = index_src[index_src.index("export function buildJudgmentsApiUrl(") :]
    block = block[: block.index("export function buildWorkspaceApiUrl(")]
    assert "encodeURIComponent(String(opportunityId))" in block, "机会 id 带冒号，必须编码"
    assert 'params.set("instrument_id"' in block
    assert 'params.set("horizon"' in block


# ---------------------------------------------------------------------------
# 11. Node 行为校验
# ---------------------------------------------------------------------------

HARNESS = r"""
import { pathToFileURL } from "node:url";

const viewUrl = process.argv[2];
const judgmentsUrl = process.argv[3];
const view = await import(pathToFileURL(viewUrl).href);
const jm = await import(pathToFileURL(judgmentsUrl).href);

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL: " + msg);
    process.exit(1);
  }
}

// ---- 1. 冻结口径：complete 不是 true 一律未冻结 ----------------------------
const judgment = {
  judgment_id: "snap-1#opp-1",
  snapshot_id: "snap-1",
  opportunity_id: "opp-1",
  episode_id: "ep-1",
  direction: "long",
  setup: "breakout_retest",
  state: "armed",
  trigger_json: '{"entry_zone_low":"100","entry_zone_high":"101"}',
  invalidation_json: '{"protective_stop":"99"}',
  targets_json: '["110"]',
  expiry_bars: 12,
  expiry_rule: "tw-timeline-v1:observe_bars",
  rules_version: "setups-v3",
  cost_assumptions_json:
    '{"complete":false,"source":"unknown","blocked_reasons":["costs_unknown","slippage_unknown"]}',
  data_freshness_json: '{"unknown_reasons":["sizing_unknown","costs_unknown"]}',
  supporting_json: '{"conditions_met":["structure"],"blocked_reasons":[]}',
  opposing_json: '{"conditions_not_met":["volume"],"path_uncertain":false}',
  sizing_json: '{"complete":false,"blocked_reasons":["sizing_unknown"]}',
  revision_kind: "initial",
  content_sha256: "sha-abc",
  as_of: "2026-11-17T00:00:00+00:00",
  published_at: "2026-11-17T00:00:01+00:00",
};

const assumptions = jm.describeFrozenAssumptions(judgment);
assert(assumptions.frozen === false, "incomplete sizing/costs are never frozen");
assert(assumptions.sizingRows.length === 0, "no sizing rows when incomplete");
assert(assumptions.costRows.length === 0, "no cost rows when incomplete");
assert(
  assumptions.sizingBlockers.some((item) => item.code === "sizing_unknown"),
  "sizing blocker carried",
);
assert(
  assumptions.costBlockers.every((item) => !item.text.includes("_unknown")),
  "blockers translated, no raw code",
);
// 老库：两列都不存在 -> 仍是未冻结，不是零成本。
const legacy = jm.describeFrozenAssumptions({
  judgment_id: "j",
  trigger_json: "{}",
  invalidation_json: "{}",
});
assert(legacy.frozen === false, "legacy row is not frozen");
assert(legacy.missingColumns === true, "legacy row reports missing columns");
// 完整口径时必须展示原样字符串（不四舍五入、不转数字）。
const complete = jm.describeFrozenAssumptions({
  sizing_json: '{"quantity":"0.12345678","leverage":"3","complete":true}',
  cost_assumptions_json: '{"fee_rate_per_side":"0.0005","complete":true}',
});
assert(complete.frozen === true, "complete row is frozen");
const quantity = complete.sizingRows.find((row) => row.key === "quantity");
assert(quantity.value === "0.12345678", "quantity kept verbatim, got " + quantity.value);
const fee = complete.costRows.find((row) => row.key === "fee_rate_per_side");
assert(fee.value === "0.0005", "fee kept verbatim, got " + fee.value);

// ---- 2. path_ambiguous 独立成态 --------------------------------------------
const ambiguousEvent = {
  event_id: "twjdev_snap-1#opp-1#1763942400000",
  judgment_id: "snap-1#opp-1",
  kind: "path_ambiguous",
  bar_open_at: "2026-11-24T00:00:00+00:00",
  bar_close_at: "2026-11-25T00:00:00+00:00",
  bar_high_text: "112.5",
  bar_low_text: "98.25",
  bar_close_text: "105",
  price_source: "okx",
  detail_json:
    '{"reason":"stop_and_target_in_same_bar","stop":"99","target":"110","direction":"long"}',
  rule_version: "tw-judgment-tracking-v1",
  observed_at: "2026-11-25T00:00:05+00:00",
};
const row = jm.buildEventRow(ambiguousEvent);
assert(row.ambiguous === true, "path_ambiguous marked ambiguous");
assert(row.outcome === "ambiguous", "outcome bucket is ambiguous, got " + row.outcome);
assert(row.stop === "99" && row.target === "110", "both prices carried");
assert(row.barWindow.includes("2026-11-24") && row.barWindow.includes("2026-11-25"), "bar window");
const summary = jm.summariseTrackedEvents([ambiguousEvent]);
assert(summary.targetCount === 0, "ambiguity never counted as target hit");
assert(summary.stopCount === 0, "ambiguity never counted as stop hit");
assert(summary.ambiguousCount === 1, "ambiguity counted separately");
assert(summary.rows.some((item) => item.kind === "path_ambiguous"), "ambiguity row present");
// 目标 hit 才进 target bucket。
const targetRow = jm.buildEventRow({
  kind: "target_hit",
  detail_json: '{"target":"110","stop":"99"}',
  bar_open_at: "2026-11-24T00:00:00+00:00",
  bar_close_at: "2026-11-25T00:00:00+00:00",
});
assert(targetRow.ambiguous === false, "target_hit is not ambiguous");
assert(jm.summariseTrackedEvents([{ kind: "target_hit" }]).targetCount === 1, "target counted");

// ---- 3. 追踪状态：paused 给原因，缺行不等于没有结论 -----------------------
const paused = jm.describeTrackingEntry(
  { status: "paused", phase: "watching" },
  { trigger_json: '{"protective_stop":"99"}', direction: "long" },
);
assert(paused.status === "paused", "paused status kept");
assert(
  paused.pausedReason && paused.pausedReason.code === "entry_zone_not_frozen",
  "no-zone reason",
);
assert(paused.note.includes("暂停追踪"), "paused note explains");
const noRow = jm.describeTrackingEntry(null, judgment);
assert(noRow.hasRow === false, "missing tracking row is explicit");
assert(noRow.statusLabel.length > 0, "missing row still has a label");

// ---- 4. 演变：derived_only 未标记时更保守 ----------------------------------
const derived = jm.summariseEvolution({
  status: "evolving",
  bars_checked: 3,
  kinds: ["triggered", "path_ambiguous"],
  path_ambiguous: true,
  derived_only: true,
  latest: { ts: "2026-11-24T00:00:00+00:00", kind: "path_ambiguous" },
});
assert(derived.derivedOnly === true, "derived_only read from payload");
assert(derived.pathAmbiguous === true, "ambiguity flag carried");
assert(derived.rows.length >= 2, "evolution rows present");
const unmarked = jm.summariseEvolution({ status: "evolving", bars_checked: 1, kinds: [] });
assert(unmarked.derivedOnly === false, "missing derived_only is not assumed true");
assert(jm.summariseEvolution(null).available === false, "no evolution -> explicit unavailable");

// ---- 5. 渲染：四件事同屏，歧义态独立且不出现输入控件 ----------------------
const payload = {
  opportunity_id: "opp-1",
  instrument_id: "btc-usdt-perp",
  horizon: "daily",
  judgments: [judgment],
  chain: [
    {
      judgment_id: "snap-1#opp-1",
      snapshot_id: "snap-1",
      version: 1,
      revision_kind: "initial",
      prior_judgment_id: null,
      content_sha256: "sha-abc",
      state: "armed",
      direction: "long",
      setup: "breakout_retest",
      published_at: "2026-11-17T00:00:01+00:00",
      as_of: "2026-11-17T00:00:00+00:00",
    },
  ],
  tracked: {
    availability: "ready",
    error: null,
    tracking: { "snap-1#opp-1": { status: "terminal", terminal_kind: "path_ambiguous" } },
    events: [ambiguousEvent],
    backlog: { unchecked_judgments: 0 },
  },
  evolution: {
    status: "evolving",
    bars_checked: 3,
    kinds: ["path_ambiguous"],
    path_ambiguous: true,
    derived_only: true,
    latest: { ts: "2026-11-24T00:00:00+00:00", kind: "path_ambiguous" },
  },
  schema_upgrade_pending: false,
};
const selection = {
  market: "crypto",
  horizon: "daily",
  instrument: { instrument_id: "btc-usdt-perp" },
  series: [],
  observations: [],
  opportunityRows: [],
  activeRow: null,
  plan: null,
  notices: [],
  gaps: [],
  gapNotices: [],
  judgmentUi: { stage: "ready", payload, error: null, notice: "" },
};
const html = view.renderWorkspaceShell({}, selection, { phase: "ready" });
for (const marker of [
  "data-ws-judgment-section",
  "data-ws-judgment-facts",
  "data-ws-judgment-chain",
  'data-ws-judgment-tracked="ready"',
  "data-ws-judgment-derived",
]) {
  assert(html.includes(marker), "missing marker " + marker);
}
assert(html.includes("原始判断（发布时冻结，不可改写）"), "frozen conditions heading");
assert(html.includes("只读重算（非落库事实）"), "evolution heading states derived");
assert(html.includes("derived_only"), "derived_only label shown");
assert(html.includes("同一根内同时触及止损与目标，先后顺序不可知"), "ambiguity copy");
assert(html.includes('data-ws-judgment-ambiguous="true"'), "ambiguity own state");
assert(html.includes("未冻结数量/成本口径"), "frozen-absent wording");
assert(html.includes("data-ws-judgment-frozen-absent"), "frozen-absent marker");
// 零手填：分区内不得出现输入控件。
const sectionStart = html.indexOf("data-ws-judgment-section");
const sectionHtml = sectionStart < 0 ? "" : html.slice(sectionStart);
for (const forbidden of ["<input", "<textarea", "<select", "contenteditable"]) {
  assert(!sectionHtml.includes(forbidden), "judgment section must not contain " + forbidden);
}
// 歧义不得被标成到达目标（只允许出现在"不记到达目标"这类否定句里）。
for (const match of sectionHtml.matchAll(/到达目标/g)) {
  const context = sectionHtml.slice(Math.max(0, match.index - 40), match.index + 10);
  assert(
    context.includes("不记") || context.includes("不能读作") || context.includes("不计入"),
    "ambiguity rendered as target reached: " + context,
  );
}
assert(!html.includes("0.00"), "no fabricated zero in judgment section");

// ---- 6. tracking unavailable：未知而不是空事实 ----------------------------
const unavailableSelection = {
  ...selection,
  judgmentUi: {
    stage: "ready",
    payload: {
      ...payload,
      tracked: {
        availability: "unavailable",
        error: "OperationalError: no such table: tw_judgment_event",
        tracking: {},
        events: [],
        backlog: { unchecked_judgments: 1 },
      },
    },
    error: null,
  },
};
const unavailableHtml = view.renderWorkspaceShell({}, unavailableSelection, { phase: "ready" });
assert(
  unavailableHtml.includes('data-ws-judgment-tracked="unavailable"'),
  "unavailable branch rendered",
);
assert(unavailableHtml.includes("跟踪状态未知"), "unavailable copy");
assert(unavailableHtml.includes("no such table"), "error message surfaced");
assert(!unavailableHtml.includes('data-ws-judgment-events="none"'), "unknown is not empty");

// ---- 7. 空态与错误态：各自解释原因 ---------------------------------------
const idleHtml = view.renderWorkspaceShell(
  {},
  { ...selection, judgmentUi: { stage: "idle", payload: null, error: null, notice: "" } },
  { phase: "ready" },
);
assert(idleHtml.includes('data-ws-judgment-action="load"'), "idle offers a read action");
assert(!idleHtml.includes("不需要手填任何字段") && idleHtml.includes("读取信号记录"),
  "idle keeps action without explanation");

const emptyHtml = view.renderWorkspaceShell(
  {},
  {
    ...selection,
    judgmentUi: {
      stage: "empty",
      payload: null,
      error: { code: "judgment_not_found", text: "该机会还没有留存判断。" },
    },
  },
  { phase: "ready" },
);
assert(emptyHtml.includes('data-ws-judgment-empty="judgment_not_found"'), "empty marker");
assert(emptyHtml.includes("发布成功时自动留存"), "empty explains the mechanism");

// ---- 8. 旧库：schema_upgrade_pending 时字段是"尚未冻结" -------------------
const pendingHtml = view.renderWorkspaceShell(
  {},
  {
    ...selection,
    judgmentUi: {
      stage: "ready",
      payload: {
        ...payload,
        schema_upgrade_pending: true,
        judgments: [
          {
            judgment_id: "snap-1#opp-1",
            snapshot_id: "snap-1",
            opportunity_id: "opp-1",
            direction: "long",
            trigger_json: '{"entry_zone_low":"100","entry_zone_high":"101"}',
            invalidation_json: '{"protective_stop":"99"}',
            as_of: "2026-11-17T00:00:00+00:00",
            published_at: "2026-11-17T00:00:01+00:00",
          },
        ],
        chain: [],
        tracked: {
          availability: "ready",
          error: null,
          tracking: {},
          events: [],
          backlog: { unchecked_judgments: 1 },
        },
        evolution: null,
      },
    },
  },
  { phase: "ready" },
);
assert(pendingHtml.includes('data-ws-judgment-schema="pending"'), "schema banner rendered");
assert(pendingHtml.includes("尚未冻结"), "schema banner states not frozen");
assert(pendingHtml.includes("升级前留存未冻结目标列表"), "unknown targets not claimed as empty");
assert(!pendingHtml.includes("未设置目标"), "legacy row must not claim empty targets");

console.log("judgment ui behavior ok");
"""


def test_judgment_ui_behavior_with_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过行为校验（静态守卫仍然生效）")
    harness = tmp_path / "workspace_judgment_ui_harness.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness), str(VIEW_JS), str(JUDGMENTS_JS)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (
        f"harness 失败:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "judgment ui behavior ok" in result.stdout
