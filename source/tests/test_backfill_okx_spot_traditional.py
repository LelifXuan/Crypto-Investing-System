"""The OKX backfill only writes confirmed candles to the selected archive."""

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.okx_research import OKXResearchClient
from app.services.closed_candles import utc
from scripts import backfill_okx_spot_traditional as backfill


@pytest.fixture
async def archive(tmp_path, monkeypatch):
    url = "sqlite+aiosqlite:///" + (tmp_path / "selected.db").as_posix()
    monkeypatch.setattr(settings, "database_url", url)
    db = DatabaseManager()
    await db.connect()
    try:
        await db.create_tables(Instrument.__table__, MarketCandle.__table__)
        instrument = Instrument(
            instrument_id="xqqq-usdt",
            symbol="XQQQ-USDT",
            venue="OKX",
            asset_class="SPOT",
            base_ccy="XQQQ",
            quote_ccy="USDT",
            settle_ccy="USDT",
            tick_size=Decimal(".01"),
            lot_size=Decimal(".0001"),
            metadata_json={"okx": {"instId": "XQQQ-USDT", "product_type": "spot"}},
        )
        async with db.writer_session() as session:
            session.add(instrument)
        yield db, instrument
    finally:
        await db.disconnect()


async def test_cli_pages_full_archive_and_preserves_closed_versions(archive, monkeypatch):
    db, instrument = archive
    start = datetime(2026, 1, 1, tzinfo=UTC)
    opens = [start + timedelta(hours=n) for n in range(8)]
    data = [
        [str(int(t.timestamp()) * 1000), "10", "11", "9", "10", "3", "3", "30", status]
        for t, status in zip(opens, ["1"] * 7 + ["0"], strict=True)
    ]
    confirmed = opens[0] + timedelta(hours=1)
    async with db.writer_session() as session:
        for opened, received in ((opens[0], confirmed), (opens[1], opens[1])):
            session.add(
                MarketCandle(
                    instrument_id=instrument.instrument_id,
                    timeframe="1h",
                    ts_open=opened,
                    open=9,
                    high=10,
                    low=8,
                    close=9,
                    volume=1,
                    created_at=received,
                    source="okx:history-candles",
                )
            )

    async def get(self, path, params):
        assert params["bar"] == "1H" and params["instId"] == "XQQQ-USDT"
        before = int(params.get("after", sys.maxsize))
        return {"data": [row for row in reversed(data) if int(row[0]) < before][:2]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    monkeypatch.setattr(backfill, "FETCH_BATCH", 3)
    args = {"bars": None, "utc_daily": False}
    assert await backfill.backfill_symbol(db, instrument, "1h", dry_run=True, **args) == (7, 0)
    assert await backfill.backfill_symbol(db, instrument, "1h", dry_run=False, **args) == (7, 6)
    assert await backfill.backfill_symbol(db, instrument, "1h", dry_run=False, **args) == (7, 0)
    async with db.session() as session:
        rows = (await session.scalars(select(MarketCandle).order_by(MarketCandle.ts_open))).all()
        saved = await session.get(Instrument, instrument.instrument_id)
        assert saved.metadata_json == instrument.metadata_json
    assert [utc(r.ts_open) for r in rows] == opens[:7]
    assert rows[0].close == 9 and utc(rows[0].created_at) == confirmed
    assert all(r.close == 10 and r.closed_confirmed_at for r in rows[1:])


async def test_cli_uses_arg_database_and_both_daily_phases(archive, tmp_path, monkeypatch):
    db, _ = archive
    url = str(db.engine.url)
    # A fresh CLI should read the selected catalog before any provider request.
    fallback = tmp_path / "unselected.db"
    cmd = [
        sys.executable,
        str(Path(backfill.__file__).resolve()),
        "--database-url",
        url,
        "--symbols",
        "NOT-LISTED",
        "--timeframes",
        "1d",
    ]
    result = subprocess.run(
        cmd,
        env={**os.environ, "DATABASE_URL": "sqlite+aiosqlite:///" + fallback.as_posix()},
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode != 0 and "instrument_not_registered: NOT-LISTED" in result.stderr
    assert not fallback.exists()

    calls = []

    async def fetch(instrument, timeframe, count, *, utc_daily, to_ts):
        calls.append((timeframe, utc_daily, count, to_ts))
        return []

    monkeypatch.setattr("app.services.okx_market_candles.fetch_okx_spot_candles", fetch)
    monkeypatch.setattr(sys, "argv", ["backfill", "--symbols", "XQQQ-USDT", "--bars", "19"])
    await backfill.main()
    assert calls == [
        (tf, phase, 19, None)
        for tf, phase in (
            ("1h", False),
            ("4h", False),
            ("1d", False),
            ("1d", True),
            ("1w", False),
            ("30d", False),
        )
    ]
