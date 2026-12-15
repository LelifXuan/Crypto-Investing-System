"""Start the cross-close observation backend with real collection enabled.

T01's next start point (TASKS.md 2026-11-25) is to add continuous observation
across an actual bar close for the daily desktop process. That needs the real
worker profile (``desktop_light``) and external reads ON, unlike the compact
verification instances used for page gates.

The database is a bounded copy of production (4 MB): BTC 1d/4h/1w candles, the
instrument catalogue and the ``tw_*`` tables. It is never the production file.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/t01-cross-close-20261125"
RUNTIME = OUT / "runtime"
PORT = int(os.getenv("PORT", "8261"))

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
    # Real collection: this is the point of the observation.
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
