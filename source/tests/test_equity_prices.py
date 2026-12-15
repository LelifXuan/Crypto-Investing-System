"""Closed regular-session cash equities must never use token quotes or adjusted aliases."""

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from app.integrations import equity_prices as source

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def history(*rows):
    body = "".join("<tr>" + "".join(f"<td>{part}</td>" for part in row) + "</tr>" for row in rows)
    return f"""
    <title>MU Historical Prices - Micron Technology | ChartExchange</title>
    <link rel="canonical" href="https://chartexchange.com/symbol/nasdaq-mu/historical/"/>
    <table><tr><td>After hours</td><td>998.80</td></tr></table>
    <table class="data hist-table"><thead>
    <tr><th>Date<br/><span>(EST)</span></th><th><span>Open</span></th>
    <th>High</th><th>Low</th><th>Close</th><th>Change</th><th>Volume</th></tr>
    </thead><tbody>{body}</tbody></table>"""


def row(day):
    return [day, "1,000.01", "1,200", "998", "1,010.09", "1%", "9,007,199,254,740,993"]


@pytest.mark.parametrize(
    ("session", "close_hour"),
    [("2026-11-27", 18), ("2026-12-11", 21), ("2026-07-08", 20)],
)
def test_calendar_includes_only_complete_sessions(session, close_hour):
    source_html = history(
        row(session), row("2026-01-02"), row("2026-01-01"), row("2026-01-03"), row("2025-12-31")
    )
    day = datetime.fromisoformat(session).replace(tzinfo=UTC)
    before = day.replace(hour=close_hour - 1, minute=59, second=59)
    first = source._parse_prices(source_html, "MU", before)
    assert [x["day"] for x in first] == ["2026-01-02"]
    actual = source._parse_prices(source_html, "MU", day.replace(hour=close_hour))
    assert [x["day"] for x in actual] == ["2026-01-02", session]
    assert actual[-1] == dict(
        day=session,
        open=Decimal("1000.01"),
        high=Decimal("1200"),
        low=Decimal("998"),
        close=Decimal("1010.09"),
        volume=9007199254740993,
    )


@pytest.mark.parametrize(
    ("index", "value"),
    [(1, ""), (2, "20"), (3, "0"), (4, "NaN"), (6, "10.3"), (6, "12,3"), (6, "0")],
)
def test_invalid_rows_remain_gaps(index, value):
    invalid = row("2026-12-10")
    invalid[index] = value
    actual = source._parse_prices(history(row("2026-12-11"), invalid, row("2026-12-09")), "MU", NOW)
    assert [r["day"] for r in actual] == ["2026-12-09", "2026-12-11"]


def test_reject_changed_market_schema_or_conflicting_values():
    one = row("2026-12-11")
    valid = history(one)
    for invalid in (
        valid.replace("nasdaq-mu", "nasdaq-ant"),
        valid.replace("Micron", "Anthropic"),
        valid.replace("Close", "Adj. close"),
        history(),
        history(one, one[:-1] + ["200"]),
    ):
        with pytest.raises(ValueError):
            source._parse_prices(invalid, "MU", NOW)
    assert len(source._parse_prices(history(one, one), "MU", NOW)) == 1


async def test_source_and_request_start_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 11, 20, 59, tzinfo=tz)

    def get(request):
        assert str(request.url) == "https://chartexchange.com/symbol/nasdaq-mu/historical/"
        return httpx.Response(200, text=history(row("2026-12-11"), row("2026-12-10")))

    def transport(key, **options):
        assert key == "chartexchange"
        return httpx.AsyncClient(transport=httpx.MockTransport(get), **options)

    monkeypatch.setattr(source, "datetime", Clock)
    monkeypatch.setattr(source.http_client_factory, "client_for_source", transport)
    assert [item["day"] for item in await source.fetch_equity_prices("MU")] == ["2026-12-10"]
    for symbol in ("XMU-USDT", "MU-USDT-SWAP", "../mu", "BTC"):
        with pytest.raises(ValueError, match="unsupported"):
            await source.fetch_equity_prices(symbol)


async def test_chart_retry_does_not_cross_cash_close(monkeypatch):
    clock = [datetime(2026, 12, 11, 20, 59, tzinfo=UTC)]
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return clock[0]

    def get(request):
        calls.append(request.url)
        if len(calls) == 1:
            clock[0] = datetime(2026, 12, 11, 21, 1, tzinfo=UTC)
            return httpx.Response(502)
        return httpx.Response(200, text=history(row("2026-12-11"), row("2026-12-10")))

    monkeypatch.setattr(source, "datetime", Clock)
    monkeypatch.setattr(
        source.http_client_factory,
        "client_for_source",
        lambda key, **kw: httpx.AsyncClient(transport=httpx.MockTransport(get), **kw),
    )
    assert [v["day"] for v in await source.fetch_equity_prices("MU")] == ["2026-12-10"]
    assert len(calls) == 2 and calls[0] == calls[1]


async def test_bounded_connect_attempts_keep_response_timeout_and_url(monkeypatch):
    attempts = []

    def send(request):
        attempts.append((request.url, request.extensions["timeout"]))
        if len(attempts) < 3:
            raise httpx.ConnectTimeout("handshake")
        return httpx.Response(200, text=history(row("2026-12-10")))

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 12, 11, 21, tzinfo=tz)

    monkeypatch.setattr(source, "datetime", Clock)
    monkeypatch.setattr(
        source.http_client_factory,
        "client_for_source",
        lambda name, **kw: httpx.AsyncClient(transport=httpx.MockTransport(send), **kw),
    )
    assert len(await source.fetch_equity_prices("MU")) == 1
    assert len({url for url, _ in attempts}) == 1
    assert [o["connect"] for _, o in attempts] == [3, 3, 8]
    assert [o["read"] for _, o in attempts] == [8, 8, 8]
