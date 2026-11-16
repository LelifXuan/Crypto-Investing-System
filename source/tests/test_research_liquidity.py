"""Scoped liquidity publishing, exact units, immutable replay and honest gaps."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox
from app.integrations.okx_research import BASE_URL, ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.schemas.research_liquidity import LiquidityCapture, LiquidityMarket
from app.schemas.research_price import ResearchSourceDocument
from app.services.refresh_jobs import RefreshJobService
from app.services.research_liquidity import ResearchLiquidityService
from app.services.research_liquidity_parser import (
    PATHS,
    SPEC_PATH,
    liquidity_fact,
    parse_instrument,
    parse_liquidity,
)

BASE = datetime(2026, 10, 1, tzinfo=UTC)


def specification(market):
    return {
        "instId": market.instrument,
        "instType": market.product,
        "state": "live",
        "tickSz": "0.01",
        "baseCcy": market.asset,
        "quoteCcy": "USDT",
        "ctType": "linear",
        "settleCcy": "USDT",
        "ctValCcy": market.asset,
        "ctVal": "0.01",
        "ctMult": "1",
    }


def book(at=BASE, large="3"):
    return [
        {
            "ts": str(int(at.timestamp() * 1000) - 100),
            "seqId": 10,
            "bids": [["99", "1", "0", "2"], ["98", large, "0", "3"]],
            "asks": [["101", "2", "0", "1"], ["102", "3", "0", "2"]],
        }
    ]


def trades(market, at=BASE):
    return [
        {
            "instId": market.instrument,
            "tradeId": "2",
            "ts": str(int(at.timestamp() * 1000) - 50),
            "px": "101",
            "sz": "0.123456789012345678",
            "side": "buy",
            "source": "0",
        },
        {
            "instId": market.instrument,
            "tradeId": "1",
            "ts": str(int(at.timestamp() * 1000) - 100),
            "px": "99",
            "sz": "0.1",
            "side": "sell",
            "source": "0",
        },
    ]


class CapturingClient:
    def __init__(self, publisher):
        self.publisher = publisher
        self.now = BASE
        self.large = "3"
        self.fail = set()

    def receipt(self, path, params, rows):
        digest = self.publisher.documents.put(json.dumps({"code": "0", "data": rows}).encode())
        return ResearchSourceDocument(
            source_url=BASE_URL + path, parameters=params, body_sha256=digest, received_at=self.now
        )

    async def specification(self, market):
        assert self.publisher.database._write_lock_holder is None
        if "specification" in self.fail:
            raise ResearchSourceError("okx_liquidity_instrument_unavailable")
        rows = [specification(market)]
        return parse_instrument(market, rows), self.receipt(
            SPEC_PATH, {"instType": market.product, "instId": market.instrument}, rows
        )

    async def collect(self, market, kind, spec, spec_doc):
        assert self.publisher.database._write_lock_holder is None
        if kind in self.fail:
            raise ResearchSourceError("okx_timeout")
        rows = book(self.now, self.large) if kind == "book" else trades(market, self.now)
        params = {
            "instId": market.instrument,
            **({"sz": "400"} if kind == "book" else {"limit": "500"}),
        }
        document = self.receipt(PATHS[kind], params, rows)
        return LiquidityCapture(
            data=parse_liquidity(spec, kind, rows, received_at=self.now),
            received_at=self.now,
            available_at=self.now,
            documents=(spec_doc, document),
        )


@pytest.fixture
def liquidity(publisher):
    client = CapturingClient(publisher)
    service = ResearchLiquidityService(
        publisher.database, publisher.documents, client, clock=lambda: client.now
    )
    return service, client


@pytest.mark.parametrize("product,multiplier", [("SPOT", Decimal("1")), ("SWAP", Decimal("0.01"))])
def test_exact_native_units_and_bounded_sample_amounts(product, multiplier):
    market = LiquidityMarket(asset="BTC", product=product)
    spec = parse_instrument(market, [specification(market)])
    depth = liquidity_fact(
        parse_liquidity(spec, "book", book(), received_at=BASE), received_at=BASE
    )
    assert depth.values["large_bid_price"] == 98
    assert depth.values["large_bid_quote_usdt"] == Decimal("294") * multiplier
    tape = liquidity_fact(
        parse_liquidity(spec, "trades", trades(market), received_at=BASE), received_at=BASE
    )
    assert tape.values["buy_quote_usdt"] == Decimal("12.469135690246913478") * multiplier
    assert tape.metadata["message_count"] == 2
    assert (
        tape.metadata["coverage"]
        == "last_up_to_500_messages_not_complete_time_window_not_cumulative_cvd"
    )
    assert depth.metadata["native_unit"] == ("contracts" if product == "SWAP" else "base_currency")


async def test_publish_view_offline_verify_and_no_execution(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="HYPE", product="SWAP")
    result = await service.sync(market)
    assert all(item["status"] == "ready" for item in result.values())
    jobs = RefreshJobService()
    view = await service.view(market, jobs, allow_refresh=False)
    assert [source.status for source in view.sources] == ["ready", "ready"]
    assert view.persistence.status == "insufficient_samples" and view.persistence.sample_count == 1
    assert view.as_of == BASE and view.refresh_job_id is None
    for source in view.sources:
        verified = await service.verify(source.attempt_id)
        assert verified.matched and not verified.network_used
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_failures_and_malformed_newest_attempt_keep_last_good(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="BTC")
    await service.sync(market)
    original = await service.view(market, RefreshJobService(), allow_refresh=False)
    client.fail = {"book"}
    client.now += timedelta(seconds=1)
    await service.sync(market)
    failed = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert (
        failed.sources[0].record == original.sources[0].record
        and failed.sources[0].status == "stale"
    )
    assert failed.sources[1].status == "ready"
    client.now += timedelta(seconds=1)
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            market.source_key("book"), {"status": "ready", "checked_at": "bad"}, at=client.now
        )
    broken = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert broken.sources[0].record == original.sources[0].record
    assert broken.sources[0].error_code == "liquidity_attempt_metadata_invalid"


async def test_republished_original_fact_restores_a_after_a_b_a(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="ETH")
    a = await service.sync(market)
    client.now += timedelta(seconds=1)
    client.large = "4"
    b = await service.sync(market)
    assert a["book"]["fact_ids"] != b["book"]["fact_ids"]
    client.now += timedelta(seconds=1)
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            market.source_key("book"),
            {**a["book"], "checked_at": client.now.isoformat()},
            at=client.now,
        )
    restored = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert restored.sources[0].record.fact_id == a["book"]["fact_ids"][0]


async def test_historical_read_and_product_isolation_never_start_jobs(liquidity):
    service, client = liquidity
    spot = LiquidityMarket(asset="BTC")
    await service.sync(spot)
    client.now += timedelta(minutes=2)
    jobs = RefreshJobService()
    old = await service.view(spot, jobs, as_of=BASE - timedelta(microseconds=1))
    assert all(source.record is None for source in old.sources) and old.refresh_job_id is None
    other = await service.view(
        LiquidityMarket(asset="BTC", product="SWAP"), jobs, allow_refresh=False
    )
    assert all(source.record is None for source in other.sources)


async def test_persistence_is_sampled_visibility_and_corrupt_archive_is_not_absence(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="OKB")
    for _ in range(3):
        await service.sync(market)
        client.now += timedelta(seconds=60)
    view = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert view.persistence.status == "observed_samples" and view.persistence.sample_count == 3
    assert view.persistence.levels[0].visible_samples == 3
    assert (
        view.persistence.interpretation
        == "sampled_visibility_not_same_order_lifetime_or_support_confirmation"
    )
    document = view.persistence.observations[0].fact.metadata["input_document"]
    # Use the store's actual layout rather than deleting any production object.
    found = list(service.documents.root.rglob(document + "*"))
    assert len(found) == 1
    found[0].write_bytes(b"corrupt")
    damaged = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert damaged.persistence.status == "history_unavailable"
    assert all(level.visible_samples is None for level in damaged.persistence.levels)


@pytest.mark.parametrize("change", ["float_price", "crossed", "future", "empty", "bad_contract"])
def test_invalid_source_inputs_are_rejected(change):
    market = LiquidityMarket(asset="BTC", product="SWAP")
    raw = specification(market)
    if change == "bad_contract":
        raw["ctValCcy"] = "USD"
        with pytest.raises((ValueError, ResearchSourceError)):
            parse_instrument(market, [raw])
        return
    spec = parse_instrument(market, [raw])
    rows = book()
    if change == "float_price":
        rows[0]["bids"][0][0] = 99.0
    if change == "crossed":
        rows[0]["bids"][0][0] = "102"
    if change == "future":
        rows[0]["ts"] = str(int((BASE + timedelta(seconds=1)).timestamp() * 1000))
    if change == "empty":
        rows = []
    with pytest.raises((ValueError, ResearchSourceError)):
        parse_liquidity(spec, "book", rows, received_at=BASE)


async def test_bounded_history_and_repeated_failures_preserve_the_last_good_head(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="BTC")
    for _ in range(12):
        await service.sync(market)
        client.now += timedelta(seconds=60)
    before = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert before.persistence.sample_count == 8
    assert before.persistence.last_event_at - before.persistence.first_event_at == timedelta(
        minutes=7
    )
    client.fail = {"book", "trades"}
    for _ in range(12):
        await service.sync(market)
        client.now += timedelta(seconds=1)
    after = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert after.sources[0].record == before.sources[0].record
    assert after.sources[0].status == "stale"
    assert after.persistence.sample_fact_ids == before.persistence.sample_fact_ids


async def test_sampling_gap_does_not_become_continuous_observation(liquidity):
    service, client = liquidity
    market = LiquidityMarket(asset="ETH")
    for offset in [0, 60, 240]:
        client.now = BASE + timedelta(seconds=offset)
        await service.sync(market)
    view = await service.view(market, RefreshJobService(), allow_refresh=False)
    assert view.persistence.sample_count == 3 and view.persistence.status == "gapped"
    assert view.persistence.levels[0].visible_samples == 3
