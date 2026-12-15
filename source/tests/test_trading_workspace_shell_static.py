"""交易工作区骨架静态守卫（W1-C / P05.1，G-U01 骨架可达性、G-U04 无未解释错误）。

锁定范围（docs/execution/parallel-task-index-20261116.md W1-C-p05.1）：
  1. 顶部标的 / 通栏图表 / 图下条件与证据的布局标记齐全（四区域 + 三相位骨架）。
  2. URL 状态纯函数只认 horizon / instrument / product 三个查询参数；
     五个级别视图共用一份模块，/traditional 不出现 4h 假入口；非法级别显式回落。
  3. 渲染字段词表与 contract_v1_normal.json 一致（fixture 驱动），
     fixture 的值不得硬编码进交付文件；缺字段降级为「待评估」，不伪造 0 值。
  4. 设计语言静态约束：无 emoji/文本箭头、无原生 <select、无 transition: all、
     无新十六进制颜色、字号下限 11px（docs/design-guidelines.md）。
  5. G-U04 生命周期守卫：监听器成对移除、在途请求可中断、无页面计时器。
  6. Node 行为校验（可用时）：以 fixture 真实驱动渲染与 URL 纯函数。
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

DELIVERABLES = (INDEX_JS, VIEW_JS, WORKSPACE_CSS)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def fixture_payload() -> dict:
    return json.loads(_read(FIXTURE))


@pytest.fixture(scope="module")
def view_src() -> str:
    return _read(VIEW_JS)


@pytest.fixture(scope="module")
def index_src() -> str:
    return _read(INDEX_JS)


@pytest.fixture(scope="module")
def css_src() -> str:
    return _read(WORKSPACE_CSS)


# ---------------------------------------------------------------------------
# 交付物与导出面
# ---------------------------------------------------------------------------


def test_shell_files_exist_and_nonempty():
    for path in DELIVERABLES:
        assert path.exists(), f"缺少交付文件: {path}"
        assert path.stat().st_size > 0, f"交付文件为空: {path}"


def test_view_exports_url_state_and_render_contract(view_src: str):
    for name in (
        "export function parseWorkspaceUrlState",
        "export function serializeWorkspaceUrlState",
        "export function resolveWorkspaceSelection",
        "export function selectionFromUrlState",
        "export function renderWorkspaceShell",
        "export const WORKSPACE_VIEWS",
    ):
        assert name in view_src, f"view.js 缺少导出: {name}"


def test_index_exports_render_page_and_loader(index_src: str):
    assert "export async function renderPage" in index_src
    assert "export async function loadContractPayload" in index_src
    assert "export const DEFAULT_CONTRACT_URL" in index_src
    assert "export const WORKSPACE_STYLE_HREF" in index_src


# ---------------------------------------------------------------------------
# URL 状态约定（horizon / instrument / product）
# ---------------------------------------------------------------------------


def test_url_state_uses_frozen_param_names(view_src: str):
    for param in ("horizon", "instrument", "product"):
        assert f'params.get("{param}")' in view_src, f"parse 未读取查询参数 {param}"
        assert f'params.set("{param}"' in view_src, f"serialize 未写入查询参数 {param}"


def test_serialize_param_order_is_deterministic(view_src: str):
    order = [
        view_src.index('params.set("horizon"'),
        view_src.index('params.set("instrument"'),
        view_src.index('params.set("product"'),
    ]
    assert order == sorted(order), "serialize 参数顺序必须固定为 horizon、instrument、product"


def test_five_shared_view_entries(view_src: str):
    block = re.search(r"export const WORKSPACE_VIEWS = \[(.*?)\];", view_src, re.DOTALL)
    assert block, "WORKSPACE_VIEWS 未找到"
    body = block.group(1)
    entries = re.findall(r"\{ market: (\w+), horizon: (\w+),", body)
    assert len(entries) == 5, f"五视图共享入口必须恰好 5 项，实际 {len(entries)}"
    assert ("MARKET_CRYPTO", "HORIZON_WEEKLY") in entries
    assert ("MARKET_CRYPTO", "HORIZON_DAILY") in entries
    assert ("MARKET_CRYPTO", "HORIZON_H4") in entries
    assert ("MARKET_TRADITIONAL", "HORIZON_WEEKLY") in entries
    assert ("MARKET_TRADITIONAL", "HORIZON_DAILY") in entries
    assert ("MARKET_TRADITIONAL", "HORIZON_H4") not in entries, (
        "传统市场不得出现 4h 假入口（G-U01）"
    )


def test_illegal_horizon_is_explicitly_handled(view_src: str):
    assert '"horizon-unsupported"' in view_src, "非法级别必须产生显式说明码"
    assert "本市场只提供周线与日线视图" in view_src, "传统市场 4h 需要明确回落文案"
    assert "已回落到周线" in view_src


def test_identity_fact_wins_over_url_guess(view_src: str):
    assert '"product-mismatch"' in view_src
    assert '"instrument-unknown"' in view_src
    assert '"market-uncovered"' in view_src


# ---------------------------------------------------------------------------
# 布局标记（G-U01 骨架可达性）
# ---------------------------------------------------------------------------


def test_layout_regions_present(view_src: str):
    for region in ("left-list", "readings", "conditions", "chart", "evidence"):
        assert f'data-region="{region}"' in view_src, f"缺少布局区域标记 {region}"


def test_three_phases_share_one_skeleton(view_src: str):
    assert "data-ws-phase=" in view_src
    for phase in ('"loading"', '"ready"', '"error"'):
        assert phase in view_src, f"缺少相位 {phase}"
    assert "恢复后将自动显示" in view_src, "失败时说明自动恢复"


def test_layout_sections_match_frozen_wording(view_src: str):
    for title in ("自选标的", "主图 · 结构与关键位", "交易条件与计划", "相关证据"):
        assert title in view_src, f"布局分区标题缺失: {title}"
    assert "尚未接入可展示证据" not in view_src


def test_chart_panel_title_does_not_promise_levels_it_cannot_show(view_src: str):
    """没有已确认形态时标题不得继续写"关键位"（2026-11-20 实测空区块）。

    该行为下 ``structureReading`` 返回 ``primary=null``，因此不会渲染任何关键位。
    标题若仍写"结构与关键位"，读者会以为价位应当在下方，而事实是系统尚未确认形态。
    已失效形态仍保留历史名称；标题以实际可展示的关键位选择，空态另附原因说明。
    """
    assert "主图 · 收盘与结构几何" in view_src
    assert 'reading.levels.length ? "主图 · 结构与关键位"' in view_src
    assert "data-ws-no-primary-structure" in view_src
    assert "暂无已确认形态" in view_src


# ---------------------------------------------------------------------------
# fixture 驱动渲染
# ---------------------------------------------------------------------------

FIXTURE_FIELD_VOCABULARY = [
    "contract_version",
    "instrument_id",
    "market",
    "asset",
    "venue",
    "product",
    "series_id",
    "scope",
    "event_time",
    "feature_sets",
    "availability",
    "opportunity_id",
    "primary_horizon",
    "direction",
    "setup",
    "state",
    "trigger",
    "invalidation",
    "expires_at",
    "blocked_reasons",
    "opportunity_version",
    "execution_instrument_id",
    "entry_zone_low",
    "entry_zone_high",
    "protective_stop",
    "targets",
    "deadline",
    "risk_policy_id",
    "research_only",
    "horizon_weights",
    "report_currency",
    "capital_basis",
    "risk_limits",
    "leverage_policy",
    "pending_params",
    "snapshot_id",
    "as_of",
]


def test_fixture_field_vocabulary_consumed(view_src: str, fixture_payload: dict):
    raw = _read(FIXTURE)
    for field in FIXTURE_FIELD_VOCABULARY:
        assert field in raw, f"fixture 缺少合同字段 {field}（合同漂移需主控升版）"
        if field == "blocked_reasons":
            # Only the eligibility module groups duplicate reasons. Verify the
            # call and actual field access instead of requiring a second reader.
            assert 'from "./plan_controls.js"' in view_src
            assert "const eligibility = describePlanEligibility(selection)" in view_src
            assert "renderPlanWorkspace(selection, eligibility)" in view_src
            controls = _read(SHELL_DIR / "plan_controls.js")
            eligibility = controls.split("export function describePlanEligibility(")[1].split(
                "\n}", 1
            )[0]
            assert "opportunity.blocked_reasons" in eligibility
            continue
        assert field in view_src, f"view.js 未消费合同字段 {field}"


def test_fixture_values_are_not_hardcoded(fixture_payload: dict):
    """fixture 驱动 = 数据只来自 payload；交付文件不得内嵌示意值或真实 fixture 值。

    唯一豁免是合同身份号（contract_version）：它是冻结词表常量，与
    app/schemas/trading_workspace.py 的 CONTRACT_VERSION 同源，不是数据值。
    """
    sources = {path.name: _read(path) for path in DELIVERABLES}
    numeric = re.compile(r"^\d+\.\d+$")
    contract_identity = fixture_payload.get("contract_version")
    embedded: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            if node == contract_identity:
                return
            if numeric.match(node) and len(node) >= 3:
                embedded.append(node)
            elif len(node) > 8 and ("-" in node or ":" in node):
                embedded.append(node)

    walk(fixture_payload)
    for value in sorted(set(embedded)):
        for name, text in sources.items():
            assert value not in text, f"{name} 硬编码了 fixture 值 {value!r}"


def test_missing_fields_degrade_to_pending_not_zero(view_src: str):
    assert "待评估" in view_src
    assert "尚未接入" in view_src
    assert "tws-empty-hint" in view_src, "空态必须说明为什么没有与下一步"
    for forbidden in ("0.00", "parseFloat"):
        assert forbidden not in view_src, f"禁止伪造 0 值或浮点解析金额: {forbidden}"
    assert "parseFloat" not in _read(INDEX_JS)
    assert "Number(" not in view_src, "合同小数是定点字符串，不做数值化改写"


# ---------------------------------------------------------------------------
# 设计语言静态约束（docs/design-guidelines.md）
# ---------------------------------------------------------------------------

EMOJI_OR_TEXT_ARROW = re.compile("[\U0001f000-\U0001faff←-⇿↑-⇩➔-⟿]")


def test_no_emoji_and_no_text_arrows():
    for path in DELIVERABLES:
        text = _read(path)
        match = EMOJI_OR_TEXT_ARROW.search(text)
        assert match is None, f"{path.name} 含 emoji/文本箭头 {match.group(0)!r}（须用内嵌 SVG）"


def test_no_native_select_markup(view_src: str, index_src: str):
    for name, text in (("view.js", view_src), ("index.js", index_src)):
        cleaned = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("//")
        )
        assert "<select " not in cleaned and "<select>" not in cleaned, (
            f"{name} 使用了原生 <select>; 下拉必须走 ui/dropdown.js"
        )


def test_css_uses_only_design_tokens(css_src: str):
    hex_color = re.search(r"#[0-9a-fA-F]{3,8}\b", css_src)
    assert hex_color is None, f"workspace.css 不得新增十六进制颜色: {hex_color.group(0)!r}"
    assert "transition: all" not in css_src, "必须逐项声明 transition property"
    assert "var(--" in css_src, "workspace.css 应复用语义令牌"


def test_css_font_size_floor(css_src: str):
    sizes = re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", css_src)
    assert sizes, "workspace.css 应显式声明字号"
    too_small = [size for size in sizes if float(size) < 11]
    assert not too_small, f"字号低于可读性下限 11px: {too_small}"


def test_availability_never_borrows_market_direction(view_src: str):
    block = re.search(r"const AVAILABILITY_META = \{(.*?)\n\};", view_src, re.DOTALL)
    assert block, "AVAILABILITY_META 未找到"
    body = block.group(1)
    for word in ("做多", "做空", "bullish", "bearish"):
        assert word not in body, f"可用态不得借用市场方向词: {word}"
    for state in ("ready", "stale", "missing", "unavailable", "not_applicable"):
        assert state in body, f"可用态词表缺少 {state}"


# ---------------------------------------------------------------------------
# G-U04 生命周期静态守卫
# ---------------------------------------------------------------------------


def test_listeners_are_removed_on_unmount(index_src: str):
    assert 'addEventListener("popstate"' in index_src
    assert 'removeEventListener("popstate"' in index_src
    assert 'addEventListener("click"' in index_src
    assert 'removeEventListener("click"' in index_src


def test_inflight_load_is_abortable_without_page_timers(index_src: str):
    assert "AbortController" in index_src
    assert ".abort()" in index_src
    assert "setTimeout" not in index_src, "骨架阶段不引入页面计时器（G-U04）"
    assert "setInterval" not in index_src
    assert "unmount" in index_src
    assert "destroyed" in index_src


def test_style_and_fixture_seams_are_documented(index_src: str):
    assert "workspace.css" in index_src, "页面局部样式需自注入或由模板挂载"
    assert "contract_v1_normal.json" in index_src, "取数接线须指向合同 fixture"
    # 视图模块需带版本标签（撤下旧浏览器模块）。版本串会随改动更新，断言"有标签"
    # 与"同页内标签一致"，而不是钉死某个日期——钉死日期会让正常改版反而破坏守卫。
    import re

    version_tags = re.findall(
        r"(?:view|reference_evidence|evidence_charts|chart)\.js\?v=([A-Za-z0-9._-]+)",
        index_src,
    )
    assert version_tags, "视图模块缺少 ?v= 版本标签"
    assert len(set(version_tags)) == 1, f"同页视图模块版本标签不一致: {sorted(set(version_tags))}"


# ---------------------------------------------------------------------------
# Node 行为校验（fixture 真实驱动；无 node 时跳过，不阻塞 CI 全量 pytest）
# ---------------------------------------------------------------------------

HARNESS = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const viewUrl = process.argv[2];
const fixturePath = process.argv[3];
const fixture = JSON.parse(readFileSync(fixturePath, "utf8"));
const view = await import(pathToFileURL(viewUrl).href);

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL: " + msg);
    process.exit(1);
  }
}

// 默认：首次进入 CRYPTO 周线
let s = view.parseWorkspaceUrlState({ pathname: "/crypto", search: "" });
assert(
  s.market === "crypto" && s.horizon === "weekly" && s.notices.length === 0,
  "default crypto weekly",
);

// 传统市场 4h 非法：回落周线并显式说明
s = view.parseWorkspaceUrlState({ pathname: "/traditional", search: "?horizon=h4" });
assert(s.horizon === "weekly", "traditional h4 falls back to weekly");
assert(s.notices.some((n) => n.code === "horizon-unsupported"), "traditional h4 notice");

// CRYPTO 4h 合法
s = view.parseWorkspaceUrlState({ pathname: "/crypto", search: "?horizon=h4" });
assert(s.horizon === "h4" && s.notices.length === 0, "crypto h4 supported");

// 序列化顺序固定
assert(
  view.serializeWorkspaceUrlState({
    horizon: "daily",
    instrument: "btc-usdt-perp",
    product: "linear_perp",
  }) === "?horizon=daily&instrument=btc-usdt-perp&product=linear_perp",
  "serialize order",
);

// fixture 驱动的选择解析
s = view.parseWorkspaceUrlState({
  pathname: "/crypto",
  search: "?horizon=daily&instrument=btc-usdt-perp&product=linear_perp",
});
const sel = view.resolveWorkspaceSelection(fixture, s);
assert(sel.instrument && sel.instrument.instrument_id === "btc-usdt-perp", "instrument resolved");
assert(
  sel.activeRow && sel.activeRow.opportunity.opportunity_id === "opp-btc-daily-tb-0001",
  "active opportunity",
);
assert(sel.plan && sel.plan.execution_instrument_id === "btc-usdt-perp", "plan linked");
assert(
  sel.publishedView && sel.publishedView.snapshot_id === "snap-btc-daily-20261115-01",
  "published view linked",
);

// The DOM reading order follows the visual layout on both desktop and mobile.
const html = view.renderWorkspaceShell(fixture, sel, { phase: "ready" });
let lastRegion = -1;
for (const region of ["left-list", "readings", "conditions", "chart", "evidence"]) {
  const position = html.indexOf(`data-region="${region}"`);
  assert(position > lastRegion, "missing or out-of-order workspace region " + region);
  lastRegion = position;
}
assert(!html.includes("data-ws-chart-canvas"), "expensive price detail rendered before expansion");
assert(html.includes("41500.0") && !html.includes("42000.5 quote"),
  "plan values preserved without raw observation cards");
assert(!html.includes("0.00"), "no fake zero");

// 产品与登记身份冲突：身份优先 + 显式说明
s = view.parseWorkspaceUrlState({
  pathname: "/crypto",
  search: "?instrument=btc-usdt-perp&product=spot",
});
const sel2 = view.resolveWorkspaceSelection(fixture, s);
assert(sel2.product === "linear_perp", "identity product wins");
assert(sel2.notices.some((n) => n.code === "product-mismatch"), "product mismatch notice");

// 未知标的：回落默认 + 显式说明
s = view.parseWorkspaceUrlState({ pathname: "/crypto", search: "?instrument=nope" });
const sel3 = view.resolveWorkspaceSelection(fixture, s);
assert(sel3.instrument.instrument_id === "btc-usdt-perp", "instrument fallback");
assert(sel3.notices.some((n) => n.code === "instrument-unknown"), "instrument unknown notice");

// 传统市场：无标的时如实未覆盖，且不渲染 4h 入口
s = view.parseWorkspaceUrlState({ pathname: "/traditional", search: "?horizon=weekly" });
const selT = view.resolveWorkspaceSelection(fixture, s);
assert(selT.instrument === null, "traditional has no instruments in fixture");
assert(selT.notices.some((n) => n.code === "market-uncovered"), "market uncovered notice");
const htmlT = view.renderWorkspaceShell(fixture, selT, { phase: "ready" });
assert(htmlT.includes("尚未接入"), "honest empty state");
assert(!htmlT.includes('data-ws-horizon="h4"'), "no fake 4h entry in traditional");

// The instrument bar must remain usable even when only one product has a snapshot.
const gold = { instrument_id: "xaut-usdt", market: "commodity", asset: "XAUT", product: "spot" };
const catalog = ["xaut-usdt", "xqqq-usdt"];
const goldPayload = { instruments: [gold] };
const goldSelection = view.resolveWorkspaceSelection(goldPayload, s);
for (const phase of ["ready", "refreshing", "error", "loading"]) {
  const hasGold = phase === "ready" || phase === "refreshing";
  const screen = view.renderWorkspaceShell(hasGold ? goldPayload : null,
    hasGold ? goldSelection : view.selectionFromUrlState(s),
    { phase, instrumentOptions: catalog, requested: { instrument: "xqqq-usdt" } });
  assert(screen.includes('data-ws-instrument="xaut-usdt"'), "gold is selectable");
  assert(screen.includes('data-ws-instrument="xqqq-usdt"'), "QQQ is selectable");
  const qqqActive = /data-ws-instrument="xqqq-usdt"[^>]*aria-current="true"/.test(screen);
  assert(qqqActive === (phase !== "ready"), "pending selection has no borrowed snapshot");
}

// A current VIX reference stays independent of the opportunity or chart snapshot.
const vix = { state: "ready", row: {
  indicator_key: "vix", source_ref: "fred:VIXCLS", observation_ts: "2026-10-01", value_num: "18.7",
} };
for (const horizon of ["daily", "weekly"]) {
  const requested = { market: "traditional", instrument: "xqqq-usdt", horizon };
  const shell = (r, v) => view.renderWorkspaceShell(null, null, {
    phase: "error", requested: r, vix: v,
  });
  assert(shell(requested, vix).includes("18.7 点"), "XQQQ shows dated VIX without a snapshot");
  assert(shell(requested, vix).includes("2026-10-01"), "archive observation date visible");
  assert(!shell({ ...requested, instrument: "xaut-usdt" }, vix).includes("data-ws-vix"), "scope");
}
assert(view.renderVixReading({ state: "failed" }) === "暂无可用报价", "failed read");
assert(view.renderVixReading({ state: "ready" }) === "暂无可核验报价或日收盘观测", "empty read");
assert(!view.renderVixReading({ ...vix, state: "failed" }).includes("18.7"), "stale read");
const observed = "2026-11-23T21:15:01Z";
const deadline = Date.parse(observed) + 12 * 3600000;
const tick = { source: "yahoo:^VIX", state: "fresh", value: "26.62",
  observed_at: observed, valid_until: new Date(deadline).toISOString() };
assert(view.renderVixReading({ quote: tick }, deadline).includes("12 小时内报价"), "at boundary");
assert(!view.renderVixReading({ quote: tick }, deadline + 1).includes("26.62"), "expired");
const proxy = { ...vix.row, source_ref: "gateio_rwa:VIX_USDT" };
assert(!view.renderVixReading({ state: "ready", row: proxy }).includes("18.7"), "proxy excluded");

// 空 payload：缺字段降级为待评估
const htmlE = view.renderWorkspaceShell(
  {},
  view.selectionFromUrlState(view.parseWorkspaceUrlState({ pathname: "/crypto", search: "" })),
  { phase: "ready" },
);
assert(htmlE.includes("待评估") || htmlE.includes("尚未接入"), "empty payload degrades honestly");

// loading / error 相位保持同骨架
const htmlLoading = view.renderWorkspaceShell(null, null, { phase: "loading" });
assert(htmlLoading.includes('data-ws-phase="loading"'), "loading phase");
const htmlError = view.renderWorkspaceShell(null, null, { phase: "error" });
assert(htmlError.includes("恢复后将自动显示"), "automatic recovery");

console.log("shell behavior ok");
"""


def test_shell_render_contract_fixture_behavior(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过行为校验（静态守卫仍然生效）")
    harness = tmp_path / "workspace_shell_harness.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness), str(VIEW_JS), str(FIXTURE)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (
        f"harness 失败:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "shell behavior ok" in result.stdout


# --- 2026-11-17：真实 API 接线与降级路径 -------------------------------------


def test_workspace_api_url_builder_targets_trading_workspace():
    """真实 API 接线：地址必须指向 P05.2 端点，市场由路径决定。"""
    js = _read(INDEX_JS)
    assert '"use strict"' not in js  # ESM
    assert "/api/v1/trading-workspace/opportunities" in js
    assert "export function buildWorkspaceApiUrl" in js
    # 市场判定必须来自路径，而不是硬编码 crypto
    assert 'includes("traditional")' in js


def test_degraded_fallback_is_visible_not_silent():
    """C71：正式页禁止回退 fixture；失败按 LKG/缺口渲染，诚实标记保留。

    生产取数路径不得再调用 fixture（DEFAULT_CONTRACT_URL 仅离线参考）；
    degraded banner（历史兼容）必须保留诚实文案，不得冒充行情。
    """
    index_js = _read(INDEX_JS)
    assert "export async function loadWorkspacePayload" in index_js
    # 生产路径无 fixture 回退：loadWorkspacePayload 内不得引用 fixture 常量
    loader_block = index_js[index_js.index("export async function loadWorkspacePayload") :]
    loader_block = loader_block[: loader_block.index("\n}\n") + 3]
    assert "DEFAULT_CONTRACT_URL" not in loader_block
    assert "fallbackToFixture" not in index_js
    view_js = _read(VIEW_JS)
    assert "tws-degraded-banner" in view_js
    assert "接口尚未就绪" in view_js
    assert "不代表当前市场行情" not in view_js
    css = _read(WORKSPACE_CSS)
    assert ".tws-degraded-banner" in css


def test_degraded_banner_uses_design_tokens_only():
    """降级提示不得硬编码颜色（设计手册：仅语义 token、字号 >= 11px）。"""
    css = _read(WORKSPACE_CSS)
    start = css.index(".tws-degraded-banner")
    block = css[start : css.index("}", start)]
    assert "#" not in block, "不得使用 hex 颜色"
    assert "var(--" in block
    assert "font-size: 12px" in block
