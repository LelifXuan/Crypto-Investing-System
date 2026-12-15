"""Exercise the independent OKX panel without relying on the external exchange."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_order_flow_observations_and_request_lifecycle():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for UI module tests")
    script = Path(__file__).parent / "fixtures" / "order_flow_ui.mjs"
    result = subprocess.run([node, str(script)], capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
