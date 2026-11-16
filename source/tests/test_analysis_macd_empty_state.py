"""分析页 MACD 空态修复守卫（证据与事件页审查 P1-1，2026-11-16）。

构造全平盘输入时，EMA(12)/EMA(26) 差值的浮点残差（~2e-10）曾被当作有效动量，
MACD 图渲染出 2.0e-10 量级的科学计数法刻度，与 RSI「无涨跌则不定义」的处理不一致。
修复：相对价格尺度归零不可判别残差 + 全零时不挂图并显示空态文案。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent
ANALYSIS_JS = SOURCE / "app" / "static" / "pages" / "analysis.js"

NODE = shutil.which("node")


def _read() -> str:
    return ANALYSIS_JS.read_text(encoding="utf8")


def test_macd_noise_tolerance_is_versioned_and_relative():
    js = _read()
    assert "MACD_NOISE_RELATIVE_TOLERANCE" in js
    assert "MACD_NOISE_VERSION" in js
    # 阈值必须挂在价格尺度上，而不是硬编码绝对值
    assert "scale * MACD_NOISE_RELATIVE_TOLERANCE" in js


def test_macd_has_signal_gate_before_mount():
    js = _read()
    assert "function macdHasSignal" in js
    # 挂载点必须有条件守卫，而不是无条件渲染
    assert "macdHasSignal(analysis.macdValues) ?" in js
    # 无信号时必须显示空态文案，而不是留白
    assert "MACD 基本不可用数据" in js


def test_macd_summary_degrades_with_chart():
    """摘要不得把归零残差解释成「位于零轴」——那是把无读数说成读数为零。"""
    js = _read()
    start = js.index("const macdText")
    block = js[start : start + 500]
    assert "macdHasSignal(analysis.macdValues)" in block
    assert "MACD 基本不可用数据" in block


def test_macd_mount_uses_spread_guard():
    """确认 MACD 图配置被条件展开包裹（避免回归成无条件数组项）。"""
    js = _read()
    start = js.index("macdHasSignal(analysis.macdValues) ?")
    block = js[start : start + 200]
    assert "[[" in block and "]] : [])" in js[start : start + 1200]


@pytest.mark.skipif(NODE is None, reason="node not available")
def test_macd_zeroes_float_noise_for_flat_input():
    """用 Node 直接执行 analysis.js 里的 macd()，验证全平盘输入归零。"""
    js = _read()
    # 抽出实现所需的最小闭包：ema + denyIndistinguishable + macd + 常量
    start = js.index("function ema(")
    end = js.index("function obv(")
    snippet = js[start:end]
    script = f"""
{snippet}
const closes = new Array(120).fill(100);
const out = macd(closes);
const finite = [...out.line, ...out.signal, ...out.hist].filter(Number.isFinite);
const maxAbs = finite.length ? Math.max(...finite.map(Math.abs)) : 0;
console.log(JSON.stringify({{ maxAbs, count: finite.length }}));
"""
    proc = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(SOURCE),
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["count"] > 0
    assert payload["maxAbs"] == 0, f"flat input must zero out, got {payload['maxAbs']}"


@pytest.mark.skipif(NODE is None, reason="node not available")
def test_macd_preserves_real_signal():
    """非平盘输入必须保留真实信号（不能一刀切归零）。"""
    js = _read()
    start = js.index("function ema(")
    end = js.index("function obv(")
    snippet = js[start:end]
    script = f"""
{snippet}
const closes = Array.from({{ length: 120 }}, (_, i) => 100 + i * 0.5);
const out = macd(closes);
const finite = [...out.line, ...out.signal, ...out.hist].filter(Number.isFinite);
const maxAbs = finite.length ? Math.max(...finite.map(Math.abs)) : 0;
console.log(JSON.stringify({{ maxAbs }}));
"""
    proc = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(SOURCE),
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["maxAbs"] > 1, f"trending input must keep signal, got {payload['maxAbs']}"
