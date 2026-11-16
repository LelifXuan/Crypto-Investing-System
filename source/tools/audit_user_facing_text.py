#!/usr/bin/env python
"""Audit user-facing text for patterns that push judgment to users.

Scans app/static/**, app/services/**, app/templates/** for forbidden
and warning patterns. Exits 1 if any forbidden pattern is found.

Restored 2026-07-23 after the file was deleted by the project restructure
(commit e2f7784). The corresponding test in
tests/test_user_facing_text_audit.py shells out to this script and asserts
it returns non-zero on a fixture containing forbidden text.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PATTERNS = [
    re.compile(p)
    for p in [
        r"若综合仍偏[多空].*说明",
        r"说明其他系统.*抵消",
        r"其他系统仍在抵消",
        r"用户自行",
        r"自行判断",
        r"自行确认",
        r"自己判断",
    ]
]

WARN_PATTERNS = [
    re.compile(p)
    for p in [
        r"若[^。；;\n]{0,60}(?:说明|表示|意味着)",
        r"如果[^。；;\n]{0,60}(?:说明|表示|意味着)",
    ]
]

SCAN_GLOBS = [
    "app/static/pages/**/*.js",
    "app/static/core/**/*.js",
    "app/services/**/*.py",
    "app/templates/**/*.html",
]

ALLOW_FORBIDDEN = {
    Path("app/static/core/knowledge.js"),
}
# This exact glossary sentence implements the user's account-free research
# boundary. Other text in the same file remains subject to the operational gate.
ALLOW_FORBIDDEN_CONTEXTS = {
    Path("app/static/core/knowledgeExtended.js"): (
        "系统输出单个机会的建议比例；用户自行结合已有敞口在OKX决定是否开仓。",
    ),
}


def scan_file(path: Path, strict_warn: bool = False) -> list[str]:
    issues = []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [f"[FAIL] {path}:0 cannot read audit input"]

    try:
        relative = path.resolve().relative_to(ROOT.resolve())
    except ValueError:
        relative = None

    allowed_spans = [
        match.span()
        for literal in ALLOW_FORBIDDEN_CONTEXTS.get(relative, ())
        for match in re.finditer(re.escape(literal), content)
    ]
    for pattern in FORBIDDEN_PATTERNS:
        matches = pattern.finditer(content)
        for match in matches:
            if relative in ALLOW_FORBIDDEN or any(
                start <= match.start() and match.end() <= end for start, end in allowed_spans
            ):
                continue
            line_num = content[: match.start()].count("\n") + 1
            issues.append(
                f"[FAIL] {path}:{line_num} contains forbidden operational text: {match.group()}"
            )

    for pattern in WARN_PATTERNS:
        matches = pattern.findall(content)
        for match in matches:
            level = "FAIL" if strict_warn else "WARN"
            line_num = _find_line(content, match)
            issues.append(f"[{level}] {path}:{line_num} contains vague conditional text: {match}")

    return issues


def _find_line(content: str, match: str) -> int:
    idx = content.find(match)
    if idx < 0:
        return 0
    return content[:idx].count("\n") + 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict-warn", action="store_true")
    parser.add_argument(
        "paths", nargs="*", type=Path, help="Explicit files/directories; default: project surfaces"
    )
    options = parser.parse_args(argv)

    paths = set()
    if options.paths:
        for path in options.paths:
            if path.is_dir():
                paths.update(
                    item for item in path.rglob("*") if item.suffix in {".py", ".js", ".html"}
                )
            else:
                paths.add(path)
    else:
        for pattern in SCAN_GLOBS:
            paths.update(ROOT.glob(pattern))

    issues: list[str] = []
    for file_path in sorted(paths):
        issues.extend(scan_file(file_path, strict_warn=options.strict_warn))

    if issues:
        for issue in issues:
            print(issue)

    failures = sum(1 for issue in issues if issue.startswith("[FAIL]"))
    warnings = sum(1 for issue in issues if issue.startswith("[WARN]"))

    print(f"\n{failures} failures, {warnings} warnings")
    return 1 if failures > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
