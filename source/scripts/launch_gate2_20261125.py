"""Launch the full-site gate instance (desktop_light, real collection on)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/gate2-20261125"
RUNTIME = OUT / "runtime"
PORT = int(os.getenv("PORT", "8002"))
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
    "WORKER_PROFILE": "desktop_light",
    "LOCAL_BOOTSTRAP_WARMUP_ENABLED": "true",
    "LOCAL_AUTO_BOOTSTRAP_ENABLED": "true",
    "RESEARCH_EXTERNAL_READS_ENABLED": "true",
    "AUTO_CREATE_SCHEMA": "true",
    "PRECOMPUTE_ENABLED": "true",
    "BTC_DERIVATIVES_LIVE_ENABLED": "false",
    "COINGLASS_API_KEY": "",
}
print(f"database: {database}")
log_path = OUT / "server.log"
with log_path.open("w", encoding="utf-8") as log:
    p = subprocess.Popen(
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
(OUT / "server.pid").write_text(str(p.pid), encoding="utf-8")
print(f"pid: {p.pid}\nlog: {log_path}")
