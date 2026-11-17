from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.core.paths import app_paths
from app.services.network.http_client_factory import client_for_source

logger = logging.getLogger(__name__)

UTC = timezone.utc
ETF_GROUPS: dict[str, dict[str, Any]] = {
    "halo": {
        "group_label": "HALO",
        "items": [
            {"code": "563010", "name": "\u7535\u4fe1ETF", "market": "SH", "order": 20},
            {"code": "512660", "name": "\u519b\u5de5ETF", "market": "SH", "order": 30},
            {"code": "516950", "name": "\u57fa\u5efaETF", "market": "SH", "order": 40},
            {"code": "512400", "name": "\u6709\u8272\u91d1\u5c5eETF", "market": "SH", "order": 50},
            {"code": "159930", "name": "\u80fd\u6e90ETF", "market": "SZ", "order": 60},
            {"code": "561560", "name": "\u7535\u529bETF", "market": "SH", "order": 70},
        ],
    },
    "cashflow": {
        "group_label": "\u73b0\u91d1\u6d41",
        "items": [
            {"code": "159201", "name": "\u73b0\u91d1\u6d41ETF", "market": "SZ", "order": 10},
        ],
    },
}

EASTMONEY_FIELDS = "f12,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18,f20,f21,f8,f10,f13,f124"
EASTMONEY_BACKUP_BASE_URLS = (
    "https://push2.eastmoney.com",
    "https://push2his.eastmoney.com",
)
SINA_QUOTE_URL = "https://hq.sinajs.cn/list="
SINA_QUOTE_PATTERN = re.compile(r'var hq_str_(?P<symbol>[a-z]{2}\d+)="(?P<body>.*)";?')


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def secid_for_code(code: str) -> str:
    normalized = str(code).strip()
    return f"1.{normalized}" if normalized.startswith(("5", "6")) else f"0.{normalized}"


def market_for_code(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6")) else "SZ"


def to_decimal_or_none(value: Any) -> Decimal | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        # 价格/金额/数量事实：Decimal 端到端，禁止经 float 往返（T2-residual 清偿）。
        # Decimal(str(...)) 保留原始十进制精度；非有限值一律视为缺失。
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError, ArithmeticError):
        return None
    return parsed if parsed.is_finite() else None


def to_float_or_none(value: Any) -> float | None:
    # 无量纲比率（涨跌幅/换手率/量比）仍用 float：仅作展示统计，不进金额计算。
    # 价格/金额字段禁止调用本函数，须用 to_decimal_or_none。
    if value in (None, "", "-", "--"):
        return None
    try:
        number = float(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def ts_to_datetime_or_none(value: Any) -> datetime | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        return datetime.fromtimestamp(int(float(value)), tz=UTC)
    except (ValueError, TypeError, OSError):
        return None


@dataclass(slots=True)
class AShareETFQuote:
    code: str
    name: str
    source_name: str | None
    group: str
    group_label: str
    market: str
    secid: str
    # 价格/金额/数量事实：Decimal 端到端（T2-residual 清偿）。
    # 无量纲比率（change_pct/turnover_rate/volume_ratio）保持 float。
    last_price: Decimal | None
    change_pct: float | None
    change_amount: Decimal | None
    volume: Decimal | None
    amount: Decimal | None
    high: Decimal | None
    low: Decimal | None
    open: Decimal | None
    prev_close: Decimal | None
    turnover_rate: float | None
    volume_ratio: float | None
    quote_time: datetime | None
    source: str | None
    status: Literal["ok", "missing", "unavailable"] = "ok"
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        # JSON/cache 边界：Decimal 转十进制字符串（与 AShareEtfQuoteRead.Money
        # 的 PlainSerializer 口径一致）；float 比率与 datetime 保持原样。
        payload = asdict(self)
        for key in (
            "last_price",
            "change_amount",
            "volume",
            "amount",
            "high",
            "low",
            "open",
            "prev_close",
        ):
            value = payload.get(key)
            payload[key] = str(value) if isinstance(value, Decimal) else None
        return payload


class EastmoneyDirectETFClient:
    provider_id = "eastmoney_direct"

    def __init__(self, *, base_url: str, timeout_seconds: int) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None

    async def fetch_quotes(self, requested_items: list[dict[str, Any]]) -> list[AShareETFQuote]:
        by_code = {str(item["code"]): item for item in requested_items}
        params = {
            "fltt": "2",
            "invt": "2",
            "fields": EASTMONEY_FIELDS,
            "secids": ",".join(secid_for_code(code) for code in by_code),
        }
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
            ),
            "Referer": "https://quote.eastmoney.com/",
            "Accept": "application/json,text/plain,*/*",
        }
        base_urls = [
            self.base_url,
            *[url for url in EASTMONEY_BACKUP_BASE_URLS if url != self.base_url],
        ]
        errors: list[str] = []
        for attempt in range(2):
            for base_url in base_urls:
                try:
                    async with client_for_source(
                        "eastmoney_direct",
                        timeout=self.timeout_seconds,
                        headers=headers,
                    ) as client:
                        response = await client.get(
                            f"{base_url}/api/qt/ulist.np/get",
                            params=params,
                        )
                        response.raise_for_status()
                        payload = response.json()
                    quotes = self._parse_payload(payload, by_code)
                    self.last_success_at = utc_now()
                    self.last_error = None
                    return quotes
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{base_url}: {type(exc).__name__}")
            if attempt == 0:
                await self._tiny_backoff()
        self.last_error = "; ".join(errors) or "eastmoney_unavailable"
        logger.warning("Eastmoney ETF fetch failed: %s", self.last_error)
        raise RuntimeError(self.last_error)

    @staticmethod
    async def _tiny_backoff() -> None:
        import asyncio

        await asyncio.sleep(0.35)

    def _parse_payload(
        self,
        payload: dict[str, Any] | None,
        by_code: dict[str, dict[str, Any]],
    ) -> list[AShareETFQuote]:
        rows = ((payload or {}).get("data") or {}).get("diff") or []
        if not rows:
            self.last_error = "empty_eastmoney_diff"
            raise RuntimeError(self.last_error)

        quote_by_code: dict[str, AShareETFQuote] = {}
        for row in rows:
            code = str(row.get("f12") or "").strip()
            if not code or code not in by_code:
                continue
            item = by_code[code]
            quote_by_code[code] = AShareETFQuote(
                code=code,
                name=str(item.get("name") or code),
                source_name=row.get("f14"),
                group=str(item.get("group") or ""),
                group_label=str(item.get("group_label") or ""),
                market=market_for_code(code),
                secid=secid_for_code(code),
                last_price=to_decimal_or_none(row.get("f2")),
                change_pct=to_float_or_none(row.get("f3")),
                change_amount=to_decimal_or_none(row.get("f4")),
                volume=to_decimal_or_none(row.get("f5")),
                amount=to_decimal_or_none(row.get("f6")),
                high=to_decimal_or_none(row.get("f15")),
                low=to_decimal_or_none(row.get("f16")),
                open=to_decimal_or_none(row.get("f17")),
                prev_close=to_decimal_or_none(row.get("f18")),
                turnover_rate=to_float_or_none(row.get("f8")),
                volume_ratio=to_float_or_none(row.get("f10")),
                quote_time=ts_to_datetime_or_none(row.get("f124")),
                source=self.provider_id,
                status="ok",
            )

        quotes: list[AShareETFQuote] = []
        for code, item in by_code.items():
            if code in quote_by_code:
                quotes.append(quote_by_code[code])
                continue
            quotes.append(
                self._unavailable_quote(item, "provider_missing_symbol", status="missing")
            )
        return quotes

    @staticmethod
    def _unavailable_quote(
        item: dict[str, Any],
        error_message: str,
        *,
        status: Literal["missing", "unavailable"] = "unavailable",
    ) -> AShareETFQuote:
        code = str(item["code"])
        return AShareETFQuote(
            code=code,
            name=str(item.get("name") or code),
            source_name=None,
            group=str(item.get("group") or ""),
            group_label=str(item.get("group_label") or ""),
            market=market_for_code(code),
            secid=secid_for_code(code),
            last_price=None,
            change_pct=None,
            change_amount=None,
            volume=None,
            amount=None,
            high=None,
            low=None,
            open=None,
            prev_close=None,
            turnover_rate=None,
            volume_ratio=None,
            quote_time=None,
            source=None,
            status=status,
            error_message=error_message,
        )


class SinaETFQuoteClient:
    """Public real-time quote fallback for A-share ETFs.

    Sina returns a compact GB18030 text payload. Keeping this as a separate
    provider lets source health and cache metadata state exactly which feed
    supplied the quote instead of presenting a daily close as live data.
    """

    provider_id = "sina_quote"

    def __init__(self, *, timeout_seconds: int) -> None:
        self.timeout_seconds = timeout_seconds
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None

    async def fetch_quotes(self, requested_items: list[dict[str, Any]]) -> list[AShareETFQuote]:
        by_symbol = {
            f"{market_for_code(str(item['code'])).lower()}{item['code']}": item
            for item in requested_items
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://finance.sina.com.cn/",
            "Accept": "*/*",
        }
        try:
            async with client_for_source(
                "sina_quote",
                timeout=self.timeout_seconds,
                headers=headers,
            ) as client:
                response = await client.get(f"{SINA_QUOTE_URL}{','.join(by_symbol)}")
                response.raise_for_status()
            text = response.content.decode("gb18030", errors="replace")
            quotes = self._parse_payload(text, by_symbol)
            if not any(item.status == "ok" for item in quotes):
                raise RuntimeError("empty_sina_quotes")
            self.last_success_at = utc_now()
            self.last_error = None
            return quotes
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Sina ETF quote fetch failed: %s", self.last_error)
            raise RuntimeError(self.last_error) from exc

    @staticmethod
    def _parse_payload(
        text: str,
        by_symbol: dict[str, dict[str, Any]],
    ) -> list[AShareETFQuote]:
        rows: dict[str, list[str]] = {}
        for line in text.splitlines():
            match = SINA_QUOTE_PATTERN.fullmatch(line.strip())
            if match:
                rows[match.group("symbol")] = match.group("body").split(",")

        output: list[AShareETFQuote] = []
        shanghai = ZoneInfo("Asia/Shanghai")
        for symbol, item in by_symbol.items():
            fields = rows.get(symbol) or []
            if len(fields) < 32 or not fields[0].strip():
                output.append(
                    EastmoneyDirectETFClient._unavailable_quote(
                        item, "sina_missing_symbol", status="missing"
                    )
                )
                continue
            code = str(item["code"])
            open_price = to_decimal_or_none(fields[1])
            prev_close = to_decimal_or_none(fields[2])
            last_price = to_decimal_or_none(fields[3])
            change_amount = (
                last_price - prev_close
                if last_price is not None and prev_close is not None
                else None
            )
            try:
                change_pct = (
                    float(change_amount / prev_close * 100)
                    if change_amount is not None and prev_close
                    else None
                )
            except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
                change_pct = None
            quote_time = None
            try:
                quote_time = (
                    datetime.strptime(f"{fields[30]} {fields[31]}", "%Y-%m-%d %H:%M:%S")
                    .replace(tzinfo=shanghai)
                    .astimezone(UTC)
                )
            except (ValueError, IndexError):
                pass
            output.append(
                AShareETFQuote(
                    code=code,
                    name=str(item.get("name") or code),
                    source_name=fields[0].strip(),
                    group=str(item.get("group") or ""),
                    group_label=str(item.get("group_label") or ""),
                    market=market_for_code(code),
                    secid=secid_for_code(code),
                    last_price=last_price,
                    change_pct=change_pct,
                    change_amount=change_amount,
                    volume=to_decimal_or_none(fields[8]),
                    amount=to_decimal_or_none(fields[9]),
                    high=to_decimal_or_none(fields[4]),
                    low=to_decimal_or_none(fields[5]),
                    open=open_price,
                    prev_close=prev_close,
                    turnover_rate=None,
                    volume_ratio=None,
                    quote_time=quote_time,
                    source=SinaETFQuoteClient.provider_id,
                    status="ok" if last_price is not None else "missing",
                    error_message=None if last_price is not None else "sina_missing_price",
                )
            )
        return output


class AShareETFQuoteService:
    cache_filename = "ashare_etf_quotes.json"

    def __init__(
        self,
        *,
        providers: list[Any],
        ttl_seconds: int,
        stale_cache_seconds: int,
        cache_path: Path | None = None,
    ) -> None:
        self.providers = providers
        self.ttl_seconds = ttl_seconds
        self.stale_cache_seconds = stale_cache_seconds
        self.cache_path = cache_path or self.default_cache_path()
        self._cache: dict[str, Any] | None = None
        self._cache_written_monotonic = 0.0
        self._refresh_tasks: dict[str, asyncio.Task[None]] = {}
        self._refresh_next_allowed: dict[str, float] = {}

    @classmethod
    def default_cache_path(cls) -> Path:
        return app_paths.cache_dir / cls.cache_filename

    @classmethod
    def persistent_cache_summary(cls) -> dict[str, Any]:
        payload = cls._read_cache_file(cls.default_cache_path())
        groups = payload.get("groups") if isinstance(payload, dict) else {}
        latest: dict[str, Any] | None = None
        if isinstance(groups, dict):
            for item in groups.values():
                if not isinstance(item, dict):
                    continue
                candidate = item.get("payload") if isinstance(item.get("payload"), dict) else None
                if not candidate:
                    continue
                candidate_ts = str(candidate.get("generated_at") or "")
                latest_ts = str(latest.get("generated_at") or "") if latest else ""
                if latest is None or candidate_ts > latest_ts:
                    latest = candidate
        return {
            "has_cache": latest is not None,
            "generated_at": latest.get("generated_at") if latest else None,
            "source_status": latest.get("source_status") if latest else None,
            "cache_status": latest.get("cache_status") if latest else None,
        }

    def catalog(self) -> dict[str, Any]:
        return {
            "groups": [
                {"group": group, "group_label": config["group_label"]}
                for group, config in ETF_GROUPS.items()
            ],
            "items": self.list_items("all"),
        }

    def list_items(self, group: str = "all") -> list[dict[str, Any]]:
        selected = group or "all"
        if selected != "all" and selected not in ETF_GROUPS:
            raise ValueError(f"unsupported_group:{selected}")
        groups = ETF_GROUPS.items() if selected == "all" else [(selected, ETF_GROUPS[selected])]
        items: list[dict[str, Any]] = []
        for group_id, group_config in groups:
            group_items = sorted(
                group_config["items"],
                key=lambda item: int(item.get("order") or 0),
            )
            for item in group_items:
                enriched = dict(item)
                enriched["group"] = group_id
                enriched["group_label"] = group_config["group_label"]
                enriched["secid"] = secid_for_code(enriched["code"])
                items.append(enriched)
        return items

    def cached_quotes(self, *, group: str = "all", enqueue: bool = True) -> dict[str, Any] | None:
        """Read a fresh process cache without synchronously fetching a quote."""
        key = group or "all"
        if (
            self._cache
            and self._cache.get("cache_key") == key
            and time.monotonic() - self._cache_written_monotonic <= self.ttl_seconds
        ):
            return dict(self._cache["payload"])
        if enqueue:
            self._enqueue_refresh(key)
        return None

    async def get_quotes(self, *, group: str = "all", force: bool = False) -> dict[str, Any]:
        cache_key = group or "all"
        now = time.monotonic()
        if (
            not force
            and self._cache
            and self._cache.get("cache_key") == cache_key
            and now - self._cache_written_monotonic <= self.ttl_seconds
        ):
            cached = dict(self._cache["payload"])
            if cached.get("source_status") == "stale":
                cached["cache_status"] = "stale"
                cached["freshness_state"] = "usable_stale"
            else:
                cached["cache_status"] = "hit"
                cached["freshness_state"] = "fresh"
            return cached

        if not force:
            stale = self._load_cached_payload(cache_key)
            if stale:
                cached = dict(stale)
                cached["source_status"] = "stale"
                cached["cache_status"] = "stale"
                cached["freshness_state"] = "usable_stale"
                cached["refresh_enqueued"] = self._enqueue_refresh(cache_key)
                self._cache = {"cache_key": cache_key, "payload": cached}
                self._cache_written_monotonic = time.monotonic()
                return cached

        return await self._fetch_and_cache(cache_key)

    def _enqueue_refresh(self, cache_key: str) -> bool:
        existing = self._refresh_tasks.get(cache_key)
        if existing is not None and not existing.done():
            return True
        now = time.monotonic()
        if now < self._refresh_next_allowed.get(cache_key, 0.0):
            return False
        self._refresh_next_allowed[cache_key] = now + 60.0
        task = asyncio.create_task(
            self._refresh_after_response(cache_key),
            name=f"ashare-etf-quotes:{cache_key}",
        )
        self._refresh_tasks[cache_key] = task
        task.add_done_callback(lambda _task: self._refresh_tasks.pop(cache_key, None))
        return True

    async def _refresh_after_response(self, cache_key: str) -> None:
        await asyncio.sleep(1.0)
        await self._refresh_in_background(cache_key)

    async def _refresh_in_background(self, cache_key: str) -> None:
        try:
            await self._fetch_and_cache(cache_key)
        except Exception:
            logger.warning("ETF background quote refresh failed", exc_info=True)

    async def _fetch_and_cache(self, cache_key: str) -> dict[str, Any]:
        requested_items = self.list_items(cache_key)
        errors: list[str] = []
        for provider in self.providers:
            try:
                quotes = await provider.fetch_quotes(requested_items)
                payload = self._format_response(
                    quotes=quotes,
                    source=provider.provider_id,
                    source_status="ok" if all(q.status == "ok" for q in quotes) else "partial",
                    cache_status="live",
                    warnings=[q.error_message for q in quotes if q.error_message],
                )
                payload["freshness_state"] = "fresh"
                payload["refresh_enqueued"] = False
                self._store_cache(cache_key, payload)
                return payload
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{provider.provider_id}: {type(exc).__name__}: {exc}")
                logger.warning("ETF provider %s failed: %s", provider.provider_id, exc)

        stale = self._load_cached_payload(cache_key)
        if stale:
            stale = dict(stale)
            stale["source_status"] = "stale"
            stale["cache_status"] = "stale"
            stale["freshness_state"] = "usable_stale"
            stale["refresh_enqueued"] = False
            stale["warnings"] = [*stale.get("warnings", []), *errors]
            self._cache = {"cache_key": cache_key, "payload": stale}
            self._cache_written_monotonic = time.monotonic()
            return stale

        history_quotes = self._history_fallback_quotes(requested_items)
        if any(quote.status == "ok" for quote in history_quotes):
            payload = self._format_response(
                quotes=history_quotes,
                source="daily_history_fallback",
                source_status="stale",
                cache_status="history_fallback",
                warnings=[
                    *errors,
                    "live_quote_unavailable_using_verified_daily_history",
                ],
            )
            payload["freshness_state"] = "usable_stale"
            payload["refresh_enqueued"] = False
            self._store_cache(cache_key, payload)
            return payload

        unavailable = [
            EastmoneyDirectETFClient._unavailable_quote(
                item,
                "\u884c\u60c5\u6e90\u6682\u4e0d\u53ef\u7528\uff0c\u7b49\u5f85\u4e0b\u6b21\u5237\u65b0",
            )
            for item in requested_items
        ]
        payload = self._format_response(
            quotes=unavailable,
            source=None,
            source_status="error",
            cache_status="empty",
            warnings=errors or ["all_providers_failed"],
        )
        payload["freshness_state"] = "missing"
        payload["refresh_enqueued"] = False
        return payload

    def _history_fallback_quotes(
        self,
        requested_items: list[dict[str, Any]],
    ) -> list[AShareETFQuote]:
        """Use verified daily history when the intraday quote CDN is unavailable."""

        from app.services.ashare_etf_history import _snapshot_from_dict, is_final_daily_point

        output: list[AShareETFQuote] = []
        # Keep the fallback in the same cache namespace as the quote cache. This
        # prevents an isolated/test service from accidentally consuming the
        # process-wide runtime history while preserving the production layout.
        history_root = self.cache_path.parent / "fund_history"
        for item in requested_items:
            code = str(item["code"])
            path = history_root / f"{code}.json"
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                snapshot = _snapshot_from_dict(payload)
                points = [
                    point.to_dict()
                    for point in snapshot.points
                    if is_final_daily_point(point, snapshot, utc_now())
                    and point.source == snapshot.source
                    and point.price_adjustment == "unadjusted"
                ]
                if not points:
                    raise ValueError("no verified final daily bar")
                latest = points[-1]
                previous = points[-2] if len(points) > 1 else {}
                close = to_decimal_or_none(latest.get("close"))
                previous_close = to_decimal_or_none(previous.get("close"))
                if close is None:
                    raise ValueError("daily history has no close")
                change_amount = close - previous_close if previous_close is not None else None
                try:
                    change_pct = (
                        float(change_amount / previous_close * 100)
                        if change_amount is not None and previous_close
                        else None
                    )
                except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
                    change_pct = None
                trade_date = datetime.fromisoformat(str(latest["date"]))
                quote_time = trade_date.replace(tzinfo=UTC)
                output.append(
                    AShareETFQuote(
                        code=code,
                        name=str(item.get("name") or payload.get("name") or code),
                        source_name=payload.get("name"),
                        group=str(item.get("group") or ""),
                        group_label=str(item.get("group_label") or ""),
                        market=market_for_code(code),
                        secid=secid_for_code(code),
                        last_price=close,
                        change_pct=change_pct,
                        change_amount=change_amount,
                        volume=to_decimal_or_none(latest.get("volume")),
                        amount=to_decimal_or_none(latest.get("amount")),
                        high=to_decimal_or_none(latest.get("high")),
                        low=to_decimal_or_none(latest.get("low")),
                        open=to_decimal_or_none(latest.get("open")),
                        prev_close=previous_close,
                        turnover_rate=None,
                        volume_ratio=None,
                        quote_time=quote_time,
                        source=str(payload.get("source") or "daily_history"),
                        status="ok",
                        error_message="实时行情不可用，展示已核验日线收盘价",
                    )
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError, KeyError):
                output.append(
                    EastmoneyDirectETFClient._unavailable_quote(
                        item,
                        "实时行情与日线历史均不可用",
                    )
                )
        return output

    def sources_health(self) -> dict[str, Any]:
        return {
            "generated_at": utc_now(),
            "providers": [
                {
                    "id": provider.provider_id,
                    "enabled": True,
                    "last_success_at": provider.last_success_at,
                    "last_error": provider.last_error,
                    "priority": index + 1,
                }
                for index, provider in enumerate(self.providers)
            ],
        }

    def _store_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        self._cache = {"cache_key": cache_key, "payload": payload}
        self._cache_written_monotonic = time.monotonic()
        stored = self._read_cache_file(self.cache_path)
        groups = stored.setdefault("groups", {})
        groups[cache_key] = {"written_at": utc_now().isoformat(), "payload": payload}
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(stored, ensure_ascii=False, default=str),
            encoding="utf-8",
        )

    def _load_cached_payload(self, cache_key: str) -> dict[str, Any] | None:
        if self._cache and self._cache.get("cache_key") == cache_key:
            return dict(self._cache.get("payload") or {})
        stored = self._read_cache_file(self.cache_path)
        groups = stored.get("groups") if isinstance(stored, dict) else {}
        if not isinstance(groups, dict):
            return None
        item = groups.get(cache_key) or groups.get("all")
        payload = item.get("payload") if isinstance(item, dict) else None
        return dict(payload) if isinstance(payload, dict) else None

    @staticmethod
    def _read_cache_file(path: Path) -> dict[str, Any]:
        try:
            if not path.exists():
                return {"version": 1, "groups": {}}
            payload = json.loads(path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {"version": 1, "groups": {}}
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "groups": {}}

    def _format_response(
        self,
        *,
        quotes: list[AShareETFQuote],
        source: str | None,
        source_status: Literal["ok", "partial", "stale", "error"],
        cache_status: Literal["live", "hit", "stale", "empty"],
        warnings: list[str | None],
    ) -> dict[str, Any]:
        groups: dict[str, dict[str, Any]] = {}
        for quote in quotes:
            groups.setdefault(
                quote.group,
                {"group": quote.group, "group_label": quote.group_label, "items": []},
            )["items"].append(quote.to_dict())
        ordered_groups = [groups[group] for group in ETF_GROUPS if group in groups]
        return {
            "generated_at": utc_now(),
            "source_status": source_status,
            "source": source,
            "cache_status": cache_status,
            "ttl_seconds": self.ttl_seconds,
            "groups": ordered_groups,
            "warnings": [warning for warning in warnings if warning],
        }
