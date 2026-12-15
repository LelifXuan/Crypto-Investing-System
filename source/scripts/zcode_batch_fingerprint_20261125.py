"""本批候选指纹（2026-11-25 ZCODE 批）。

记录 HEAD + 全部改动/未跟踪维护文件的 sha256（排除 runtime/reports/
缓存与数据库/日志产物）。输出 reports/zcode-cross-close-20261125/candidate.json。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "zcode-cross-close-20261125"

SKIP_PREFIXES = ("runtime", "reports/", "cache", "tmp", "logs")
SKIP_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sqlite3", ".log", ".pid")


def _tracked(path: Path) -> bool:
    text = path.as_posix()
    if text.startswith(SKIP_PREFIXES):
        return False
    return not text.endswith(SKIP_SUFFIXES)


def main() -> int:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    porcelain = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True)
    files: dict[str, str] = {}
    for line in porcelain.splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if not _tracked(Path(path)):
            continue
        full = ROOT / path
        if not full.is_file():
            files[path] = "missing"
            continue
        files[path] = hashlib.sha256(full.read_bytes()).hexdigest()
    payload = {
        "head": head,
        "fingerprinted_at": datetime.now(timezone.utc).isoformat(),
        "files": dict(sorted(files.items())),
    }
    blob = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode()
    payload["working_tree_sha256"] = hashlib.sha256(blob).hexdigest()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "candidate.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"head={head} files={len(files)} tree={payload['working_tree_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
