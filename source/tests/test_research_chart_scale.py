"""Display axes preserve prices and keep dense labels inside the chart."""

import json
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/chart_scale.js").as_uri()


def run_js(script):
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import {{createPriceAxis,layoutPriceLabels}} from {json.dumps(MODULE)};\n{script}",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


def test_log_axis_places_equal_ratios_at_equal_distances():
    result = run_js("""
      const a=createPriceAxis([100,10000],'log');
      console.log(JSON.stringify({mode:a.mode,y:[100,1000,10000].map(a.fraction),ticks:[0,.5,1].map(a.tick)}));
    """)
    assert result["mode"] == "log"
    assert result["y"][0] - result["y"][1] == pytest.approx(result["y"][1] - result["y"][2])
    assert result["ticks"][1] == pytest.approx(1000)


@pytest.mark.parametrize("bad", [0, -1])
def test_nonpositive_prices_fall_back_without_nan_or_dropping_data(bad):
    result = run_js(
        f"const a=createPriceAxis([{bad},10,100],'log'); "
        f"console.log(JSON.stringify({{mode:a.mode,fallback:a.fallback,y:a.fraction({bad})}}));"
    )
    assert result["mode"] == "linear" and result["fallback"] is True
    assert 0 <= result["y"] <= 1


@pytest.mark.parametrize("count", [10, 40])
def test_labels_near_lower_edge_are_all_retained_and_separated(count):
    result = run_js(f"""
      const original=Array.from({{length:{count}}},(_,i)=>({{price:100+i/1000,label:String(i)}}));
      const before=JSON.stringify(original);
      const rows=layoutPriceLabels(original,v=>490-(v-100)*100,20,500);
      console.log(JSON.stringify({{rows,unchanged:before===JSON.stringify(original)}}));
    """)
    assert result["unchanged"]
    assert len(result["rows"]) == count
    ys = [row["y"] for row in result["rows"]]
    assert min(ys) >= 20 - 1e-8 and max(ys) <= 500 + 1e-8
    assert all(b - a >= min(18, 480 / (count - 1)) - 1e-8 for a, b in zip(ys, ys[1:], strict=False))
