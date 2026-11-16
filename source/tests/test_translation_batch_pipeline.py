"""Batching cuts network round trips without weakening cache or writer boundaries."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketEvent
from app.repositories.market_repository import MarketRepository
from app.services.translation import MarketEventTranslationService
from app.services.translation.normalizer import is_legacy_glossary_result
from app.services.translation.payload import complete_translation
from app.services.translation.providers.tencent import TencentTmtTranslationProvider
from app.workers.market_event_translation import MarketEventTranslationWorker


@pytest.fixture(autouse=True)
def isolate_provider_backoff(monkeypatch):
    monkeypatch.setattr(MarketEventTranslationService, "_provider_backoff_until", {})


class Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return {"Response": self.data}


class Client:
    def __init__(self, error=None, mismatch=False):
        self.calls = []
        self.error = error
        self.mismatch = mismatch

    async def post(self, url, *, content, headers):
        payload = json.loads(content)
        self.calls.append((headers["X-TC-Action"], payload))
        if headers["X-TC-Action"] == "TextTranslateBatch":
            if self.error:
                return Response({"Error": {"Code": self.error}})
            return Response(
                {
                    "TargetTextList": []
                    if self.mismatch
                    else ["译文：" + text for text in payload["SourceTextList"]]
                }
            )
        return Response({"TargetText": "译文：" + payload["SourceText"]})


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setattr(settings, "tencent_tmt_secret_id", "TEST_ONLY")
    monkeypatch.setattr(settings, "tencent_tmt_secret_key", "TEST_ONLY")


@pytest.mark.asyncio
async def test_many_texts_use_one_batch_and_keep_order(credentials):
    client = Client()
    texts = [f"Market headline {index}" for index in range(24)]
    result = await TencentTmtTranslationProvider().translate_many(
        texts, source_language="en", target_language="zh-CN", client=client
    )
    assert result == ["译文：" + text for text in texts]
    assert len(client.calls) == 1
    assert client.calls[0][0] == "TextTranslateBatch"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code", ["InvalidAction", "RequestLimitExceeded", "AuthFailure.SignatureFailure"]
)
async def test_only_unsupported_batch_falls_back_to_single_requests(credentials, code):
    client = Client(error=code)
    call = TencentTmtTranslationProvider().translate_many(
        ["First news", "Second news"], source_language="en", target_language="zh", client=client
    )
    if code == "InvalidAction":
        assert len(await call) == 2
        assert [action for action, _ in client.calls] == [
            "TextTranslateBatch",
            "TextTranslate",
            "TextTranslate",
        ]
    else:
        with pytest.raises(RuntimeError, match=code):
            await call
        assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_mismatched_batch_response_is_rejected(credentials):
    with pytest.raises(RuntimeError, match="response_mismatch"):
        await TencentTmtTranslationProvider().translate_many(
            ["First news", "Second news"],
            source_language="en",
            target_language="zh",
            client=Client(mismatch=True),
        )


def test_batches_respect_item_and_character_limits():
    texts = ["x" * 2000] * 7 + ["headline"] * 50
    chunks = TencentTmtTranslationProvider.text_batches(texts)
    assert [item for chunk in chunks for item in chunk] == texts
    assert all(sum(map(len, chunk)) < 6000 and len(chunk) <= 40 for chunk in chunks)
    with pytest.raises(ValueError, match="text_too_long"):
        TencentTmtTranslationProvider.text_batches(["x" * 6000])


@pytest.mark.asyncio
async def test_prefetch_dedupes_and_does_not_repeat_failed_batch(monkeypatch):
    calls = []

    class Provider:
        async def translate_many(self, texts, **kwargs):
            calls.append(texts)
            raise RuntimeError("verification unavailable")

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    service = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    await service.prefetch_segments(["First news", "Same summary", "Same summary"], client=None)
    result = await service.translate_event_texts("First news", "Same summary")
    assert result.translation_status == "error"
    assert calls == [["First news", "Same summary"]]


@pytest.mark.asyncio
async def test_prefetch_respects_active_rate_backoff(monkeypatch):
    class Provider:
        async def translate_many(self, *args, **kwargs):
            raise AssertionError("No remote call during rate backoff")

    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider", lambda _: Provider()
    )
    service = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    service._mark_provider_backoff("RequestLimitExceeded")
    await service.prefetch_segments(["Market headline"], client=None)
    bundle = await service.translate_event_texts("Market headline", None)
    assert bundle.translation_status == "pending"


@pytest.mark.asyncio
async def test_pending_backlog_runs_before_idle_wait(monkeypatch):
    worker = MarketEventTranslationWorker()
    worker._stopping = asyncio.Event()
    phases = []

    async def collect(*, wait_for_first):
        phases.append(("queue", wait_for_first))
        return []

    async def backlog():
        phases.append(("backlog", False))
        return ["event"]

    async def translate(ids):
        phases.append(("translate", ids))
        worker._stopping.set()
        return 1

    monkeypatch.setattr(worker, "_collect_queued_batch", collect)
    monkeypatch.setattr(worker, "_load_backlog_batch", backlog)
    monkeypatch.setattr(worker, "_translate_event_ids", translate)
    await worker._run_loop()
    assert phases == [("queue", False), ("backlog", False), ("translate", ["event"])]


@pytest.mark.asyncio
async def test_no_progress_batch_waits_instead_of_spinning(monkeypatch):
    worker = MarketEventTranslationWorker()
    worker._stopping = asyncio.Event()
    sleeps = []

    async def collect(**kwargs):
        return []

    async def backlog():
        return ["pending-event"]

    async def translate(ids):
        return 0

    async def pause(seconds):
        sleeps.append(seconds)
        worker._stopping.set()

    monkeypatch.setattr(worker, "_collect_queued_batch", collect)
    monkeypatch.setattr(worker, "_load_backlog_batch", backlog)
    monkeypatch.setattr(worker, "_translate_event_ids", translate)
    monkeypatch.setattr(asyncio, "sleep", pause)
    await worker._run_loop()
    assert sleeps == [1]


@pytest.mark.asyncio
async def test_backlog_reaches_older_events_and_legacy_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'backlog.db'}")
    monkeypatch.setattr(settings, "market_events_translation_provider", "tencent_tmt")
    monkeypatch.setattr(settings, "market_events_translation_batch_size", 12)
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    try:
        async with db_manager.writer_session() as session:
            for index in range(61):
                session.add(
                    MarketEvent(
                        event_id=f"event-{index}",
                        category="news",
                        source="test",
                        reliability="high",
                        title=f"Market news number {index}",
                        summary=None,
                        ts_event=datetime(2026, 10, 14, tzinfo=UTC) - timedelta(minutes=index // 3),
                        payload_json={
                            "translation_status": "translated",
                            "translated_title": "完整新闻译文",
                        }
                        if index < 60
                        else {},
                    )
                )
        assert await MarketEventTranslationWorker()._load_backlog_batch() == ["event-60"]
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            first = await repo.list_translation_candidates(50)
            second = await repo.list_translation_candidates(
                50, before=(first[-1].ts_event, first[-1].event_id)
            )
            assert len({item.event_id for item in first + second}) == 61
    finally:
        await db_manager.disconnect()


def test_exact_legacy_dictionary_fallback_requires_real_translation():
    original = "Binance Is Shutting Down Its Bitcoin Mining Pool After Six Years"
    fallback = "Binance Is Shutting Down Its 比特币 Mining Pool After Six Years"
    assert is_legacy_glossary_result(original, fallback)
    payload = {
        "translation_status": "translated",
        "translation_provider": "tencent_tmt",
        "translated_title": fallback,
    }
    assert not complete_translation(payload, original, None)
    assert complete_translation(
        {**payload, "translated_title": "Binance 将在六年后关闭比特币矿池"}, original, None
    )


def test_read_view_marks_legacy_partial_as_pending_without_mutating_stored_payload():
    from app.api.v1.endpoints.market_events import _event_payload_for_view

    title = "Binance Is Shutting Down Its Bitcoin Mining Pool After Six Years"
    fallback = "Binance Is Shutting Down Its 比特币 Mining Pool After Six Years"
    payload = {"translation_status": "translated", "translated_title": fallback}
    result = _event_payload_for_view(payload, True, title, None)
    assert result["translation_status"] == "pending"
    assert not result.get("translated_title")
    assert payload["translation_status"] == "translated" and payload["translated_title"] == fallback
