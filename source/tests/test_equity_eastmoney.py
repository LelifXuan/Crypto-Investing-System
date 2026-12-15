"""The secondary US-equity series is validated separately from CoinGlass."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import equity_eastmoney as em

AS_OF = datetime(2026, 12, 11, 21, tzinfo=UTC)
ROW = (
    "2026-12-11,112644784,61518336,110600960,59546720,53098064,"
    "0.35,0.19,0.34,0.18,0.16,756.750,6.62"
)


def payload(*rows: str, **changes):
    data = {"code": "MU", "name": "美光科技", "market": 105, "klines": list(rows or [ROW])}
    return {"rc": 0, "data": {**data, **changes}}


def test_signed_breakdown_in_ascending_order_preserves_subtotal_and_close():
    prior = (
        "2026-12-10,-118511616,-67855648,-106589952,36810816,-155322432,"
        "-0.34,-0.20,-0.31,0.11,-0.45,709.770,-3.97"
    )
    history = em._parse(payload(ROW, prior), "MU", AS_OF)
    assert history[0]["day"] == "2026-12-10"
    assert history[0]["extra_large"] == Decimal("-155322432")
    assert history[0]["large"] == Decimal("36810816")
    assert history[1] == {
        "day": "2026-12-11",
        "main": Decimal("112644784"),
        "small": Decimal("61518336"),
        "medium": Decimal("110600960"),
        "large": Decimal("59546720"),
        "extra_large": Decimal("53098064"),
        "close": Decimal("756.750"),
    }
    assert all(isinstance(v, Decimal) for k, v in history[1].items() if k != "day")


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {**payload(), "rc": 1},
        payload(name="Micron"),
        payload(code="NVDA"),
        payload(market=106),
        payload(klines=[]),
        payload(ROW, ROW),
        payload(ROW.replace("2026-12-11", "2026-12-13")),
        payload(ROW.replace("2026-12-11", "2026-12-05")),
        payload(ROW.replace("2026-12-11", "2026-11-26")),
        payload(ROW.replace("2026-12-11", "2026-11-31")),
        payload(ROW.replace("112644784", "112644780")),
        payload(ROW.replace("59546720", "NaN")),
        payload(ROW.replace("61518336", "-61518336")),
        payload(ROW.replace("756.750", "0")),
        payload(ROW.replace("110600960", "-")),
        payload(ROW + ",0"),
        payload("2026-12-11,0,0,0,0,0,0,0,0,0,0,756.750,6.62"),
    ],
)
def test_fail_closed_on_malformed_scope_day_or_amount(bad):
    with pytest.raises(ValueError):
        em._parse(bad, "MU", AS_OF)


def test_half_session_uses_the_actual_cutoff_and_drops_forming_data():
    prior = ROW.replace("2026-12-11", "2026-11-25")
    early = ROW.replace("2026-12-11", "2026-11-27")
    sample = payload(prior, early)
    assert len(em._parse(sample, "MU", datetime(2026, 11, 27, 17, 59, tzinfo=UTC))) == 1
    assert len(em._parse(sample, "MU", datetime(2026, 11, 27, 18, tzinfo=UTC))) == 2


async def test_transport_fallback_keeps_market_and_never_substitutes_another_issuer(monkeypatch):
    calls = []

    def factory(route, **_kwargs):
        def handler(request):
            calls.append(route)
            assert request.url.host == "push2his.eastmoney.com"
            assert request.url.params["secid"] == "105.ANT"
            if route == "eastmoney_direct":
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(
                200,
                json=payload(ROW, code="ANT", name="Anthropic"),
            )

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(em, "datetime", SimpleNamespace(now=lambda _: AS_OF))
    monkeypatch.setattr(em.http_client_factory, "client_for_source", factory)
    monkeypatch.setattr(
        em.http_client_factory, "get_proxy_state", lambda: SimpleNamespace(proxy_detected=True)
    )
    assert (await em.fetch_eastmoney("ANT"))[0]["close"] == Decimal("756.750")
    with pytest.raises(ValueError):
        await em.fetch_eastmoney("ANT&secid=105.MU")
    assert calls == ["eastmoney_direct", "eastmoney"]


async def test_direct_stall_leaves_time_for_fallback_and_keeps_first_cutoff(monkeypatch):
    calls = []
    clock = [datetime(2026, 12, 11, 20, 59, tzinfo=UTC)]

    def factory(route, **kwargs):
        async def handler(request):
            calls.append(route)
            if route == "eastmoney_direct":
                clock[0] = AS_OF
                raise TimeoutError()
            return httpx.Response(200, json=payload(ROW, ROW.replace("2026-12-11", "2026-12-10")))

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(em, "datetime", SimpleNamespace(now=lambda _: clock[0]))
    monkeypatch.setattr(em.http_client_factory, "client_for_source", factory)
    monkeypatch.setattr(
        em.http_client_factory, "get_proxy_state", lambda: SimpleNamespace(proxy_detected=True)
    )
    assert [x["day"] for x in await em.fetch_eastmoney("MU")] == ["2026-12-10"]
    assert calls == ["eastmoney_direct", "eastmoney"]
    calls.clear()
    monkeypatch.setattr(
        em.http_client_factory, "get_proxy_state", lambda: SimpleNamespace(proxy_detected=False)
    )
    with pytest.raises(TimeoutError):
        await em.fetch_eastmoney("MU")
    assert calls == ["eastmoney_direct"]
