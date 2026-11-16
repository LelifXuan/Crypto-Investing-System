from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from app.integrations.okx_research import ResearchSourceError
from app.integrations.research_public import (
    FUND_VALID_UNTIL,
    ResearchPublicClient,
    parse_assistance_balance,
    parse_assistance_fills,
    parse_validator_queue,
)

NOW = datetime(2026, 10, 19, tzinfo=timezone.utc)


def meta():
    return {
        "tokens": [
            {"index": 150, "name": "HYPE", "tokenId": "0x0d01dc56dcaaca66ad901c959b4011ec"},
            {"index": 0, "name": "USDC"},
            {"index": 151, "name": "HYPE", "tokenId": "different-token"},
        ],
        "universe": [{"name": "@107", "tokens": [150, 0]}, {"name": "@999", "tokens": [151, 0]}],
    }


def fill(**changes):
    return {
        "coin": "@107",
        "side": "B",
        "sz": "22.05",
        "px": "78.629",
        "time": int((NOW - timedelta(minutes=1)).timestamp() * 1000),
        "tid": 12345,
        "fee": "0.1",
        "feeToken": "HYPE",
        "hash": "0xabc",
        **changes,
    }


def test_eth_queues_use_publisher_eth_not_validator_count_or_withdrawals():
    document = (
        "const historical_data = "
        + json.dumps(
            [
                {"date": "2026-10-17", "entry_queue": 1291577, "exit_queue": 965887},
                {"date": "2026-10-18", "entry_queue": 1269887, "exit_queue": 928024},
                {"date": "2026-10-19", "entry_queue": 1, "exit_queue": 1},
            ]
        )
        + ";"
    )
    result = parse_validator_queue(document, received_at=NOW)
    assert len(result) == 2
    assert result[-1].values == {"entry": Decimal("1269887"), "exit": Decimal("928024")}
    assert result[-1].unit == "ETH"
    assert result[-1].metadata["withdrawable_and_withdrawn"] == "not_observed"
    assert result[-1].availability_basis == "first_observed"
    assert result[-1].available_at == NOW


@pytest.mark.parametrize(
    "document",
    [
        "<html>challenge or login</html>",
        "const historical_data = []",
        'const historical_data = [{"date":"2026-10-18","entry_queue":null,"exit_queue":0}]',
        'const historical_data = [{"date":"2026-10-18","entry_queue":1,"exit_queue":-1}]',
    ],
)
def test_queue_missing_or_changed_document_is_not_zero_success(document):
    with pytest.raises(ResearchSourceError):
        parse_validator_queue(document, received_at=NOW)


def test_assistance_burned_stock_is_separate_from_executed_buyback_flow():
    stock = parse_assistance_balance(
        meta(),
        {
            "balances": [{"coin": "HYPE", "token": 150, "total": "48123737.2547392324"}],
        },
        received_at=NOW,
    )
    buys = parse_assistance_fills(
        meta(),
        [fill(), fill(), fill(coin="@999", tid=999), fill(side="A", tid=998)],
        received_at=NOW,
    )
    assert len(buys) == 1
    assert stock.values["stock"] == Decimal("48123737.2547392324")
    assert stock.metadata["aggregation"] == "stock_not_flow_do_not_sum_snapshots"
    assert buys[0].values["gross_quantity"] == Decimal("22.05")
    assert buys[0].metadata["quote_currency"] == "USDC"
    assert buys[0].metadata["fee"] == "0.1"
    assert stock.metric != buys[0].metric
    rebate = parse_assistance_fills(meta(), [fill(fee="-0.02")], received_at=NOW)[0]
    assert rebate.metadata["fee"] == "-0.02"


def test_unverified_token_and_expired_address_cannot_be_trusted():
    altered = meta()
    altered["tokens"][0]["tokenId"] = "unknown"
    with pytest.raises(ResearchSourceError, match="identity"):
        parse_assistance_fills(altered, [fill()], received_at=NOW)
    with pytest.raises(ResearchSourceError, match="verification_expired"):
        parse_assistance_fills(meta(), [fill()], received_at=FUND_VALID_UNTIL)


def test_capped_fills_conflicts_and_future_fills_are_explicit_errors():
    with pytest.raises(ResearchSourceError, match="capped"):
        parse_assistance_fills(meta(), [fill()] * 2000, received_at=NOW)
    with pytest.raises(ResearchSourceError, match="conflicting"):
        parse_assistance_fills(meta(), [fill(), fill(sz="23")], received_at=NOW)
    with pytest.raises(ResearchSourceError, match="future"):
        parse_assistance_fills(
            meta(), [fill(time=int(NOW.timestamp() * 1000) + 1)], received_at=NOW
        )


async def test_http_failure_is_source_unavailable_not_empty_queue():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(401, json={"error": "unauthorized"}))
    ) as client:
        with pytest.raises(ResearchSourceError, match="validatorqueue_unavailable"):
            await ResearchPublicClient(client).staking_queue()
