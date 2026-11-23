"""Run the full non-browser pytest suite and capture output reliably.

Bash `nohup ... > file &` silently produced an empty file in this environment,
so this launcher runs pytest as a child process and streams stdout to a file.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/full-baseline-20261122"
modules = [
    name for name in (OUT / "nonbrowser-modules.txt").read_text(encoding="utf-8").split() if name
]
print(f"modules: {len(modules)}")
targets = [f"tests/{name}.py" for name in modules]
with (OUT / "nonbrowser-final.txt").open("w", encoding="utf-8") as log:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets],
        cwd=ROOT,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
print("exit", result.returncode)
raise SystemExit(0)
