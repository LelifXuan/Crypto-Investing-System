"""Workspace consumes the existing reference readers, with identity and LKG guards."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_reference_data_and_failure_paths():
    if not shutil.which("node"):
        pytest.skip("Node is required for browser-module behavior")
    harness = ROOT / "tests" / "fixtures" / "trading_workspace" / "reference_reading.mjs"
    result = subprocess.run(
        [shutil.which("node"), str(harness), str(ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_structure_minimum_history_matches_closed_bar_screening():
    from app.services.structure.classic import MIN_CLASSIC_CANDLES
    from app.services.structure.pivots import adaptive_pivot_parameters

    if not shutil.which("node"):
        pytest.skip("Node is required for browser-module behavior")
    module = ROOT / "app/static/pages/structureReading.js"
    result = subprocess.run(
        [
            shutil.which("node"),
            "--input-type=module",
            "-e",
            """
            const s = await import(process.argv[1]);
            const window = n => s.shortClassicWindow({timeframe:"1w"}, Array(n));
            const tfs = ["1h", "4h", "1d", "1w", "30d", "1M"];
            console.log(JSON.stringify({
              limits: Object.fromEntries(tfs.map(t => [t,s.reversalMinimum(t)])),
              short: Boolean(window(Number(process.argv[2])-1)),
              full: Boolean(window(Number(process.argv[2])))
            }));
            """,
            module.as_uri(),
            str(MIN_CLASSIC_CANDLES),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    values = json.loads(result.stdout)
    assert values["short"] and not values["full"]
    for tf, minimum in values["limits"].items():
        # First left pivot, neckline and second extreme each require a lag.
        lag, _ = adaptive_pivot_parameters(tf, minimum)
        assert minimum == 3 * lag + 1
