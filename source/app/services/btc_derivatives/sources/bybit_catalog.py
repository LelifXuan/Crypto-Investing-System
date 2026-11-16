"""A complete, bounded BTC option catalogue; pages are not complete snapshots."""

from dataclasses import replace
from datetime import datetime, timezone

CATALOG_VERSION = "bybit-btc-option-catalog.v1"
CURRENCY_VERSION = "bybit-native-currency.v1"
CURRENCY_REFRESH_REASON = "bybit_option_currency_unverified"
MAX_PAGES = 8


def valid_page(payload, *, maximum_rows=1000):
    if (
        not isinstance(payload, dict)
        or type(payload.get("retCode")) is not int
        or payload["retCode"] != 0
    ):
        return False
    result = payload.get("result")
    return (
        isinstance(result, dict)
        and result.get("category") == "option"
        and isinstance(result.get("list"), list)
        and len(result["list"]) <= maximum_rows
        and isinstance(result.get("nextPageCursor", ""), str)
        and len(result.get("nextPageCursor", "")) <= 2048
        and all(
            isinstance(row, dict)
            and isinstance(row.get("symbol"), str)
            and row["symbol"].startswith("BTC-")
            and row.get("baseCoin") == "BTC"
            for row in result["list"]
        )
    )


def complete_catalog(payload):
    metadata = payload.get("_catalog") if isinstance(payload, dict) else None
    return bool(
        valid_page(payload, maximum_rows=MAX_PAGES * 1000)
        and isinstance(metadata, dict)
        and metadata.get("version") == CATALOG_VERSION
        and metadata.get("complete") is True
        and not payload["result"].get("nextPageCursor")
        and metadata.get("row_count") == len(payload["result"]["list"])
        and isinstance(metadata.get("pages"), list)
        and 1 <= len(metadata["pages"]) <= MAX_PAGES
    )


async def fetch_catalog(http, provider, endpoint, *, force):
    """Publish/cache only after every cursor page succeeds; keep normal HTTP guards."""
    rows, pages, seen = {}, [], set()
    cursor, first, latency = "", None, 0.0
    for _ in range(MAX_PAGES):
        params = {
            **(endpoint.params or {}),
            "category": "option",
            "baseCoin": "BTC",
            "limit": "1000",
        }
        if cursor:
            params["cursor"] = cursor
        else:
            params.pop("cursor", None)
        page_endpoint = replace(endpoint, params=params)
        payload, elapsed, _ = await http.request(
            provider,
            page_endpoint,
            force=force,
            decimal_json=True,
            payload_validator=valid_page,
            invalid_payload_reason="bybit_option_catalog_invalid",
        )
        if not valid_page(payload):
            raise ValueError("bybit_option_catalog_invalid")
        if first is None:
            first = payload
        latency += elapsed or 0
        result = payload["result"]
        next_cursor = result.get("nextPageCursor", "")
        pages.append(
            {
                "cursor": cursor,
                "next_cursor": next_cursor,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "rows": len(result["list"]),
                "response_time": payload.get("time"),
            }
        )
        for row in result["list"]:
            symbol = row["symbol"]
            if symbol in rows and rows[symbol] != row:
                raise ValueError("bybit_option_catalog_conflicting_symbol")
            rows[symbol] = row
        if not next_cursor:
            return {
                **first,
                "result": {**first["result"], "list": list(rows.values()), "nextPageCursor": ""},
                "_catalog": {
                    "version": CATALOG_VERSION,
                    "complete": True,
                    "row_count": len(rows),
                    "pages": pages,
                },
            }, latency
        if not result["list"] or next_cursor in seen:
            raise ValueError("bybit_option_catalog_cursor_cycle")
        seen.add(next_cursor)
        cursor = next_cursor
    raise ValueError("bybit_option_catalog_page_limit")


def currency_coverage(rows):
    rows = [row for row in rows if row.provider == "bybit"]
    known = [
        row
        for row in rows
        if row.provider == "bybit"
        and row.premium_currency in {"USDT", "USDC"}
        and row.premium_currency_source == "option_instruments.quoteCoin"
    ]
    return {
        "version": CURRENCY_VERSION,
        "available_count": len(known),
        "total_count": len(rows),
        "status": "verified"
        if rows and len(known) == len(rows)
        else "partial"
        if known
        else "missing"
        if rows
        else "not_applicable",
        "currencies": sorted({row.premium_currency for row in known}),
    }


def quarantine_cached_currency(envelope):
    affected = [
        row
        for row in envelope.options
        if row.provider == "bybit"
        and row.premium_currency is not None
        and row.premium_currency_source != "option_instruments.quoteCoin"
    ]
    for row in affected:
        row.premium_currency = row.settlement_currency = row.premium_currency_source = None
        row.premium_metadata_at = None
        if CURRENCY_REFRESH_REASON not in row.quality_notes:
            row.quality_notes.append(CURRENCY_REFRESH_REASON)
    if affected:
        envelope.snapshot_state = "stale"
        if CURRENCY_REFRESH_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(CURRENCY_REFRESH_REASON)
    return envelope
