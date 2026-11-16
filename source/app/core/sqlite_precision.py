"""Offline, recoverable conversion of recognized legacy SQLite precision.

All original rows are archived with SQLite types before table replacement. REAL
values keep their original IEEE754 bits; conversion preserves current Decimal
read semantics, not the irrecoverably lost original financial decimal input.
"""

import hashlib
import logging
import re
import sqlite3
import time
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.core import sqlite_migrations as schema
from app.core import sqlite_precision_archive as archive
from app.core.sqlite_precision_ddl import reject_numeric_dependencies, revised_table

logger = logging.getLogger(__name__)
CONSTRAINT_RULES = {
    "market_events": {"is_frozen": "drop_default_zero"},
    "supply_event_calendar_nodes": {
        "created_at": "set_not_null",
        "snapshot_id": "drop_not_null",
        "source_event_id": "drop_not_null",
    },
}


def checkpoint(phase, table=None):
    logger.info("precision phase=%s table=%s", phase, table or "-")


def objects(connection):
    return [
        list(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type='table' DESC,type,name"
        )
    ]


def rowid_alias(connection, table):
    names = {
        row[1].lower() for row in connection.execute(f"PRAGMA table_xinfo({schema.quoted(table)})")
    }
    for name in ("rowid", "_rowid_", "oid"):
        if name not in names:
            return name
    raise ValueError(f"precision_physical_rowid_shadowed:{table}")


def records(connection, table, columns, alias):
    selected = ",".join(schema.quoted(name) for name in [alias, *columns])
    return connection.execute(
        f"SELECT {selected} FROM {schema.quoted(table)} ORDER BY {schema.quoted(alias)}"
    )


def protected_fingerprint(connection, table, *, exclude_archives=False):
    alias = rowid_alias(connection, table)
    where = " WHERE event_type NOT IN (?,?)" if exclude_archives else ""
    parameters = (archive.CHUNK_EVENT, archive.MANIFEST_EVENT) if exclude_archives else ()
    sha, count = hashlib.sha256(), 0
    for row in connection.execute(
        f"SELECT {schema.quoted(alias)},* FROM {schema.quoted(table)}{where} "
        f"ORDER BY {schema.quoted(alias)}",
        parameters,
    ):
        sha.update(archive.row_bytes(row[0], row[1:]))
        count += 1
    return {"rows": count, "sha256": sha.hexdigest()}


def foreign_keys_clean(connection):
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("precision_foreign_key_violation")


def build_plan(connection, reference, resource, before):
    if before["profile"] not in {*schema.LEGACY_MISSING, "unversioned_current"}:
        raise ValueError("precision_source_profile_unsupported")
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?",
        (schema.JOURNAL,),
    ).fetchone():
        raise ValueError("precision_versioned_schema_drift")
    if connection.execute(
        "SELECT 1 FROM event_store WHERE event_type IN (?,?) LIMIT 1",
        (archive.CHUNK_EVENT, archive.MANIFEST_EVENT),
    ).fetchone():
        raise ValueError("precision_partial_archive_conflict")
    source_objects = objects(connection)
    table_sql = {name: sql for kind, name, _, sql in source_objects if kind == "table"}
    numeric, constraints, allowed = {}, {}, set()
    for table, names in resource["exact_numeric_columns"].items():
        if table not in table_sql:
            continue
        actual = schema.columns(connection, table)
        for name in names:
            if name in actual and actual[name][0] != "TEXT":
                if actual[name][0] != "NUMERIC":
                    raise ValueError(f"precision_source_numeric_type_unsupported:{table}.{name}")
                numeric.setdefault(table, []).append(name)
                allowed.add(f"exact_numeric_storage_required:{table}.{name}")
    for table, rules in CONSTRAINT_RULES.items():
        if table not in table_sql:
            continue
        actual, expected = schema.columns(connection, table), schema.columns(reference, table)
        for name, rule in rules.items():
            if name not in actual or actual[name] == expected[name]:
                continue
            fixed = list(actual[name])
            if rule == "drop_default_zero" and fixed[2] == "0":
                fixed[2] = None
            elif rule in {"drop_not_null", "set_not_null"}:
                fixed[1] = rule == "set_not_null"
            if tuple(fixed) != expected[name]:
                raise ValueError(f"precision_constraint_source_unsupported:{table}.{name}")
            constraints.setdefault(table, {})[name] = rule
            allowed.add(f"column_definition_conflict:{table}.{name}")
    if set(before["conflicts"]) - allowed:
        raise ValueError("precision_source_has_unrecognized_schema_conflicts")
    changed = sorted(set(numeric) | set(constraints))
    if not changed:
        raise ValueError("precision_no_conversion_needed_use_baseline_tool")
    plans = []
    for table in changed:
        fields = [
            row[1] for row in connection.execute(f"PRAGMA table_xinfo({schema.quoted(table)})")
        ]
        numeric_fields, rules = numeric.get(table, []), constraints.get(table, {})
        reject_numeric_dependencies(
            connection, table, numeric_fields, table_sql[table], source_objects
        )
        temp = f"__precision_v1_{table}"
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (temp,)).fetchone():
            raise ValueError("precision_temporary_name_conflict")
        alias = rowid_alias(connection, table)
        # Reject WITHOUT ROWID and shadowed aliases during read-only planning.
        connection.execute(f"SELECT {schema.quoted(alias)} FROM {schema.quoted(table)} LIMIT 0")
        sequence = None
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'"
        ).fetchone():
            row = connection.execute(
                "SELECT seq FROM sqlite_sequence WHERE name=?", (table,)
            ).fetchone()
            sequence = row[0] if row else None
        plans.append(
            {
                "table": table,
                "columns": fields,
                "rowid_alias": alias,
                "numeric_columns": numeric_fields,
                "constraints": rules,
                "sequence": sequence,
                "source_ddl": table_sql[table],
                "target_ddl": revised_table(table_sql[table], table, numeric_fields, rules),
                "temporary_ddl": revised_table(
                    table_sql[table], table, numeric_fields, rules, target=temp
                ),
                "temporary_table": temp,
            }
        )
    # Rehearse structure only. No production row is copied to this memory DB.
    replacements = {plan["table"]: plan["target_ddl"] for plan in plans}
    with closing(sqlite3.connect(":memory:")) as simulated:
        for kind, name, _, sql in source_objects:
            simulated.execute(replacements.get(name, sql) if kind == "table" else sql)
        for revision in before["legacy_revisions"]:
            simulated.execute("INSERT INTO alembic_version VALUES(?)", (revision,))
        checked = schema.inspect_schema(simulated, reference, resource)
        if checked["conflicts"]:
            raise ValueError("precision_target_schema_incompatible")
    foreign_keys_clean(connection)
    return {
        "source_schema": source_objects,
        "source_schema_sha256": archive.digest(source_objects),
        "tables": plans,
        "source_profile": before["profile"],
        "legacy_revisions": before["legacy_revisions"],
    }


def converted_values(plan, rowid, values):
    converted = list(values)
    for index, name in enumerate(plan["columns"]):
        value = values[index]
        if plan["constraints"].get(name) == "set_not_null" and value is None:
            raise ValueError(f"precision_required_value_missing:{plan['table']}.{name}:{rowid}")
        if name not in plan["numeric_columns"] or value is None:
            continue
        try:
            decimal = Decimal(str(value))
            if not decimal.is_finite():
                raise ValueError("nonfinite")
            if abs(decimal.adjusted()) > 1000:
                raise ValueError("oversized")
            converted[index] = format(decimal, "f")
        except (InvalidOperation, ValueError):
            raise ValueError(f"precision_invalid_decimal:{plan['table']}.{name}:{rowid}") from None
    return tuple(converted)


def scan_table(connection, plan, *, writer=None, target=None):
    original, expected, count, size = hashlib.sha256(), hashlib.sha256(), 0, 0
    selected = [plan["rowid_alias"], *plan["columns"]]
    statement = (
        f"INSERT INTO {schema.quoted(target)}({','.join(map(schema.quoted, selected))}) "
        f"VALUES({','.join('?' for _ in selected)})"
        if target
        else None
    )
    for row in records(connection, plan["table"], plan["columns"], plan["rowid_alias"]):
        rowid, values = row[0], row[1:]
        line = archive.row_bytes(rowid, values)
        if len(line) > archive.MAX_RAW:
            raise ValueError(f"precision_archive_row_too_large:{plan['table']}")
        new_values = converted_values(plan, rowid, values)
        original.update(line)
        expected.update(archive.row_bytes(rowid, new_values))
        size += len(line)
        count += 1
        if count % 10_000 == 0:
            logger.info("precision scanning table=%s rows=%d", plan["table"], count)
        if writer:
            writer.write(line)
            connection.execute(statement, (rowid, *new_values))
    if writer:
        writer.flush()
    return {
        "table": plan["table"],
        "rows": count,
        "raw_bytes": size,
        "source_sha256": original.hexdigest(),
        "target_sha256": expected.hexdigest(),
    }


def plan_identity(plan, statistics):
    return archive.plan_identity(plan["source_schema_sha256"], plan["tables"], statistics)


def target_verified(connection, plan, statistics):
    sha, count = hashlib.sha256(), 0
    for row in records(connection, plan["temporary_table"], plan["columns"], plan["rowid_alias"]):
        sha.update(archive.row_bytes(row[0], row[1:]))
        count += 1
    if count != statistics["rows"] or sha.hexdigest() != statistics["target_sha256"]:
        raise ValueError(f"precision_target_values_mismatch:{plan['table']}")


def apply_conversion(connection, reference, resource, before, plan, expected_plan_id):
    at_ms = time.time_ns() // 1_000_000
    migration_id = f"sqlite-precision:{expected_plan_id}"
    protected = {
        name: protected_fingerprint(connection, name)
        for name in ("event_store", "event_outbox", "alembic_version")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
    }
    # Suspend all triggers/views inside the same transaction. No copy INSERT may
    # fire an old audit trigger, and temporary missing parents must not break views.
    for kind, name, _, _ in plan["source_schema"]:
        if kind in {"trigger", "view"}:
            connection.execute(f"DROP {kind.upper()} {schema.quoted(name)}")
    statistics, tables = [], []
    for entry in plan["tables"]:
        table, temp = entry["table"], entry["temporary_table"]
        connection.execute(entry["temporary_ddl"])
        writer = archive.RowArchive(connection, migration_id, table, at_ms, checkpoint)
        stats = scan_table(connection, entry, writer=writer, target=temp)
        target_verified(connection, entry, stats)
        checkpoint("target_verified", table)
        connection.execute(f"DROP TABLE {schema.quoted(table)}")
        checkpoint("old_table_dropped", table)
        connection.execute(f"ALTER TABLE {schema.quoted(temp)} RENAME TO {schema.quoted(table)}")
        if entry["sequence"] is not None:
            connection.execute(
                "UPDATE sqlite_sequence SET seq=? WHERE name=?", (entry["sequence"], table)
            )
        checkpoint("table_replaced", table)
        statistics.append(stats)
        tables.append({**entry, **stats, "chunks": writer.chunks})
    if plan_identity(plan, statistics) != expected_plan_id:
        raise ValueError("precision_source_plan_changed")
    # Only indexes on rebuilt tables were dropped by SQLite. Preserve all their
    # original definitions, including unknown non-numeric indexes.
    replaced = {entry["table"] for entry in plan["tables"]}
    for kind, _, owner, sql in plan["source_schema"]:
        if kind in {"view", "trigger"} or kind == "index" and owner in replaced:
            connection.execute(sql)
    compatible = schema.inspect_schema(connection, reference, resource)
    after = schema.apply_baseline(
        connection,
        reference,
        resource,
        compatible,
        source_profile=before["profile"] + "/" + archive.VERSION,
    )
    checkpoint("baseline_applied")
    foreign_keys_clean(connection)
    for name, expected in protected.items():
        actual = protected_fingerprint(connection, name, exclude_archives=name == "event_store")
        if actual != expected:
            raise ValueError(f"precision_protected_facts_changed:{name}")
    document = {
        "formula_version": archive.VERSION,
        "plan_id": expected_plan_id,
        "baseline_sha256": schema.RESOURCE_SHA256,
        "applied_at_ms": at_ms,
        "source_profile": before["profile"],
        "legacy_revisions": before["legacy_revisions"],
        "source_schema": plan["source_schema"],
        "source_schema_sha256": plan["source_schema_sha256"],
        "tables": tables,
        "protected_facts": protected,
        "precision_origin": "legacy_sqlite_storage_original_decimal_not_recoverable",
        "conversion": "Decimal(str(original_value)), fixed decimal text, no new rounding",
    }
    document["manifest_sha256"] = archive.digest(document)
    append_id = migration_id + ":manifest"
    archive.append_event(connection, append_id, archive.MANIFEST_EVENT, document, at_ms)
    restored = archive.verify_archive(connection)
    checkpoint("archive_verified")
    return {
        "applied": True,
        "status": "ready",
        "before": before,
        "after": after,
        "plan_id": expected_plan_id,
        "tables": statistics,
        "archive": restored,
    }


def migrate_precision(
    database, *, apply=False, deep_check=False, expected_plan_id=None, verify_archive=False
):
    path = Path(database).resolve(strict=True)
    resource = schema.baseline()
    with (
        closing(schema.reference_database(resource)) as reference,
        closing(
            sqlite3.connect(
                path.as_uri() + ("?mode=rw" if apply else "?mode=ro"),
                uri=True,
                timeout=30,
            )
        ) as connection,
    ):
        # SQLite requires this before BEGIN. Atomic table replacement must not
        # cascade-delete child facts; FK checks run both before and before commit.
        connection.execute("PRAGMA foreign_keys=OFF")
        if not apply:
            connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        try:
            before = schema.inspect_schema(connection, reference, resource)
            if verify_archive:
                if apply:
                    raise ValueError("archive_verification_is_read_only")
                result = archive.verify_archive(connection)
                connection.rollback()
                return {"applied": False, "status": result["status"], "archive": result}
            if before["status"] == "ready":
                existing = archive.manifest(connection)
                connection.rollback()
                return {
                    "applied": False,
                    "status": "ready",
                    "plan_id": existing["plan_id"] if existing else None,
                }
            plan = build_plan(connection, reference, resource, before)
            if apply:
                if not isinstance(expected_plan_id, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", expected_plan_id
                ):
                    raise ValueError("precision_apply_requires_deep_check_plan_id")
                result = apply_conversion(
                    connection, reference, resource, before, plan, expected_plan_id
                )
                checkpoint("before_commit")
                connection.commit()
                return result
            statistics = []
            if deep_check:
                for entry in plan["tables"]:
                    statistics.append(scan_table(connection, entry))
                    checkpoint("audit_table", entry["table"])
            connection.rollback()
            return {
                "applied": False,
                "status": "migration_required",
                "before": before,
                "source_schema_sha256": plan["source_schema_sha256"],
                "plan_id": plan_identity(plan, statistics) if deep_check else None,
                "data_checked": deep_check,
                "tables": statistics
                if deep_check
                else [
                    {
                        "table": entry["table"],
                        "numeric_columns": entry["numeric_columns"],
                        "constraints": entry["constraints"],
                    }
                    for entry in plan["tables"]
                ],
            }
        except BaseException:
            connection.rollback()
            raise
