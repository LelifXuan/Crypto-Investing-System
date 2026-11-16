import json
import sqlite3
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine

from app.db.models.eventing import EventStore
from app.services.local_price_archive import (
    CHUNK_EVENT,
    MANIFEST_EVENT,
    archive_connection,
    import_file,
    inspect_file,
    price_rows,
    read_archive,
)


@pytest.fixture
def local_database(tmp_path):
    path = tmp_path / "local archive.db"
    engine = create_engine("sqlite:///" + str(path))
    EventStore.__table__.create(engine)
    engine.dispose()
    return path


def csv_file(tmp_path, *, name="btc_daily.csv", suffix=""):
    path = tmp_path / name
    path.write_text(
        "Timestamp,Open,High,Low,Close,Volume\n"
        "1325376000,4.123456789012345678901,5,4,4.5,0\n" + suffix,
        encoding="utf-8",
    )
    return path


def test_import_roundtrip_exact_bytes_idempotence_alias_and_changed_revision(
    local_database, tmp_path
):
    source = csv_file(tmp_path)
    before = source.read_bytes()
    assert import_file(local_database, source)["status"] == "audit_only"
    with archive_connection(local_database) as c:
        assert c.execute("SELECT count(*) FROM event_store").fetchone()[0] == 0
    first = import_file(local_database, source, apply=True)
    alias = tmp_path / "btc_24h.csv"
    alias.write_bytes(before)
    assert import_file(local_database, alias, apply=True)["status"] == "already_imported"
    with archive_connection(local_database) as c:
        manifest, content = read_archive(c, first["archive_id"])
        assert content == before
        assert manifest["spec"]["quote"] is None and manifest["venue"] is None
        assert (
            list(price_rows(content, manifest["spec"]))[0][1]["open"] == "4.123456789012345678901"
        )
        assert c.execute("SELECT count(*) FROM event_store").fetchone()[0] == 2
    source.write_bytes(before.replace(b"4.5", b"4.6"))
    second = import_file(local_database, source, apply=True)
    assert second["archive_id"] != first["archive_id"]
    with archive_connection(local_database) as c:
        assert read_archive(c, first["archive_id"])[1] == before


def test_invalid_rows_retained_in_source_but_never_become_valid_bars(local_database, tmp_path):
    source = csv_file(tmp_path, suffix="1325462400,0,12,0,9.55,432\n1325548800,NaN,5,4,4.5,1\n")
    result = import_file(local_database, source, apply=True)
    assert result["valid_rows"] == 1 and result["invalid_rows"] == 2
    assert result["zero_volume_rows"] == 1
    with archive_connection(local_database) as c:
        manifest, raw = read_archive(c, result["archive_id"])
        assert raw == source.read_bytes()
        assert len([bar for _, bar, error in price_rows(raw, manifest["spec"]) if not error]) == 1


def test_mixed_timestamp_units_and_date_assumption_are_explicit(tmp_path):
    source = tmp_path / "ETH_1H.txt"
    source.write_text(
        "Unix Timestamp,Date,Symbol,Open,High,Low,Close,Volume\n"
        "1586995200000,2020-04-16 00:00:00,ETHUSD,152,153,150,151,1\n"
        "1462798800,2016-05-09 13:00:00,ETHUSD,9,10,8,9,2\n",
        encoding="utf-8",
    )
    manifest, raw = inspect_file(source)
    assert manifest["spec"]["quote"] == "USD"
    assert manifest["first_timestamp_ms"] == 1462798800000
    assert manifest["last_timestamp_ms"] == 1586995200000
    assert list(price_rows(raw, manifest["spec"]))[1][1]["timestamp_ms"] == 1462798800000
    source = tmp_path / "ethereum_daily.csv"
    source.write_text("Start,End,Open,High,Low,Close,Volume\n2020-01-01,2020-01-02,1,2,1,2,3\n")
    manifest, _ = inspect_file(source)
    assert manifest["timestamp_basis"] == "date_assumed_utc"
    assert (
        manifest["first_timestamp_ms"]
        == int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()) * 1000
    )


def test_corrupt_archive_fails_and_writer_rolls_back(local_database, tmp_path, monkeypatch):
    import app.services.local_price_archive as service

    source = csv_file(tmp_path)
    original = service.append_event

    def fail_manifest(connection, identity, event_type, partition, payload, at):
        if event_type == MANIFEST_EVENT:
            raise ValueError("injected_manifest_failure")
        original(connection, identity, event_type, partition, payload, at)

    monkeypatch.setattr(service, "append_event", fail_manifest)
    with pytest.raises(ValueError, match="injected"):
        import_file(local_database, source, apply=True)
    with archive_connection(local_database) as c:
        assert c.execute("SELECT count(*) FROM event_store").fetchone()[0] == 0
    monkeypatch.setattr(service, "append_event", original)
    import_file(local_database, source, apply=True)
    with sqlite3.connect(local_database) as c:
        c.execute(
            "UPDATE event_store SET payload=? WHERE event_type=?",
            (json.dumps({"sha256": "0" * 64, "gzip_base64": "bad"}), CHUNK_EVENT),
        )
    with pytest.raises(ValueError):
        import_file(local_database, source, apply=True)


def test_missing_file_or_table_never_created(tmp_path):
    with pytest.raises(FileNotFoundError):
        with archive_connection(tmp_path / "missing.db", writable=True):
            pass
    assert not (tmp_path / "missing.db").exists()
