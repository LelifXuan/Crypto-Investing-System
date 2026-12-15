from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.services.translation.providers.mymemory import text_segments
from app.services.translation.service import MarketEventTranslationService


def test_segment_limit_preserves_multibyte_characters_and_all_words():
    for text in ["Market news " * 130, "行情" * 300, "a" * 501]:
        chunks = list(text_segments(text))
        assert all(0 < len(chunk.encode("utf-8")) <= 500 for chunk in chunks)
        assert "".join("".join(chunks).split()) == "".join(text.split())


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 429])
async def test_translate_and_daily_quota(monkeypatch, status):
    service = MarketEventTranslationService(provider="mymemory", enabled=True)
    monkeypatch.setattr(service, "_provider_backoff_until", {})
    title = "Bitcoin trading volume rose on Monday."
    calls = []

    def respond(request):
        calls.append(request.url)
        assert request.url.params["langpair"] == "en|zh-CN"
        return httpx.Response(
            200,
            json={
                "responseStatus": status,
                "quotaFinished": status == 429,
                "responseData": {
                    "translatedText": "周一比特币交易量上升。" if status == 200 else "WARNING"
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        bundle = await service.translate_event_texts(title, None, client=client)
        second = await service.translate_event_texts(title, None, client=client)
    assert len(calls) == 1
    if status == 429:
        assert not bundle.translated and bundle.error == "mymemory_daily_quota_exhausted"
        assert second.translation_status == "pending"
        assert service.backoff_remaining() > 23 * 3600
    else:
        assert bundle.translated_title == second.translated_title == "周一比特币交易量上升。"


def test_previous_provider_retry_deadline_does_not_delay_migration():
    service = MarketEventTranslationService(provider="mymemory", enabled=True)
    assert service.needs_translation(
        {
            "translation_status": "error",
            "translation_provider": "tencent_tmt",
            "translation_retry_after": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
        "Market volume rises",
        None,
    )
