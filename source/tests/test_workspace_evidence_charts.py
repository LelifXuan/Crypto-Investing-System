"""Read-only evidence graphs preserve the reference page's indicator contract."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_reference_graph_data_and_rendering():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for reference graph behavior")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, str(root / "tests/fixtures/trading_workspace/evidence_charts.mjs"), str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
