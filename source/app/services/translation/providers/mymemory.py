from __future__ import annotations

import html

import httpx

from app.core.config import settings


def text_segments(text: str):
    """MyMemory caps q at 500 UTF-8 bytes. Prefer word boundaries in long articles."""
    encoded = text.strip().encode("utf-8")
    while len(encoded) > 500:
        prefix = encoded[:500].decode("utf-8", errors="ignore")
        words = prefix.rsplit(None, 1)
        segment = words[0] if len(words) == 2 else prefix
        yield segment
        encoded = encoded[len(segment.encode("utf-8")) :].lstrip()
    if encoded:
        yield encoded.decode("utf-8")


class MyMemoryTranslationProvider:
    async def translate_many(
        self,
        texts: list[str],
        *,
        source_language: str,
        target_language: str,
        client: httpx.AsyncClient,
    ) -> list[str]:
        results = []
        for text in texts:
            translated = []
            for segment in text_segments(text):
                response = await client.get(
                    settings.market_events_translation_base_url,
                    params={"q": segment, "langpair": f"{source_language}|{target_language}"},
                )
                if response.status_code == 429:
                    raise RuntimeError("mymemory_daily_quota_exhausted")
                if not response.is_success:
                    raise RuntimeError(f"mymemory_http_{response.status_code}")
                data = response.json()
                if data.get("quotaFinished") or str(data.get("responseStatus")) == "429":
                    raise RuntimeError("mymemory_daily_quota_exhausted")
                if str(data.get("responseStatus")) != "200":
                    raise RuntimeError("mymemory_translation_failed")
                value = (data.get("responseData") or {}).get("translatedText")
                if not isinstance(value, str) or not value.strip():
                    raise RuntimeError("mymemory_missing_translation")
                translated.append(html.unescape(value).strip())
            results.append(" ".join(translated))
        return results
