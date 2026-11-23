"""Start the plan-scenario backend on its own port with an explicit environment.

Bash `VAR=... nohup ... &` did not reliably propagate DATABASE_URL here, so this
launcher builds the child environment explicitly (same overrides as
``scripts/run_verification.py``) and prints the resolved database path so the run
is auditable.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/full-baseline-20261122/plans"
RUNTIME = OUT / "runtime"
PORT = int(os.getenv("PORT", "8233"))

database = (RUNTIME / "data" / "trading_system.db").resolve()
env = {
    **os.environ,
    "PYTHONPATH": str(ROOT),
    "PYTHONUTF8": "1",
    "TEMP": str(RUNTIME),
    "TMP": str(RUNTIME),
    "TMPDIR": str(RUNTIME),
    "APP_RUNTIME_ROOT": str(RUNTIME),
    "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}",
    "WORKER_PROFILE": "none",
    "LOCAL_BOOTSTRAP_WARMUP_ENABLED": "false",
    "LOCAL_AUTO_BOOTSTRAP_ENABLED": "false",
    "AUTO_CREATE_SCHEMA": "true",
    "PRECOMPUTE_ENABLED": "false",
    "RESEARCH_EXTERNAL_READS_ENABLED": "true",
    "BTC_DERIVATIVES_LIVE_ENABLED": "false",
    "COINGLASS_API_KEY": "",
}
print(f"database: {database}")
print(f"exists  : {database.is_file()}")
log_path = OUT / "server.log"
with log_path.open("w", encoding="utf-8") as log:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
        ],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
(OUT / "server.pid").write_text(str(process.pid), encoding="utf-8")
print(f"pid     : {process.pid}")
print(f"log     : {log_path}")
raise SystemExit(0)
