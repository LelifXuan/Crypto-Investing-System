"""Persistent refresh state must release SQLite handles without relying on GC."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from app.schemas.refresh import RefreshReceipt
from app.services.refresh_jobs import RefreshJobService


@pytest.mark.parametrize("phase", ["initialize", "persist"])
@pytest.mark.parametrize("fail", [False, True])
def test_refresh_state_connection_closes_after_transaction(tmp_path, monkeypatch, phase, fail):
    path = tmp_path / "refresh_jobs.sqlite3"
    service = RefreshJobService(state_path=path) if phase == "persist" else None
    connections = []

    class TrackedConnection(sqlite3.Connection):
        closed = False
        transaction_at_close = None

        def execute(self, statement, *args, **kwargs):
            result = super().execute(statement, *args, **kwargs)
            trigger = "CREATE TABLE" if phase == "initialize" else "INSERT INTO"
            if fail and trigger in statement:
                raise sqlite3.OperationalError("controlled state persistence failure")
            return result

        def close(self):
            self.transaction_at_close = self.in_transaction
            super().close()
            self.closed = True

    def connect(self):
        connection = sqlite3.connect(self._state_path, factory=TrackedConnection)
        connections.append(connection)
        return connection

    monkeypatch.setattr(RefreshJobService, "_connect", connect)
    receipt = RefreshReceipt(
        job_id="owned-job", scope="research", status="queued", created_at=datetime.now(timezone.utc)
    )

    def operation():
        if phase == "initialize":
            RefreshJobService(state_path=path)
        else:
            service._persist(receipt, "research:ETH")

    try:
        if fail:
            with pytest.raises(sqlite3.OperationalError, match="controlled"):
                operation()
        else:
            operation()
        assert len(connections) == 1
        connection = connections[0]  # Retain a strong reference: GC cannot close it for us.
        assert connection.closed
        assert connection.transaction_at_close is False
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
        if phase == "persist":
            with closing(sqlite3.connect(path)) as check:
                rows = check.execute("SELECT job_id FROM refresh_jobs").fetchall()
            assert rows == ([] if fail else [("owned-job",)])
    finally:
        for connection in connections:
            if not connection.closed:
                connection.close()
