"""Exercise the actual JS protocol with adversarial exact-decimal responses."""

import subprocess
from pathlib import Path


def test_strategy_client_protocol_without_float_or_mutable_write_identity():
    path = Path(__file__).parent / "js/research_strategy_model.test.mjs"
    result = subprocess.run(
        ["node", "--test", str(path)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stdout + result.stderr
