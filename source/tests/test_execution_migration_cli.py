"""The operator command stays read-only unless explicitly asked to apply."""

import hashlib
import json

from app.core import sqlite_migrations
from scripts.migrate_execution_ledger import main


def test_cli_inspects_then_applies_only_an_explicit_empty_baseline(tmp_path, capsys):
    path = tmp_path / "empty.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert main(["--database", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "migration_required"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert main(["--database", str(path), "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["applied"] is True
    assert main(["--database", str(path), "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["applied"] is False


def test_cli_missing_database_reports_blocked_without_creating_it(tmp_path, capsys):
    path = tmp_path / "missing.db"
    assert main(["--database", str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert not path.exists()
