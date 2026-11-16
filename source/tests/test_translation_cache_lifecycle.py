"""Completed translations survive UI/read modes, source refreshes and restarts."""

from datetime import UTC, datetime

import httpx
import pytest

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketEvent
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.services.translation import MarketEventTranslationService
from app.workers.market_event_translation import MarketEventTranslationWorker


@pytest.fixture
async def translation_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'translations.db'}"
    )
    monkeypatch.setattr(settings, "market_events_translation_provider", "tencent_tmt")
    monkeypatch.setattr(settings, "market_events_translate_enabled", True)
    # Provider backoff is deliberately process-wide in production. Each test
    # owns a fresh provider clock so test ordering cannot suppress its requests.
    monkeypatch.setattr(MarketEventTranslationService, "_provider_backoff_until", {})
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    try:
        yield
    finally:
        await db_manager.disconnect()


def event(
    event_id="event-1", *, title="Bitcoin market news", summary="Market update", payload=None
):
    return MarketEvent(
        event_id=event_id,
        title=title,
        summary=summary,
        category="news",
        source="test",
        reliability="high",
        ts_event=datetime(2026, 10, 14, tzinfo=UTC),
        payload_json=payload or {},
    )


async def save(item):
    async with db_manager.writer_session() as session:
        return await MarketRepository(session).add_market_event(item)


@pytest.mark.asyncio
async def test_worker_durable_cache_dedupes_text_and_survives_restart(translation_db, monkeypatch):
    calls = []

    class Provider:
        async def translate_many(self, texts, **kwargs):
            calls.extend(texts)
            return ["译文：" + value for value in texts]

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    await save(event())
    await save(event("event-2", title="Ethereum market news"))
    assert await MarketEventTranslationWorker()._translate_event_ids(["event-1", "event-2"]) == 2
    assert sorted(calls) == sorted(["Bitcoin market news", "Market update", "Ethereum market news"])
    await db_manager.disconnect()
    await db_manager.connect()
    await save(event("event-3", title="Solana market news"))
    calls.clear()
    assert await MarketEventTranslationWorker()._translate_event_ids(["event-3"]) == 1
    assert calls == ["Solana market news"]
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        stored = await repo.get_market_event("event-3")
        assert stored.payload_json["translated_title"] == "译文：Solana market news"
        maps = await repo.list_market_event_translation_maps("event-3")
        assert len(maps) == 2 and all(row.status == "translated" for row in maps)


@pytest.mark.asyncio
async def test_read_off_on_and_source_resync_preserve_completed_translation(translation_db):
    translator = MarketEventTranslationService(enabled=True)
    payload = {
        "translation_status": "translated",
        "original_title": "Bitcoin market news",
        "original_summary": "Market update",
        "translated_title": "比特币市场新闻",
        "translated_summary": "市场更新",
        "translation_provider": "tencent_tmt",
        "translation_target_language": translator.target_language,
    }
    await save(event(payload=payload))
    # A periodic feed delivers the same source with fresh pending metadata.
    await save(
        event(
            payload=translator.build_initial_payload(
                {"link": "https://example.test/a"}, "Bitcoin market news", "Market update"
            )
        )
    )
    transport = httpx.ASGITransport(app=create_app(enable_lifespan=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for enabled in (True, False, True):
            response = await client.get("/api/v1/marketevents", params={"translate": enabled})
            assert response.status_code == 200
            view = response.json()["items"][0]["payload_json"]
            assert (view.get("translated_title") == "比特币市场新闻") is enabled
    async with db_manager.session() as session:
        stored = await MarketRepository(session).get_market_event("event-1")
        assert stored.payload_json["translated_title"] == "比特币市场新闻"
        assert stored.payload_json["link"] == "https://example.test/a"
        assert not translator.needs_translation(stored.payload_json, stored.title, stored.summary)


@pytest.mark.asyncio
async def test_source_update_invalidates_translation_without_reusing_wrong_text(translation_db):
    await save(
        event(
            payload={
                "translation_status": "translated",
                "translated_title": "旧译文",
                "translated_summary": "旧摘要",
            }
        )
    )
    await save(
        event(
            title="Ethereum market news",
            payload={
                "translation_status": "translated",
                "translated_title": "旧译文",
                "translated_summary": "旧摘要",
            },
        )
    )
    async with db_manager.session() as session:
        stored = await MarketRepository(session).get_market_event("event-1")
        assert not stored.payload_json.get("translated_title")
        assert stored.payload_json["translation_status"] == "pending"


@pytest.mark.asyncio
async def test_provider_failure_is_not_cached_as_a_success(translation_db, monkeypatch):
    class Provider:
        async def translate_many(self, texts, **kwargs):
            raise RuntimeError("verification provider unavailable")

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    await save(event())
    assert await MarketEventTranslationWorker()._translate_event_ids(["event-1"]) == 0
    async with db_manager.session() as session:
        stored = await MarketRepository(session).get_market_event("event-1")
        assert stored.payload_json["translation_status"] == "error"
        assert not stored.payload_json.get("translated_title")
        assert stored.payload_json["translation_retry_after"]
        maps = await MarketRepository(session).list_market_event_translation_maps("event-1")
        assert all(row.status == "error" for row in maps)


def test_incomplete_translated_payload_is_not_a_cache_hit():
    translator = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    assert translator.needs_translation(
        {"translation_status": "translated"}, "English title", "Summary"
    )
    assert translator.needs_translation(
        {"translation_status": "translated", "translated_title": "中文"}, "English title", "Summary"
    )


@pytest.mark.asyncio
async def test_source_changes_during_translation_cannot_be_overwritten(translation_db, monkeypatch):
    class Provider:
        async def translate_many(self, texts, **kwargs):
            assert not db_manager._write_lock.locked()
            await save(event(title="Updated market news", summary=None))
            return ["旧新闻译文" for _ in texts]

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    await save(event(summary=None))
    assert await MarketEventTranslationWorker()._translate_event_ids(["event-1"]) == 0
    async with db_manager.session() as session:
        stored = await MarketRepository(session).get_market_event("event-1")
        assert stored.title == "Updated market news"
        assert not stored.payload_json.get("translated_title")


def test_translation_target_language_change_requires_new_translation():
    translator = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    assert translator.needs_translation(
        {
            "translation_status": "translated",
            "translated_title": "古い翻訳",
            "translation_target_language": "ja",
        },
        "English title",
        None,
    )


@pytest.mark.asyncio
async def test_failed_target_language_change_does_not_publish_old_language(
    translation_db, monkeypatch
):
    class Provider:
        async def translate_many(self, texts, **kwargs):
            raise RuntimeError("verification unavailable")

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    await save(
        event(
            summary=None,
            payload={
                "translation_status": "translated",
                "translated_title": "古い翻訳",
                "translation_target_language": "ja",
            },
        )
    )
    assert await MarketEventTranslationWorker()._translate_event_ids(["event-1"]) == 0
    async with db_manager.session() as session:
        stored = await MarketRepository(session).get_market_event("event-1")
        assert stored.payload_json["translation_status"] == "error"
        assert stored.payload_json["translation_target_language"] != "ja"
        assert not stored.payload_json.get("translated_title")
