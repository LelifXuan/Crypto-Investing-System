from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin
from xml.etree import ElementTree

import httpx

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketEvent, MarketEventInstrument
from app.repositories.market_repository import MarketRepository
from app.services.market_event_sources import (
    MarketEventSource,
    load_market_event_normalization_rules,
    load_market_event_sources,
)
from app.services.network.http_client_factory import client_for_source
from app.services.translation import MarketEventTranslationService
from app.workers.market_event_translation import market_event_translation_worker

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class FeedEntry:
    title: str
    summary: str
    link: str
    published_at: datetime
    source: str
    source_id: str
    category: str
    reliability: str
    importance: str
    tags: list[str]
    source_time_kind: str = "published"
    source_published_at: datetime | None = None


class MarketEventFeedService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository
        self.sources = [item for item in load_market_event_sources() if item.enabled]
        self.rules = load_market_event_normalization_rules()
        self.translator = MarketEventTranslationService(enabled=True)

    async def sync_default_feeds(self) -> int:
        # 2026-10-11（翻译提效批）：写会话纪律重构（§九.4）。此前调用方
        # （feed worker run_once）把整个 8 源网络同步包在一个 writer session
        # 里——单源抓取最慢 10s × 8 源 + 逐条入库，写锁被持有数分钟，
        # 翻译落库 / 事件查询写入全部排队饿死。现在：品种目录一次性读会话
        # 读取；每源抓取（无锁）后用一次短 writer session 批量入库。
        total = 0
        translation_queue: list[str] = []
        queued_ids: set[str] = set()
        async with db_manager.session() as session:
            instruments = await MarketRepository(session).list_instruments()
        # Use the same detected route as the public-market collectors. Relying
        # on HTTPX environment discovery alone misses the Windows system proxy.
        async with client_for_source(
            "market_events",
            timeout=settings.gateio_timeout_seconds,
            follow_redirects=True,
        ) as client:
            for source in self.sources:
                if source.access_mode not in {"rss", "atom", "rss_or_atom", "html"}:
                    continue
                try:
                    entries = await self._fetch_feed(client, source)
                except Exception as exc:  # pragma: no cover
                    logger.warning(
                        "market event feed fetch failed for %s: %s",
                        source.source_id,
                        f"HTTP_{exc.response.status_code}"
                        if isinstance(exc, httpx.HTTPStatusError)
                        else type(exc).__name__,
                    )
                    continue
                if not entries:
                    continue
                latest = max(entry.source_published_at or entry.published_at for entry in entries)
                if datetime.now(timezone.utc) - latest > timedelta(days=7):
                    logger.warning(
                        "market event feed latest source time is older than seven days: %s %s",
                        source.source_id,
                        latest.isoformat(),
                    )
                saved_ids = await self._persist_entries(source, entries, instruments)
                for event_id, payload_json, title, summary in saved_ids:
                    total += 1
                    if event_id not in queued_ids and self.translator.needs_translation(
                        payload_json, title, summary
                    ):
                        translation_queue.append(event_id)
                        queued_ids.add(event_id)
        if translation_queue:
            await market_event_translation_worker.enqueue_event_ids(translation_queue)
        return total

    async def _persist_entries(
        self,
        source: MarketEventSource,
        entries: list[FeedEntry],
        instruments: list[Any],
    ) -> list[tuple[str, dict, str, str]]:
        """把一个源的全部条目写进一次短 writer session（§九.4：锁内无网络）。"""
        saved: list[tuple[str, dict, str, str]] = []
        async with db_manager.writer_session() as session:
            repo = MarketRepository(session)
            for entry in entries:
                payload_json = self.translator.build_initial_payload(
                    {
                        "link": entry.link,
                        "source_id": entry.source_id,
                        "official_priority": source.official_priority,
                        "access_confidence": source.access_confidence,
                        "importance": entry.importance,
                        "tags": entry.tags,
                        "feed_url": source.entry_url,
                        "source_event_time_kind": entry.source_time_kind,
                        "source_published_at": entry.source_published_at.isoformat()
                        if entry.source_published_at is not None
                        else None,
                    },
                    entry.title,
                    entry.summary,
                )
                saved_event = await repo.add_market_event(
                    MarketEvent(
                        event_id=self._event_id(entry),
                        category=entry.category,
                        title=self._clean_text(entry.title),
                        summary=self._clean_text(entry.summary),
                        source=entry.source,
                        reliability=entry.reliability,
                        ts_event=entry.published_at,
                        payload_json=payload_json,
                    )
                )
                await repo.add_market_event_links(
                    [
                        MarketEventInstrument(
                            event_id=saved_event.event_id,
                            instrument_id=item,
                        )
                        for item in self._match_instruments(entry, instruments)
                    ]
                )
                saved.append(
                    (saved_event.event_id, saved_event.payload_json, entry.title, entry.summary)
                )
        return saved

    async def _fetch_feed(
        self,
        client: httpx.AsyncClient,
        source: MarketEventSource,
    ) -> list[FeedEntry]:
        response = await client.get(source.entry_url)
        response.raise_for_status()
        response_text = response.text
        content_type = response.headers.get("content-type", "")
        if source.access_mode == "html" or self._looks_like_html(response_text, content_type):
            return self._parse_html_feed(response_text, source)
        try:
            root = ElementTree.fromstring(response_text)
        except ElementTree.ParseError:
            if self._supports_html_fallback(source):
                return self._parse_html_feed(response_text, source)
            if self._looks_like_html(response_text, content_type):
                return self._parse_html_feed(response_text, source)
            raise
        if root.tag.endswith("feed"):
            return self._parse_atom_feed(root, source)
        return self._parse_rss_feed(root, source)

    @staticmethod
    def _looks_like_html(text: str, content_type: str) -> bool:
        content_type = (content_type or "").lower()
        sample = (text or "").lstrip().lower()
        return "html" in content_type or sample.startswith(("<!doctype html", "<html"))

    def _parse_html_feed(self, text: str, source: MarketEventSource) -> list[FeedEntry]:
        if self._supports_html_fallback(source):
            return self._parse_panews_html(text, source)
        return []

    @staticmethod
    def _supports_html_fallback(source: MarketEventSource) -> bool:
        return "panews" in source.source_id.lower() or "panewslab" in source.entry_url.lower()

    def _parse_panews_html(self, text: str, source: MarketEventSource) -> list[FeedEntry]:
        if source.item_limit <= 0:
            return []
        script_match = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*)</script>', text, re.S)
        if not script_match:
            return []
        try:
            payload = json.loads(script_match.group(1))
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, list):
            return []
        entries: list[FeedEntry] = []
        for item in payload:
            if not isinstance(item, dict) or not {"slug", "title", "desc", "createdAt"} <= set(
                item.keys()
            ):
                continue
            title = self._resolve_nuxt_ref(payload, item.get("title"))
            summary = self._clean_html(self._resolve_nuxt_ref(payload, item.get("desc")))
            slug = self._resolve_nuxt_ref(payload, item.get("slug"))
            created_at = self._resolve_nuxt_ref(payload, item.get("createdAt"))
            if not title or not slug or not created_at:
                continue
            try:
                published_at = self._parse_pub_date(created_at)
            except ValueError as error:
                logger.warning("market event skipped: source=%s %s", source.source_id, error)
                continue
            category = self._infer_category(source, title, summary)
            entries.append(
                FeedEntry(
                    title=self._clean_text(title),
                    summary=self._clean_text(summary),
                    link=urljoin(source.entry_url, f"/zh/articles/{slug}"),
                    published_at=published_at,
                    source=source.provider_name,
                    source_id=source.source_id,
                    category=category,
                    reliability=source.reliability,
                    importance=self._infer_importance(title, summary),
                    tags=list(source.tags),
                    source_published_at=published_at,
                )
            )
            if len(entries) >= source.item_limit:
                break
        return entries

    @staticmethod
    def _resolve_nuxt_ref(payload: list[Any], value: Any) -> str:
        if isinstance(value, int) and 0 <= value < len(payload):
            resolved = payload[value]
            return resolved.strip() if isinstance(resolved, str) else ""
        return value.strip() if isinstance(value, str) else ""

    def _parse_rss_feed(
        self,
        root: ElementTree.Element,
        source: MarketEventSource,
    ) -> list[FeedEntry]:
        return self._parse_items(root.findall(".//item"), source, self._build_entry_from_rss_item)

    def _parse_atom_feed(
        self,
        root: ElementTree.Element,
        source: MarketEventSource,
    ) -> list[FeedEntry]:
        return self._parse_items(
            root.findall(".//{*}entry"), source, self._build_entry_from_atom_item
        )

    def _parse_items(
        self,
        items: list[ElementTree.Element],
        source: MarketEventSource,
        build: Callable[[ElementTree.Element, MarketEventSource], FeedEntry],
    ) -> list[FeedEntry]:
        if source.item_limit <= 0:
            return []
        entries: list[FeedEntry] = []
        for item in items:
            try:
                entries.append(build(item, source))
            except ValueError as error:
                logger.warning("market event skipped: source=%s %s", source.source_id, error)
            if len(entries) >= source.item_limit:
                break
        return entries

    def _build_entry_from_rss_item(
        self,
        item: ElementTree.Element,
        source: MarketEventSource,
    ) -> FeedEntry:
        title = self._clean_text(self._text(item, "title"))
        summary = self._clean_text(self._clean_html(self._text(item, "description")))
        published_at = self._parse_pub_date(self._text(item, "pubDate"))
        return FeedEntry(
            title=title,
            summary=summary,
            link=self._text(item, "link"),
            published_at=published_at,
            source=source.provider_name,
            source_id=source.source_id,
            category=self._infer_category(source, title, summary),
            reliability=source.reliability,
            importance=self._infer_importance(title, summary),
            tags=list(source.tags),
            source_published_at=published_at,
        )

    def _build_entry_from_atom_item(
        self,
        item: ElementTree.Element,
        source: MarketEventSource,
    ) -> FeedEntry:
        title = self._clean_text(self._text_ns(item, "title"))
        summary = self._clean_text(
            self._clean_html(self._text_ns(item, "summary") or self._text_ns(item, "content"))
        )
        updated = self._text_ns(item, "updated")
        published = self._text_ns(item, "published")
        try:
            source_published_at = self._parse_pub_date(published) if published else None
        except ValueError:
            source_published_at = None
        if updated:
            try:
                event_time = self._parse_pub_date(updated)
                time_kind = "updated"
            except ValueError:
                if source_published_at is None:
                    raise
                event_time, time_kind = source_published_at, "published"
        elif source_published_at is not None:
            event_time, time_kind = source_published_at, "published"
        else:
            raise ValueError("event_time_missing_or_invalid")
        return FeedEntry(
            title=title,
            summary=summary,
            link=self._atom_link(item),
            published_at=event_time,
            source=source.provider_name,
            source_id=source.source_id,
            category=self._infer_category(source, title, summary),
            reliability=source.reliability,
            importance=self._infer_importance(title, summary),
            tags=list(source.tags),
            source_time_kind=time_kind,
            source_published_at=source_published_at,
        )

    @staticmethod
    def _text(node: ElementTree.Element, tag: str) -> str:
        child = node.find(tag)
        return (child.text or "").strip() if child is not None and child.text else ""

    @staticmethod
    def _text_ns(node: ElementTree.Element, tag: str) -> str:
        child = node.find(f".//{{*}}{tag}")
        return (child.text or "").strip() if child is not None and child.text else ""

    @staticmethod
    def _atom_link(node: ElementTree.Element) -> str:
        for child in node.findall(".//{*}link"):
            href = (child.attrib.get("href") or "").strip()
            if href:
                return href
        return ""

    @staticmethod
    def _clean_html(value: str) -> str:
        text = html.unescape(value or "")
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", text).strip()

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

    @staticmethod
    def _parse_pub_date(value: str) -> datetime:
        if not value:
            raise ValueError("event_time_missing_or_invalid")
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError) as error:
                raise ValueError("event_time_missing_or_invalid") from error
        if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("event_time_timezone_unknown")
        return parsed.astimezone(timezone.utc)

    def _infer_category(self, source: MarketEventSource, title: str, summary: str) -> str:
        haystack = f"{title} {summary}".lower()
        for category, keywords in self.rules.get("category_rules", {}).items():
            if any(keyword.lower() in haystack for keyword in keywords or []):
                return category
        return "news" if source.category in {"newsflash", "news"} else source.category

    def _infer_importance(self, title: str, summary: str) -> str:
        haystack = f"{title} {summary}".lower()
        importance_rules = self.rules.get("importance_rules", {})
        for level in ("high", "medium"):
            if any(
                keyword.lower() in haystack for keyword in importance_rules.get(level, []) or []
            ):
                return level
        return "low"

    @staticmethod
    def _event_id(entry: FeedEntry) -> str:
        slug = f"{entry.link}|{entry.title}|{entry.published_at.isoformat()}"
        digest = hashlib.sha1(slug.encode("utf-8")).hexdigest()[:24]
        return f"feed-{digest}"

    def _match_instruments(self, entry: FeedEntry, instruments: list[Any]) -> list[str]:
        text = f"{entry.title} {entry.summary}".upper()
        keyword_map = self.rules.get("symbol_keywords", {})
        matched: list[str] = []
        for instrument in instruments:
            base = str(getattr(instrument, "base_ccy", "")).upper()
            tokens = keyword_map.get(base, [base])
            if any(token and str(token).upper() in text for token in tokens):
                matched.append(instrument.instrument_id)
        return matched
