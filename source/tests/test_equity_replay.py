"""No look-ahead, even when the provider revises an earlier trading day."""

import asyncio
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_equity_flow import parse, raw

from app.services import equity_flow_reader as reader
from app.services.equity_flow import equity_flows
from app.services.equity_flow_archive import record

FIRST = datetime(2026, 1, 6, 8, 15, 0, 123456, tzinfo=UTC)
TICK = timedelta(microseconds=1)


@pytest.fixture
def root(monkeypatch, tmp_path):
    paths = SimpleNamespace(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")
    monkeypatch.setattr(reader, "app_paths", paths)

    async def forbidden(symbol):
        pytest.fail("Replay requested external data")

    for key, (_, model) in reader.READERS.items():
        monkeypatch.setitem(reader.READERS, key, (forbidden, model))
    return paths


def replay(cutoff):
    return asyncio.run(equity_flows("xmu-usdt", as_of=cutoff))


def sample(price=12):
    return parse(raw("2026-01-05", closePrice=price))


def test_visibility_and_delayed_position_are_in_receipt_time(root):
    assert record(root.data_dir, "coinglass", "MU", FIRST, sample())
    later = FIRST + timedelta(hours=1)
    interest = reader._validate([{"day": "2025-12-31", "short": 120}], "short_interest", later)
    assert record(root.data_dir, "short_interest", "MU", later, interest)
    assert record(root.data_dir, "coinglass", "MU", later, sample(13))
    early = replay(FIRST - TICK)
    assert early.status == "unavailable" and not early.flows and not early.short_interest
    at = replay(FIRST.astimezone(timezone(timedelta(hours=8))))
    assert at.as_of.tzinfo == UTC and at.as_of == FIRST and at.flows[0].close == 12
    assert at.sources[0].status == "ready" and at.sources[0].archived
    assert not replay(later - TICK).short_interest
    after = replay(later)
    assert after.short_interest[0].short == 120 and after.flows[0].close == 13
    assert replay(FIRST).flows[0].close == 12
    assert not root.cache_dir.exists()


def test_legacy_cache_import_dedup_and_offline_replay(root, monkeypatch):
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=False))
    cache = root.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    reader._publish(cache, "coinglass", "MU", FIRST, sample())
    assert replay(FIRST).status == "unavailable" and not root.data_dir.exists()
    for _ in range(2):
        status, rows = asyncio.run(reader.read_series("coinglass", "MU"))
        assert status.archived and rows == sample()
    assert record(root.data_dir, "coinglass", "MU", FIRST + TICK, sample())
    assert len(list(root.data_dir.rglob("*.ref"))) == 2
    assert len(list(root.data_dir.rglob("*.json.gz"))) == 1
    cache.unlink()
    assert not replay(FIRST - TICK).flows and replay(FIRST).flows == sample()
    assert not record(root.data_dir, "coinglass", "MU", FIRST, sample(13))
    assert replay(FIRST).flows == sample()


def test_invalid_reference_or_blob_does_not_leak_a_revision(root):
    for i in range(3):
        assert record(root.data_dir, "coinglass", "MU", FIRST + i * TICK, sample(11 + i))
    first, second, third = sorted(root.data_dir.rglob("*.ref"))
    second.write_bytes(third.read_bytes())
    fallback = replay(FIRST + TICK)
    assert fallback.flows == sample(11) and fallback.sources[0].status == "stale"
    digest = third.read_text().split()[1]
    next(root.data_dir.rglob(digest + ".json.gz")).write_bytes(b"broken")
    assert replay(FIRST + 2 * TICK).flows == sample(11)
    first.write_text("../outside")
    assert replay(FIRST + 2 * TICK).status == "unavailable"


def test_archive_failure_preserves_original_cache(root, monkeypatch):
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))

    async def fresh(symbol):
        return sample(13)

    monkeypatch.setitem(reader.READERS, "coinglass", (fresh, reader.StockFlowDay))
    cache = root.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    reader._publish(cache, "coinglass", "MU", FIRST, sample())
    original = cache.read_bytes()
    root.data_dir.write_text("unwritable")
    state, rows = asyncio.run(reader.read_series("coinglass", "MU", True))
    assert not state.archived and rows == sample(13)
    assert cache.read_bytes() == original


def test_reject_ambiguous_cutoff_or_forced_replay(root):
    with pytest.raises(ValueError):
        replay(FIRST.replace(tzinfo=None))
    with pytest.raises(ValueError):
        replay(datetime.now(UTC) + timedelta(days=1))
    with pytest.raises(ValueError):
        asyncio.run(equity_flows("xmu-usdt", force=True, as_of=FIRST))


@pytest.mark.asyncio
async def test_archive_wins_after_interrupted_cache_replace_and_later_rollover(root, monkeypatch):
    """A stale cache must not undo corrections or discard the session rolling off the feed."""
    from datetime import date

    from app.services.equity_flow import _calendar_days

    days = sorted(_calendar_days(date(2026, 1, 2), date(2026, 3, 1)))
    values = parse(*(raw(day.isoformat()) for day in days))
    original = values[:20]
    revision = values[1].model_copy(update={"close": Decimal("14")})
    revised = [revision, *values[2:21]]
    responses = iter([revised, values[2:22]])
    settings = SimpleNamespace(research_external_reads_enabled=True)
    monkeypatch.setattr(reader, "settings", settings)

    async def fetch(symbol):
        return next(responses)

    def interrupted(*args):
        raise OSError("cache locked")

    cache = root.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    first = datetime(2026, 3, 1, tzinfo=UTC)
    reader._publish(cache, "coinglass", "MU", first, original)
    monkeypatch.setitem(reader.READERS, "coinglass", (fetch, reader.StockFlowDay))
    with monkeypatch.context() as context:
        context.setattr(reader, "_publish", interrupted)
        latest, updated = await reader.read_series("coinglass", "MU", True)
        assert latest.archived and updated == [original[0], *revised]
        assert reader._cached(cache, "coinglass", "MU", latest.fetched_at)[1] == original
    settings.research_external_reads_enabled = False
    state, rows = await reader.read_series("coinglass", "MU")
    assert rows == updated and state.fetched_at == latest.fetched_at and state.archived
    before = await reader.read_series("coinglass", "MU", as_of=latest.fetched_at - TICK)
    assert before[1] == original
    assert (await reader.read_series("coinglass", "MU", as_of=latest.fetched_at))[1] == updated
    settings.research_external_reads_enabled = True
    final, rolled = await reader.read_series("coinglass", "MU", True)
    assert rolled == [*updated, values[21]]
    assert reader._cached(cache, "coinglass", "MU", final.fetched_at)[1] == rolled


@pytest.mark.asyncio
async def test_corrupt_newer_receipt_does_not_silently_revive_fresh_cache(root, monkeypatch):
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=False))
    cache = root.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    stamp = datetime.now(UTC) - timedelta(minutes=5)
    reader._publish(cache, "coinglass", "MU", stamp, sample())
    assert record(root.data_dir, "coinglass", "MU", stamp + TICK, sample(13))
    next(root.data_dir.rglob("*.ref")).write_text("broken")
    status, rows = await reader.read_series("coinglass", "MU")
    assert status.status == "stale" and status.archived and status.fetched_at == stamp
    assert rows == sample() and "归档" in status.message


@pytest.mark.asyncio
async def test_matching_time_conflict_keeps_published_receipt_and_protects_cache(root, monkeypatch):
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))
    cache = root.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    stamp = datetime.now(UTC) - timedelta(minutes=5)
    assert record(root.data_dir, "coinglass", "MU", stamp, sample(13))
    reader._publish(cache, "coinglass", "MU", stamp, sample(12))
    original = cache.read_bytes()
    state, rows = await reader.read_series("coinglass", "MU")
    assert state.archived and state.fetched_at == stamp and rows == sample(13)

    async def fresh(symbol):
        return sample(14)

    monkeypatch.setitem(reader.READERS, "coinglass", (fresh, reader.StockFlowDay))
    later, latest = await reader.read_series("coinglass", "MU", True)
    assert later.archived and latest == sample(14)
    assert cache.read_bytes() == original
    assert (await reader.read_series("coinglass", "MU"))[1] == latest
    assert (await reader.read_series("coinglass", "MU", as_of=stamp))[1] == sample(13)


@pytest.mark.asyncio
async def test_archive_only_uses_server_cutoff_without_cache_or_network(root):
    from fastapi import HTTPException

    from app.api.v1.endpoints.analysis import get_equity_flows

    assert record(root.data_dir, "coinglass", "MU", FIRST, sample())
    assert record(
        root.data_dir, "coinglass", "MU", datetime.now(UTC) + timedelta(days=1), sample(13)
    )
    before = datetime.now(UTC)
    result = await get_equity_flows(
        archive_only=True, as_of=None, instrument_id="xmu-usdt", force=False
    )
    assert before <= result.as_of <= datetime.now(UTC)
    assert result.flows == sample() and not root.cache_dir.exists()
    for force, cutoff in [(True, None), (False, FIRST)]:
        with pytest.raises(HTTPException) as error:
            await get_equity_flows(
                archive_only=True, as_of=cutoff, instrument_id="xmu-usdt", force=force
            )
        assert error.value.status_code == 422
