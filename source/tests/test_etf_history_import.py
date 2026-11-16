"""Standalone imports preserve exact source documents and one active series."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def test_standalone_import_is_exact_idempotent_and_archives_each_source(tmp_path):
    root = Path(__file__).resolve().parents[1]
    runtime = tmp_path / "runtime"
    source = tmp_path / "history.csv"
    env = dict(os.environ, APP_RUNTIME_ROOT=str(runtime))
    env.pop("PYTHONPATH", None)

    def run():
        return subprocess.run(
            [
                sys.executable,
                str(root / "scripts" / "import_etf_history_csv.py"),
                "--csv",
                str(source),
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

    source.write_text("date,561560_close,561560_volume\n2026-01-01,1.234567890123456789,99\n")
    first_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    run()
    cache = runtime / "cache" / "fund_history" / "561560.json"
    first = cache.read_bytes()
    point = json.loads(first)["points"][0]
    assert point["close"] == "1.234567890123456789"
    assert point["source"] == "csv_import" and point["price_adjustment"] == "unknown"
    assert point["source_document_sha256"] == first_digest
    run()
    assert cache.read_bytes() == first
    source.write_text("date,561560_close,561560_volume\n2026-01-01,9.99,99\n")
    second_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    run()
    assert cache.read_bytes() == first
    archive = runtime / "cache" / "fund_history" / "source"
    assert (archive / f"history-{first_digest}.csv").exists()
    assert (archive / f"history-{second_digest}.csv").exists()

    source.write_text("date,561560_close\n2026-01-02,2.0\n")
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "import_etf_history_csv.py"), "--csv", str(source)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and "etf_history_import_source_conflict" in result.stderr
    assert cache.read_bytes() == first
