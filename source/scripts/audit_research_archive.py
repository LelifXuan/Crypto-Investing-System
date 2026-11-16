"""Read-only reference/capacity inventory. No delete, repair or migration option."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.research_archive_inventory import inventory_archive  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--documents", type=Path, required=True)
    args = parser.parse_args()
    try:
        inventory = inventory_archive(args.database, args.documents)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "error_code": "research_archive_audit_unavailable",
                    "error_type": type(exc).__name__,
                }
            )
        )
        return 2
    print(inventory.model_dump_json(indent=2))
    return 0 if inventory.status == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
