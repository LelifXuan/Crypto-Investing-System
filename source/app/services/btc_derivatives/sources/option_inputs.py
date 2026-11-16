"""Use the already-requested index endpoints for option cash conversion."""

from datetime import datetime

from app.services.btc_derivatives.funding_contract import epoch_clock
from app.services.btc_derivatives.option_money import price
from app.services.btc_derivatives.sources.deribit_inputs import (
    _receipt,
    _response_clock_ok,
    _success,
)
from app.services.btc_derivatives.sources.normalizer import normalize_deribit_option


def option_index(provider, payloads, received_at):
    if provider == "deribit":
        payload, at = payloads.get("btc_index"), _receipt(received_at, "btc_index")
        if at and _success(payload) and _response_clock_ok(payload, at):
            result = payload.get("result")
            if isinstance(result, dict) and result.get("index_name", "btc_usd") == "btc_usd":
                return price(result.get("index_price")), at
    if provider == "okx":
        payload, receipt = payloads.get("index_usd"), (received_at or {}).get("index_usd")
        if (
            not isinstance(payload, dict)
            or payload.get("code") != "0"
            or not isinstance(receipt, datetime)
            or receipt.tzinfo is None
        ):
            return None, None
        rows = payload.get("data")
        if isinstance(rows, list):
            matches = [
                row for row in rows if isinstance(row, dict) and row.get("instId") == "BTC-USD"
            ]
            if matches and all(row == matches[0] for row in matches):
                at = epoch_clock(matches[0].get("ts"))
                if at and -30 <= (receipt - at).total_seconds() <= 120:
                    return price(matches[0].get("idxPx")), at
    return None, None


def deribit_options(payloads, received_at):
    book, receipt = payloads.get("option_book"), _receipt(received_at, "option_book")
    if (
        not receipt
        or not _success(book)
        or not isinstance(book.get("result"), list)
        or len(book["result"]) > 10000
    ):
        return []
    index, index_at = option_index("deribit", payloads, received_at)
    if not _response_clock_ok(book, receipt):
        index = index_at = None
    rows = []
    for item in book["result"]:
        if not isinstance(item, dict):
            continue
        try:
            rows.append(
                normalize_deribit_option(
                    item, collected_at=receipt, index_price=index, index_at=index_at
                )
            )
        except (ValueError, TypeError):
            continue
    return rows
