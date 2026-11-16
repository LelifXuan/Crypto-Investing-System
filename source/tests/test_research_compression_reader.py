"""Real append-only archives, REST/OpenAPI and independent missing-daily fallback."""

from datetime import timedelta

import pytest
from test_research_compression import case
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.services.research_compression_reader import (
    ResearchCompressionError,
    ResearchCompressionService,
)


async def pair(publications, asset="BTC", product="SPOT"):
    _, h = case([100 + i % 5 for i in range(2400)], timeframe="4h", asset=asset, product=product)
    close = h.received_at - timedelta(seconds=1)
    four, _ = await publish(
        publications, close, asset=asset, product=product, bars=h.candles, seen=h.received_at
    )
    _, d = case([100 + i % 5 for i in range(399)], timeframe="1d", asset=asset, product=product)
    dc = d.received_at - timedelta(seconds=1)
    day, _ = await publish(
        publications,
        dc,
        asset=asset,
        product=product,
        timeframe="1d",
        bars=d.candles,
        seen=d.received_at,
    )
    return (
        four,
        day,
        dict(
            asset=asset,
            product=product,
            as_of=h.received_at + timedelta(minutes=1),
            four_hour_snapshot_id=four.snapshot_id,
            day_snapshot_id=day.snapshot_id,
        ),
    )


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_read_archive_market_scope_native_and_aligned_cutoffs_without_writes(
    publisher, asset, product
):
    four, day, args = await pair(publisher, asset, product)
    before = await counts(publisher)
    out = await ResearchCompressionService(publisher).read(**args)
    assert (
        out.four_hour.snapshot_id == four.snapshot_id and out.daily.snapshot_id == day.snapshot_id
    )
    assert out.four_hour.end_close_ms > out.daily.end_close_ms == out.aligned_four_hour.end_close_ms
    assert out.daily_status == "projected"
    assert out.four_hour.features[-2].unit == ("contracts" if product == "SWAP" else asset)
    assert await counts(publisher) == before


async def test_unknown_unreadable_and_future_daily_do_not_erase_valid_four_hour(
    publisher, monkeypatch
):
    four, day, args = await pair(publisher)
    service = ResearchCompressionService(publisher)
    original = await service.read(**args)
    missing = await service.read(**{**args, "day_snapshot_id": "research-price:" + "f" * 64})
    assert missing.daily_status == "not_known" and missing.four_hour == original.four_hour
    read = publisher.history

    async def broken(s):
        if s.snapshot_id == day.snapshot_id:
            raise OSError("archive unavailable")
        return await read(s)

    monkeypatch.setattr(publisher, "history", broken)
    out = await service.read(**args)
    assert out.daily_status == "unreadable" and out.four_hour == original.four_hour
    monkeypatch.setattr(publisher, "history", read)
    before = await counts(publisher)
    for patch in (
        {"product": "SWAP"},
        {"four_hour_snapshot_id": "research-price:" + "f" * 64},
        {"as_of": four.published_at - timedelta(microseconds=1)},
        {"window_days": 21},
    ):
        with pytest.raises(ResearchCompressionError):
            await service.read(**{**args, **patch})
    assert await counts(publisher) == before


async def test_rest_parameters_decimal_strings_openapi_and_no_refresh(api, publisher, monkeypatch):
    client, workbench, app = api
    _, _, args = await pair(publisher)
    params = {k: v.isoformat() if k == "as_of" else v for k, v in args.items() if k != "asset"}
    before = await counts(publisher)

    async def forbidden(*a, **k):
        raise AssertionError("read must not refresh")

    monkeypatch.setattr(workbench.publications, "refresh", forbidden)
    for days in (7, 14, 28):
        response = await client.get(
            "/api/v1/research/compression/BTC", params={**params, "window_days": days}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["four_hour"]["window_days"] == days
        assert isinstance(body["four_hour"]["features"][0]["value"], str)
    for patch in (
        {"window_days": 21},
        {"as_of": "2024-02-01T00:00:00"},
        {"four_hour_snapshot_id": "bad"},
    ):
        response = await client.get("/api/v1/research/compression/BTC", params={**params, **patch})
        assert response.status_code == 422, response.text
    schema = app.openapi()
    operation = schema["paths"]["/api/v1/research/compression/{asset}"]["get"]
    window = next(p for p in operation["parameters"] if p["name"] == "window_days")
    assert window["schema"]["enum"] == [7, 14, 28]
    assert "No external calls" in operation["description"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ResearchCompressionContext"
    )
    assert not workbench.jobs._tasks and await counts(publisher) == before


async def test_later_daily_cannot_be_presented_as_simultaneous(publisher):
    four, _, args = await pair(publisher)
    _, h = case([100] * 401, timeframe="1d")
    close = h.received_at - timedelta(seconds=1)
    day, _ = await publish(publisher, close, timeframe="1d", bars=h.candles, seen=h.received_at)
    out = await ResearchCompressionService(publisher).read(
        **{
            **args,
            "day_snapshot_id": day.snapshot_id,
            "as_of": h.received_at + timedelta(minutes=1),
        }
    )
    assert (
        out.daily_status == "after_four_hour_close"
        and out.daily is None
        and out.aligned_four_hour is None
    )
    assert out.four_hour.snapshot_id == four.snapshot_id


async def test_missing_alignment_keeps_valid_daily_and_foreign_daily_is_rejected(publisher):
    four, day, args = await pair(publisher)
    # Publish only the four-hour root's last three bars; the older daily close is
    # outside that segment. Do not synthesize a matching four-hour history.
    history = await publisher.history(four)
    short, _ = await publish(
        publisher,
        history.received_at - timedelta(seconds=1),
        bars=history.candles[-3:],
        seen=history.received_at,
    )
    out = await ResearchCompressionService(publisher).read(
        **{**args, "four_hour_snapshot_id": short.snapshot_id}
    )
    assert out.daily.snapshot_id == day.snapshot_id and out.daily_status == "alignment_unavailable"
    assert out.aligned_four_hour is None
    _, foreign = case([100] * 399, timeframe="1d", asset="ETH")
    other, _ = await publish(
        publisher,
        foreign.received_at - timedelta(seconds=1),
        timeframe="1d",
        asset="ETH",
        bars=foreign.candles,
        seen=foreign.received_at,
    )
    with pytest.raises(ResearchCompressionError, match="scope_mismatch"):
        await ResearchCompressionService(publisher).read(
            **{**args, "day_snapshot_id": other.snapshot_id}
        )
