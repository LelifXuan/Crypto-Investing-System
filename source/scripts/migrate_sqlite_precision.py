"""Audit/apply legacy precision offline; the original row archive is never deleted."""

import argparse
import json
import logging
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.sqlite_precision import migrate_precision  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--deep-check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-id", help="ID from the prior deep check; source changes roll back")
    parser.add_argument("--verify-archive", action="store_true")
    parser.add_argument(
        "--report", type=Path, help="Exclusive-create metadata report, no raw values"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        # A report-path conflict must be discovered before a database commit.
        with ExitStack() as stack:
            stream = (
                stack.enter_context(args.report.open("x", encoding="utf-8"))
                if args.report
                else None
            )
            result = migrate_precision(
                args.database,
                apply=args.apply,
                deep_check=args.deep_check,
                expected_plan_id=args.plan_id,
                verify_archive=args.verify_archive,
            )
            text = json.dumps(result, indent=2)
            if stream:
                stream.write(text)
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.exit(1, f"{exc}\n")
    print(text)
    return 0 if result["status"] in {"ready", "verified"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
