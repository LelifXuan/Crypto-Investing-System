"""U2/E5 研究计划闭环前端守卫（2026-11-18）。

锁定契约（不是实现细节）：

1. **计划表单必须覆盖合同字段**：入场区上下沿、保护止损、目标、金额、可选费用；
   这些键必须与后端 ``POST /plans`` 的请求体一致，改字段名就是改合同。
2. **资格优先于表单**：没有可核验目标或存在 blocked_reasons 时，页面必须先说明
   "为什么不能建计划"，而不是摆一份看起来能填的死表单。
3. **拒因必须翻译成业务中文**：后端 ``_PLAN_GEOMETRY_REASONS`` 的稳定机器码到
   文案的映射必须齐全，未知码不得把原码直接显示给用户。
4. **计划映射按 opportunity_id**：真实计划 DTO 不带 ``opportunity_version``，
   只读后者会永远匹配不上（已保存的计划在页面上消失）。
5. **金额全程 Decimal 字符串**：``view.js`` 内不得出现 ``Number(`` /
   ``parseFloat``；算术只在 ``plan_controls.js``（BigInt 定点）里做。
6. 设计语言守卫沿用骨架测试口径：无 emoji/文本箭头、无原生 ``<select``、
   ``workspace.css`` 只用语义令牌且字号 >= 11px。
7. 生命周期：计划请求可中断、监听器成对摘除、不得自建页面计时器。

静态断言 + Node 行为校验（模板见 test_trading_workspace_shell_static.py）。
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
PLAN_JS = SHELL_DIR / "plan_controls.js"
WORKSPACE_CSS = SHELL_DIR / "workspace.css"
FIXTURE = ROOT / "tests" / "fixtures" / "trading_workspace" / "contract_v1_normal.json"

FILES = (INDEX_JS, VIEW_JS, PLAN_JS, WORKSPACE_CSS)

#: 后端 ``_validate_plan_geometry`` + 计划域稳定拒因码。
#: 新增拒因时这里必须同步，否则页面会退化成通用文案。
GEOMETRY_REASON_CODES = (
    "plan_geometry_required",
    "plan_geometry_entry_zone_inverted",
    "plan_geometry_stop_inside_entry_zone",
    "plan_geometry_long_stop_not_below_entry",
    "plan_geometry_short_stop_not_above_entry",
    "plan_geometry_target_not_beyond_entry",
    "plan_geometry_targets_unordered",
    "plan_direction_required",
)

BUDGET_REASON_CODES = (
    "plan_budget_invalid",
    "plan_budget_undeclared",
    "plan_budget_exhausted",
    "plan_budget_version_mismatch",
    "plan_budget_scope_ineligible",
)

STATE_REASON_CODES = (
    "plan_opportunity_not_published",
    "plan_idempotency_conflict",
    "plan_state_conflict",
    "plan_state_inconsistent",
    "plan_not_found",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def view_src() -> str:
    return _read(VIEW_JS)


@pytest.fixture(scope="module")
def index_src() -> str:
    return _read(INDEX_JS)


@pytest.fixture(scope="module")
def plan_src() -> str:
    return _read(PLAN_JS)


@pytest.fixture(scope="module")
def css_src() -> str:
    return _read(WORKSPACE_CSS)


# ---------------------------------------------------------------------------
# 1. 表单字段覆盖（合同字段名 == 请求体键）
# ---------------------------------------------------------------------------


def test_plan_form_renders_required_fields(view_src: str):
    """表单必须渲染入场区、止损、目标、金额与方向绑定。"""
    assert "建立研究计划" in view_src
    for field in (
        "entry_zone_low",
        "entry_zone_high",
        "protective_stop",
        "targets",
        "amount",
    ):
        assert f'data-ws-plan-field="{field}"' in view_src, f"计划表单缺少字段 {field}"
    assert "data-ws-plan-cost=" in view_src, "费用口径输入必须存在（可选字段）"
    # 方向不是自由输入：来自已发布机会，必须作为事实展示。
    assert "方向 " in view_src


def test_plan_form_has_preview_before_save(view_src: str):
    """保存前必须有独立的预览步骤：保存按钮由预览结果控制。"""
    assert 'data-ws-plan-action="preview"' in view_src
    assert 'data-ws-plan-action="save"' in view_src
    assert "预览" in view_src
    # 保存按钮的可用性必须同时绑定 preview.ok 与 stage=preview：
    # 只有"真的先点过预览"才能保存，避免直接跳步提交未核对的条件。
    save_button = re.search(
        r'data-ws-plan-action="save"\s*\$\{\s*\n?\s*preview\.ok && stage === "preview" && !busy',
        view_src,
    )
    assert save_button, "保存按钮必须要求 preview.ok 且 stage=preview"


def test_saved_plan_keeps_facts_without_disclaimer(view_src: str):
    assert "data-ws-saved-plan" in view_src
    assert "不代表成交" not in view_src
    assert "data-ws-plan-nature" not in view_src


def test_reserve_and_release_actions_present(view_src: str):
    assert 'data-ws-plan-action="reserve"' in view_src
    assert 'data-ws-plan-action="release"' in view_src
    # 预留/释放只在对应状态下可点：draft 才能预留，reserved 才能释放。
    assert 'status === "draft"' in view_src
    assert 'status === "reserved"' in view_src


def test_budget_after_is_displayed(view_src: str, plan_src: str):
    """budget_after 必须展示成可核对的明细行（不是一句话）。"""
    assert "buildBudgetRows" in plan_src
    for label in ("已声明总额", "已占用风险额", "可用风险额", "预算口径"):
        assert label in plan_src, f"预算明细缺少 {label}"
    assert "data-ws-plan-budget" in view_src


def test_budget_undeclared_is_explained_not_zeroed(view_src: str):
    """未声明预算时必须说明原因，不得填 0 当作可用额度。"""
    assert 'data-ws-plan-budget="undeclared"' in view_src
    assert "尚未声明研究预算" in view_src


# ---------------------------------------------------------------------------
# 2. 资格优先
# ---------------------------------------------------------------------------


def test_eligibility_blocks_render_before_form(view_src: str):
    """不满足资格时先渲染阻断原因，且不输出可填写表单。"""
    block = view_src[view_src.index("function renderPlanWorkspace(") :]
    block = block[: block.index("function renderPlanActions(")]
    ineligible = block[: block.index("const direction = eligibility.direction;")]
    assert 'data-ws-plan-stage="ineligible"' in ineligible
    assert "data-ws-plan-blocker=" in ineligible
    assert "data-ws-plan-field=" not in ineligible, "不合格时不得渲染死表单"
    assert "条件补齐后会在此出现可填写的计划表单" in ineligible


def test_eligibility_requires_target_and_published_geometry(plan_src: str):
    """资格判定必须检查目标、入场区、止损与快照身份（缺一即阻断）。"""
    block = plan_src[plan_src.index("export function describePlanEligibility(") :]
    block = block[: block.index("// 草案：初始化、解析、校验")]
    for needle in (
        "no_verifiable_target",
        "plan_entry_zone_missing",
        "plan_protective_stop_missing",
        "plan_snapshot_missing",
        "describeBlockedReason",
    ):
        assert needle in block, f"资格判定缺少 {needle}"


def test_blocked_reasons_are_translated_not_echoed(plan_src: str):
    """blocked_reasons 前缀码必须剥掉并翻译；未知码给通用文案。"""
    assert "PLAN_INCOMPLETE:" in plan_src
    assert "INPUT_GAP:" in plan_src
    assert "CONDITION_NOT_MET:" in plan_src
    block = plan_src[plan_src.index("export function describeBlockedReason(") :]
    block = block[: block.index("/** 计划状态词表")]
    assert "PLAN_BLOCKED_GENERIC" in block, "未知缺口码必须有通用文案"
    assert "no_verifiable_target" in plan_src


# ---------------------------------------------------------------------------
# 3. 拒因映射完备（机器码 -> 业务中文）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", GEOMETRY_REASON_CODES + BUDGET_REASON_CODES + STATE_REASON_CODES)
def test_every_reason_code_has_business_text(plan_src: str, code: str):
    assert f"{code}:" in plan_src, f"拒因码 {code} 没有对应业务文案"


def test_reason_text_lookup_never_returns_raw_code(plan_src: str):
    """未知码不得回显机器码：统一返回保守通用文案。"""
    assert "PLAN_REASON_FALLBACK" in plan_src
    block = plan_src[plan_src.index("export function planReasonText(") :]
    block = block[: block.index("/** 机会 `blocked_reasons`")]
    assert "PLAN_REASON_TEXT[raw] || PLAN_REASON_FALLBACK" in block
    assert "return raw" not in block, "不得把机器码原样返回给用户"


def test_error_decoder_maps_detail_to_business_text(plan_src: str):
    block = plan_src[plan_src.index("export function describePlanError(") :]
    block = block[: block.index("/** 读取运行期预算口径")]
    assert "detail.code" in block
    assert "planReasonText(code)" in block
    # 几何拒因即使后端没给 field，也必须落到具体输入框上。
    assert "plan_geometry_stop_inside_entry_zone" in block
    assert "plan_geometry_target_not_beyond_entry" in block


def test_field_errors_are_attached_to_offending_input(view_src: str, plan_src: str):
    """字段级错误必须渲染在对应输入下面（而不是顶部一句总错误）。"""
    assert "planFieldError" in plan_src
    block = view_src[view_src.index("function renderPlanWorkspace(") :]
    block = block[: block.index("function renderPlanActions(")]
    for field in ("entry_zone_low", "entry_zone_high", "protective_stop", "targets", "amount"):
        assert f'errorRow("{field}")' in block, f"字段 {field} 缺少就地错误位"


# ---------------------------------------------------------------------------
# 4. 计划映射按 opportunity_id
# ---------------------------------------------------------------------------


def test_plans_mapping_uses_opportunity_id(view_src: str):
    """真实计划 DTO 只有 opportunity_id：只读 version 会永远匹配不上。"""
    assert "export function buildPlansIndex(" in view_src
    block = view_src[view_src.index("export function buildPlansIndex(") :]
    block = block[: block.index("export function matchPlanForOpportunity(")]
    assert "plan.opportunity_id" in block, "必须按 opportunity_id 建索引"
    assert "plan.opportunity_version" in block, "旧版本串兜底必须保留（向后兼容）"

    match_block = view_src[view_src.index("export function matchPlanForOpportunity(") :]
    match_block = match_block[: match_block.index("export function withOverlayPlans(")]
    assert "index.byOpportunity.get(opportunityId)" in match_block
    assert "index.byVersion.get(opportunityId)" in match_block
    # 优先 opportunity_id，再回落 version。
    assert match_block.index("byOpportunity") < match_block.index("byVersion")


def test_plan_mapping_is_used_by_selection(view_src: str):
    assert "const plansIndex = buildPlansIndex(data.plans)" in view_src
    assert "matchPlanForOpportunity(plansIndex, opportunity)" in view_src
    assert "planMatchedBy" in view_src, "必须记录匹配来源，便于渲染区分真实身份与兜底"


def test_snapshot_id_is_read_from_payload(view_src: str):
    """计划要绑定可核验快照：normalizePayload 必须透传 snapshot_id。"""
    assert "snapshotId: data.snapshot_id" in view_src
    assert "snapshotId," in view_src  # 选择对象透传


# ---------------------------------------------------------------------------
# 5. Decimal 字符串与无浮点守卫
# ---------------------------------------------------------------------------


def test_view_js_never_parses_decimals_as_numbers(view_src: str):
    for forbidden in ("Number(", "parseFloat", "parseInt("):
        assert forbidden not in view_src, f"view.js 不得数值化改写合同小数: {forbidden}"


def test_plan_module_keeps_decimals_as_strings(plan_src: str):
    """plan_controls 用 BigInt 定点：不得出现浮点解析。"""
    for forbidden in ("parseFloat", "Number("):
        assert forbidden not in plan_src, f"plan_controls.js 不得使用浮点: {forbidden}"
    assert "BigInt(" in plan_src, "预览的定点运算必须走 BigInt"
    assert "export function decCmp(" in plan_src
    assert "export function decDiv(" in plan_src


def test_plan_payload_passes_decimal_strings_unchanged(plan_src: str):
    """请求体里的金额/价格必须原样字符串，不格式化、不补零。"""
    block = plan_src[plan_src.index("export function buildPlanPayload(") :]
    block = block[: block.index("export function describePlanError(")]
    for field in ("amount", "entry_zone_low", "entry_zone_high", "protective_stop"):
        assert f"{field}:" in block
    assert ".trim()" in block
    # 不允许对这些字段做任何数值计算。
    assert "parseFloat" not in block
    assert "Number(" not in block


def test_local_geometry_validation_mirrors_backend_order(plan_src: str):
    """本地校验必须与后端同序：倒置 -> 止损在区间内 -> 方向关系 -> 目标。"""
    block = plan_src[plan_src.index("export function validatePlanDraft(") :]
    block = block[: block.index("// 预览：计算值全部由本模块给出")]
    order = [
        block.index("plan_geometry_entry_zone_inverted"),
        block.index("plan_geometry_stop_inside_entry_zone"),
        block.index("plan_geometry_long_stop_not_below_entry"),
        block.index("plan_geometry_short_stop_not_above_entry"),
        block.index("plan_geometry_target_not_beyond_entry"),
        block.index("plan_geometry_targets_unordered"),
    ]
    assert order == sorted(order), "几何校验顺序必须与后端 _validate_plan_geometry 一致"


# ---------------------------------------------------------------------------
# 6. 设计语言与静态守卫
# ---------------------------------------------------------------------------

EMOJI_OR_TEXT_ARROW = re.compile("[\U0001f000-\U0001faff←-⇿↑-⇩➔-⟿]")


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_no_emoji_and_no_text_arrows(path: Path):
    match = EMOJI_OR_TEXT_ARROW.search(_read(path))
    assert match is None, f"{path.name} 含 emoji/文本箭头 {match.group(0)!r}（须用内嵌 SVG）"


@pytest.mark.parametrize("path", (VIEW_JS, INDEX_JS, PLAN_JS), ids=["view", "index", "plan"])
def test_no_native_select(path: Path):
    text = _read(path)
    cleaned = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert "<select " not in cleaned and "<select>" not in cleaned, (
        f"{path.name} 使用了原生 <select>; 下拉必须走 ui/dropdown.js"
    )


def test_css_tokens_only_and_font_floor(css_src: str):
    hex_color = re.search(r"#[0-9a-fA-F]{3,8}\b", css_src)
    assert hex_color is None, f"workspace.css 不得新增十六进制颜色: {hex_color.group(0)!r}"
    assert "transition: all" not in css_src
    sizes = re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", css_src)
    assert sizes
    assert not [size for size in sizes if float(size) < 11], "字号低于可读性下限 11px"
    # 计划区块必须真的接到了样式（不是裸 HTML）。
    for selector in (".tws-plan", ".tws-plan-fields", ".tws-plan-error", ".tws-btn"):
        assert selector in css_src, f"缺少计划区样式 {selector}"


# ---------------------------------------------------------------------------
# 7. 生命周期（不可中断 / 监听器 / 计时器）
# ---------------------------------------------------------------------------


def test_plan_requests_are_abortable(index_src: str):
    assert "PLANS_API_ROOT" in index_src
    assert "beginPlanOperation" in index_src
    assert "planAbort" in index_src
    teardown = index_src[index_src.index("const teardown = () =>") :]
    teardown = teardown[: teardown.index("const root = render()")]
    assert "planAbort.abort()" in teardown, "离页必须中断在途计划请求"


def test_plan_listeners_are_paired(index_src: str):
    for event in ("click", "input", "change"):
        assert f'root.addEventListener("{event}"' in index_src
        assert f'root.removeEventListener("{event}"' in index_src


def test_no_page_owned_timers(index_src: str):
    code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", index_src, flags=re.DOTALL))
    for timer in ("setTimeout", "setInterval", "requestIdleCallback"):
        assert timer not in code, f"页面不得自建 {timer}（轮询交给 ui/automaticRead.js）"


def test_plan_actions_do_not_trigger_full_reload(index_src: str):
    """计划动作是局部操作：点保存/预留不应触发整页取数。"""
    handler = index_src[index_src.index("const onRootClick = (event) =>") :]
    handler = handler[: handler.index("const onPopState")]
    plan_branch = handler[: handler.index("[data-ws-horizon], [data-ws-instrument]")]
    assert "runPlanAction(" in plan_branch
    assert "void load()" not in plan_branch, "计划动作不得触发工作区重读"
    assert "return;" in plan_branch


def test_saved_plan_folds_the_editor(view_src: str):
    """保存后必须折叠编辑器：右栏不许因为"表单 + 预览 + 已保存"三段全展开而拉长。

    2026-11-18 实测：三段全展开时右栏 3100px、整页 4737px；折叠后右栏 2098px、
    整页 3734px。历史上有过一次把 33,000px 页面压到 2,300px 的修复，不得回退。
    """
    block = view_src[view_src.index("function renderPlanWorkspace(") :]
    block = block[: block.index("function renderPlanActions(")]
    assert "tws-plan-editor" in block, "计划表单必须包在可折叠容器里"
    assert 'const editorFolded = stage === "saved"' in block
    assert '${editorFolded ? "" : "open"}' in block, "未保存展开、保存后折叠"
    assert "修改条件并另存为新计划" in block, "折叠后必须说明如何再编辑"


def test_page_height_budget_is_documented(view_src: str, css_src: str):
    """页面高度守卫：右栏不得同时展开"表单 + 预览 + 已保存"三段。

    实测（2560x1440，XAUT 日线，已保存 + 已声明预算）：
      - 三段全展开：右栏 3101px，整页 4737px（回退风险）
      - 编辑器折叠 + 可选行省略：右栏 2098px，整页 3734-3808px
    历史上曾有把 33,000px 页面压到 2,300px 的修复，本条钉住那次口径。
    """
    # 表单必须可折叠（编辑器容器 + 保存后默认收起）
    assert "tws-plan-editor" in css_src
    assert ".tws-plan-editor[open] > summary" in css_src
    # 预览块受限于容器宽度，长 Decimal 价格不得被裁切
    assert ".tws-plan-fields" in css_src
    assert "@container (min-width: 520px)" in css_src, (
        "两列布局必须按容器宽度启用：右栏 380px 时两列会截断未舍入的 Decimal 价格"
    )
    # 观测折叠沿用既有口径（默认只列最近 N 条）
    assert "renderObservationBlock" not in view_src


def test_saved_plan_omits_empty_optional_rows(view_src: str):
    """可选的策略字段缺失时不铺"待评估"占位行（右栏高度有限）。"""
    block = view_src[view_src.index("function renderFrozenGeometryRows(") :]
    block = block[: block.index("function renderSavedPlan(")]
    assert "plan.deadline ? factRow" in block
    assert "plan.risk_policy_id" in block
    assert ".filter(Boolean)" in block


def test_plan_request_paths_do_not_double_the_plans_prefix(index_src: str):
    """路径拼接必须去重斜杠：``/plans/`` 会 307，``/plans/plans/{id}`` 会恒 404。

    这是 2026-11-18 Playwright 实测到的真实缺陷：保存成功后读回打到
    ``/plans/plans/{id}``，于是"保存成功但读回失败"，页面永远不显示已保存计划。
    """
    block = index_src[index_src.index("const planRequest = async (") :]
    block = block[: block.index("const beginPlanOperation")]
    assert "/{2,}/g" in block, "planRequest 必须合并重复斜杠"
    # 集合端点用空路径（传 "/" 会产生 307 Temporary Redirect）。
    assert 'planRequest("", { method: "POST"' in index_src
    assert 'planRequest("/", { method: "POST"' not in index_src


def test_all_five_u2_endpoints_are_wired(index_src: str):
    """五个 U2 端点都必须接线：预算声明 / 保存 / 读回 / 预留 / 释放。"""
    assert 'export const PLANS_API_ROOT = "/api/v1/trading-workspace/plans"' in index_src
    for needle in ("`/${encodeURIComponent(planId)}`", "/reserve`", "/release`", '"/budget"'):
        assert needle in index_src, f"缺少端点接线：{needle}"
    # 集合根已含 /plans：子路径不得再拼一次 "/plans/..."（会 404）。
    assert "/plans/${encodeURIComponent" not in index_src, (
        "读回路径不得重复 PLANS_API_ROOT 的 /plans 前缀"
    )


def test_idempotency_key_is_content_derived(plan_src: str):
    """同内容同键：重复点击重放原回执，不会建第二条计划。"""
    block = plan_src[plan_src.index("export function planIdempotencyKey(") :]
    block = block[: block.index("// 渲染辅助")]
    assert "JSON.stringify(body)" in block
    assert "twplan-ui-" in block


# ---------------------------------------------------------------------------
# 8. Node 行为校验
# ---------------------------------------------------------------------------

HARNESS = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const planUrl = process.argv[2];
const viewUrl = process.argv[3];
const fixturePath = process.argv[4];
const pc = await import(pathToFileURL(planUrl).href);
const view = await import(pathToFileURL(viewUrl).href);
const fixture = JSON.parse(readFileSync(fixturePath, "utf8"));

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL: " + msg);
    process.exit(1);
  }
}

// ---- 1. 定点运算：精确、无浮点漂移 -----------------------------------------
assert(pc.decAdd("0.1", "0.2") === "0.3", "decimal add exact: " + pc.decAdd("0.1", "0.2"));
assert(pc.decSub("100", "99.5") === "0.5", "decimal sub");
assert(pc.decMul("0.0005", "1000") === "0.5", "decimal mul");
assert(pc.decDiv("1", "3", 4) === "0.3333", "decimal div rounding: " + pc.decDiv("1","3",4));
assert(pc.decDiv("10", "4", 2) === "2.5", "decimal div exact");
assert(pc.decCmp("100", "100.0") === 0, "equal values of different spelling");
assert(pc.decCmp("0.10", "0.9") === -1, "string compare would be wrong; decimal compare right");
assert(pc.decAbs("-12.5") === "12.5", "abs");
assert(pc.isDecimalText("41500.0") === true, "decimal text accepted");
assert(pc.isDecimalText("1e5") === false, "exponent notation rejected");
assert(pc.isDecimalText("abc") === false, "non numeric rejected");

// ---- 2. 拒因映射：每个码都有业务文案，未知码不外露原码 --------------------
for (const code of [
  "plan_geometry_required",
  "plan_geometry_entry_zone_inverted",
  "plan_geometry_stop_inside_entry_zone",
  "plan_geometry_long_stop_not_below_entry",
  "plan_geometry_short_stop_not_above_entry",
  "plan_geometry_target_not_beyond_entry",
  "plan_geometry_targets_unordered",
  "plan_direction_required",
  "plan_budget_undeclared",
  "plan_budget_exhausted",
  "plan_budget_version_mismatch",
  "plan_opportunity_not_published",
  "plan_idempotency_conflict",
  "plan_state_conflict",
]) {
  const text = pc.planReasonText(code);
  assert(typeof text === "string" && text.length > 6, "missing text for " + code);
  assert(!text.includes(code), "reason text must not echo the code: " + code);
  assert(!/^plan_[a-z_]+$/.test(text), "reason text is a raw code: " + code);
}
const unknown = pc.planReasonText("plan_some_future_code");
assert(unknown === pc.PLAN_REASON_FALLBACK, "unknown code falls back to generic text");
assert(!unknown.includes("plan_some_future_code"), "unknown code leaked to user text");

// ---- 3. blocked_reasons 前缀剥离 -------------------------------------------
const blocked = pc.describeBlockedReason("PLAN_INCOMPLETE:no_verifiable_target");
assert(blocked.detailCode === "no_verifiable_target", "prefix stripped");
assert(blocked.text.includes("目标"), "blocked reason translated");
assert(!blocked.text.includes("PLAN_INCOMPLETE"), "raw prefix not shown");
const blocked2 = pc.describeBlockedReason("CONDITION_NOT_MET:target_available");
assert(!blocked2.text.includes("CONDITION_NOT_MET"), "raw condition prefix not shown");
const blockedUnknown = pc.describeBlockedReason("INPUT_GAP:some_new_gap");
assert(blockedUnknown.text === pc.PLAN_BLOCKED_GENERIC, "unknown gap gets generic text");

// ---- 4. 几何校验：与后端同义 -----------------------------------------------
const longDraft = {
  direction: "long",
  amount: "1000",
  entry_zone_low: "100",
  entry_zone_high: "101",
  protective_stop: "99",
  targets: "110, 115",
  costs: {},
};
assert(pc.validatePlanDraft(longDraft, { direction: "long" }).ok, "valid long draft passes");

function codeOf(draft, direction) {
  const result = pc.validatePlanDraft(draft, { direction });
  return result.ok ? null : result.errors[0].code;
}
assert(
  codeOf({ ...longDraft, entry_zone_low: "102" }) === "plan_geometry_entry_zone_inverted",
  "inverted zone",
);
assert(
  codeOf({ ...longDraft, protective_stop: "100.5" }) === "plan_geometry_stop_inside_entry_zone",
  "stop inside zone",
);
assert(
  codeOf({ ...longDraft, protective_stop: "100.5", entry_zone_low: "100", entry_zone_high: "101" })
    === "plan_geometry_stop_inside_entry_zone",
  "stop inside zone beats direction check (backend order)",
);
assert(
  codeOf({ ...longDraft, protective_stop: "100.5" }) !== "plan_geometry_long_stop_not_below_entry",
  "inside-zone reason wins over long-not-below",
);
assert(
  codeOf({ ...longDraft, targets: "100.5" }) === "plan_geometry_target_not_beyond_entry",
  "target at/below entry high is not beyond entry",
);
assert(
  codeOf({ ...longDraft, targets: "115, 110" }) === "plan_geometry_targets_unordered",
  "unordered long targets",
);
assert(
  codeOf({ ...longDraft, amount: "0" }) === "plan_amount_invalid",
  "zero amount rejected",
);
assert(
  codeOf({ ...longDraft, amount: "" }) === "plan_geometry_required",
  "missing amount rejected as required",
);
const shortDraft = {
  direction: "short",
  amount: "1000",
  entry_zone_low: "100",
  entry_zone_high: "101",
  protective_stop: "102",
  targets: "90, 85",
  costs: {},
};
assert(pc.validatePlanDraft(shortDraft, { direction: "short" }).ok, "valid short draft passes");
assert(
  codeOf({ ...shortDraft, protective_stop: "100.5" }, "short")
    === "plan_geometry_stop_inside_entry_zone",
  "short stop inside zone",
);
assert(
  codeOf({ ...shortDraft, targets: "105" }, "short") === "plan_geometry_target_not_beyond_entry",
  "short target not beyond entry",
);
assert(
  codeOf({ ...shortDraft, targets: "85, 90" }, "short") === "plan_geometry_targets_unordered",
  "unordered short targets",
);

// ---- 5. 预览：算出来的值必须精确 -------------------------------------------
const preview = pc.buildPlanPreview(longDraft, { direction: "long" });
assert(preview.ok, "preview ok for valid draft");
const labelOf = (label) => {
  const row = preview.rows.find((item) => item.label === label);
  return row ? row.value : null;
};
assert(labelOf("计划金额") === "1000", "preview amount stays as submitted");
assert(labelOf("入场区") === "100 至 101", "preview entry zone");
assert(labelOf("入场区中点") === "100.5", "preview midpoint exact: " + labelOf("入场区中点"));
assert(labelOf("每单位风险") === "2", "preview risk per unit (v1 max entry 101 - 99)");
assert(labelOf("目标 1 每单位回报") === "9", "preview reward to first target (110-101)");
assert(labelOf("目标 2 每单位回报") === "14", "preview reward to second target");
assert(
  labelOf("回报风险比（第一目标）") === "4.5 : 1",
  "preview RR: " + labelOf("回报风险比（第一目标）"),
);
assert(!preview.rows.some((row) => row.value === "0.00"), "no fake zero in preview");

const badPreview = pc.buildPlanPreview(
  { ...longDraft, protective_stop: "100.5" },
  { direction: "long" },
);
assert(badPreview.ok === false, "invalid draft yields no preview rows");
assert(badPreview.rows.length === 0, "no rows when invalid");

// 费用：只算已填写字段，且按名义额比例给出合计
const withCosts = pc.buildPlanPreview(
  { ...longDraft, costs: { entry_fee_rate: "0.0005", exit_fee_rate: "0.0005" } },
  { direction: "long" },
);
assert(withCosts.ok, "preview with costs ok");
const totalRate = withCosts.rows.find((row) => row.label === "费用率合计（入场与出场）");
assert(
  totalRate && totalRate.value === "0.1%",
  "cost rate total: " + (totalRate && totalRate.value),
);
const badCosts = pc.validatePlanDraft(
  { ...longDraft, costs: { entry_fee_rate: "-1" } },
  { direction: "long" },
);
assert(!badCosts.ok, "negative cost rate rejected");
assert(badCosts.errors.some((item) => item.code === "plan_cost_invalid"), "negative cost reason");

// ---- 6. 请求体：Decimal 原样，幂等键同内容同值 ------------------------------
const context = {
  instrumentId: "xaut-usdt",
  market: "traditional",
  horizon: "daily",
  opportunityId: "opp:xaut-usdt:daily:breakout_retest:long",
  episodeId: "ep:xaut-usdt:daily:breakout_retest:long",
  snapshotId: "tw-0490652e8016da69dc24984f749b0d9b",
  direction: "long",
};
const payloadA = pc.buildPlanPayload(longDraft, context, {
  expectedBudgetVersion: "trading-workspace-budget-v1",
});
assert(payloadA.amount === "1000", "amount string preserved");
assert(payloadA.entry_zone_low === "100", "entry low string preserved");
assert(payloadA.targets.length === 2 && payloadA.targets[0] === "110", "targets parsed as strings");
assert(payloadA.snapshot_id === context.snapshotId, "snapshot bound");
assert(payloadA.opportunity_id === context.opportunityId, "opportunity bound");
assert(payloadA.expected_budget_version === "trading-workspace-budget-v1", "budget version passed");
const noCosts = pc.buildPlanPayload({ ...longDraft, costs: {} }, context, {});
assert(!("costs" in noCosts), "empty costs omitted (backend zero-cost model)");
const noVersion = pc.buildPlanPayload(longDraft, context, {});
assert(!("expected_budget_version" in noVersion), "empty budget version omitted");
const keyA = pc.planIdempotencyKey(payloadA);
const keyB = pc.planIdempotencyKey(
  pc.buildPlanPayload(longDraft, context, {
    expectedBudgetVersion: "trading-workspace-budget-v1",
  }),
);
assert(keyA === keyB, "same content yields same idempotency key");
const changed = pc.planIdempotencyKey(
  pc.buildPlanPayload({ ...longDraft, protective_stop: "98" }, context, {}),
);
assert(changed !== keyA, "different content yields different key");
assert(keyA.startsWith("twplan-ui-"), "idempotency key namespace");

// ---- 7. 错误解码：字符串 detail 不外泄 ------------------------------------
const decoded = pc.describePlanError({
  status: 400,
  payload: { detail: { code: "plan_geometry_target_not_beyond_entry", targets: ["4200"] } },
});
assert(decoded.code === "plan_geometry_target_not_beyond_entry", "code decoded");
assert(decoded.field === "targets", "field mapped from code");
assert(!decoded.text.includes("plan_geometry"), "business text only");
assert(decoded.extra.targets[0] === "4200", "extra keeps values for display");

const stringDetail = pc.describePlanError({
  status: 500,
  payload: { detail: "Internal Server Error" },
});
assert(stringDetail.code === "unknown", "string detail treated as unknown");
assert(!stringDetail.text.includes("Internal Server Error"), "raw server text not shown");

const networkError = pc.describePlanError({ code: "network", payload: null });
assert(networkError.text.includes("网络"), "network failure has business text");

// ---- 8. 预算行：原样字符串、未声明为空 ------------------------------------
const budgetRows = pc.buildBudgetRows({
  scope_key: "daily|traditional",
  total: "50000",
  reserved_risk: "2500",
  reserved_margin: "2500",
  available_risk: "47500",
  available_margin: "47500",
  budget_version: "trading-workspace-budget-v1",
  declared_at: "2026-11-18T09:39:09+00:00",
});
const budgetLabel = (label) => {
  const row = budgetRows.find((item) => item.label === label);
  return row ? row.value : null;
};
assert(budgetLabel("已声明总额") === "50000", "budget total verbatim");
assert(budgetLabel("可用风险额") === "47500", "budget available verbatim");
assert(pc.buildBudgetRows(null).length === 0, "undeclared budget renders no zero rows");

// ---- 9. 资格判定：不合格给出原因，合格给出方向/快照 ------------------------
const triggerSel = {
  activeRow: {
    opportunity: {
      opportunity_id: "opp:1",
      direction: "long",
      blocked_reasons: [],
      trigger: { entry_zone_low: "100", entry_zone_high: "101", target: "110" },
      invalidation: { protective_stop: "99" },
    },
  },
  plan: null,
  publishedView: { snapshot_id: "snap-1" },
  snapshotId: "snap-1",
};
const eligible = pc.describePlanEligibility(triggerSel);
assert(eligible.eligible === true, "eligible when target + geometry + snapshot present");
assert(eligible.direction === "long", "direction from opportunity");
assert(eligible.snapshotId === "snap-1", "snapshot resolved");

const noTarget = pc.describePlanEligibility({
  ...triggerSel,
  activeRow: {
    opportunity: {
      ...triggerSel.activeRow.opportunity,
      trigger: { entry_zone_low: "100", entry_zone_high: "101", target: null },
      blocked_reasons: ["PLAN_INCOMPLETE:no_verifiable_target"],
    },
  },
});
assert(noTarget.eligible === false, "no target blocks plan creation");
assert(
  noTarget.blockers.some((item) => item.detailCode === "plan_target_missing"),
  "target blocker named by stable group",
);
assert(
  noTarget.blockers.filter((item) => item.detailCode === "plan_target_missing").length === 1,
  "same root cause stated once (PLAN_INCOMPLETE + INPUT_GAP + CONDITION_NOT_MET collapse)",
);
assert(
  noTarget.blockers.every((item) => !item.text.includes("PLAN_INCOMPLETE")),
  "no raw code in blockers",
);
assert(
  noTarget.blockers.every((item) => !item.text.includes("CONDITION_NOT_MET")),
  "no raw condition code",
);

const noSnapshot = pc.describePlanEligibility({
  ...triggerSel,
  publishedView: null,
  snapshotId: null,
});
assert(noSnapshot.eligible === false, "missing snapshot blocks plan creation");
assert(
  noSnapshot.blockers.some((item) => item.detailCode === "plan_snapshot_missing"),
  "snapshot blocker",
);

const noRow = pc.describePlanEligibility({
  activeRow: null,
  publishedView: null,
  snapshotId: null,
});
assert(noRow.eligible === false && noRow.blockers.length === 1, "no opportunity single blocker");
assert(
  !noRow.blockers[0].text.includes("plan_no_opportunity"),
  "no raw code for missing opportunity",
);

// 合同 v1 fixture：几何在计划里，也应判为可建计划
const url = view.parseWorkspaceUrlState({
  pathname: "/crypto",
  search: "?horizon=daily&instrument=btc-usdt-perp&product=linear_perp",
});
const sel = view.resolveWorkspaceSelection(fixture, url);
const fixtureEligibility = pc.describePlanEligibility(sel);
assert(fixtureEligibility.eligible === true, "fixture geometry from plan is eligible");
assert(fixtureEligibility.direction === "long", "fixture direction");

// ---- 10. 计划映射：真实 DTO（无 opportunity_version）必须能匹配 ------------
const realPlans = [
  {
    plan_id: "twplan_1",
    opportunity_id: "opp:xaut-usdt:daily:breakout_retest:long",
    snapshot_id: "tw-0490",
    instrument_id: "xaut-usdt",
    direction: "long",
    status: "draft",
    research_only: true,
    execution_authority: "none",
  },
];
const index = view.buildPlansIndex(realPlans);
assert(
  index.byOpportunity.has("opp:xaut-usdt:daily:breakout_retest:long"),
  "indexed by opportunity_id",
);
const matched = view.matchPlanForOpportunity(index, {
  opportunity_id: "opp:xaut-usdt:daily:breakout_retest:long",
});
assert(matched.plan && matched.plan.plan_id === "twplan_1", "real plan matched");
assert(matched.matchedBy === "opportunity_id", "match source recorded");

// 旧合同 v1 计划（只有 opportunity_version）仍可匹配（向后兼容）
const legacyPlans = [
  { opportunity_version: "opp-legacy@v1", execution_instrument_id: "btc-usdt-perp" },
];
const legacyIndex = view.buildPlansIndex(legacyPlans);
const legacyMatch = view.matchPlanForOpportunity(legacyIndex, { opportunity_id: "opp-legacy" });
assert(
  legacyMatch.plan && legacyMatch.matchedBy === "opportunity_version",
  "legacy plan still matched",
);

// 叠加：同 plan_id 覆盖而不是重复
const overlaid = view.withOverlayPlans(
  [{ plan_id: "a", status: "draft" }, { plan_id: "b", status: "draft" }],
  [{ plan_id: "b", status: "reserved" }, { plan_id: "c", status: "draft" }],
);
assert(overlaid.length === 3, "overlay does not duplicate plan_id");
assert(
  overlaid.find((item) => item.plan_id === "b").status === "reserved",
  "overlay replaces same plan_id",
);

// ---- 11. 渲染：资格阻断 / 表单 / 已保存计划性质 ----------------------------
const ineligibleHtml = view.renderWorkspaceShell(
  fixture,
  { ...sel, planUi: { stage: "idle" } },
  { phase: "ready" },
);
assert(ineligibleHtml.includes("data-ws-plan-section"), "plan section rendered");
assert(ineligibleHtml.includes("data-ws-plan-field="), "eligible fixture renders the form");
assert(ineligibleHtml.includes("data-ws-plan-action=\"preview\""), "preview button present");
assert(ineligibleHtml.includes("data-ws-plan-action=\"save\""), "save button present");
assert(ineligibleHtml.includes("data-ws-plan-action=\"budget\""), "budget declare entry present");
assert(!ineligibleHtml.includes("0.00"), "no fake zero in plan section");

const blockedHtml = view.renderWorkspaceShell(
  fixture,
  {
    ...sel,
    activeRow: {
      ...sel.activeRow,
      opportunity: {
        ...sel.activeRow.opportunity,
        blocked_reasons: ["PLAN_INCOMPLETE:no_verifiable_target"],
        trigger: { entry_zone_low: "41500", entry_zone_high: "41750", target: null },
      },
    },
    plan: null,
    planUi: { stage: "idle" },
  },
  { phase: "ready" },
);
assert(blockedHtml.includes('data-ws-plan-stage="ineligible"'), "ineligible stage marked");
assert(blockedHtml.includes("data-ws-plan-blocker="), "blocker rendered");
assert(
  !blockedHtml.includes('data-ws-plan-field="entry_zone_low"'),
  "no dead form when ineligible",
);
assert(blockedHtml.includes("不能冻结计划"), "ineligible copy explains why");

const savedHtml = view.renderWorkspaceShell(
  fixture,
  {
    ...sel,
    planUi: {
      stage: "saved",
      saved: {
        plan_id: "twplan_1",
        opportunity_id: "opp-btc-daily-tb-0001",
        snapshot_id: sel.publishedView.snapshot_id,
        status: "draft",
        amount: "1000",
        entry_zone_low: "41500",
        entry_zone_high: "41750",
        protective_stop: "39950",
        targets: ["43200"],
        research_only: true,
        execution_authority: "none",
      },
      budget: {
        scope_key: "daily|crypto",
        total: "10000",
        reserved_risk: "0",
        reserved_margin: "0",
        available_risk: "10000",
        available_margin: "10000",
        budget_version: "trading-workspace-budget-v1",
      },
    },
  },
  { phase: "ready" },
);
assert(savedHtml.includes("data-ws-plan-saved=\"true\""), "saved plan block rendered");
assert(savedHtml.includes("twplan_1"), "saved plan id shown");
assert(!savedHtml.includes("不代表成交") && savedHtml.includes("data-ws-saved-plan"),
  "saved plan without disclaimer");
assert(savedHtml.includes("data-ws-plan-action=\"reserve\""), "reserve action present");
assert(savedHtml.includes("已声明总额"), "budget_after rows rendered");
assert(!savedHtml.includes("0.00"), "saved plan has no fake zero");

console.log("plan ui behavior ok");
"""


def test_plan_ui_behavior_with_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过行为校验（静态守卫仍然生效）")
    harness = tmp_path / "workspace_plan_ui_harness.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness), str(PLAN_JS), str(VIEW_JS), str(FIXTURE)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (
        f"harness 失败:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "plan ui behavior ok" in result.stdout


# ---------------------------------------------------------------------------
# 计划重载回填：走 scope 列表端点，不依赖会话缓存（2026-11-19）
# ---------------------------------------------------------------------------


def test_plan_restore_uses_list_endpoint_not_session_cache(index_src: str):
    """重载后必须能发现已有计划；不得只靠 sessionStorage 里的本会话 id。"""
    assert "/api/v1/trading-workspace/plans" in index_src, "应接 GET /plans 列表端点"
    assert "listPlansForScope" in index_src
    assert "planScopeFor" in index_src
    # 只断言代码路径：注释里提到历史方案是允许的
    code_lines = [line for line in index_src.splitlines() if not line.lstrip().startswith("//")]
    code = " ".join(code_lines)
    assert "sessionStorage" not in code, "不得再用会话缓存充当计划发现来源"


def test_plan_list_reports_truncation(index_src: str):
    """total 大于本次返回条数时要知道还有更早的计划，不能假装列表完整。"""
    assert "morePlans" in index_src
    assert "listed.total - listed.plans.length" in index_src


def test_plan_restore_failure_does_not_clear_existing_plans(index_src: str):
    """列表读失败保持现状，不清空已展示的计划、不编造。"""
    block = index_src.split("const restoreSavedPlans = async (signal) => {", 1)[1][:1200]
    assert "if (!listed) return;" in block, "列表读失败应直接返回，不清空"


def test_plan_restore_is_reentrancy_guarded(index_src: str):
    """同一 scope 的回填只跑一轮，避免列表与单计划 GET 叠加重复请求。"""
    assert "plansListInFlight" in index_src


# ---------------------------------------------------------------------------
# 几何来源标注（2026-11-22 审计修正）
# ---------------------------------------------------------------------------


def test_saved_plan_separates_frozen_from_published_basis(view_src: str):
    """「几何冻结」与「几何来源」是两件事，页面必须都说。

    审计复现：真实判断没有可核验目标，页面正确地拒绝打开计划表单；但通过 API
    提交一个自算目标后，同一屏上出现「已保存计划 目标 80444…」与「没有可确认的
    结构目标位，不能建立」——因为 `geometry_frozen` 被当成"条件已被系统确认"。
    它只说明值可落库读回。来源要单独说。
    """
    assert '"几何来源"' in view_src
    assert "data-ws-plan-geometry-source" in view_src
    # 逐项标注：假设与未知都不能默认成发布事实。
    assert "GEOMETRY_BASIS_LABEL" in view_src
    assert "user_assumption" in view_src
    assert "data-ws-plan-basis-kind" in view_src


def test_saved_plan_marks_user_assumption_visibly(view_src: str, css_src: str):
    """用户假设必须有独立可见样式，不能与"发布事实"同一视觉权重。"""
    assert "is-assumption" in view_src
    assert ".tws-caption.is-assumption" in css_src
    # 未知（老行）也要有区分，不能只靠省略。
    assert ".tws-caption.is-unknown" in css_src


def test_geometry_basis_absence_is_reported_as_unknown(view_src: str):
    """`geometry_basis` 缺失（升级前保存的计划）→ 说"来源未登记"，不补发布事实。"""
    assert "来源未登记" in view_src
    # 缺失时不得落到 published 分支。
    block = view_src.split("function geometrySourceSummary(plan) {", 1)[1][:400]
    assert 'return { kind: "unknown"' in block or '"unknown"' in block
