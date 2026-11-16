from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr
from test_research_evidence import fact
from test_research_publication import publisher as publisher

from app.core.config import Settings
from app.integrations.coinglass_research import CoinGlassResearchClient
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.services.coinglass_research import METRICS, CoinGlassResearchService
from app.services.refresh_jobs import RefreshJobService


def latest_closed_open():
    return (int(datetime.now(timezone.utc).timestamp() * 1000) // 14_400_000 - 1) * 14_400_000


def client_for(tmp_path, handler, *, credential="test-private-key"):
    transport = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = CoinGlassResearchClient(
        documents=ResearchDocumentStore(tmp_path / "docs"),
        credential=SecretStr(credential),
        client=transport,
    )
    return client, transport


async def test_exact_json_closed_buckets_and_no_credential_archiving(tmp_path):
    stamp = latest_closed_open()
    body = (
        '{"code":"0","data":[{"time":' + str(stamp) + ',"open":"100",'
        '"high":"101","low":"99","close":100.123456789012345678901},'
        '{"time":' + str(stamp + 14_400_000) + ',"open":"100","high":"102",'
        '"low":"99","close":"101"}]}'
    ).encode()

    async def handler(request):
        assert request.headers["CG-API-KEY"] == "test-private-key"
        assert "test-private-key" not in str(request.url)
        return httpx.Response(200, content=body)

    client, transport = client_for(tmp_path, handler)
    try:
        facts, provenance = await client.fetch("BTC", "oi")
    finally:
        await transport.aclose()
    assert len(facts) == 1
    assert facts[0].values["close"] == Decimal("100.123456789012345678901")
    assert facts[0].event_time.timestamp() * 1000 == stamp + 14_400_000
    assert facts[0].metadata["scope"] == "provider_aggregate"
    assert client.documents.get(provenance["raw_response_sha256"]) == body
    assert b"test-private-key" not in client.documents.get(provenance["raw_response_sha256"])


@pytest.mark.parametrize(
    "code,message,expected",
    [
        ("401", "Upgrade plan", "endpoint_not_entitled"),
        ("401", "invalid key", "authentication_failed"),
        ("429", "limit", "rate_limited"),
        ("400", "pair invalid", "unsupported_market_or_parameter"),
    ],
)
async def test_http_200_is_not_api_success(tmp_path, code, message, expected):
    client, transport = client_for(
        tmp_path, lambda _: httpx.Response(200, json={"code": code, "msg": message})
    )
    try:
        with pytest.raises(ResearchSourceError, match=expected):
            await client.fetch("BTC", "oi")
        assert not list((tmp_path / "docs").rglob("*.gz"))
    finally:
        await transport.aclose()


async def test_missing_key_does_not_contact_provider(tmp_path):
    def forbidden(_):
        raise AssertionError("missing credential attempted a network request")

    client, transport = client_for(tmp_path, forbidden, credential="")
    try:
        with pytest.raises(ResearchSourceError, match="api_key_missing"):
            await client.fetch("BTC", "oi")
    finally:
        await transport.aclose()


async def test_credential_echo_is_rejected_before_any_archive(tmp_path):
    client, transport = client_for(
        tmp_path,
        lambda _: httpx.Response(200, content=b'{"code":"0","data":[],"debug":"test-private-key"}'),
    )
    try:
        with pytest.raises(ResearchSourceError, match="credential_echo_rejected"):
            await client.fetch("BTC", "oi")
        assert not list((tmp_path / "docs").rglob("*.gz"))
    finally:
        await transport.aclose()


async def test_funding_market_is_resolved_from_catalog_not_symbol_guess(tmp_path):
    stamps = []

    async def handler(request):
        if "supported-exchange-pairs" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": {
                        "OKX": [
                            {
                                "instrument_id": "OKB-USDT-SWAP",
                                "base_asset": "OKB",
                                "quote_asset": "USDT",
                                "settlement_currency": "USDT",
                            }
                        ]
                    },
                },
            )
        stamps.append(request.url.params["symbol"])
        return httpx.Response(
            200,
            json={
                "code": "0",
                "data": [
                    {
                        "time": latest_closed_open(),
                        "open": "-0.01",
                        "high": "0.01",
                        "low": "-0.02",
                        "close": "0",
                    }
                ],
            },
        )

    client, transport = client_for(tmp_path, handler)
    try:
        facts, _ = await client.fetch("OKB", "funding")
    finally:
        await transport.aclose()
    assert stamps == ["OKB-USDT-SWAP"]
    assert facts[0].values["close"] == 0
    assert facts[0].unit == "percentage_points"
    assert facts[0].metadata["settlement_payment"] is False


async def test_etf_missing_issuer_values_do_not_become_zero(tmp_path):
    now = datetime.now(timezone.utc)
    stamp = int(
        (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        * 1000
    )
    client, transport = client_for(
        tmp_path,
        lambda _: httpx.Response(
            200,
            json={
                "code": "0",
                "data": [
                    {
                        "timestamp": stamp,
                        "flow_usd": -1200000,
                        "etf_flows": [
                            {"etf_ticker": "BHYP"},
                            {"etf_ticker": "THYP", "flow_usd": -1200000},
                        ],
                    }
                ],
            },
        ),
    )
    try:
        facts, _ = await client.fetch("HYPE", "etf")
    finally:
        await transport.aclose()
    assert facts[0].values["net_flow_usd"] == -1200000
    assert "flow_usd" not in facts[0].metadata["issuer_breakdown"][0]
    assert facts[0].available_at >= now
    assert facts[0].metadata["original_release_time_unknown"] is True


async def test_source_failure_keeps_lkg_and_permission_is_not_automatically_retried(publisher):
    class Client:
        configured = True
        failed = False
        calls = []

        async def fetch(self, asset, metric):
            assert publisher.database._writer_owner is not asyncio.current_task()
            self.calls.append(metric)
            if (metric == "etf" and self.calls.count("etf") <= 2) or self.failed:
                raise ResearchSourceError("coinglass_endpoint_not_entitled")
            return [
                fact(
                    source="coinglass",
                    asset=asset,
                    metric=METRICS[metric],
                    family="etf" if metric == "etf" else "leverage",
                )
            ], {"scope": "test"}

    client = Client()
    service = CoinGlassResearchService(publisher.database, client)
    first = await service.sync("HYPE")
    assert first["sources"]["oi"]["status"] == "ready"
    assert "vesting" not in first["sources"]
    assert first["sources"]["etf"]["error_code"] == "coinglass_endpoint_not_entitled"
    await service.sync("HYPE")
    assert client.calls.count("etf") == 1
    await service.sync("HYPE", force=True)
    assert client.calls.count("etf") == 2
    assert "vesting" not in client.calls
    client.failed = True
    await service.sync("HYPE")
    jobs = RefreshJobService()
    view = await service.view("HYPE", jobs)
    assert view.refresh_job_id is None
    oi = next(source for source in view.sources if source.metric == "oi")
    assert oi.record is not None and oi.status == "stale"
    async with publisher.database.session_factory() as session:
        attempt = await ResearchRepository(session).source_attempt_as_of(
            "coinglass:HYPE:oi", as_of=datetime.now(timezone.utc)
        )
        assert attempt["status"] == "source_unavailable"


async def test_removed_vesting_endpoint_never_makes_a_network_request(tmp_path):
    def unexpected(request):
        pytest.fail(f"fixed HYPE calendar made external request: {request.url.path}")

    client, transport = client_for(tmp_path, unexpected)
    try:
        with pytest.raises(ResearchSourceError, match="coinglass_metric_not_applicable"):
            await client.fetch("HYPE", "vesting")
    finally:
        await transport.aclose()


def test_settings_repr_and_json_never_expose_credential():
    credential = "test-configured-private-value"
    configured = Settings(_env_file=None, COINGLASS_API_KEY=credential)
    assert credential not in repr(configured)
    assert credential not in configured.model_dump_json()
    assert configured.coinglass_api_key.get_secret_value() == credential
