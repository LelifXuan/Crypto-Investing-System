from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from app.core.config import settings
from app.services.translation.normalizer import (
    LOCAL_GLOSSARY,
    is_legacy_glossary_result,
    is_probably_mojibake,
    looks_like_english,
    normalize_segment,
    normalized_text_hash,
)
from app.services.translation.payload import TRANSLATION_FIELDS, complete_translation


@dataclass(slots=True)
class TranslationBundle:
    original_title: str
    original_summary: str
    translated_title: str | None = None
    translated_summary: str | None = None
    translated: bool = False
    translation_status: str = "disabled"
    provider: str = "none"
    source_language: str = "en"
    target_language: str = settings.market_events_translation_target_lang
    error: str | None = None


class MarketEventTranslationService:
    """Small, resilient translation facade for market event text."""

    _provider_backoff_until: dict[str, float] = {}

    def __init__(self, *, enabled: bool | None = None, provider: str | None = None) -> None:
        configured_enabled = settings.market_events_translate_enabled
        self.enabled = configured_enabled if enabled is None else enabled
        default_provider = settings.market_events_translation_provider
        self.provider = (provider or default_provider or "none").lower()
        self.target_language = settings.market_events_translation_target_lang
        self.source_language = "en"
        self.segment_cache: dict[str, str] = {}
        self._segment_tasks: dict[str, asyncio.Task] = {}
        self._segment_errors: dict[str, Exception] = {}
        self.prefetch_requested_segments = 0
        self.prefetch_cache_hits = 0

    async def prefetch_segments(self, texts: list[str], *, client: httpx.AsyncClient) -> None:
        """Fetch unique cache misses in bounded provider batches before publication."""
        from app.services.translation.providers.router import get_translation_provider
        from app.services.translation.providers.tencent import TencentTmtTranslationProvider

        if self.provider not in {"tencent_tmt", "tencent", "tmt"} or self._provider_in_backoff():
            return
        missing: dict[str, str] = {}
        for text in texts:
            value = normalize_segment(self._clean_text(text))
            if not looks_like_english(value):
                continue
            key = normalized_text_hash(value)
            if key in self.segment_cache:
                self.prefetch_cache_hits += 1
            else:
                missing[key] = value
        provider = get_translation_provider(self.provider)
        if provider is None:
            return
        # Bound each remote request; successful earlier chunks remain usable
        # even if a later chunk fails. Never retry the same failed chunk per event.
        bounded = [
            value
            for value in missing.values()
            if len(value) <= TencentTmtTranslationProvider.BATCH_CHARACTER_LIMIT
        ]
        requests = TencentTmtTranslationProvider.text_batches(bounded) + [
            [value]
            for value in missing.values()
            if len(value) > TencentTmtTranslationProvider.BATCH_CHARACTER_LIMIT
        ]
        for chunk in requests:
            self.prefetch_requested_segments += len(chunk)
            try:
                values = await provider.translate_many(
                    chunk,
                    source_language=self.source_language,
                    target_language=self.target_language,
                    client=client,
                )
                if len(values) != len(chunk):
                    raise ValueError("translation_provider_batch_response_mismatch")
                for source, value in zip(chunk, values, strict=True):
                    result = self._clean_text(value)
                    key = normalized_text_hash(source)
                    if (
                        not result
                        or normalize_segment(result) == source
                        or is_legacy_glossary_result(source, result)
                    ):
                        self._segment_errors[key] = ValueError("translation_provider_empty_result")
                    else:
                        self.segment_cache[key] = result
            except Exception as exc:
                self._mark_provider_backoff(str(exc))
                for source in chunk:
                    self._segment_errors[normalized_text_hash(source)] = exc

    def _mark_provider_backoff(self, reason: str, *, seconds: int = 30) -> bool:
        # 2026-10-11（翻译提效批）：429 退避 300s → 30s。免费档限流窗口
        # 秒级即恢复；此前一次 429 会让整个 provider 停摆 5 分钟，是吞吐
        # 瓶颈之一。返回是否真的进入退避（供测试断言）。
        text = str(reason).lower()
        if text == "mymemory_daily_quota_exhausted":
            self._provider_backoff_until[self.provider] = time.monotonic() + 24 * 3600
            return True
        if (
            "429" in text
            or "too many" in text
            or "requestlimitexceeded" in text
            or "limitexceeded" in text
        ):
            self._provider_backoff_until[self.provider] = time.monotonic() + seconds
            return True
        return False

    def backoff_remaining(self) -> float:
        return max(0, self._provider_backoff_until.get(self.provider, 0) - time.monotonic())

    def _provider_in_backoff(self) -> bool:
        return self.backoff_remaining() > 0

    def http_client(self) -> httpx.AsyncClient:
        # Anonymous MyMemory quota belongs to one egress IP. Keep its route stable.
        return httpx.AsyncClient(
            timeout=settings.market_events_translation_timeout_seconds,
            trust_env=self.provider != "mymemory",
        )

    @staticmethod
    def looks_like_english(text: str | None) -> bool:
        return looks_like_english(text)

    @staticmethod
    def is_probably_mojibake(text: str | None) -> bool:
        return is_probably_mojibake(text)

    @classmethod
    def should_translate_content(cls, title: str | None, summary: str | None) -> bool:
        return cls.looks_like_english(title) or cls.looks_like_english(summary)

    def needs_translation(
        self, payload: dict | None, title: str | None, summary: str | None
    ) -> bool:
        if not self.enabled or self.provider in {"none", "disabled"}:
            return False
        payload = dict(payload or {})
        source_changed = any(
            f"original_{field}" in payload
            and normalize_segment(payload[f"original_{field}"] or "")
            != normalize_segment(source or "")
            for field, source in (("title", title), ("summary", summary))
        )
        if (
            source_changed
            or payload.get("translation_target_language", self.target_language)
            != self.target_language
        ):
            return self.should_translate_content(title, summary)
        if (
            complete_translation(payload, title, summary)
            and payload.get("translation_target_language", self.target_language)
            == self.target_language
        ):
            return False
        retry_after = payload.get("translation_retry_after")
        if retry_after and payload.get("translation_provider", self.provider) == self.provider:
            try:
                retry_after_ts = datetime.fromisoformat(str(retry_after).replace("Z", "+00:00"))
                if retry_after_ts.tzinfo is None:
                    retry_after_ts = retry_after_ts.replace(tzinfo=timezone.utc)
                if retry_after_ts > datetime.now(timezone.utc):
                    return False
            except ValueError:
                pass
        return self.should_translate_content(title, summary)

    def build_initial_payload(
        self, existing_payload: dict | None, title: str | None, summary: str | None
    ) -> dict:
        if complete_translation(existing_payload, title, summary) and not self.needs_translation(
            existing_payload, title, summary
        ):
            return dict(existing_payload)
        existing_payload = dict(existing_payload or {})
        for key in TRANSLATION_FIELDS:
            existing_payload.pop(key, None)
        status = (
            "pending" if self.needs_translation(existing_payload, title, summary) else "skipped"
        )
        if not self.enabled:
            status = "disabled"
        bundle = TranslationBundle(
            original_title=self._clean_text(title),
            original_summary=self._clean_text(summary),
            translation_status=status,
            provider=self.provider if self.enabled else "none",
            target_language=self.target_language,
        )
        return self.build_payload(existing_payload, bundle)

    async def translate_event_texts(
        self,
        title: str,
        summary: str | None,
        *,
        client: httpx.AsyncClient | None = None,
        event_id: str | None = None,
    ) -> TranslationBundle:
        del event_id
        original_title = self._clean_text(title)
        original_summary = self._clean_text(summary)
        if not self.enabled or self.provider in {"none", "disabled"}:
            return TranslationBundle(
                original_title=original_title,
                original_summary=original_summary,
                translation_status="disabled",
                provider="none",
            )
        if self._provider_in_backoff() and any(
            self.should_translate_content(value, None)
            and normalized_text_hash(value) not in self.segment_cache
            for value in (original_title, original_summary)
        ):
            return TranslationBundle(
                original_title=original_title,
                original_summary=original_summary,
                translated=False,
                translation_status="pending",
                provider=self.provider,
                target_language=self.target_language,
            )

        own_client = client is None
        if own_client:
            client = self.http_client()
        try:
            texts = [original_title]
            if original_summary:
                texts.append(original_summary)
            # 2026-10-11（翻译提效批）：标题与摘要并行翻译。此前串行 await，
            # 每条事件要等 2 个网络往返；腾讯 TextTranslate 单请求单文本，
            # 并行后单事件延迟 ≈ 一次请求耗时。
            translated = list(
                await asyncio.gather(
                    *(self.translate_text(item, client=client) for item in texts),
                    return_exceptions=True,
                )
            )
            for value in translated:
                if isinstance(value, BaseException):
                    raise value
            translated_title = translated[0] if len(translated) > 0 else original_title
            translated_summary = translated[1] if len(translated) > 1 else original_summary
            return TranslationBundle(
                original_title=original_title,
                original_summary=original_summary,
                translated_title=translated_title,
                translated_summary=translated_summary,
                translated=True,
                translation_status="translated",
                provider=self.provider,
                target_language=self.target_language,
            )
        except Exception as exc:
            self._mark_provider_backoff(str(exc))
            return TranslationBundle(
                original_title=original_title,
                original_summary=original_summary,
                translated=False,
                translation_status="error",
                provider=self.provider,
                target_language=self.target_language,
                error=self._sanitize_error(exc),
            )
        finally:
            if own_client and client is not None:
                await client.aclose()

    async def translate_text(self, text: str, *, client: httpx.AsyncClient) -> str:
        cleaned = normalize_segment(self._clean_text(text))
        if not cleaned or not looks_like_english(cleaned):
            return cleaned
        key = normalized_text_hash(cleaned)
        if key in self.segment_cache:
            return self.segment_cache[key]
        if key in self._segment_errors:
            raise self._segment_errors[key]
        task = self._segment_tasks.get(key)
        if task is None:
            task = asyncio.create_task(self._translate_uncached(cleaned, client=client))
            self._segment_tasks[key] = task
        try:
            result = await task
            self.segment_cache[key] = result
            return result
        finally:
            if task.done() and self._segment_tasks.get(key) is task:
                self._segment_tasks.pop(key, None)

    async def _translate_uncached(self, cleaned: str, *, client: httpx.AsyncClient) -> str:
        if self.provider in {"local", "local_glossary", "glossary"}:
            return self.local_glossary_translate(cleaned)
        from app.services.translation.providers.router import get_translation_provider

        provider_obj = get_translation_provider(self.provider)
        if provider_obj is None:
            raise ValueError("translation_provider_unavailable")
        try:
            translated = await provider_obj.translate_many(
                [cleaned],
                source_language=self.source_language,
                target_language=self.target_language,
                client=client,
            )
        except Exception as exc:
            self._mark_provider_backoff(str(exc))
            raise
        result = self._clean_text(translated[0] if translated else "")
        if (
            not result
            or normalize_segment(result) == cleaned
            or is_legacy_glossary_result(cleaned, result)
        ):
            raise ValueError("translation_provider_empty_result")
        return result

    def local_glossary_translate(self, text: str) -> str:
        translated = self._clean_text(text)
        for source, target in sorted(LOCAL_GLOSSARY.items(), key=lambda item: -len(item[0])):
            translated = re.sub(
                rf"\b{re.escape(source)}\b",
                target,
                translated,
                flags=re.IGNORECASE,
            )
        return translated

    def build_payload(self, existing_payload: dict | None, bundle: TranslationBundle) -> dict:
        payload = dict(existing_payload or {})
        payload["original_title"] = self._clean_text(bundle.original_title)
        payload["original_summary"] = self._clean_text(bundle.original_summary)
        payload["translation_provider"] = bundle.provider
        payload["translation_target_language"] = bundle.target_language
        payload["translation_status"] = bundle.translation_status
        if not bundle.translated:
            payload.pop("translated_title", None)
            payload.pop("translated_summary", None)
        if bundle.translated_title:
            payload["translated_title"] = self._clean_text(bundle.translated_title)
        if bundle.translated_summary:
            payload["translated_summary"] = self._clean_text(bundle.translated_summary)
        if bundle.error:
            payload["translation_error"] = self._sanitize_error_message(bundle.error)
            from datetime import timedelta

            payload["translation_retry_after"] = (
                datetime.now(timezone.utc)
                + timedelta(
                    seconds=max(
                        settings.market_events_translation_retry_delay_seconds,
                        self.backoff_remaining(),
                    )
                )
            ).isoformat()
        else:
            payload.pop("translation_error", None)
            payload.pop("translation_retry_after", None)
        return payload

    def text_cache_key(self, text: str) -> str:
        return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

    @staticmethod
    def _sanitize_error(exc: Exception) -> str:
        text = str(exc) or type(exc).__name__
        return MarketEventTranslationService._sanitize_error_message(text)

    @staticmethod
    def _sanitize_error_message(message: str) -> str:
        text = str(message or "")
        for marker in ("SecretId", "SecretKey", "Authorization", "Credential="):
            if marker in text:
                return "translation_provider_error"
        return text[:240]

    @staticmethod
    def _clean_text(value: str | None) -> str:
        text = str(value or "")
        replacements = {
            "\ufffds": "'s",
            "\ufffdS": "'s",
            "\ufffd": "'",
            "\u2018": "'",
            "\u2019": "'",
            "\u201c": '"',
            "\u201d": '"',
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        return text.strip()
