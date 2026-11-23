"""Start the T05 UI-walkthrough backend on its own port, with an explicit env.

Same reason as ``launch_plan_scenario_20261122.py``: the shell form
``VAR=... nohup uvicorn ... &`` did not reliably propagate ``DATABASE_URL``
here, so the child environment is built explicitly and the resolved database
path is printed for auditability.

The database is a disposable compact copy (``build_plan_scenario_db_20261122``);
production is only ever opened read-only by the builder.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/t05-ui-20261122"
RUNTIME = OUT / "runtime"
PORT = int(os.getenv("PORT", "8251"))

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
    # The walkthrough must not write candles/indicators behind our back; the
    # published snapshot already carries the judgement we are exercising.
    "WORKER_PROFILE": "none",
    "LOCAL_BOOTSTRAP_WARMUP_ENABLED": "false",
    "LOCAL_AUTO_BOOTSTRAP_ENABLED": "false",
    "AUTO_CREATE_SCHEMA": "true",
    "PRECOMPUTE_ENABLED": "false",
    # Workspace assembly reads live market data; without this the page answers
    # ``external_reads_disabled`` instead of rendering.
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
