from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from xml.etree import ElementTree

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.models.instrument import Instrument
from app.db.models.market import MarketEvent
from app.repositories.market_repository import MarketRepository
from app.services import market_events_feed as feed
from app.services.market_event_sources import MarketEventSource, load_market_event_sources
from app.services.market_events_feed import FeedEntry, MarketEventFeedService


class DummyRepo:
    def __init__(self) -> None:
        self.events = []
        self.links = []
        self._instruments = [
            Instrument(
                instrument_id="btc-usdt-perp",
                venue="GATEIO",
                symbol="BTC_USDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="ISOLATED",
                metadata_json={},
            ),
            Instrument(
                instrument_id="eth-usdt-perp",
                venue="GATEIO",
                symbol="ETH_USDT",
                asset_class="PERP",
                base_ccy="ETH",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="ISOLATED",
                metadata_json={},
            ),
        ]

    async def list_instruments(self):
        return self._instruments

    async def add_market_event(self, event):
        self.events.append(event)
        return event

    async def add_market_event_links(self, links):
        self.links.extend(links)


async def test_feed_uses_detected_route_and_continues_after_redacted_failures(monkeypatch, caplog):
    @asynccontextmanager
    async def read_session():
        yield None

    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/unreachable":
            raise httpx.ConnectError("private-proxy-detail", request=request)
        if request.url.path == "/restricted":
            return httpx.Response(403)
        if request.url.path == "/old":
            return httpx.Response(308, headers={"location": "/new"})
        return httpx.Response(200, text="<rss><channel/></rss>")

    def factory(key, **kwargs):
        assert key == "market_events"
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(feed.db_manager, "session", read_session)
    monkeypatch.setattr(feed, "MarketRepository", lambda _: DummyRepo())
    monkeypatch.setattr(feed, "client_for_source", factory)
    service = MarketEventFeedService(DummyRepo())
    service.sources = [
        MarketEventSource(name, name, f"https://feed.test/{name}?key=private-key", "news")
        for name in ("unreachable", "restricted", "old")
    ]
    assert await service.sync_default_feeds() == 0
    assert seen == ["/unreachable", "/restricted", "/old", "/new"]
    assert "ConnectError" in caplog.text and "HTTP_403" in caplog.text
    assert "private-proxy-detail" not in caplog.text and "private-key" not in caplog.text


async def test_match_instruments_from_keywords() -> None:
    repo = DummyRepo()
    service = MarketEventFeedService(repo)
    entry = FeedEntry(
        title="Bitcoin and Ethereum rally after ETF optimism",
        summary="BTC leads while Ethereum follows.",
        link="https://example.test/story",
        published_at=datetime(2026, 4, 5, tzinfo=UTC),
        source="Cointelegraph",
        source_id="crypto.cointelegraph.markets",
        category="news",
        reliability="high",
        importance="high",
        tags=["markets"],
    )
    matched = service._match_instruments(entry, await repo.list_instruments())
    assert matched == ["btc-usdt-perp", "eth-usdt-perp"]


def test_event_id_is_stable() -> None:
    entry = FeedEntry(
        title="BTC market update",
        summary="Summary",
        link="https://example.test/story",
        published_at=datetime(2026, 4, 5, tzinfo=UTC),
        source="Decrypt",
        source_id="crypto.decrypt.feed",
        category="news",
        reliability="high",
        importance="medium",
        tags=["retail"],
    )
    first = MarketEventFeedService._event_id(entry)
    second = MarketEventFeedService._event_id(entry)
    assert first == second


def test_event_id_ignores_source_identity() -> None:
    published_at = datetime(2026, 4, 5, tzinfo=UTC)
    first = FeedEntry(
        title="BTC market update",
        summary="Summary",
        link="https://example.test/story",
        published_at=published_at,
        source="Cointelegraph",
        source_id="crypto.cointelegraph.markets",
        category="news",
        reliability="high",
        importance="medium",
        tags=["retail"],
    )
    second = FeedEntry(
        title="BTC market update",
        summary="Summary",
        link="https://example.test/story",
        published_at=published_at,
        source="Cointelegraph Markets",
        source_id="crypto.cointelegraph.rss",
        category="news",
        reliability="high",
        importance="medium",
        tags=["retail"],
    )
    assert MarketEventFeedService._event_id(first) == MarketEventFeedService._event_id(second)


def test_clean_html_unescapes_entities() -> None:
    raw = "<p>Bitcoin &amp; Ethereum rally on ETF&nbsp;hopes</p>"
    assert MarketEventFeedService._clean_html(raw) == "Bitcoin & Ethereum rally on ETF hopes"


def test_load_source_catalog_includes_panews() -> None:
    source_ids = {item.source_id for item in load_market_event_sources()}
    assert "crypto.panews.rss" in source_ids


def test_parse_atom_feed_supports_updated_and_link() -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="crypto.atom.sample",
        provider_name="Atom Sample",
        entry_url="https://example.test/feed",
        category="news",
        access_mode="atom",
        reliability="medium",
    )
    root = ElementTree.fromstring(
        """
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>SEC reviews ETH ETF filing</title>
            <updated>2026-04-05T05:00:00+00:00</updated>
            <summary>ETF review moves into another stage.</summary>
            <link href="https://example.test/eth-etf" />
          </entry>
        </feed>
        """
    )
    entries = service._parse_atom_feed(root, source)
    assert len(entries) == 1
    assert entries[0].link == "https://example.test/eth-etf"
    assert entries[0].category == "macro"


def test_rss_skips_individually_invalid_dates_without_fabricating_now(caplog) -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="test.rss",
        provider_name="Test",
        entry_url="https://example.test",
        category="news",
        item_limit=2,
    )
    root = ElementTree.fromstring(
        """<rss><channel>
          <item><title>missing</title></item>
          <item><title>naive</title><pubDate>2026-04-05T05:00:00</pubDate></item>
          <item><title>bad</title><pubDate>nonsense</pubDate></item>
          <item><title>first</title><pubDate>Sun, 05 Apr 2026 13:00:00 +0800</pubDate></item>
          <item><title>second</title><pubDate>2026-04-05T06:00:00Z</pubDate></item>
          <item><title>over limit</title><pubDate>2026-04-05T07:00:00Z</pubDate></item>
        </channel></rss>"""
    )
    entries = service._parse_rss_feed(root, source)
    assert [entry.title for entry in entries] == ["first", "second"]
    assert entries[0].published_at == datetime(2026, 4, 5, 5, tzinfo=UTC)
    assert entries[0].source_published_at == entries[0].published_at
    assert "event_time_timezone_unknown" in caplog.text
    assert "event_time_missing_or_invalid" in caplog.text


def test_atom_keeps_updated_identity_and_separately_records_publication_time() -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="test.atom",
        provider_name="Test",
        entry_url="https://example.test",
        category="news",
        access_mode="atom",
    )
    root = ElementTree.fromstring(
        """<feed xmlns="http://www.w3.org/2005/Atom">
          <updated>2026-10-30T00:00:00Z</updated>
          <entry><title>old publication</title>
            <updated>2026-10-29T00:00:00Z</updated>
            <published>2026-01-07T00:00:00Z</published>
          </entry>
          <entry><title>fallback</title>
            <updated>bad</updated><published>2026-02-03T00:00:00Z</published>
          </entry>
          <entry><title>missing</title></entry>
        </feed>"""
    )
    old, fallback = service._parse_atom_feed(root, source)
    assert old.published_at == datetime(2026, 10, 29, tzinfo=UTC)
    assert old.source_time_kind == "updated"
    assert old.source_published_at == datetime(2026, 1, 7, tzinfo=UTC)
    assert fallback.source_time_kind == "published"
    assert fallback.published_at == fallback.source_published_at == datetime(2026, 2, 3, tzinfo=UTC)


def test_panews_html_skips_bad_time_and_keeps_later_valid_item() -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="crypto.panews",
        provider_name="PANews",
        entry_url="https://example.test",
        category="news",
        access_mode="html",
    )
    html = """<script id="__NUXT_DATA__">[
      {"slug":"a","title":"old","desc":"x","createdAt":"bad"},
      {"slug":"b","title":"valid","desc":"y","createdAt":"2026-04-05T06:00:00Z"}
    ]</script>"""
    entries = service._parse_html_feed(html, source)
    assert [entry.title for entry in entries] == ["valid"]
    assert entries[0].source_published_at == datetime(2026, 4, 5, 6, tzinfo=UTC)


async def test_feed_persists_time_provenance_with_original_identity(monkeypatch) -> None:
    from app.services.market_events_feed import db_manager

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    @asynccontextmanager
    async def writer_session():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr(db_manager, "writer_session", writer_session)
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="test.atom",
        provider_name="Test",
        entry_url="https://example.test",
        category="news",
        access_mode="atom",
    )
    root = ElementTree.fromstring(
        """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Old news</title>
          <updated>2026-10-29T00:00:00Z</updated><published>2026-01-07T00:00:00Z</published>
          <link href="https://example.test/story" />
        </entry></feed>"""
    )
    entry = service._parse_atom_feed(root, source)[0]
    saved = await service._persist_entries(source, [entry], [])
    async with factory() as session:
        event = await session.get(MarketEvent, saved[0][0])
        assert event.event_id == service._event_id(entry)
        assert event.ts_event.replace(tzinfo=UTC) == datetime(2026, 10, 29, tzinfo=UTC)
        assert event.payload_json["source_event_time_kind"] == "updated"
        assert event.payload_json["source_published_at"] == "2026-01-07T00:00:00+00:00"
    await engine.dispose()


def test_parse_panews_html_feed_fallback() -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="crypto.panews.rss",
        provider_name="PANews",
        entry_url="https://www.panewslab.com/zh/rss",
        category="newsflash",
        access_mode="rss",
        reliability="medium",
    )
    html = """
    <html>
      <body>
        <script id="__NUXT_DATA__" type="application/json">
        [
          {"slug":1,"title":2,"desc":3,"createdAt":4},
          "btc-breakout",
          "BTC breakout confirmed",
          "Momentum expands",
          "2026-04-10T08:57:19.686Z"
        ]
        </script>
      </body>
    </html>
    """
    entries = service._parse_html_feed(html, source)
    assert len(entries) == 1
    assert entries[0].title == "BTC breakout confirmed"
    assert entries[0].link == "https://www.panewslab.com/zh/articles/btc-breakout"


async def test_fetch_feed_uses_panews_html_fallback_on_parse_error() -> None:
    service = MarketEventFeedService(DummyRepo())
    source = MarketEventSource(
        source_id="crypto.panews.rss",
        provider_name="PANews",
        entry_url="https://www.panewslab.com/zh/rss",
        category="newsflash",
        access_mode="rss",
        reliability="medium",
    )
    html = """
    <html>
      <body>
        <script id="__NUXT_DATA__" type="application/json">
        [
          {"slug":1,"title":2,"desc":3,"createdAt":4},
          "btc-breakout",
          "BTC breakout confirmed",
          "Momentum expands",
          "2026-04-10T08:57:19.686Z"
        ]
        </script>
      </body>
    </html>
    """

    class DummyResponse:
        text = html
        headers = {"content-type": "application/xml"}

        def raise_for_status(self) -> None:
            return None

    class DummyClient:
        async def get(self, url: str):
            return DummyResponse()

    entries = await service._fetch_feed(DummyClient(), source)

    assert len(entries) == 1
    assert entries[0].title == "BTC breakout confirmed"


async def test_market_repository_dedupes_existing_duplicate_market_events() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    ts_event = datetime(2026, 4, 5, 0, 0, tzinfo=UTC)
    payload = {"link": "https://example.test/story"}

    async with session_factory() as session:
        session.add_all(
            [
                MarketEvent(
                    event_id="feed-old-1",
                    category="news",
                    title="BTC market update",
                    summary="Summary",
                    source="Cointelegraph",
                    reliability="high",
                    ts_event=ts_event,
                    payload_json=payload,
                ),
                MarketEvent(
                    event_id="feed-old-2",
                    category="news",
                    title="BTC market update",
                    summary="Summary",
                    source="Cointelegraph Markets",
                    reliability="high",
                    ts_event=ts_event,
                    payload_json=payload,
                ),
                MarketEvent(
                    event_id="feed-other",
                    category="macro",
                    title="ETH market update",
                    summary="Another summary",
                    source="Decrypt",
                    reliability="high",
                    ts_event=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
                    payload_json={"link": "https://example.test/other"},
                ),
            ]
        )
        await session.commit()

    async with session_factory() as session:
        repo = MarketRepository(session)
        events = await repo.list_market_events(limit=10)
        assert len(events) == 2
        assert events[0].title == "BTC market update"
        assert events[0].event_id in {"feed-old-1", "feed-old-2"}
        assert events[1].event_id == "feed-other"

    await engine.dispose()


async def test_add_market_event_reuses_existing_matching_event() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    ts_event = datetime(2026, 4, 5, 0, 0, tzinfo=UTC)

    async with session_factory() as session:
        repo = MarketRepository(session)
        await repo.add_market_event(
            MarketEvent(
                event_id="feed-old-1",
                category="news",
                title="BTC market update",
                summary="Summary",
                source="Cointelegraph",
                reliability="high",
                ts_event=ts_event,
                payload_json={"link": "https://example.test/story"},
            )
        )
        await session.commit()

    async with session_factory() as session:
        repo = MarketRepository(session)
        saved = await repo.add_market_event(
            MarketEvent(
                event_id="feed-new-2",
                category="news",
                title="BTC market update",
                summary="Summary",
                source="Cointelegraph Markets",
                reliability="high",
                ts_event=ts_event,
                payload_json={"link": "https://example.test/story"},
            )
        )
        await session.commit()

        count = await session.scalar(select(func.count()).select_from(MarketEvent))
        assert saved.event_id == "feed-old-1"
        assert count == 1

    await engine.dispose()


class TestFeedWorkerRetryBackoff:
    """2026-10-11（UI 全局审查）：全源空抓取快速重试退避。

    启动窗口网络未就绪时 7 源可能瞬态全失败（count=0）；此前固定等满
    1800s 轮询，事件页会空置半小时。退避必须是：成功复位到轮询间隔，
    空抓起始 60s 并翻倍，上限轮询间隔。
    """

    def test_delay_resets_to_poll_interval_on_success(self):
        from app.core.config import settings
        from app.workers.market_events_feed import MarketEventFeedWorker

        assert MarketEventFeedWorker._next_poll_delay(0) == float(
            settings.market_events_poll_seconds
        )

    def test_delay_backs_off_exponentially_capped_at_poll_interval(self):
        from app.core.config import settings
        from app.workers.market_events_feed import MarketEventFeedWorker

        assert MarketEventFeedWorker._next_poll_delay(1) == 60.0
        assert MarketEventFeedWorker._next_poll_delay(2) == 120.0
        assert MarketEventFeedWorker._next_poll_delay(3) == 240.0
        # 封顶到轮询间隔，不会无限翻倍。
        assert MarketEventFeedWorker._next_poll_delay(99) == float(
            settings.market_events_poll_seconds
        )

    def test_zero_count_is_logged_as_empty_streak(self):
        """count=0 必须记 warning 并进入空抓计数（可观测性守卫）。"""
        from pathlib import Path

        worker_src = (
            Path(__file__).resolve().parents[1] / "app" / "workers" / "market_events_feed.py"
        ).read_text(encoding="utf-8")
        assert "empty_streak += 1" in worker_src
        assert "synced 0 items" in worker_src
        assert "_next_poll_delay(empty_streak)" in worker_src
