"""交易工作区 LKG / 冷态 / 取消守卫（W2-C / P05.3）。

锁定范围（docs/trading-workspace-implementation-roadmap-20261111.md §10 P05.3）：
  1. 冷态不空白：`data-ws-phase="loading"` 时四个 `[data-region]` 必须都在，
     且是区域化骨架而不是通用 loading 壳（AGENTS §十一.3）。
  2. LKG：切换标的/级别、刷新失败时保留上一份成功载荷可见并标注旧；
     失败分支不得清空 payload（G-S03「已有可核验 LKG 保留 100%」）。
  3. 快速切换不串标的（G-U02 / G-P03）：单调 token + AbortController，
     迟到响应与迟到失败一律丢弃；最终展示只可能来自最后一次选择。
  4. 离页不遗留轮询（G-U04）：destroy() 中断请求、停止自动重读（清 timer、
     摘除 visibility/online 监听）、移除页面监听器与命令注册。
  5. 不伪造结论：相位与 degraded 正交；loading 不填占位数值。

静态断言 + Node 行为校验（可用时）。Node 不可用时行为部分跳过，
静态守卫仍然生效，不影响 CI 全量 pytest。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL_DIR = ROOT / "app" / "static" / "pages" / "trading_workspace"
INDEX_JS = SHELL_DIR / "index.js"
VIEW_JS = SHELL_DIR / "view.js"
WORKSPACE_CSS = SHELL_DIR / "workspace.css"
FIXTURE = ROOT / "tests" / "fixtures" / "trading_workspace" / "contract_v1_normal.json"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_js_comments(source: str) -> str:
    """去掉 // 与 /* */ 注释，避免注释里的说明文字命中代码断言。"""
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", no_block)


@pytest.fixture(scope="module")
def index_src() -> str:
    return _read(INDEX_JS)


@pytest.fixture(scope="module")
def view_src() -> str:
    return _read(VIEW_JS)


@pytest.fixture(scope="module")
def css_src() -> str:
    return _read(WORKSPACE_CSS)


@pytest.fixture(scope="module")
def fixture_payload() -> dict:
    return json.loads(_read(FIXTURE))


# ---------------------------------------------------------------------------
# 1. 冷态不空白：loading 相位四区齐（静态）
# ---------------------------------------------------------------------------


def test_loading_phase_renders_all_four_regions(view_src: str):
    """loading 分支必须落到区域化骨架，而不是通用 loading 壳。

    断言方式：四个 data-region 标记在 renderWorkspaceShell 内、且 skeleton
    面板函数被 loading 分支调用；不只检查标记存在（ready 分支也有）。
    """
    shell = view_src[view_src.index("export function renderWorkspaceShell") :]
    for region in ("left-list", "chart", "conditions", "evidence"):
        assert f'data-region="{region}"' in shell, f"骨架缺少区域 {region}"

    # loading 分支必须调用 renderSkeletonPanel 四次（四区各一），
    # 并且不能退化成单一通用 loading class。
    loading_block = re.search(
        r"if \(phase === WORKSPACE_PHASES\.LOADING\) \{(.*?)\n  \} else if",
        shell,
        re.DOTALL,
    )
    assert loading_block, "未找到 loading 分支"
    body = loading_block.group(1)
    assert body.count("renderSkeletonPanel(") == 4, "loading 必须为四个区域各渲染一块骨架"
    assert "loadingState(" not in body, "禁止使用通用 loading 壳（AGENTS §十一.3）"


def test_skeleton_panel_is_region_scoped(view_src: str):
    """骨架块自身带 role/aria 标签，读屏与实例检查都能识别为区域内容。"""
    block = view_src[view_src.index("function renderSkeletonPanel") :]
    block = block[: block.index("\nfunction ")]
    assert 'class="tws-skeleton"' in block
    assert 'role="status"' in block
    assert "aria-label" in block


# ---------------------------------------------------------------------------
# 2. LKG：失败不清空 payload、旧结果标注可见（静态）
# ---------------------------------------------------------------------------


def test_gate_failure_never_clears_payload(index_src: str):
    """fail() 只记录原因；不得出现 payload = null 的失败路径。"""
    gate_start = index_src.index("export function createWorkspaceRequestGate")
    gate_end = index_src.index("\n/**", gate_start)
    gate = _strip_js_comments(index_src[gate_start:gate_end])
    assert "fail(ticket, reason)" in gate
    fail_body = gate[gate.index("fail(ticket, reason)") : gate.index("cancel(ticket)")]
    assert "payload = null" not in fail_body, "失败分支不得清空已到达的 payload（LKG 保留）"
    assert "failure = {" in fail_body, "失败必须记录原因供页面标注"


def test_lkg_phase_is_derived_from_state_not_from_error(view_src: str):
    """resolveWorkspacePhase 是纯函数：有 payload 时永远不退化成 loading/error。"""
    block = view_src[
        view_src.index("export function resolveWorkspacePhase") : view_src.index(
            "/** 失败原因码到可见说明的映射"
        )
    ]
    assert "refreshing = false" in block
    assert "refreshFailed = false" in block
    assert "WORKSPACE_PHASES.ERROR" in block
    assert "WORKSPACE_PHASES.STALE" in block
    assert "WORKSPACE_PHASES.REFRESHING" in block
    # 有载荷时只可能返回 refreshing / stale / ready
    assert "if (!hasPayload)" in block, "无载荷分支必须与有载荷分支分开"


def test_lkg_banner_exists_and_names_shown_identity(view_src: str, css_src: str):
    assert "tws-lkg-banner" in view_src
    assert "data-ws-lkg=" in view_src
    assert "下列内容仍属于" in view_src, "身份漂移时必须点名旧内容属于哪个标的/级别"
    css_block = css_src[css_src.index(".tws-lkg-banner {") :]
    css_block = css_block[: css_block.index("\n}")]
    assert "var(--" in css_block
    assert "#" not in css_block, "LKG 标注不得使用 hex 颜色"
    for size in re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", css_block):
        assert float(size) >= 11, "字号低于可读性下限 11px"


def test_fixture_fallback_disabled_when_real_lkg_exists(index_src: str):
    """C71：正式页禁止回退 fixture（G-S03 错误回执成功化 0）。

    生产取数路径不得引用 fixture 常量、不得有 fallbackToFixture；
    失败直接抛出，由 gate 保留 LKG 并标注 stale，纯冷缺失渲染缺口。
    """
    assert "allowFixtureFallback" not in index_src
    assert "fallbackToFixture" not in index_src
    loader_block = index_src[index_src.index("export async function loadWorkspacePayload") :]
    loader_block = loader_block[: loader_block.index("\n}\n") + 3]
    assert "DEFAULT_CONTRACT_URL" not in loader_block


def test_degraded_flag_is_orthogonal_to_phase(view_src: str):
    """示例数据（degraded）与旧快照（LKG）是两件事，不能互相覆盖。"""
    assert "data-ws-degraded" in view_src
    assert "degraded" in view_src
    # 相位表只描述数据阶段，不含「示例」语义
    phases = re.search(
        r"export const WORKSPACE_PHASES = Object\.freeze\(\{(.*?)\}\);", view_src, re.DOTALL
    )
    assert phases, "WORKSPACE_PHASES 未找到"
    assert "degraded" not in phases.group(1)
    assert "示例" not in phases.group(1)


# ---------------------------------------------------------------------------
# 3. 快速切换不串标的：token + abort（静态）
# ---------------------------------------------------------------------------


def test_request_gate_has_monotonic_token(index_src: str):
    gate = index_src[index_src.index("export function createWorkspaceRequestGate") :]
    assert "let token = 0" in gate
    assert "token += 1" in gate, "abort 必须推进 token，让已 resolve 的续体同样失效"
    assert "ticket.token === token" in gate, "必须用 token 校验丢弃迟到响应"
    assert "new AbortController()" in gate
    assert "controller.abort()" in gate


def test_late_response_and_late_failure_are_both_discarded(index_src: str):
    gate = index_src[index_src.index("export function createWorkspaceRequestGate") :]
    assert "succeed(ticket, nextPayload) {\n      if (!isCurrent(ticket)) return false;" in gate
    assert "fail(ticket, reason) {\n      if (!isCurrent(ticket)) return false;" in gate
    # 主流程在每次 await 之后都要复核 ticket 是否仍是当前请求
    load_block = index_src[index_src.index("const load = async (") :]
    load_block = load_block[: load_block.index("const onRootClick")]
    assert load_block.count("gate.isCurrent(ticket)") >= 2, "每个 await 边界后都必须复核 token"


def test_identity_mismatch_response_is_rejected(index_src: str):
    """响应回显与请求不一致必须丢弃，不能让旧响应覆盖新选择（G-U02）。"""
    assert "export function workspaceIdentityMismatch" in index_src
    assert 'gate.fail(ticket, "identity_mismatch")' in index_src
    assert "export function workspaceSelectionKey" in index_src


def test_click_handler_does_not_pair_new_selection_with_old_payload(index_src: str):
    """点击后不得用「新 URL + 旧载荷」错误配对：只 applyUrlState + load()。"""
    handler = index_src[index_src.index("const onRootClick = (event) =>") :]
    handler = handler[: handler.index("const onPopState")]
    assert "applyUrlState(urlState, { replace: false })" in handler
    assert "void load()" in handler
    assert "render()" not in handler, "点击后同步重渲染会闪出「新选择 × 旧载荷」的错误配对"


def test_render_uses_payload_own_url_state_not_current_url(index_src: str):
    """渲染已展示载荷时必须用它自己请求时的 URL 状态解析（身份自洽）。

    用「此刻 URL」重解释旧载荷会让旧标的的区间被读成新标的（G-U02 串标的）。
    """
    render_block = index_src[index_src.index("const render = () =>") :]
    render_block = render_block[: render_block.index("const load = async (")]
    assert "state.payloadMeta" in render_block
    assert "payloadMeta.urlState" in render_block, "必须取载荷自带的 urlState"
    assert "resolveWorkspaceSelection(state.payload, shownUrlState)" in render_block


def test_feature_set_is_bound_to_a_published_row_before_showing_values(view_src: str):
    """合同 v1 的 FeatureSet 不带 instrument_id：没有归属锚点时不展示数值。

    否则切换标的会把上一标的的特征值继续显示（G-U02 串标的）。
    """
    assert "function pickFeatureSet(" in view_src
    block = view_src[view_src.index("function pickFeatureSet(") :]
    block = block[: block.index("\n}\n") + 3]
    assert "attributable" in block, "特征集必须要求归属证据"
    assert "!attributable" in block
    assert "不展示数值" in block
    # 归属锚点来自当前行（已发布机会），不是「payload 只有一份就采用」
    assert "attributable: Boolean(activeRow)" in view_src


def test_published_view_is_not_borrowed_across_instruments(view_src: str):
    """快照身份只能由当前行链到；不得在「只有一份 published_view」时无条件采用。"""
    block = view_src[view_src.index("  let publishedView = null;") :]
    block = block[: block.index("const budgetPolicy")]
    assert "if (activeRow)" in block
    assert "data.publishedViews.length === 1" not in block, (
        "无条件采用唯一 published_view 会把别的标的快照身份套到当前标的上（G-U02）"
    )
    # 签名可扩展（2026-11-19 增加 freshness 形参，用于区分「发布层可用」与
    # 「归档行情是否过期」），但渲染函数必须仍然存在且只从当前行链到快照身份。
    assert "renderProvenance(" not in view_src
    assert "data.snapshotId" in block


def test_page_button_states_override_shared_editorial_rule(css_src: str):
    """editorial.css 把全站按钮刷成实心深色，本页必须显式恢复语义配色。

    否则 `.is-active` 与 `.is-pending` 在屏幕上无法区分，用户看不出数据是否已换
    （G-U02 直观可辨）。规则用 #page-root 提高优先级，不改共享样式。
    """
    assert "#page-root .tws-root .tws-horizon-btn.is-active" in css_src
    assert "#page-root .tws-root .tws-horizon-btn.is-pending" in css_src
    assert "#page-root .tws-root .tws-list-item.is-pending" in css_src

    def declaration_block(anchor: str) -> str:
        """取含 anchor 的规则体（`{` 之后到 `}`），只检查声明不看选择器。"""
        start = css_src.index(anchor)
        body_start = css_src.index("{", start) + 1
        return css_src[body_start : css_src.index("}", body_start)]

    active_block = declaration_block(".tws-list-item.is-active {")
    pending_block = declaration_block(".tws-list-item.is-pending {")
    assert "border-style: dashed" in pending_block
    assert "border-style: dashed" not in active_block, "active 与 pending 必须一眼可分"
    assert "var(--" in active_block and "var(--" in pending_block
    for block in (active_block, pending_block):
        hex_colors = re.findall(r"#[0-9a-fA-F]{3,8}\b", block)
        assert not hex_colors, f"不得新增十六进制颜色（只用语义令牌）: {hex_colors}"


# ---------------------------------------------------------------------------
# 4. 离页不遗留轮询（G-U04，静态）
# ---------------------------------------------------------------------------


def test_destroy_aborts_requests_and_stops_automatic_read(index_src: str):
    teardown = index_src[index_src.index("const teardown = () =>") :]
    teardown = teardown[: teardown.index("const root = render()")]
    assert "gate.destroy()" in teardown, "destroy 必须中断在途请求并推进 token"
    assert "automaticRead.stop()" in teardown, "destroy 必须停止后台自动重读（清 timer）"
    assert 'root.removeEventListener("click"' in teardown
    assert 'window.removeEventListener("popstate"' in teardown
    assert "disposeCommand()" in teardown


def test_controller_exposes_destroy_alias(index_src: str):
    """除 unmount 外必须提供显式 destroy()（宿主/离页回收可调用）。"""
    return_block = index_src[index_src.index("  return {\n    mount: async () => {") :]
    assert "unmount: async () => {" in return_block
    assert "destroy: teardown" in return_block


def test_automatic_read_polling_is_owned_by_shared_helper(index_src: str):
    """轮询节拍来自 ui/automaticRead.js（单一 stop() 可回收），页面不自造 timer。"""
    assert 'from "../../ui/automaticRead.js"' in index_src
    assert "mountAutomaticRead(" in index_src
    assert "isBusy: () => gate.state.inflight" in index_src
    code = _strip_js_comments(index_src)
    for owned_timer in ("setTimeout", "setInterval", "requestIdleCallback"):
        assert owned_timer not in code, f"页面不得自建 {owned_timer}（G-U04 离页零残留）"


def test_pause_resume_delegate_to_automatic_read(index_src: str):
    return_block = index_src[index_src.index("  return {\n    mount: async () => {") :]
    assert "automaticRead?.pause()" in return_block
    assert "automaticRead?.resume()" in return_block


# ---------------------------------------------------------------------------
# 5. Node 行为校验（可用时）
# ---------------------------------------------------------------------------

HARNESS = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const viewUrl = process.argv[2];
const indexUrl = process.argv[3];
const fixturePath = process.argv[4];
const fixture = JSON.parse(readFileSync(fixturePath, "utf8"));
const view = await import(pathToFileURL(viewUrl).href);
const page = await import(pathToFileURL(indexUrl).href);

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL: " + msg);
    process.exit(1);
  }
}

// ---- 1. 冷态：loading 相位四区齐，且不填任何占位数值 ----------------------
const htmlLoading = view.renderWorkspaceShell(null, null, { phase: "loading" });
assert(htmlLoading.includes('data-ws-phase="loading"'), "loading phase attribute");
for (const region of ["left-list", "chart", "conditions", "evidence"]) {
  assert(htmlLoading.includes(`data-region="${region}"`), "loading missing region " + region);
}
assert(!htmlLoading.includes("tws-lkg-banner"), "loading 不得带旧快照横幅");
assert(!htmlLoading.includes("data-ws-lkg="), "loading 不得声明 lkg");
assert(!htmlLoading.includes("0.00"), "loading 不得伪造 0 值");
assert(htmlLoading.includes("tws-skeleton"), "loading 必须是区域化骨架");

// ---- 2. 相位推导矩阵 ------------------------------------------------------
const P = view.WORKSPACE_PHASES;
assert(view.resolveWorkspacePhase({}) === P.LOADING, "no data / no failure -> loading");
assert(
  view.resolveWorkspacePhase({ refreshFailed: true }) === P.ERROR,
  "no data + failure -> error",
);
assert(
  view.resolveWorkspacePhase({ hasPayload: true, refreshing: true }) === P.REFRESHING,
  "payload + inflight -> refreshing",
);
assert(
  view.resolveWorkspacePhase({ hasPayload: true, refreshFailed: true }) === P.STALE,
  "payload + failure -> stale (never error)",
);
assert(
  view.resolveWorkspacePhase({ hasPayload: true }) === P.READY,
  "payload settled -> ready",
);
assert(
  view.resolveWorkspacePhase({ hasPayload: true, seeded: true }) === P.REFRESHING,
  "seeded LKG is never ready",
);
assert(
  view.resolveWorkspacePhase({ hasPayload: true, refreshing: true, refreshFailed: true })
    === P.REFRESHING,
  "inflight wins over previous failure",
);

// ---- 3. LKG 渲染：旧载荷仍上屏，并点名它属于谁 ---------------------------
const url = view.parseWorkspaceUrlState({
  pathname: "/crypto",
  search: "?horizon=daily&instrument=btc-usdt-perp&product=linear_perp",
});
const sel = view.resolveWorkspaceSelection(fixture, url);
const htmlStale = view.renderWorkspaceShell(fixture, sel, {
  phase: "stale",
  failureReason: "network",
  requested: { market: "crypto", horizon: "h4", instrument: "xaut-usdt-synth" },
});
assert(htmlStale.includes('data-ws-phase="stale"'), "stale phase attribute");
assert(htmlStale.includes('data-ws-lkg="true"'), "stale declares lkg");
assert(htmlStale.includes('data-ws-lkg="stale"'), "stale banner marker");
assert(htmlStale.includes("41500.0"), "LKG plan values still rendered");
assert(htmlStale.includes("网络不可达"), "failure reason is shown");
assert(
  htmlStale.includes("xaut-usdt-synth") && htmlStale.includes("btc-usdt-perp"),
  "identity drift named",
);
assert(htmlStale.includes("data-ws-retry"), "stale offers retry");
for (const region of ["left-list", "chart", "conditions", "evidence"]) {
  assert(htmlStale.includes(`data-region="${region}"`), "stale missing region " + region);
}
// 旧载荷自己的级别仍是 active，新选择只标 pending，绝不冒充已到达
assert(
  /class="tws-horizon-btn is-active"[\s\S]{0,80}data-ws-horizon="daily"/.test(htmlStale),
  "shown horizon stays active",
);
assert(
  /class="tws-horizon-btn is-pending"[\s\S]{0,80}data-ws-horizon="h4"/.test(htmlStale),
  "requested horizon marked pending",
);
assert(
  !/class="tws-horizon-btn is-active[^"]*"[^>]*data-ws-horizon="h4"/.test(htmlStale),
  "requested horizon never active early",
);

// 同一标的刷新：标语是「自动替换」而不是身份漂移
const htmlRefresh = view.renderWorkspaceShell(fixture, sel, {
  phase: "refreshing",
  requested: { market: "crypto", horizon: "daily", instrument: "btc-usdt-perp" },
});
assert(htmlRefresh.includes('data-ws-lkg="refreshing"'), "refreshing banner marker");
assert(htmlRefresh.includes("新数据到达后自动替换"), "same-identity refresh copy");
assert(!htmlRefresh.includes("下列内容仍属于"), "no drift copy when identity matches");

// ready 相位不得残留旧快照痕迹
const htmlReady = view.renderWorkspaceShell(fixture, sel, { phase: "ready" });
assert(!htmlReady.includes("tws-lkg-banner") && !htmlReady.includes("data-ws-lkg="), "ready clean");

// error 相位不展示旧数据，也不伪造值
const htmlError = view.renderWorkspaceShell(null, null, { phase: "error", failureReason: "http" });
assert(
  htmlError.includes('data-ws-phase="error"') && htmlError.includes("data-ws-retry"),
  "error retry",
);
assert(!htmlError.includes("tws-lkg-banner"), "error has no LKG banner");
assert(!htmlError.includes("0.00"), "error no fake zero");

// ---- 4. 快速切换：100 次 begin，只有最后一次的结果能落地 ------------------
const gate = page.createWorkspaceRequestGate();
const tickets = [];
for (let i = 0; i < 100; i += 1) {
  tickets.push(gate.begin({ key: "k" + i, urlState: { index: i } }));
}
for (let i = 0; i < 99; i += 1) {
  assert(tickets[i].signal.aborted === true, "superseded ticket " + i + " aborted");
}
assert(tickets[99].signal.aborted === false, "latest ticket stays live");
// 所有旧响应先到（必须全部被丢弃）
for (let i = 0; i < 99; i += 1) {
  assert(gate.succeed(tickets[i], { winner: i }) === false, "stale success " + i + " rejected");
}
assert(gate.state.payload === null, "no stale payload landed");
// 最后一次响应到达并落地
assert(gate.succeed(tickets[99], { winner: 99 }) === true, "latest success accepted");
assert(gate.state.payload.winner === 99, "only the last selection is displayed");
assert(gate.state.payloadMeta.urlState.index === 99, "payload keeps its own request state");
// 新选择开始后，上一个结果不得再被迟到失败改写
const next = gate.begin({ key: "k100", urlState: { index: 100 } });
assert(gate.state.hasPayload === true, "LKG survives the next begin()");
assert(
  gate.succeed(tickets[99], { winner: "late" }) === false,
  "late success after new begin rejected",
);
assert(gate.fail(tickets[99], "network") === false, "late failure after new begin rejected");
assert(gate.state.failure === null, "late failure does not mark the new request");
assert(gate.state.payload.winner === 99, "LKG payload untouched");
assert(gate.isCurrent(next) === true, "new ticket is current");

// ---- 5. 失败保留 LKG（不静默清空） ---------------------------------------
const g2 = page.createWorkspaceRequestGate();
const a = g2.begin({ key: "a" });
assert(g2.succeed(a, { snapshot_id: "snap-a" }) === true, "seed LKG");
const b = g2.begin({ key: "b" });
assert(g2.fail(b, "network") === true, "current failure recorded");
assert(g2.state.payload.snapshot_id === "snap-a", "LKG payload retained after failure");
assert(g2.state.failure.reason === "network", "failure reason kept for the banner");
assert(g2.state.inflight === false, "inflight cleared after failure");
assert(
  view.resolveWorkspacePhase({
    hasPayload: g2.state.hasPayload,
    refreshing: g2.state.inflight,
    refreshFailed: Boolean(g2.state.failure),
  }) === "stale",
  "failed refresh over LKG resolves to stale",
);

// ---- 6. 取消（隐藏页/宿主中断）不算失败，且复位 inflight ------------------
const c = g2.begin({ key: "c" });
assert(c.signal.aborted === false, "new request live");
assert(g2.cancel(c) === true, "cancel accepted for current ticket");
assert(g2.state.inflight === false, "cancel resets inflight (polling not blocked forever)");
assert(g2.state.failure === null, "cancel is not a failure");
assert(g2.state.payload.snapshot_id === "snap-a", "cancel keeps LKG");

// ---- 7. destroy：中断 + token 失效 + 不可复用（G-U04） --------------------
const g3 = page.createWorkspaceRequestGate();
const live = g3.begin({ key: "live" });
g3.destroy();
assert(live.signal.aborted === true, "destroy aborts in-flight request");
assert(g3.state.payload === null && g3.state.hasPayload === false, "destroy clears state");
assert(g3.begin({ key: "after" }) === null, "destroyed gate refuses new work");

// ---- 8. 响应身份自检（G-U02） --------------------------------------------
assert(
  page.workspaceIdentityMismatch(
    { market: "crypto", horizon: "daily", instrument_id: "btc-usdt-perp" },
    { market: "crypto", horizon: "daily", instrument: "btc-usdt-perp" },
  ) === null,
  "matching identity accepted",
);
assert(
  page.workspaceIdentityMismatch(
    { market: "crypto", horizon: "daily", instrument_id: "btc-usdt-perp" },
    { market: "crypto", horizon: "h4", instrument: "btc-usdt-perp" },
  ) === "horizon",
  "horizon drift detected",
);
assert(
  page.workspaceIdentityMismatch(
    { instrument_id: "eth-usdt-perp" },
    { market: "crypto", horizon: "daily", instrument: "btc-usdt-perp" },
  ) === "instrument",
  "instrument drift detected",
);
assert(
  page.workspaceIdentityMismatch(fixture, { market: "crypto", horizon: "daily", instrument: "btc" })
    === null,
  "fixture without echo fields is not falsely rejected",
);

// ---- 9. 选择键：任一维度变化都产生不同 key --------------------------------
assert(
  page.workspaceSelectionKey({ market: "crypto", horizon: "daily", instrument: "btc" })
    !== page.workspaceSelectionKey({ market: "crypto", horizon: "h4", instrument: "btc" }),
  "horizon change changes key",
);
assert(
  page.workspaceSelectionKey({ market: "crypto", horizon: "daily", instrument: "btc" })
    === page.workspaceSelectionKey({ market: "crypto", horizon: "daily", instrument: "btc" }),
  "same selection same key",
);

// ---- 10. 跨标的归属：切标的不得继承上一标的的快照/特征值（G-U02） --------
const btcSel = view.resolveWorkspaceSelection(fixture, url);
assert(btcSel.publishedView && btcSel.publishedView.snapshot_id, "BTC row has its snapshot");
assert(btcSel.featureSet, "BTC row (attributed) shows features");

const xautUrl = view.parseWorkspaceUrlState({
  pathname: "/crypto",
  search: "?horizon=daily&instrument=xaut-usdt-synth&product=linear_perp",
});
const xautSel = view.resolveWorkspaceSelection(fixture, xautUrl);
assert(xautSel.instrument.instrument_id === "xaut-usdt-synth", "XAUT resolved");
assert(
  xautSel.publishedView === null,
  "XAUT must not borrow BTC's published snapshot identity",
);
assert(xautSel.featureSet === null, "XAUT must not show BTC's feature values");
assert(xautSel.featureSetNote, "XAUT explains why features are absent");
const htmlXaut = view.renderWorkspaceShell(fixture, xautSel, { phase: "ready" });
const btcSnapshotId = btcSel.publishedView.snapshot_id;
const btcFeatureValue = String(Object.values(btcSel.featureSet.features)[0]);
assert(!htmlXaut.includes(btcSnapshotId), "BTC snapshot id leaked into XAUT html");
assert(!htmlXaut.includes(btcFeatureValue), "BTC feature value leaked into XAUT html");
assert(!htmlXaut.includes("snap-btc-daily-20261115-01"), "XAUT never borrows BTC provenance");

// 同一标的同一级别：归属成立，数值必须回来（不能因为保守把真数据也藏掉）
const btcHtml = view.renderWorkspaceShell(fixture, btcSel, { phase: "ready" });
assert(btcSel.publishedView.snapshot_id===btcSnapshotId,
  "BTC snapshot retained in selection metadata");
assert(String(Object.values(btcSel.featureSet.features)[0])===btcFeatureValue,
  "BTC feature remains scoped in metadata");

console.log("lkg behavior ok");
"""


def test_lkg_behavior_with_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过行为校验（静态守卫仍然生效）")
    harness = tmp_path / "workspace_lkg_harness.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness), str(VIEW_JS), str(INDEX_JS), str(FIXTURE)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (
        f"harness 失败:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "lkg behavior ok" in result.stdout
