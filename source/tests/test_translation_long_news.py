"""Long articles are translated completely, never truncated to a valid prefix."""

import pytest
from test_translation_batch_pipeline import Client
from test_translation_batch_pipeline import credentials as credentials

from app.services.translation import MarketEventTranslationService
from app.services.translation.providers.tencent import TencentTmtTranslationProvider


@pytest.fixture(autouse=True)
def isolated_provider_clock(monkeypatch):
    monkeypatch.setattr(MarketEventTranslationService, "_provider_backoff_until", {})


@pytest.mark.parametrize("text", ["News paragraph. " * 800, "x" * 10935, "😀 bitcoin. " * 1300])
def test_long_text_segmentation_is_lossless_and_bounded(text):
    parts = TencentTmtTranslationProvider.text_segments(text)
    assert "".join(parts) == text
    assert len(parts) > 1
    assert all(0 < len(part) <= 5900 for part in parts)


@pytest.mark.asyncio
async def test_long_prefetch_reassembles_all_chunks_and_reuses_whole_text(credentials):
    text = "Long market article. " * 560
    client = Client()
    service = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    await service.prefetch_segments(["Market headline", text], client=client)
    calls = len(client.calls)
    result = await service.translate_event_texts("Market headline", text, client=client)
    assert result.translation_status == "translated"
    assert len(client.calls) == calls
    parts = TencentTmtTranslationProvider.text_segments(text)
    assert result.translated_summary == "\n".join("译文：" + part.strip() for part in parts)
    for _, payload in client.calls:
        texts = payload.get("SourceTextList", [payload.get("SourceText", "")])
        assert sum(map(len, texts)) <= 5900


@pytest.mark.asyncio
async def test_later_chunk_failure_cannot_publish_partial_translation(credentials):
    class LateFailure(Client):
        async def post(self, *args, **kwargs):
            if self.calls:
                raise RuntimeError("AuthFailure.SignatureFailure")
            return await super().post(*args, **kwargs)

    client = LateFailure()
    service = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    text = "Bitcoin market report. " * 600
    await service.prefetch_segments([text], client=client)
    calls = len(client.calls)
    result = await service.translate_event_texts(text, None, client=client)
    assert result.translation_status == "error"
    assert not result.translated_title
    assert result.original_title == text.strip()
    assert len(client.calls) == calls
