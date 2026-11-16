"""Inspect immutable equity reports storage; --apply performs its checked offline migration.

Stop the managed backend before applying. Requires the application baseline and
execution ledger to be ready; never applies those prerequisites automatically.
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv=None):
    from app.core.execution_equity_report_schema import migrate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args(argv)
    try:
        result = migrate(options.database, apply=options.apply)
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps(dict(status="blocked", error=str(error)), ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
