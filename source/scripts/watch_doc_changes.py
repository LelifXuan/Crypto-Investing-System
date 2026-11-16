"""检测 Codex 侧文档变更（2026-11-17 起，未来 4 小时持续变更窗口）。

用法：
    python scripts/watch_doc_changes.py            # 对比基线，报告变更
    python scripts/watch_doc_changes.py --update   # 把当前状态登记为新基线

设计：只做哈希对比，不修改任何文档。变更时输出每个文件的 old/new sha 与
mtime，并提示需要重读哪些章节。基线文件在 reports/doc-watch/（gitignored）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "reports" / "doc-watch" / "baseline.json"

# 关键规范文档：变更即可能影响已完成实现，需逐条提取 A/B/C/D 类要求。
PRIORITY = [
    "AGENTS.md",
    "README.md",
    "CHANGELOG.md",
    "docs/trading-workspace-redesign-20261111.md",
    "docs/trading-workspace-implementation-roadmap-20261111.md",
    "docs/trading-workspace-algorithm-spec-20261111.md",
    "docs/trading-workspace-acceptance-matrix-20261111.md",
    "docs/codex-parallel-development-plan-20261111.md",
    "docs/engineering-guidelines.md",
    "docs/design-guidelines.md",
    "docs/tech-debt-backlog.md",
]


def _discover() -> list[str]:
    """全量发现：根目录 *.md + docs/**/*.md。

    2026-11-17 修正（监测代理发现）：原范围只有 13 个规范文档，漏掉了
    docs/execution/ 下的状态卡与新增审计报告——而 Codex 侧实际也在改那些文件。
    只盯规范文档会错过「工作包状态推进/新增审计结论」这类需要跟进的变更。
    """
    found: list[str] = []
    for pattern in ("*.md", "docs/**/*.md"):
        for path in sorted(REPO.glob(pattern)):
            rel = path.relative_to(REPO).as_posix()
            if rel.startswith(("dist/", "reports/", "runtime", "source/runtime")):
                continue
            found.append(rel)
    # 关键文档排在前面，便于输出时优先呈现
    priority_set = set(PRIORITY)
    return sorted(set(found), key=lambda rel: (rel not in priority_set, rel))


def _digest(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot() -> dict[str, dict[str, object]]:
    out: dict[str, dict[str, object]] = {}
    for rel in _discover():
        path = REPO / rel
        if not path.exists():
            out[rel] = {"sha256": None, "missing": True}
            continue
        stat = path.stat()
        out[rel] = {
            "sha256": _digest(path),
            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            "size": stat.st_size,
        }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="把当前状态登记为新基线")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出变更")
    args = parser.parse_args(argv)

    current = _snapshot()
    if args.update or not BASELINE.exists():
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(
            json.dumps(
                {"registered_at": datetime.now().isoformat(timespec="seconds"), "files": current},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf8",
        )
        print(f"baseline registered: {len(current)} files -> {BASELINE}")
        return 0

    baseline = json.loads(BASELINE.read_text(encoding="utf8")).get("files", {})
    changes = []
    for rel, now in current.items():
        before = baseline.get(rel) or {}
        if before.get("sha256") != now.get("sha256"):
            changes.append(
                {
                    "file": rel,
                    "status": "added"
                    if not before.get("sha256")
                    else ("removed" if now.get("sha256") is None else "modified"),
                    "old": before.get("sha256"),
                    "new": now.get("sha256"),
                    "mtime": now.get("mtime"),
                    "size": now.get("size"),
                }
            )

    if args.json:
        print(
            json.dumps(
                {"changed": changes, "checked_at": datetime.now().isoformat(timespec="seconds")},
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        if not changes:
            print(f"no doc changes since baseline ({len(current)} files checked)")
        else:
            print(f"{len(changes)} doc change(s) detected:")
            for change in changes:
                status = change["status"]
                name = change["file"]
                print(f"  [{status}] {name}")
                print(f"      mtime={change['mtime']} size={change['size']}")
            print("\n需要重读上述文件并把受影响的工作包/合同/验收口径同步到任务索引。")
    return 1 if changes else 0


if __name__ == "__main__":
    sys.exit(main())
