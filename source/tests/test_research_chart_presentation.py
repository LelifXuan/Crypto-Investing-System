"""Display rounding never changes a raw Fib price or its ratio identity."""

import json
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/chart_presentation.js").as_uri()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("82581.1028", "82,581.1"),
        ("82217.8986", "82,217.9"),
        ("774.19934", "774.2"),
        ("1.005", "1.01"),
        ("999.999", "1,000"),
        ("9007199254740993.125", "9,007,199,254,740,993.13"),
        ("0", "0"),
        ("0.001", "<0.01"),
        ("-0.001", ">-0.01"),
        ("1e-7", "<0.01"),
        (None, "待核验"),
        ("", "待核验"),
        (" ", "待核验"),
        ("bad", "待核验"),
        ("Infinity", "待核验"),
    ],
)
def test_chart_display_at_most_two_decimals_preserves_zero_missing_and_large_exact(raw, expected):
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import {{chartNumber}} from {json.dumps(MODULE)};"
            f"console.log(JSON.stringify(chartNumber({json.dumps(raw)})));",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(result.stdout) == expected
