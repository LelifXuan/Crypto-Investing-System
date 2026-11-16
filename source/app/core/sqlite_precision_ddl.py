"""Narrow, token-aware edits to existing DDL; unrelated definitions survive."""

import re
from dataclasses import dataclass

from app.core.sqlite_migrations import quoted

LEXER = re.compile(
    r"--[^\n]*(?:\n|$)|/\*[\s\S]*?\*/|"
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|"
    r"[A-Za-z_][A-Za-z0-9_$]*|[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?|[^\s]"
)


@dataclass(frozen=True)
class Token:
    value: str
    start: int
    end: int


def tokens(sql):
    result = []
    for match in LEXER.finditer(sql):
        value = match.group()
        if value.startswith(("--", "/*")):
            continue
        if value[0] in "\"'`[":
            marker = value[0]
            value = value[1:-1].replace(marker * 2, marker)
        result.append(Token(value, match.start(), match.end()))
    return result


def table_parts(sql, table):
    items = tokens(sql)
    opening = next((i for i, token in enumerate(items) if token.value == "("), None)
    if opening is None or [t.value.upper() for t in items[:2]] != ["CREATE", "TABLE"]:
        raise ValueError(f"unsupported_precision_table_ddl:{table}")
    name = items[opening - 1]
    if name.value != table or any(t.value == "." for t in items[:opening]):
        raise ValueError(f"unsupported_precision_table_name:{table}")
    depth, begin, parts, closing = 1, items[opening].end, [], None
    for item in items[opening + 1 :]:
        # Parentheses inside quoted tokens must not become SQL punctuation.
        raw = sql[item.start : item.end]
        if raw == "(":
            depth += 1
        elif raw == ")":
            depth -= 1
            if depth == 0:
                parts.append(sql[begin : item.start])
                closing = item
                break
        elif raw == "," and depth == 1:
            parts.append(sql[begin : item.start])
            begin = item.end
    if closing is None or sql[closing.end :].strip().rstrip(";").strip():
        raise ValueError(f"unsupported_precision_table_options:{table}")
    return name, items[opening], closing, parts


def top_level(sql):
    result, depth = [], 0
    for item in tokens(sql):
        raw = sql[item.start : item.end]
        if raw == ")":
            depth -= 1
        if depth == 0:
            result.append(item)
        if raw == "(":
            depth += 1
    return result


def edit_column(sql, *, numeric=False, constraint=None):
    items = tokens(sql)
    replacements = []
    if numeric:
        if len(items) < 2 or items[1].value.upper() != "NUMERIC":
            raise ValueError("unsupported_legacy_precision_type")
        end = items[1].end
        if len(items) > 2 and sql[items[2].start : items[2].end] == "(":
            end = next(item.end for item in items[3:] if sql[item.start : item.end] == ")")
        replacements.append((items[1].start, end, "VARCHAR(96)"))
    outer = top_level(sql)
    if constraint == "drop_default_zero":
        defaults = [i for i, item in enumerate(outer) if item.value.upper() == "DEFAULT"]
        if len(defaults) != 1 or outer[defaults[0] + 1].value != "0":
            raise ValueError("unsupported_precision_default")
        first = defaults[0]
        replacements.append((outer[first].start, outer[first + 1].end, ""))
    elif constraint == "drop_not_null":
        pairs = [
            (a, b)
            for a, b in zip(outer, outer[1:], strict=False)
            if a.value.upper() == "NOT" and b.value.upper() == "NULL"
        ]
        if len(pairs) != 1:
            raise ValueError("unsupported_precision_nullable_constraint")
        replacements.append((pairs[0][0].start, pairs[0][1].end, ""))
    elif constraint == "set_not_null":
        sql += " NOT NULL"
    for start, end, value in sorted(replacements, reverse=True):
        sql = sql[:start] + value + sql[end:]
    return sql


def revised_table(sql, table, numeric_columns, constraints, *, target=None):
    name, opening, closing, parts = table_parts(sql, table)
    seen = set()
    revised = []
    for part in parts:
        items = tokens(part)
        column = items[0].value if items else None
        if column in numeric_columns or column in constraints:
            seen.add(column)
            revised.append(
                edit_column(
                    part,
                    numeric=column in numeric_columns,
                    constraint=constraints.get(column),
                )
            )
        else:
            revised.append(part)
    if seen != set(numeric_columns) | set(constraints):
        raise ValueError(f"precision_column_ddl_not_found:{table}")
    prefix = sql[: name.start] + quoted(target or table) + sql[name.end : opening.end]
    return prefix + ",".join(revised) + sql[closing.start :]


def reject_numeric_dependencies(connection, table, numeric_columns, ddl, objects):
    """Unknown numerical SQL must be reviewed, not silently changed to TEXT order.

    Plain unknown indexes/triggers/views using other columns are preserved. Raw
    SELECT * projections are allowed, but explicit uses of converted columns in
    dependent SQL, generated fields and CHECKs fail before any live DDL.
    """
    names = {name.lower() for name in numeric_columns}
    for row in connection.execute(f"PRAGMA table_xinfo({quoted(table)})"):
        if row[6]:
            raise ValueError(f"precision_generated_column_requires_review:{table}")
    items = tokens(ddl)
    for index, item in enumerate(items):
        if ddl[item.start : item.end].upper() != "CHECK":
            continue
        depth, expression = 0, []
        for token in items[index + 1 :]:
            raw = ddl[token.start : token.end]
            depth += raw == "("
            depth -= raw == ")"
            expression.append(token.value.lower())
            if depth == 0:
                break
        if names & set(expression):
            raise ValueError(f"precision_check_constraint_requires_review:{table}")
    for kind, name, owner, sql in objects:
        if kind not in {"index", "view", "trigger"}:
            continue
        identifiers = {item.value.lower() for item in tokens(sql)}
        if names & identifiers and (owner == table or table.lower() in identifiers):
            raise ValueError(f"precision_numeric_dependency_requires_review:{name}")
