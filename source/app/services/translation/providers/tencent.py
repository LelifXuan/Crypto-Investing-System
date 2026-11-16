from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class TencentTmtTranslationProvider:
    provider_key = "tencent_tmt"
    service = "tmt"
    action = "TextTranslate"
    version = "2018-03-21"

    # 进程级 QPS 门按旧文本接口默认 5 QPS 留余量保护；实际账号额度以
    # 控制台为准。批量减少请求数量，不提高请求频率上限。
    # 请求前按最小时距预约槽位（锁内只做排队，网络请求在锁外发出），
    # 稳定压在 4.5 QPS。
    MIN_INTERVAL_SECONDS = 0.22
    _gate: asyncio.Lock | None = None
    _next_slot_at: float = 0.0
    BATCH_CHARACTER_LIMIT = 5900
    BATCH_ITEM_LIMIT = 40

    @classmethod
    def _gate_for(cls) -> asyncio.Lock:
        if cls._gate is None:
            cls._gate = asyncio.Lock()
        return cls._gate

    async def translate_many(
        self,
        texts: list[str],
        *,
        source_language: str,
        target_language: str,
        client: httpx.AsyncClient,
    ) -> list[str]:
        # News summaries may contain a full article. Keep all source content,
        # split on whitespace where possible, then reassemble in source order.
        # Requests still use the same bounded batches and process-wide QPS gate.
        parts = [self.text_segments(text) for text in texts]
        translated = await self._translate_segments(
            [part for group in parts for part in group],
            source_language=source_language,
            target_language=target_language,
            client=client,
        )
        if any(not value.strip() for value in translated):
            raise RuntimeError("translation_provider_empty_segment")
        results, offset = [], 0
        for group in parts:
            results.append("\n".join(translated[offset : offset + len(group)]))
            offset += len(group)
        return results

    @classmethod
    def text_segments(cls, text: str) -> list[str]:
        parts = []
        while len(text) > cls.BATCH_CHARACTER_LIMIT:
            window = text[: cls.BATCH_CHARACTER_LIMIT]
            boundaries = list(re.finditer(r"\s+", window))
            end = boundaries[-1].end() if boundaries else len(window)
            # A very early whitespace must not produce thousands of tiny calls.
            if end < cls.BATCH_CHARACTER_LIMIT // 2:
                end = len(window)
            parts.append(text[:end])
            text = text[end:]
        if text or not parts:
            parts.append(text)
        return parts

    async def _translate_segments(
        self,
        texts: list[str],
        *,
        source_language: str,
        target_language: str,
        client: httpx.AsyncClient,
    ) -> list[str]:
        if not settings.tencent_tmt_secret_id or not settings.tencent_tmt_secret_key:
            raise RuntimeError("tencent_tmt_auth_missing")
        translated: list[str] = []
        for chunk in self.text_batches(texts):
            if len(chunk) == 1:
                translated.append(
                    await self._translate_one(
                        chunk[0],
                        source_language=source_language,
                        target_language=target_language,
                        client=client,
                    )
                )
                continue
            payload = {
                "SourceTextList": chunk,
                "Source": self._language_code(source_language),
                "Target": self._language_code(target_language),
                "ProjectId": settings.tencent_tmt_project_id,
            }
            try:
                result = await self._request(payload, client=client, action="TextTranslateBatch")
            except RuntimeError as exc:
                # Some accounts expose only the single-text legacy action.
                # Authentication, rate and transient failures must not fan out.
                if str(exc) not in {
                    "InvalidAction",
                    "UnsupportedOperation",
                    "UnauthorizedOperation",
                }:
                    raise
                logger.warning("Tencent batch unavailable (%s); using TextTranslate", exc)
                for text in chunk:
                    translated.append(
                        await self._translate_one(
                            text,
                            source_language=source_language,
                            target_language=target_language,
                            client=client,
                        )
                    )
                continue
            values = result.get("TargetTextList")
            if (
                not isinstance(values, list)
                or len(values) != len(chunk)
                or any(not isinstance(value, str) for value in values)
            ):
                raise RuntimeError("tencent_tmt_batch_response_mismatch")
            translated.extend(value.strip() for value in values)
        return translated

    @classmethod
    def text_batches(cls, texts: list[str]) -> list[list[str]]:
        batches: list[list[str]] = []
        chunk: list[str] = []
        characters = 0
        for text in texts:
            if len(text) > cls.BATCH_CHARACTER_LIMIT:
                raise ValueError("tencent_tmt_text_too_long")
            if chunk and (
                characters + len(text) > cls.BATCH_CHARACTER_LIMIT
                or len(chunk) >= cls.BATCH_ITEM_LIMIT
            ):
                batches.append(chunk)
                chunk, characters = [], 0
            chunk.append(text)
            characters += len(text)
        if chunk:
            batches.append(chunk)
        return batches

    async def _translate_one(
        self,
        text: str,
        *,
        source_language: str,
        target_language: str,
        client: httpx.AsyncClient,
    ) -> str:
        payload = {
            "SourceText": text,
            "Source": self._language_code(source_language),
            "Target": self._language_code(target_language),
            "ProjectId": settings.tencent_tmt_project_id,
        }
        result = await self._request(payload, client=client, action="TextTranslate")
        translated = str(result.get("TargetText") or "").strip()
        if not translated:
            raise RuntimeError("translation_provider_empty_segment")
        return translated

    async def _request(self, payload: dict, *, client: httpx.AsyncClient, action: str) -> dict:
        await self._reserve_rate_slot()
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        endpoint = settings.tencent_tmt_endpoint
        headers = self._signed_headers(body, action=action)
        response = await client.post(endpoint, content=body.encode("utf-8"), headers=headers)
        response.raise_for_status()
        data = response.json()
        result = data.get("Response", {})
        if "Error" in result:
            code = str(result["Error"].get("Code") or "tencent_tmt_error")
            raise RuntimeError(code)
        return result

    @classmethod
    async def _reserve_rate_slot(cls) -> None:
        """预约下一个可发请求的时间槽；等待在锁内，请求本身在锁外。"""
        async with cls._gate_for():
            wait = cls._next_slot_at - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            cls._next_slot_at = max(time.monotonic(), cls._next_slot_at) + cls.MIN_INTERVAL_SECONDS

    def _signed_headers(self, body: str, *, action: str | None = None) -> dict[str, str]:
        endpoint = settings.tencent_tmt_endpoint
        parsed = urlparse(endpoint)
        host = parsed.netloc or "tmt.tencentcloudapi.com"
        timestamp = int(datetime.now(tz=UTC).timestamp())
        date = datetime.fromtimestamp(timestamp, tz=UTC).strftime("%Y-%m-%d")
        content_type = "application/json; charset=utf-8"
        hashed_payload = hashlib.sha256(body.encode("utf-8")).hexdigest()
        canonical_headers = f"content-type:{content_type}\nhost:{host}\n"
        signed_headers = "content-type;host"
        canonical_request = "\n".join(
            [
                "POST",
                "/",
                "",
                canonical_headers,
                signed_headers,
                hashed_payload,
            ]
        )
        credential_scope = f"{date}/{self.service}/tc3_request"
        string_to_sign = "\n".join(
            [
                "TC3-HMAC-SHA256",
                str(timestamp),
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        secret_date = self._hmac_sha256(
            ("TC3" + settings.tencent_tmt_secret_key).encode("utf-8"), date
        )
        secret_service = self._hmac_sha256(secret_date, self.service)
        secret_signing = self._hmac_sha256(secret_service, "tc3_request")
        signature = hmac.new(
            secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        authorization = (
            "TC3-HMAC-SHA256 "
            f"Credential={settings.tencent_tmt_secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return {
            "Authorization": authorization,
            "Content-Type": content_type,
            "Host": host,
            "X-TC-Action": action or self.action,
            "X-TC-Version": self.version,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Region": settings.tencent_tmt_region,
        }

    @staticmethod
    def _hmac_sha256(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    @staticmethod
    def _language_code(language: str) -> str:
        key = (language or "").lower()
        if key in {"zh", "zh-cn", "zh_cn", "chinese"}:
            return "zh"
        if key in {"en", "en-us", "en_us", "english"}:
            return "en"
        return key or "auto"
