"""Frozen SQLite baseline and checked, offline upgrades for the desktop app.

Legacy Alembic history remains untouched. A new journal records only completed,
transactional upgrades, never a guessed stamp. Existing facts are not rewritten.
"""

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from importlib.resources import files
from pathlib import Path

VERSION = "sqlite-20261019-v1"
RESOURCE_SHA256 = "7c023c300bf9f2a48bf63fb8e8230985e33ff514ad18612bddf81ea36e61e21e"
JOURNAL = "app_schema_migrations"
JOURNAL_DDL = f"""CREATE TABLE {JOURNAL} (
    version TEXT NOT NULL PRIMARY KEY,
    resource_sha256 TEXT NOT NULL,
    applied_at_ms INTEGER NOT NULL,
    source_profile TEXT NOT NULL,
    legacy_revisions_json TEXT NOT NULL
)"""
LEGACY_MISSING = {
    "0015_research_readiness": {
        "volatility_research_snapshots",
        "volatility_feature_observations",
    },
    "0012_volatility_research_shadow": {
        "gold_policy_versions",
        "gold_execution_events",
        "supply_event_calendar_nodes",
    },
}


def baseline():
    raw = files("app").joinpath("db/migrations/sqlite_20261019_v1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != RESOURCE_SHA256:
        raise ValueError("sqlite_migration_resource_checksum_mismatch")
    resource = json.loads(raw)
    if resource["version"] != VERSION:
        raise ValueError("sqlite_migration_resource_version_mismatch")
    return resource


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def declared_type(value):
    kind = value.upper().split("(", 1)[0].strip()
    return "TEXT" if kind in {"VARCHAR", "CHAR", "TEXT"} else kind


def default_value(value):
    # SQLite adds optional outer parentheses around constant defaults. Preserve
    # string case and contents; CURRENT_TIMESTAMP is the only function here.
    if value is None:
        return None
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value


def columns(connection, table):
    return {
        row[1]: (declared_type(row[2]), bool(row[3]), default_value(row[4]), row[5], row[6])
        for row in connection.execute(f"PRAGMA table_xinfo({quoted(table)})")
    }


def indexes(connection, table):
    result = {}
    for row in connection.execute(f"PRAGMA index_list({quoted(table)})"):
        name = row[1]
        keys = [
            (key[2], key[3], key[4])
            for key in connection.execute(f"PRAGMA index_xinfo({quoted(name)})")
            if key[5]
        ]
        ddl = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
        ).fetchone()[0]
        # Expressions have no column name in xinfo. Compare their SQL too so a
        # JSON path/predicate with different case can never pass as equivalent.
        expression_sql = " ".join((ddl or "").split()) if any(k[0] is None for k in keys) else None
        predicate = re.split(r"\bWHERE\b", ddl or "", maxsplit=1, flags=re.I)
        result[name] = {
            "signature": (
                bool(row[2]),
                keys,
                bool(row[4]),
                expression_sql,
                " ".join(predicate[1].split()) if len(predicate) > 1 else None,
            ),
            "unique_columns": tuple(k[0] for k in keys) if row[2] and not row[4] else None,
        }
    return result


def foreign_keys(connection, table):
    # Group composite keys by SQLite's FK id; group ids themselves are arbitrary.
    groups = {}
    for row in connection.execute(f"PRAGMA foreign_key_list({quoted(table)})"):
        groups.setdefault(row[0], []).append(tuple(row[1:]))
    return sorted(tuple(sorted(group)) for group in groups.values())


def reference_database(resource):
    reference = sqlite3.connect(":memory:")
    try:
        for statement in resource["tables"].values():
            reference.execute(statement)
        for statement in resource["indexes"].values():
            reference.execute(statement)
        reference.execute(JOURNAL_DDL)
    except BaseException:
        reference.close()
        raise
    return reference


def inspect_schema(connection, reference, resource):
    tables = {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not row[0].startswith("sqlite_")
    }
    revisions = []
    conflicts = []
    if "alembic_version" in tables:
        revisions = sorted(
            row[0] for row in connection.execute("SELECT version_num FROM alembic_version")
        )
    known = set(resource["tables"])
    missing_tables = sorted(known - tables)
    business_tables = tables - {JOURNAL, "alembic_version"}
    profile = "empty" if not business_tables else "unversioned_current"
    if revisions:
        profile = revisions[0] if len(revisions) == 1 else "multiple_legacy_heads"
        if profile not in LEGACY_MISSING:
            conflicts.append("unsupported_legacy_revision")
        elif set(missing_tables) - LEGACY_MISSING[profile]:
            conflicts.append("legacy_schema_missing_required_tables")
    elif business_tables and missing_tables:
        conflicts.append("unversioned_partial_schema")

    all_names = {
        row[0]: row[1] for row in connection.execute("SELECT name,type FROM sqlite_master")
    }
    missing_indexes = []
    for table in resource["tables"]:
        if table not in tables:
            if table in all_names:
                conflicts.append(f"table_name_conflict:{table}")
            missing_indexes.extend(
                name for name in indexes(reference, table) if name in resource["indexes"]
            )
            continue
        expected, actual = columns(reference, table), columns(connection, table)
        for name in actual.keys() - expected.keys():
            definition = actual[name]
            if definition[1] and definition[2] is None and definition[4] == 0:
                conflicts.append(f"extra_required_column:{table}.{name}")
        for name, definition in expected.items():
            if name not in actual:
                conflicts.append(f"missing_column:{table}.{name}")
                continue
            if actual[name] != definition:
                code = "column_definition_conflict"
                if (
                    name in resource["exact_numeric_columns"].get(table, [])
                    and actual[name][0] != "TEXT"
                ):
                    code = "exact_numeric_storage_required"
                conflicts.append(f"{code}:{table}.{name}")
        expected_pk = sorted((value[3], key) for key, value in expected.items() if value[3])
        actual_pk = sorted((value[3], key) for key, value in actual.items() if value[3])
        if expected_pk != actual_pk:
            conflicts.append(f"primary_key_conflict:{table}")
        if foreign_keys(connection, table) != foreign_keys(reference, table):
            conflicts.append(f"foreign_key_conflict:{table}")
        expected_indexes, actual_indexes = indexes(reference, table), indexes(connection, table)
        actual_unique = {item["unique_columns"] for item in actual_indexes.values()}
        for name, item in expected_indexes.items():
            if (
                item["unique_columns"]
                and item["unique_columns"] not in actual_unique
                and name not in resource["indexes"]
            ):
                conflicts.append(f"unique_constraint_missing:{table}:{name}")
            if name not in resource["indexes"]:
                continue
            if name not in actual_indexes:
                missing_indexes.append(name)
                if name in all_names:
                    conflicts.append(f"index_name_conflict:{name}")
            elif item["signature"] != actual_indexes[name]["signature"]:
                conflicts.append(f"index_definition_conflict:{name}")

    journal_rows = []
    if JOURNAL in tables:
        if columns(connection, JOURNAL) != columns(reference, JOURNAL):
            conflicts.append("migration_journal_schema_conflict")
        else:
            journal_rows = connection.execute(
                f"SELECT version,resource_sha256 FROM {JOURNAL} ORDER BY version"
            ).fetchall()
            if journal_rows != [(VERSION, RESOURCE_SHA256)]:
                conflicts.append("migration_journal_version_or_checksum_conflict")
            elif missing_tables or missing_indexes:
                conflicts.append("versioned_schema_drift")
    elif JOURNAL in all_names:
        conflicts.append("migration_journal_name_conflict")
    return {
        "version": VERSION,
        "resource_sha256": RESOURCE_SHA256,
        "profile": profile,
        "legacy_revisions": revisions,
        "missing_tables": missing_tables,
        "missing_indexes": sorted(set(missing_indexes)),
        "preserved_extra_tables": sorted(tables - known - {JOURNAL, "alembic_version"}),
        "conflicts": sorted(set(conflicts)),
        "status": "blocked" if conflicts else "ready" if journal_rows else "migration_required",
    }


def apply_baseline(connection, reference, resource, before, *, source_profile=None):
    """Apply verified DDL on the caller's transaction; never commit or reconnect.

    Precision upgrades need archival, table copying and this journal to share a
    single transaction. A second connection would contend with that writer.
    """
    if before["conflicts"] or before["status"] == "ready":
        raise ValueError("sqlite_baseline_apply_requires_compatible_unversioned_schema")
    for table in resource["tables"]:
        if table in before["missing_tables"]:
            connection.execute(resource["tables"][table])
    for name in before["missing_indexes"]:
        connection.execute(resource["indexes"][name])
    connection.execute(JOURNAL_DDL)
    connection.execute(
        f"INSERT INTO {JOURNAL} VALUES(?,?,?,?,?)",
        (
            VERSION,
            RESOURCE_SHA256,
            time.time_ns() // 1_000_000,
            source_profile or before["profile"],
            json.dumps(before["legacy_revisions"]),
        ),
    )
    after = inspect_schema(connection, reference, resource)
    if after["status"] != "ready":
        raise ValueError("sqlite_migration_postcondition_failed")
    return after


def migrate(database, *, apply=False, initialize=False):
    """Read-only by default; apply is one offline BEGIN IMMEDIATE transaction.

    Initialization requires a new path and explicit apply. An existing NUMERIC
    affinity conflict is never silently cast/rebuilt: old binary rounding cannot
    be undone, and original historical rows must survive any precision migration.
    """
    resource = baseline()
    path = Path(database).resolve()
    created = False
    if initialize:
        if not apply:
            raise ValueError("initialize_requires_apply")
        with path.open("xb"):
            created = True
    else:
        path = path.resolve(strict=True)
    try:
        with (
            closing(reference_database(resource)) as reference,
            closing(
                sqlite3.connect(
                    path.as_uri() + ("?mode=rw" if apply else "?mode=ro"),
                    uri=True,
                    timeout=30,
                )
            ) as connection,
        ):
            connection.execute("PRAGMA foreign_keys=ON")
            if not apply:
                connection.execute("PRAGMA query_only=ON")
            # Freeze preflight and DDL under the same write transaction. DDL in
            # Python's legacy SQLite driver mode otherwise commits independently.
            connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            try:
                before = inspect_schema(connection, reference, resource)
                if not apply or before["conflicts"] or before["status"] == "ready":
                    connection.rollback()
                    return {"applied": False, "before": before, "after": before}
                after = apply_baseline(connection, reference, resource, before)
                connection.commit()
                return {"applied": True, "before": before, "after": after}
            except BaseException:
                connection.rollback()
                raise
    except BaseException:
        if created:
            path.unlink()
        raise
