"""Corrections to archived bars must invalidate workspace publications safely."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import trading_workspace as endpoint
from app.services.trading_workspace.publication import StalePublication


def candles():
    start = datetime(2026, 11, 1, tzinfo=UTC)
    return [
        dict(
            ts_open=start + timedelta(days=i),
            created_at=start + timedelta(days=i + 1),
            closed_confirmed_at=None,
            source="okx:history-candles",
            open=Decimal("100"),
            high=Decimal("110"),
            low=Decimal("90"),
            close=Decimal("105"),
            volume=Decimal("12.12345678901234567890123456789"),
        )
        for i in range(3)
    ]


@pytest.mark.parametrize("index", [0, 2])
@pytest.mark.parametrize(
    "field,value",
    [
        ("open", Decimal("101")),
        ("high", Decimal("111")),
        ("low", Decimal("89")),
        ("close", Decimal("106")),
        ("volume", Decimal("12.12345678901234567890123456788")),
        ("source", "gateio"),
        ("created_at", datetime(2026, 11, 5, tzinfo=UTC)),
        ("closed_confirmed_at", datetime(2026, 11, 5, tzinfo=UTC)),
    ],
)
def test_revision_changes_identity_without_advancing_bar_clock(index, field, value):
    rows = candles()
    before, sequence = endpoint._workspace_input_identity(rows)
    rows[index][field] = value
    after, updated_sequence = endpoint._workspace_input_identity(rows)
    assert before != after
    assert sequence == updated_sequence


def test_equivalent_decimal_and_utc_representations_do_not_refresh():
    rows = candles()
    expected = endpoint._workspace_input_identity(rows)
    for row in rows:
        row["open"] = "100.000"
        row["created_at"] = row["created_at"].replace(tzinfo=None)
        row["ts_open"] = row["ts_open"].astimezone(timezone(timedelta(hours=8)))
    with localcontext() as context:
        context.prec = 5
        assert endpoint._workspace_input_identity(rows) == expected


def test_missing_invalid_and_zero_are_distinct():
    rows = candles()
    versions = set()
    for value in (None, Decimal("0"), Decimal("NaN"), Decimal("Infinity")):
        rows[0]["volume"] = value
        versions.add(endpoint._workspace_input_identity(rows)[0])
    assert len(versions) == 4


async def test_refresh_detects_correction_and_preserves_served_head(monkeypatch):
    rows = candles()
    version, _ = endpoint._workspace_input_identity(rows)
    served = SimpleNamespace(market={"snapshot_id": "old"}, input_version=version)
    requests = []

    async def load(*args):
        return rows

    async def view(key):
        return served

    async def request(scope, compute):
        requests.append(scope)
        return SimpleNamespace(job_id="revision-job")

    monkeypatch.setattr(endpoint, "_load_candles", load)
    monkeypatch.setattr(endpoint, "_freshness", lambda *a, **k: {"state": "fresh"})
    refresh = SimpleNamespace(served_view=view, request=request)
    args = (
        refresh,
        None,
        "btc-usdt-perp",
        "crypto",
        "daily",
        "1d",
        240,
        SimpleNamespace(profile_id="daily"),
    )
    assert (await endpoint._workspace_refresh_if_due(*args))[3] is None
    rows[0]["volume"] += Decimal("1")
    result = await endpoint._workspace_refresh_if_due(*args)
    assert result[0] is served
    assert result[3].job_id == "revision-job"
    assert requests[0].input_version != version
    # Legacy heads remain readable and migrate through the same refresh path.
    served.input_version = "okx:history-candles:3:1793664000000"
    assert (await endpoint._workspace_refresh_if_due(*args))[0] is served
    assert len(requests) == 2


async def test_compute_validates_archive_and_catalog_again_under_publish_session(monkeypatch):
    from app.core import db

    rows = candles()
    instrument = SimpleNamespace(instrument_id="btc-usdt-perp")
    seen_sessions = []

    @asynccontextmanager
    async def session():
        yield "read-session"

    async def load(session, *args):
        seen_sessions.append(session)
        return rows

    async def contract(*args):
        return instrument

    monkeypatch.setattr(db, "db_manager", SimpleNamespace(session=session))
    monkeypatch.setattr(endpoint, "_load_candles", load)
    monkeypatch.setattr(endpoint, "_instrument_contract", contract)
    monkeypatch.setattr(endpoint, "_freshness", lambda *a, **k: {"state": "fresh"})
    monkeypatch.setattr(endpoint, "_structure_input", lambda **k: ("result", None))
    computed = await endpoint._compute_closure(
        instrument_id="btc-usdt-perp",
        market="crypto",
        horizon="daily",
        interval="1d",
        limit=240,
        profile=SimpleNamespace(profile_id="daily"),
    )()
    await computed.validate_inputs("writer-session")
    assert seen_sessions[-1] == "writer-session"
    rows[0]["close"] += Decimal("1")
    with pytest.raises(StalePublication):
        await computed.validate_inputs("writer-session")
    rows[0]["close"] -= Decimal("1")
    instrument = SimpleNamespace(instrument_id="different-product")
    with pytest.raises(StalePublication):
        await computed.validate_inputs("writer-session")


@pytest.mark.parametrize("interval,hours", [("4h", 4), ("1d", 24), ("1w", 168)])
def test_gate_provisional_tail_is_not_a_new_workspace_version(interval, hours):
    end = datetime(2026, 11, 23, tzinfo=UTC)
    duration = timedelta(hours=hours)
    closed = dict(
        candles()[0],
        instrument_id="btc-usdt-perp",
        timeframe=interval,
        source="gateio:futures.candlesticks",
        ts_open=end - duration,
        created_at=end,
    )
    forming = dict(closed, ts_open=end, created_at=end + timedelta(seconds=1))
    baseline = endpoint._workspace_input_identity([closed])
    assert baseline[1] == int(end.timestamp()) * 1000
    assert endpoint._workspace_input_identity([forming]) == ("cold:no_closed_candles", 0)
    assert endpoint._workspace_input_identity([closed, forming]) == baseline
    forming["volume"] += Decimal("1")
    assert endpoint._workspace_input_identity([closed, forming]) == baseline
    corrected = dict(closed, close=Decimal("106"))
    version, sequence = endpoint._workspace_input_identity([corrected, forming])
    assert version != baseline[0] and sequence == baseline[1]
    forming["closed_confirmed_at"] = end + duration
    version, sequence = endpoint._workspace_input_identity([closed, forming])
    assert version != baseline[0] and sequence == int((end + duration).timestamp()) * 1000
