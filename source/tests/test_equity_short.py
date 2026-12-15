"""FINRA equity rows are separate from derivative order flow and from each other."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from app.integrations import equity_short as finra

SYMBOL_FIELD = "securitiesInformationProcessorSymbolIdentifier"


@pytest.fixture
def exchange(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz is UTC
            return cls(2026, 12, 11, 22, 59, tzinfo=tz)

    replies = []

    def client(source, **kwargs):
        assert source == "finra"
        return httpx.AsyncClient(transport=httpx.MockTransport(replies.pop(0)), **kwargs)

    monkeypatch.setattr(finra, "datetime", Clock)
    monkeypatch.setattr(finra.http_client_factory, "client_for_source", client)
    return replies


def _volume(market="B", day="2026-12-10"):
    return {
        "marketCode": market,
        "tradeReportDate": day,
        SYMBOL_FIELD: "MU",
        "shortParQuantity": 50,
        "shortExemptParQuantity": 5,
        "totalParQuantity": 120,
    }


async def test_reg_sho_one_request_groups_by_date_exempt_included_once(exchange):
    def response(request):
        assert request.method == "POST" and request.url.path.endswith("/regShoDaily")
        body = json.loads(request.content)
        assert body["compareFilters"] == [
            {"fieldName": SYMBOL_FIELD, "fieldValue": "MU", "compareType": "EQUAL"}
        ]
        date_range = body["dateRangeFilters"][0]
        assert date_range["fieldName"] == "tradeReportDate"
        assert date_range["endDate"] == "2026-12-10"
        rows = [_volume("Q"), _volume("D", "2026-12-09"), _volume("N")]
        raw = json.dumps(rows).replace('"shortParQuantity": 50', '"shortParQuantity": 50.123456', 1)
        return httpx.Response(200, text=raw)

    exchange.append(response)
    rows = await finra.fetch_short_volume("MU")
    assert not exchange
    assert [x["day"] for x in rows] == ["2026-12-09", "2026-12-10"]
    assert isinstance(rows[1]["short"], Decimal)
    assert rows[1] == dict(day="2026-12-10", short=Decimal("100.123456"), exempt=10, total=240)


@pytest.mark.parametrize(
    "change",
    [
        {"marketCode": "ORF"},
        {SYMBOL_FIELD: "WDC"},
        {"tradeReportDate": "2026-12-11"},
        {"tradeReportDate": "2026-12-06"},
        {"shortParQuantity": True},
        {"shortParQuantity": None},
        {"shortParQuantity": 121},
        {"totalParQuantity": -1},
        {"shortExemptParQuantity": 51},
        {"shortParQuantity": "NaN"},
        {"shortParQuantity": "Infinity"},
    ],
)
async def test_rejects_wrong_security_unpublished_dates_and_bad_quantities(exchange, change):
    exchange.append(lambda _: httpx.Response(200, json=[_volume() | change]))
    with pytest.raises(ValueError):
        await finra.fetch_short_volume("MU")


@pytest.mark.parametrize("rows", [[], {}, [[]], [_volume(), _volume()], [_volume()] * 500])
async def test_empty_duplicate_or_truncated_data_not_published(exchange, rows):
    exchange.append(lambda _: httpx.Response(200, json=rows))
    with pytest.raises(ValueError):
        await finra.fetch_short_volume("MU")


def _position():
    return dict(
        symbolCode="ANT",
        issueName="Anthropic, PBC Class A Common",
        settlementDate="2026-11-30",
        currentShortPositionQuantity=109931786,
        averageDailyVolumeQuantity=257335277,
        daysToCoverQuantity=1,
    )


async def test_short_history_does_not_infer_zero_or_repeat_prior_settlements(exchange):
    def response(request):
        assert request.url.path.endswith("/consolidatedShortInterest")
        body = json.loads(request.content)
        assert body["compareFilters"][0]["fieldName"] == "symbolCode"
        assert body["dateRangeFilters"][0]["fieldName"] == "settlementDate"
        return httpx.Response(200, json=[_position()])

    exchange.append(response)
    assert await finra.fetch_short_interest("ANT") == [
        dict(day="2026-11-30", short=109931786, average_daily=257335277, days_to_cover="1")
    ]


async def test_issuer_check_and_duplicates(exchange):
    for rows in (
        [_position() | {"issueName": "Previous issuer"}],
        [_position() | {"currentShortPositionQuantity": "1.5"}],
        [_position(), _position()],
    ):
        exchange.append(lambda _, payload=rows: httpx.Response(200, json=payload))
        with pytest.raises(ValueError):
            await finra.fetch_short_interest("ANT")


async def test_window_size_and_sorting(exchange):
    dates = [datetime(2026, 12, 10, tzinfo=UTC).date() - timedelta(days=n) for n in range(65)]
    sessions = [_volume(day=d.isoformat()) for d in dates if d.weekday() < 5]
    exchange.append(lambda _: httpx.Response(200, json=sessions))
    volume = await finra.fetch_short_volume("MU")
    assert len(volume) == 40
    assert volume[-1]["day"] == "2026-12-10"
    assert volume[0]["day"] == sessions[39]["tradeReportDate"]
    positions = [
        _position()
        | {
            "settlementDate": row["tradeReportDate"],
            "averageDailyVolumeQuantity": 0,
            "daysToCoverQuantity": 0,
        }
        for row in sessions
    ]
    exchange.append(lambda _: httpx.Response(200, json=positions))
    history = await finra.fetch_short_interest("ANT")
    assert len(history) == 24 and history[0]["day"] == sessions[23]["tradeReportDate"]
    assert history[-1]["average_daily"] is None and history[-1]["days_to_cover"] is None


async def test_unavailable_and_unknown_symbol(exchange):
    with pytest.raises(ValueError, match="unsupported"):
        await finra.fetch_short_interest("BTC")
    exchange.append(lambda _: httpx.Response(429))
    with pytest.raises(ValueError, match="request_failed"):
        await finra.fetch_short_interest("MU")


async def test_short_volume_transport_recovery_keeps_finra_query(exchange):
    requests = []

    def respond(request):
        requests.append((str(request.url), request.content))
        if len(requests) == 1:
            raise httpx.ProxyError("temporary tunnel error")
        if len(requests) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json=[_volume()])

    exchange.append(respond)
    rows = await finra.fetch_short_volume("MU")
    assert len(requests) == 3 and len(set(requests)) == 1
    assert rows[0]["short"] == 50


@pytest.mark.parametrize("code", [307, 400, 403, 429, 503])
async def test_short_history_respects_http_refusal_and_retry_after(exchange, code):
    calls = []

    def refuse(request):
        calls.append(request.url)
        return httpx.Response(code, headers={"Retry-After": "180"} if code == 503 else {})

    exchange.append(refuse)
    with pytest.raises(ValueError, match="finra_request_failed"):
        await finra.fetch_short_interest("MU")
    assert len(calls) == 1
