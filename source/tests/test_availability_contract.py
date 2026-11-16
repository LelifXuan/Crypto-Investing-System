"""L1 可用性合同（2026-11-11 用户可用性优化）的守卫。

背景：2026-11-09 用户使用审查发现三类问题同源——系统在「数据存在性」层面
严谨，但在「数据可用性」层面没有表达通道：

1. 黄金页 `ready = !!observed`，12 天前的快照被标成 fresh；
2. 图表按 `count > 0` 决定画不画，过期数据与实时数据视觉一致；
3. 机会扫描 pending（还没算）与 idle（算完了确实没有）共用同一个破折号。

本模块把「能不能用来做判断」收敛成 `availabilityOf()` 单一判定，供所有展示型
页面调用。测试钉住：

- 五种可用性归类与其边界（TTL、24h expired 档、无效时间戳、未来时间戳）；
- 显式 hasData 与 inferred 两种入口行为一致；
- verifying 优先于新鲜度（未核验的新数据仍是 unverified，不是 ready）；
- 该函数只归类状态，不产出交易结论或新用户可见措辞。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRESHNESS = "app/static/core/freshness.js"


def _source() -> str:
    return (ROOT / FRESHNESS).read_text(encoding="utf-8")


def _run(expr: str):
    """Run a JS expression against the real module inside node.

    The module is imported as an ES module so the helpers under test are the
    shipped ones, not a re-implementation.
    """
    if shutil.which("node") is None:
        pytest.skip("node not available")
    module_spec = (ROOT / FRESHNESS).as_uri()
    script = (
        f'import * as fresh from "{module_spec}";\n'
        "const now = Date.now;\n"
        f"const out = (() => {{ {expr} }})();\n"
        "console.log(JSON.stringify(out));\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    return json.loads(result.stdout.strip())


def _at(seconds_ago: int) -> str:
    """ISO timestamp for `seconds_ago` before now, computed inside node."""
    return f"new Date(Date.now() - {seconds_ago} * 1000).toISOString()"


# ---------------------------------------------------------------------------
# 五种归类
# ---------------------------------------------------------------------------


def test_availability_constants_are_frozen_and_distinct():
    result = _run(
        "return {keys: Object.keys(fresh.AVAILABILITY), "
        "frozen: Object.isFrozen(fresh.AVAILABILITY), "
        "values: Object.values(fresh.AVAILABILITY)};"
    )
    assert result["frozen"] is True
    assert result["values"] == ["ready", "stale", "unverified", "pending", "missing"]
    assert len(set(result["values"])) == 5


def test_fresh_data_is_ready():
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(60)} }});")
    assert state == "ready"


def test_data_within_ttl_is_ready():
    # TTL 默认 1800s；29 分钟前仍在窗口内。
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(29 * 60)} }});")
    assert state == "ready"


def test_data_beyond_ttl_is_stale_not_ready():
    # 这是黄金页的核心缺陷：31 分钟前必须 stale，不能被当成 ready。
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(31 * 60)} }});")
    assert state == "stale"


def test_data_older_than_a_day_is_still_stale_not_missing():
    # 12 天前：数据还在，只是旧。不能归类成 missing（那会被当作「没有数据」）。
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(12 * 86400)} }});")
    assert state == "stale"


def test_verifying_outranks_freshness():
    # 刚取到但口径未核验的数据不是 ready。
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(10)}, verifying: true }});")
    assert state == "unverified"


def test_verifying_without_data_stays_missing():
    # 没有数据时 verifying 不应伪造一个 unverified。
    state = _run("return fresh.availabilityOf({ observedAt: null, verifying: true });")
    assert state == "missing"


def test_absent_data_while_building_is_pending():
    state = _run("return fresh.availabilityOf({ observedAt: null, building: true });")
    assert state == "pending"


def test_absent_data_without_build_is_missing():
    state = _run("return fresh.availabilityOf({ observedAt: null });")
    assert state == "missing"


# ---------------------------------------------------------------------------
# 边界与非法输入
# ---------------------------------------------------------------------------


def test_ttl_boundary_is_inclusive():
    # age == ttl 仍算 ready（与 freshnessState 一致）。
    # 用纯函数验证边界，避免 Date.now() 在 node 构造与求值之间的微秒漂移
    # 把 600s 推成 600.0001s 而误判（这类抖动属于测试本身，不是实现问题）。
    result = _run(
        "const boundary = fresh.freshnessState(600, 600);"
        "const justOver = fresh.freshnessState(601, 600);"
        "return {boundary, justOver};"
    )
    assert result == {"boundary": "fresh", "justOver": "cached"}


def test_availability_maps_freshness_boundary_to_ready():
    # availabilityOf 必须沿用同一边界语义：ttl 内 ready，超过即 stale。
    # 用一个明显在窗口内的年龄，避开边界抖动。
    state = _run(
        "return fresh.availabilityOf({"
        "observedAt: new Date(Date.now() - 500 * 1000).toISOString(),"
        "ttlSeconds: 600"
        "});"
    )
    assert state == "ready"


def test_custom_ttl_is_respected():
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(90)}, ttlSeconds: 60 }});")
    assert state == "stale"


def test_timezone_free_wall_clock_is_not_an_instant():
    # 与 snapshotInstant 一致：无时区的墙钟不构成「可用数据」。
    state = _run("return fresh.availabilityOf({ observedAt: '2026-11-09 00:00:00' });")
    assert state == "missing"


def test_future_timestamp_is_not_ready():
    # 未来时间戳无法证明数据新鲜，按无数据处理（ageSecondsFrom 返回 null）。
    state = _run("return fresh.availabilityOf({ observedAt: '2099-01-01T00:00:00Z' });")
    assert state == "missing"


def test_date_object_and_epoch_ms_are_accepted():
    result = _run(
        "return ["
        "fresh.availabilityOf({ observedAt: new Date(Date.now() - 1000) }),"
        "fresh.availabilityOf({ observedAt: Date.now() - 1000 })"
        "];"
    )
    assert result == ["ready", "ready"]


def test_explicit_has_data_overrides_inference():
    # 有载荷但没有可解析时间戳：调用方声明 hasData 时按 stale 处理（旧但存在），
    # 不能静默当成 ready。
    state = _run("return fresh.availabilityOf({ observedAt: null, hasData: true });")
    assert state == "stale"


def test_explicit_has_data_false_with_timestamp_is_missing():
    # 时间戳存在但调用方声明没有载荷（例如历史占位记录）：没有数据。
    state = _run(f"return fresh.availabilityOf({{ observedAt: {_at(60)}, hasData: false }});")
    assert state == "missing"


def test_building_with_has_data_false_is_pending():
    state = _run(
        "return fresh.availabilityOf({ observedAt: null, hasData: false, building: true });"
    )
    assert state == "pending"


def test_no_argument_defaults_to_missing():
    state = _run("return fresh.availabilityOf();")
    assert state == "missing"


# ---------------------------------------------------------------------------
# isCurrentAvailability
# ---------------------------------------------------------------------------


def test_only_ready_counts_as_current():
    result = _run(
        "return {"
        "ready: fresh.isCurrentAvailability('ready'),"
        "stale: fresh.isCurrentAvailability('stale'),"
        "unverified: fresh.isCurrentAvailability('unverified'),"
        "pending: fresh.isCurrentAvailability('pending'),"
        "missing: fresh.isCurrentAvailability('missing')"
        "};"
    )
    assert result == {
        "ready": True,
        "stale": False,
        "unverified": False,
        "pending": False,
        "missing": False,
    }


# ---------------------------------------------------------------------------
# 合同守卫：不得产出用户可见措辞或交易结论
# ---------------------------------------------------------------------------


def test_availability_does_not_introduce_user_facing_copy():
    """可用性层只归类状态；措辞必须走 freshnessLabel（唯一口径）。

    PENDING/MISSING 的区分是给视觉与可交互性用的，不能演变成第二套词汇。
    注释里的中文是给维护者的说明，不算用户可见措辞，因此先剥离注释再检查。
    """
    source = _source()
    start = source.index("export const AVAILABILITY")
    end = source.index("export function isCurrentAvailability")
    slice_ = source[start:end]
    # 去掉块注释与行注释，剩下的才是会被执行/返回的内容
    code = re.sub(r"/\*.*?\*/", "", slice_, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in code), (
        "availabilityOf 不得自带用户可见中文措辞，措辞走 freshnessLabel"
    )


def test_availability_has_no_trading_vocabulary():
    """可用性不得派生方向/仓位/执行许可。"""
    source = _source()
    lowered = source.lower()
    for banned in ("long", "short", "position", "leverage", "bullish", "bearish"):
        assert banned not in lowered, f"freshness.js 不应包含交易词汇: {banned}"


# ---------------------------------------------------------------------------
# L4：布局与语义门禁
#
# 为什么这些不在 verify_pages.py 里：该脚本用 `full_page=True` 截图，会自动
# 展开所有滚动容器，因此「内层滚动到底有没有露出来」在截图里永远看不出来。
# 2026-11-09 审查的三类问题（滚动不可发现、过期数据照常绘制、状态语义塌缩）
# 全部逃过了既有门禁，原因就是这个可观测面比用户感知面窄。
# ---------------------------------------------------------------------------


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_global_table_wrap_has_visible_scrollbar():
    """长表格的内层滚动必须可被发现（滚动条不得被压到 1-2px）。

    缺陷背景：宏观日历 21 条事件里 8 行藏在滚动区下方，滚动条实测只有 2px，
    用户不会想到去悬停表格区滚动，于是漏读排期。
    """
    css = _read("app/static/styles.css")
    start = css.index(".table-wrap {")
    block = css[start : css.index("}", start)]
    assert "overflow-y: auto" in block
    # 自身可见的滚动条 + 稳定 gutter
    assert "scrollbar-width: thin" in block
    assert "scrollbar-gutter: stable" in block
    # WebKit 需要单独规则（scrollbar-width 在 Chromium 上未生效的旧版本）
    assert ".table-wrap::-webkit-scrollbar" in css
    assert "width: 10px" in css[css.index(".table-wrap::-webkit-scrollbar") :][:400]


def test_table_wrap_still_caps_height_for_sticky_header():
    """加可见滚动条不能顺手取消高度上限——sticky 表头依赖它。"""
    css = _read("app/static/styles.css")
    start = css.index(".table-wrap {")
    block = css[start : css.index("}", start)]
    assert "max-height: min(60vh, 960px)" in block


def test_scan_cell_exposes_data_kind_for_gating():
    """矩阵单元格必须暴露 data-kind，否则门禁无法断言「语义不得塌缩」。"""
    js = _read("app/static/pages/strategy/renderScanMatrix.js")
    assert 'data-kind="${escapeHtml(state.kind)}"' in js


def test_scan_cell_kinds_map_to_distinct_classes():
    """四种语义必须四种 class；pending 与 idle 尤其不能共用同一视觉。

    缺陷背景：pending（还没算）与 idle（算完了确实没机会）此前 direction
    都是空串，渲染成同一个大号横杠，只有 1px 边框不同。
    """
    js = _read("app/static/pages/strategy/renderScanMatrix.js")
    assert 'cls.push("scan-cell-pending")' in js
    assert 'cls.push("scan-cell-stale")' in js
    assert 'cls.push("scan-cell-wait")' in js

    css = _read("app/static/editorial.css")
    # idle 必须有自己的规则（此前完全没有 .scan-cell-wait 样式）
    assert ".scan-cell-wait .scan-cell-btn" in css
    # idle 实线 / pending 虚线：已定论 vs 未定论
    wait_block_start = css.index(".scan-cell-wait .scan-cell-btn")
    wait_block = css[wait_block_start : css.index("}", wait_block_start)]
    assert "dashed" not in wait_block, "idle 不能用虚线（会被读作未定论）"
    pending_block_start = css.index(".scan-cell-pending .scan-cell-btn")
    pending_block = css[pending_block_start : css.index("}", pending_block_start)]
    assert "dashed" in pending_block


def test_pending_sweep_respects_reduced_motion():
    """pending 的扫光只是「进行中」提示，必须尊重减少动效偏好。"""
    css = _read("app/static/editorial.css")
    # 文件里有多段 prefers-reduced-motion，必须定位到本规则自己的那段
    marker = "@keyframes scan-cell-pending-sweep"
    assert marker in css
    after_keyframes = css[css.index(marker) :]
    assert "prefers-reduced-motion: reduce" in after_keyframes
    guard = after_keyframes[after_keyframes.index("prefers-reduced-motion: reduce") :]
    assert "scan-cell-pending" in guard[:400]


def test_gold_chart_grid_declares_availability_attribute():
    """黄金图表网格必须输出 data-availability，供门禁判断是否已降级。"""
    js = _read("app/static/pages/gold_v5.js")
    assert 'data-availability="${escapeHtml(availability)}"' in js
    # 过期时必须有一条不可折叠的水印文案
    assert "gold-chart-stale-banner" in js
    assert "不代表当前判断" in js


def test_gold_stale_banner_only_for_stale_or_unverified():
    """ready / missing / pending 不得出现旧数据水印（防止误伤正常数据）。"""
    js = _read("app/static/pages/gold_v5.js")
    start = js.index("function goldStalenessNote")
    block = js[start : js.index("\n}", start)]
    assert "AVAILABILITY.READY" in block
    assert "AVAILABILITY.MISSING" in block
    assert "AVAILABILITY.PENDING" in block


def test_gold_server_exposes_quote_availability_facts():
    """服务端必须透传可核验的观测年龄与 TTL，前端才可能判断过期。

    只透传 observed_at 是不够的：前端无法知道该数据源的 TTL 契约。
    2026-11-16 起另透传日线决策窗口（quote_bar_current）、执行参考价来源
    （quote_freshness_basis）与展示层数据源契约 TTL（quote_display_ttl_seconds）。
    """
    endpoint = _read("app/api/v1/endpoints/gold.py")
    assert '"quote_age_seconds": quote_age_seconds' in endpoint
    assert '"quote_max_age_seconds": quote_max_age_seconds' in endpoint
    assert '"quote_usable": quote_usable' in endpoint
    assert '"quote_bar_current": quote_bar_current' in endpoint
    assert '"quote_freshness_basis": "daily_bar"' in endpoint
    assert '"quote_display_ttl_seconds": _GOLD_DISPLAY_TTL_SECONDS' in endpoint


def test_gold_quote_age_never_fabricates_zero_for_daily_bars():
    """今天/昨天的日线不得再被伪造成 0 秒年龄（2026-11-16 时间口径修复）。

    曾经的映射让服务端说「0 秒前」而前端按同一时间戳算出「X 小时前」，
    同屏出现「旧数据」+「建议执行 500 USD」的矛盾组合。
    """
    endpoint = _read("app/api/v1/endpoints/gold.py")
    start = endpoint.index("def _gold_quote_age_seconds")
    block = endpoint[start : endpoint.index("\ndef ", start)]
    assert "return 0" not in block
    # 决策窗口必须是独立函数，不得再揉进年龄里
    assert "def _gold_quote_bar_current" in endpoint


def test_gold_display_ttl_uses_data_source_contract():
    """展示层新鲜度 TTL 必须来自数据源契约（quote_display_ttl_seconds）。

    policy 的秒级延迟 TTL 是「执行报价契约」，只属于服务端决策门禁；
    误用它当展示 TTL 会让正常更新的日线被常年打上旧快照水印
    （session-handoff-20261111.md 优先项 2）。
    """
    js = _read("app/static/pages/gold_v5.js")
    start = js.index("function goldAvailability")
    block = js[start : js.index("\n}", start)]
    assert "quote_display_ttl_seconds" in block
    assert "Number(snapshot.quote_max_age_seconds)" not in block


def test_gold_preview_action_requires_realtime_price_reminder():
    """日线预览口径的可执行建议必须带「执行前核对实时报价」提醒。

    XAUT 无带可信时间戳的实时报价，日线不能当成实时执行价；
    「建议执行/建议加仓」在 daily_bar_preview 下不得裸奔。
    """
    js = _read("app/static/pages/gold_v5.js")
    assert "daily_bar_preview" in js
    assert "核对实时报价" in js
    workbench = _read("app/services/gold_workbench.py")
    assert "daily_bar_preview" in workbench
    assert "核对实时报价" in workbench


def test_gold_governance_no_longer_marks_any_timestamp_as_fresh():
    """治理栏曾用 `!!observed` 判 fresh，12 天前的快照也被标成 fresh。"""
    js = _read("app/static/pages/gold_v5.js")
    start = js.index("function governanceSnapshotItem")
    block = js[start : js.index("\n}", start)]
    # 必须按 availability 分流，不能只判「有没有日期」
    assert "AVAILABILITY.READY" in block
    assert 'state: ready ? "fresh"' in block


def test_gold_expired_quote_maps_to_stale_not_unverified():
    """报价过期必须归为 stale，不能归为 unverified。

    两者降级文案与语义不同：
      stale      = 数据旧（可查阅历史）
      unverified = 数据新但来源/口径未核验
    服务端 `quote_usable=false` 表达的是前者。曾一度把它映射成 verifying，
    结果黄金页在 14 天旧快照上标注「来源未核验」，属于错误归因。
    """
    js = _read("app/static/pages/gold_v5.js")
    start = js.index("function goldAvailability")
    block = js[start : js.index("\n}", start)]
    # 不得把 quote_usable 当作 verifying 传入
    assert "verifying: snapshot.quote_usable" not in block
    assert "verifying:true" not in block.replace(" ", "")
    # 必须传 TTL，否则无法判定过期
    assert "ttlSeconds" in block
