"""Client fallback and published ATR must use the same smoothing."""

import json
import subprocess
from pathlib import Path


def test_atr_fallback_uses_wilder_recurrence_and_respects_warmup():
    source = (Path(__file__).resolve().parents[1] / "app/static/pages/analysis.js").read_text(
        encoding="utf-8"
    )
    start = source.index("function atr(")
    end = source.index("\nfunction adx(", start)
    script = (
        source[start:end]
        + """
const highs = Array(14).fill(11).concat([15, 12]);
const lows = Array(16).fill(9);
const closes = Array(16).fill(10);
console.log(JSON.stringify(atr(highs, lows, closes, 14)));
"""
    )
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True
    )
    values = json.loads(result.stdout)
    assert values[:13] == [None] * 13
    assert values[13] == 2
    first = (13 * 2 + 6) / 14
    second = (13 * first + 3) / 14
    assert abs(values[14] - first) < 1e-12
    assert abs(values[15] - second) < 1e-12
