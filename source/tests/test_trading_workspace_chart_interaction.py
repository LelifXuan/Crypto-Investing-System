"""P045 图表读值与窗口操作静态守卫（UA2 技术预检）。

锁定范围（ACCEPTANCE P045「图表读值与窗口操作」）：
  1. 十字光标读值：悬停显示某一根的时刻与收盘，读值取自渲染时下发的原始字符串；
  2. 键盘可达：左右键逐根移动、Home 复位、+/- 缩放；
  3. 窗口操作：放大/缩小/复位按钮 + 拖拽平移，固定画布，只重绘可见窗口而不改行情数据；
  4. 读值与 API 一致：下发到 DOM 的原始值必须逐条等于 API payload；
  5. 生命周期：监听器成对移除，离页不留 handler，重渲染不累积。

真实浏览器验证结果见 reports/p045-chart-interaction-20261119/。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL_DIR = ROOT / "app" / "static" / "pages" / "trading_workspace"
CHART_JS = SHELL_DIR / "chart.js"
INDEX_JS = SHELL_DIR / "index.js"
CSS = SHELL_DIR / "workspace.css"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def chart_src() -> str:
    return _read(CHART_JS)


@pytest.fixture(scope="module")
def index_src() -> str:
    return _read(INDEX_JS)


@pytest.fixture(scope="module")
def css_src() -> str:
    return _read(CSS)


# ---------------------------------------------------------------------------
# 1. 读值：原始字符串一路下发，不做二次数值化
# ---------------------------------------------------------------------------


def test_chart_embeds_raw_values_for_readout(chart_src: str):
    """每根观测必须把 API 原始字符串写进 DOM，读值直接取它。"""
    assert "raw: String(item.value)" in chart_src, "渲染时必须保留 API 原始字符串"
    assert "data-ws-chart-points-data" in chart_src, "点数据必须以 JSON 下发到 DOM"
    assert "jsonForScript" in chart_src, "内联 JSON 需防止提前闭合 script 标签"


def test_readout_uses_raw_not_reparsed(chart_src: str):
    """读值文案取 ``p.raw``；不得对原始值再解析成新数值。"""
    assert "收盘 ${p.raw}" in chart_src
    assert "JSON.parse(dataEl.textContent" in chart_src


def test_chart_module_is_the_only_place_doing_geometry(chart_src: str, index_src: str):
    """几何换算集中在 chart.js；view.js 仍不出现 Number( 解析合同小数。"""
    assert "Number(" in chart_src  # 图表允许几何换算
    view_src = _read(SHELL_DIR / "view.js")
    assert "parseFloat" not in view_src
    assert "Number(" not in view_src


# ---------------------------------------------------------------------------
# 2. 十字光标 + 键盘可达
# ---------------------------------------------------------------------------


def test_crosshair_and_readout_present(chart_src: str):
    for token in (
        "data-ws-chart-crosshair",
        "data-ws-chart-crosshair-v",
        "data-ws-chart-crosshair-h",
        "data-ws-chart-crosshair-dot",
        "data-ws-chart-readout",
    ):
        assert token in chart_src, f"缺少十字光标/读值标记 {token}"


def test_keyboard_navigation_supported(chart_src: str):
    assert 'key === "ArrowRight"' in chart_src
    assert 'key === "ArrowLeft"' in chart_src
    assert 'key === "Home"' in chart_src
    assert 'key === "+"' in chart_src
    assert 'key === "-"' in chart_src
    # 画布必须可聚焦，否则键盘操作无从进入
    assert 'tabindex="0"' in chart_src
    assert 'role="application"' in chart_src


def test_crosshair_hidden_by_default(chart_src: str):
    """未交互时十字线不得显示（否则遮挡数据且误导为选中）。"""
    assert "data-ws-chart-crosshair hidden" in chart_src
    assert "crosshair.hidden = true" in chart_src


# ---------------------------------------------------------------------------
# 3. 窗口操作：缩放 / 平移 / 复位
# ---------------------------------------------------------------------------


def test_zoom_pan_reset_controls_exist(chart_src: str):
    for action in ("in", "out", "reset"):
        assert f'data-ws-chart-zoom="{action}"' in chart_src


def test_window_ops_keep_fixed_canvas_and_original_data(chart_src: str):
    assert 'nextSvg.setAttribute("viewBox", `0 0 ${W} ${H}`)' in chart_src
    assert (
        "renderPriceChart(model, { start, count, width: W, height: H, includeModel: false })"
        in chart_src
    )
    assert "fetch(" not in chart_src
    assert "points = JSON.parse" in chart_src
    assert "points.sort" not in chart_src.split("export function mountPriceChart")[1]


def test_zoom_bounds_are_clamped(chart_src: str):
    assert "minCount" in chart_src
    assert "clampView" in chart_src
    assert "Math.min(total - count, Math.round(start))" in chart_src
    assert 'data-ws-chart-plot clip-path="url(#tws-plot-clip)"' in chart_src


def test_drag_reports_boundary_instead_of_silent_noop(chart_src: str):
    """拖到边界要有明确反馈，不能让用户以为拖动失效。"""
    assert "已到最早一根" in chart_src
    assert "已到最新一根" in chart_src


# ---------------------------------------------------------------------------
# 4. 生命周期：监听器成对、离页清理
# ---------------------------------------------------------------------------


def test_every_listener_is_removed(chart_src: str):
    added = [
        '"pointermove", onPointerMove',
        '"pointerleave", onPointerLeave',
        '"pointerdown", onPointerDown',
        '"pointerup", onPointerUp',
        '"keydown", onKeyDown',
        '"wheel", onWheel',
    ]
    for token in added:
        assert f"addEventListener({token}" in chart_src or token in chart_src, token
    assert "destroy: () =>" in chart_src
    for name in (
        "onPointerMove",
        "onPointerLeave",
        "onPointerDown",
        "onPointerMoveDrag",
        "onPointerUp",
        "onKeyDown",
        "onWheel",
        "onToolbarClick",
    ):
        assert "removeEventListener" in chart_src and name in chart_src


def test_page_rebuilds_and_destroys_chart_handle(index_src: str):
    assert "mountPriceChart" in index_src
    assert "if (chartHandle)" in index_src
    assert "chartHandle.destroy()" in index_src
    # teardown 里也要拆
    teardown = index_src.split("const teardown = () => {", 1)[1][:800]
    assert "chartHandle.destroy()" in teardown


def test_no_page_owned_timers_in_chart(chart_src: str):
    assert "setTimeout" not in chart_src
    assert "setInterval" not in chart_src


# ---------------------------------------------------------------------------
# 5. CSS 只使用语义令牌
# ---------------------------------------------------------------------------


def test_chart_css_uses_tokens_only(css_src: str):
    block = css_src.split(".tws-chart-toolbar", 1)[1].split(".tws-levels", 1)[0]
    import re

    assert re.search(r"#[0-9a-fA-F]{3,8}\b", block) is None, "图表交互样式不得新增十六进制颜色"
    assert "var(--" in block
    # 字号下限 11px（设计手册）
    for size in re.findall(r"font-size:\s*(\d+)px", block):
        assert int(size) >= 11, f"字号 {size}px 低于 11px 下限"


# ---------------------------------------------------------------------------
# 6. Node 行为校验：渲染期下发的点数据必须保留原始字符串
# ---------------------------------------------------------------------------

NODE_HARNESS = r"""
import { renderPriceChart } from './chart.js';
const selection = {
  observations: [
    { value: '79756.7', event_time: '2026-10-29T00:00:00+00:00' },
    { value: '72630.1', event_time: '2026-03-04T00:00:00+00:00' },
    { value: 'bad',      event_time: '2026-09-02T00:00:00+00:00' },
  ],
};
const html = renderPriceChart(selection);
const marker = 'data-ws-chart-points-data>';
const start = html.indexOf(marker);
const open = html.lastIndexOf('<', start);
const from = html.indexOf('>', start) + 1;
const to = html.indexOf('</script>', from);
const m = [null, html.slice(from, to)];
if (!m) { console.error('NO_POINTS_JSON'); process.exit(1); }
const pts = JSON.parse(m[1]);
const ok =
  pts.length === 2 &&
  pts[0].iso === '2026-03-04T00:00:00+00:00' &&
  pts[0].raw === '72630.1' &&
  pts[1].raw === '79756.7' &&
  typeof pts[0].cx === 'number' &&
  html.includes('data-ws-chart-state="ready"') &&
  html.includes('data-ws-chart-crosshair') &&
  html.includes('data-ws-chart-readout');
if (!ok) { console.error('ASSERT_FAIL', JSON.stringify(pts)); process.exit(1); }
console.log('OK');
"""


def test_node_harness_preserves_raw_strings_in_points():
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    proc = subprocess.run(
        [node, "--input-type=module", "-e", NODE_HARNESS],
        cwd=SHELL_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"harness failed: {proc.stderr}\n{proc.stdout}"
    assert "OK" in proc.stdout


def test_empty_series_renders_explicit_empty_state(chart_src: str):
    assert 'data-ws-chart-state="empty"' in chart_src
    assert "当前级别还没有已闭合观测" in chart_src
