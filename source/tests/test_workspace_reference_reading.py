"""Workspace consumes the existing reference readers, with identity and LKG guards."""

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
