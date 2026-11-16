"""Audit/apply the SQLite research index upgrade without stamping legacy Alembic.

Default is read-only. Stop the application before --apply on an existing file.
No facts, caches, archives, unknown indexes or Alembic versions are modified.
"""

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import URL, create_engine
from sqlalchemy.schema import CreateIndex

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.research_schema import (  # noqa: E402
    RESEARCH_INDEX_VERSION,
    ensure_research_indexes,
    normalize_research_ddl,
)
from app.db.models.eventing import RESEARCH_QUERY_INDEXES  # noqa: E402


def status(connection):
    rows = dict(
        connection.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='event_store'"
        ).all()
    )

    return {
        index.name: "missing"
        if index.name not in rows
        else (
            "ready"
            if normalize_research_ddl(rows[index.name] or "")
            == normalize_research_ddl(str(CreateIndex(index).compile(connection)))
            else "conflicting_definition"
        )
        for index in RESEARCH_QUERY_INDEXES
    }


def migrate(database, *, apply=False):
    path = Path(database).resolve(strict=True)
    # mode=rw prevents accidental file creation; --apply requires this exact
    # SQLite file. Read-only audits cannot change WAL mode or run schema hooks.
    url = URL.create(
        "sqlite", database=path.as_uri(), query={"mode": "rw" if apply else "ro", "uri": "true"}
    )
    engine = create_engine(url, connect_args={"timeout": 30})
    try:
        with engine.begin() as connection:
            if (
                connection.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='event_store'"
                ).first()
                is None
            ):
                raise ValueError("research_event_store_missing")
            before = status(connection)
            if apply:
                ensure_research_indexes(connection)
            after = status(connection)
        return {
            "version": RESEARCH_INDEX_VERSION,
            "applied": apply,
            "before": before,
            "after": after,
        }
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = migrate(args.database, apply=args.apply)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 0 if all(v == "ready" for v in result["after"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
