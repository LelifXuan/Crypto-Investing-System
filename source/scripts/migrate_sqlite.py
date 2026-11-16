"""Audit or upgrade an explicitly named SQLite database while the app is stopped."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.sqlite_migrations import migrate  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--initialize", action="store_true", help="Create a new path; requires --apply"
    )
    args = parser.parse_args()
    try:
        report = migrate(args.database, apply=args.apply, initialize=args.initialize)
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["after"]["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
