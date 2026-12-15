"""charts.js canvas 光栅管线预热守卫（2026-11-28 卡顿修复配套）。

卡顿诊断（reports/lag-20261128/REPORT.md）证实：页面第一个 2D canvas 首次使用时
浏览器光栅管线初始化会同步阻塞主线程 1.3–1.5s，全部计入首个 Chart.js 图表构建帧；
charts.js 模块求值期的 64×64 离屏 canvas 预热把该成本挪到启动骨架期（对照实验
4 组数据见报告 §3）。本守卫防止预热被移除或退化为空操作。

静态断言（与 test_analysis_frontend_static.py 同模式，不在 Node 中执行源码）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

CHARTS_PATH = Path(__file__).resolve().parents[1] / "app" / "static" / "ui" / "charts.js"


def _charts_source() -> str:
    return CHARTS_PATH.read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize(
    ("needle", "message"),
    [
        ("function warmUpCanvasPipeline(", "预热函数缺失——首个图表将承担 GPU 冷启动 1.3–1.5s 阻塞"),
        ("warmUpCanvasPipeline();", "预热必须在模块求值期调用（数据到达前），不能只定义不调用"),
        ("ctx.fillRect(", "预热缺少 fillRect（光栅管线初始化依赖真实绘制调用）"),
        ("ctx.fillText(", "预热缺少 fillText（字形缓存初始化依赖文本绘制）"),
        ("ctx.getImageData(", "预热缺少 getImageData（回读确保绘制真正执行）"),
        ('getContext("2d")', "预热必须取 2D 上下文"),
    ],
)
def test_canvas_warmup_present_and_invoked(needle: str, message: str):
    source = _charts_source()
    assert needle in source, message


def test_canvas_warmup_not_deferred_into_render_chart():
    """预热属于一次性模块级成本；若被挪进 renderChart，每次渲染都会重复执行。"""
    source = _charts_source()
    render_body_start = source.index("export function renderChart(")
    render_body = source[render_body_start : render_body_start + 2000]
    assert "warmUpCanvasPipeline" not in render_body, "预热不应挂在 renderChart 内"
