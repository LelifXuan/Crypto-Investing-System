"""Closed joins, exact quantities, ambiguous interpretations and frozen replay."""

import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from test_coinglass_research import client_for
from test_research_observation_reading import observed_state
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output
from test_research_reasoning import NOW, STAMP, run

from app.integrations.coinglass_flow import flow_facts
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.schemas.research_observations import FlowWindow
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_flow import read_flow
from app.services.research_observations import ResearchObservationService, changes
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService

D = 14_400_000


def captures(end=STAMP, known=NOW):
    at = datetime.fromisoformat(known.replace("Z", "+00:00"))
    stamp = end - D
    flow = [{"time": stamp, "taker_buy_volume_usd": "120.000001", "taker_sell_volume_usd": "100"}]
    oi = [
        {"time": t, "open": v, "high": v, "low": v, "close": v}
        for t, v in ((stamp - D, "110"), (stamp, "100"))
    ]
    return {
        "spot": (deepcopy(flow), "a" * 64, at),
        "swap": (deepcopy(flow), "b" * 64, at),
        "oi": (oi, "c" * 64, at),
    }


def flow_fixture(end=STAMP, known=NOW):
    fact = flow_facts("BTC", captures(end, known))[0][0]
    return FlowWindow(
        status="ready",
        from_close_ms=end - D,
        to_close_ms=end,
        record={"fact_id": "research:fixture-flow", "recorded_at": known, "fact": fact},
        publication_attempt_id="research-attempt:fixture-flow",
        observed_at=known,
        spot_delta_usd="20.000001",
        swap_delta_usd="20.000001",
        oi_delta_coin="-10",
    ).model_dump(mode="json")


def joint_state(price="111", spot="120", swap="120", oi="100"):
    s = observed_state(price_after=price)
    w = flow_fixture()
    v = w["record"]["fact"]["values"]
    v.update(spot_buy_usd=spot, swap_buy_usd=swap, oi_after_coin=oi)
    for key, before, after in (
        ("spot_delta_usd", "100", spot),
        ("swap_delta_usd", "100", swap),
        ("oi_delta_coin", "110", oi),
    ):
        w[key] = str(changes(Decimal(before), Decimal(after), relative=False)[0])
    s["observations"]["flow"] = w
    return s


def test_join_uses_closed_intersection_and_adjacent_quantity_oi():
    c = captures()
    facts = flow_facts("BTC", c)
    f, body = facts[0]
    assert len(facts) == 1 and f.values["spot_buy_usd"] == Decimal("120.000001")
    assert f.values["oi_before_coin"] == 110 and f.values["oi_after_coin"] == 100
    assert json.loads(body)["oi_before"]["time"] == STAMP - 2 * D
    c["spot"][0][0]["time"] += D  # Forming trade bucket cannot meet a closed OI bucket.
    with pytest.raises(ResearchSourceError, match="no_matching_closed_window"):
        flow_facts("BTC", c)
    c = captures()
    c["oi"][0].pop(0)
    with pytest.raises(ResearchSourceError, match="no_matching_closed_window"):
        flow_facts("BTC", c)


@pytest.mark.parametrize(
    "bad", ["negative", "missing", "nonfinite", "float", "duplicate", "seconds", "unaligned"]
)
def test_bad_provider_rows_cannot_become_neutral_flow(bad):
    c = captures()
    row = c["spot"][0][0]
    if bad == "negative":
        row["taker_buy_volume_usd"] = "-1"
    elif bad == "missing":
        row.pop("taker_sell_volume_usd")
    elif bad == "nonfinite":
        row["taker_buy_volume_usd"] = "NaN"
    elif bad == "float":
        row["taker_buy_volume_usd"] = 1.2
    elif bad == "duplicate":
        c["spot"][0].append({**row, "taker_buy_volume_usd": "999"})
    elif bad == "seconds":
        row["time"] //= 1000
    else:
        row["time"] += 1
    with pytest.raises((ResearchSourceError, KeyError)):
        flow_facts("BTC", c)


@pytest.mark.parametrize(
    "price,swap,oi,expected",
    [
        ("111", "120", "100", "空头回补参与上涨"),
        ("105", "80", "120", "新增空头主动参与下行"),
        ("111", "80", "120", "价格没有下跌"),
        ("108", "80", "120", "被动买盘吸收主动卖单"),
        ("105", "120", "120", "价格没有上涨"),
        ("111", "120", "120", "主动买方增仓参与"),
        ("105", "80", "100", "多头退出参与下跌"),
        ("108", "100", "110", "尚不足以区分开仓与平仓"),
    ],
)
def test_price_response_changes_interpretation_without_trade_permission(price, swap, oi, expected):
    s = joint_state(price=price, swap=swap, oi=oi)
    baseline = reading_output(observed_state(price_after=price))
    result = reading_output(s)
    assert expected in result["fundingTakeaway"]

    # V18 path explanations respond to flow. Structural facts and filters must
    # remain identical; description changes are not new execution authority.
    def paths(reading):
        return [
            {key: value for key, value in path.items() if key != "research"}
            for path in reading["scenarios"]
        ]

    assert paths(result) == paths(baseline) and result["regime"] == baseline["regime"]
    assert "research:fixture-flow" in result["inputIds"]
    assert "permission" not in result


def test_both_markets_and_split_flow_are_explicit_not_assumed():
    run(joint_state(), "assert.match(r.fundingTakeaway,/现货与合约均为主动买入占优/);")
    run(
        joint_state(spot="80"),
        "assert.match(r.fundingTakeaway,/方向分歧/);assert.ok(!r.fundingTakeaway.includes('均为主动买入'));",
    )


@pytest.mark.parametrize("bad", ["asset", "unit", "scope", "bucket", "future", "capture", "sample"])
def test_wrong_identity_or_knowledge_clock_rejects_joint_interpretation(bad):
    s = joint_state()
    w = s["observations"]["flow"]
    f = w["record"]["fact"]
    if bad == "asset":
        f["asset"] = "ETH"
    elif bad == "unit":
        f["metadata"]["oi_unit"] = "USD"
    elif bad == "scope":
        f["metadata"]["scope"] = "provider_aggregate"
    elif bad == "bucket":
        w["from_close_ms"] -= D
    elif bad == "future":
        f["available_at"] = "2026-10-21T00:00:00Z"
    elif bad == "capture":
        w["publication_attempt_id"] = None
    else:
        f["metadata"]["coverage"] = "last_500_trades"
    run(
        s,
        "assert.ok(!r.fundingTakeaway.includes('空头回补'));assert.ok(!r.inputIds.includes('research:fixture-flow'));",
    )


def test_failed_or_old_flow_remains_explicitly_old():
    s = joint_state()
    s["observationsError"] = True
    run(
        s,
        "assert.match(r.fundingTakeaway,/上次窗口分析/);assert.match(r.fundingTakeaway,/当前窗口待更新/);",
    )


async def test_api_catalog_pair_scope_archives_and_coin_parameter(tmp_path):
    c = captures()
    paths = []
    client = None

    def handler(request):
        client._last_request = -1e20
        path = request.url.path
        paths.append(path)
        if "supported-exchange-pairs" in path:
            row = {"instrument_id": "BTC-USDT", "base_asset": "BTC", "quote_asset": "USDT"}
            if "/futures/" in path:
                row.update(instrument_id="BTC-USDT-SWAP", settlement_currency="USDT")
            return httpx.Response(200, json={"code": "0", "data": {"OKX": [row]}})
        kind = "oi" if "open-interest" in path else "spot" if "/spot/" in path else "swap"
        if kind == "oi":
            assert request.url.params["unit"] == "coin"
        assert request.url.params["exchange"] == "OKX" and request.url.params["interval"] == "4h"
        return httpx.Response(200, json={"code": "0", "data": c[kind][0]})

    client, transport = client_for(tmp_path, handler)
    client.clock = lambda: datetime.fromisoformat(NOW.replace("Z", "+00:00"))
    try:
        facts, meta = await client.fetch("BTC", "flow")
        assert len(facts) == 1 and len(paths) == 5
        # Equal spot/swap mock response bodies share one immutable document.
        assert len(meta["archive_document_hashes"]) == 8
        assert set(meta["participation_publications"]) == {"spot", "swap", "oi"}
        assert all(client.documents.get(h) for h in meta["archive_document_hashes"])
    finally:
        await transport.aclose()


async def test_published_read_known_time_failure_lkg_and_capture_replay(publisher):
    request = await capture_request(publisher)
    inputs = deepcopy(request.inputs)
    obs = inputs["observations"]
    end = obs["price"]["to_close_ms"]
    known = inputs["data"]["generated_at"]
    at = datetime.fromisoformat(known)
    fact = flow_facts("BTC", captures(end, known))[0][0]
    async with publisher.database.writer_session() as session:
        repo = ResearchRepository(session)
        saved = await repo.append_fact(fact, recorded_at=at)
        await repo.append_source_attempt(
            "coinglass:BTC:flow",
            {"status": "ready", "checked_at": known, "fact_ids": [saved.fact_id]},
            at=at,
        )
    service = ResearchObservationService(publisher, clock=lambda: at)
    b = await service.read(asset="BTC", product="SPOT", snapshot_id=obs["snapshot_id"], as_of=at)
    assert b.flow.status == "ready" and b.flow.oi_delta_coin == -10
    assert b.flow.record.fact_id in b.fact_ids
    inputs["observations"] = b.model_dump(mode="json")
    request = ReadingCaptureRequest(
        request_id=request.request_id,
        rule_digest=request.rule_digest,
        inputs=inputs,
        output=reading_output(inputs),
    )
    archive = ReadingService(publisher, clock=lambda: at + timedelta(seconds=1))
    receipt = await archive.capture(request, tenant_id="flow-test", actor_id="flow-test")
    detail = await archive.get(receipt.reading_id, "flow-test")
    assert reading_output(detail.artifact.request.inputs) == detail.artifact.request.output
    assert saved.fact_id in receipt.fact_ids and receipt.reader_version == "research-reading-v27"
    # Altering captured flow values fails immutable input verification.
    corrupt = request.model_dump(mode="json")
    corrupt["request_id"] = "11111111-1111-4111-8111-111111111111"
    corrupt["inputs"]["observations"]["flow"]["oi_delta_coin"] = "999"
    with pytest.raises(ReadingError, match="observations_changed"):
        await archive.capture(
            ReadingCaptureRequest.model_validate(corrupt),
            tenant_id="flow-test",
            actor_id="flow-test",
        )
    later = at + timedelta(seconds=2)
    async with publisher.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "coinglass:BTC:flow",
            {
                "status": "source_unavailable",
                "checked_at": later.isoformat(),
                "error_code": "coinglass_rate_limited",
            },
            at=later,
        )
    async with publisher.database.session_factory() as session:
        kwargs = dict(
            asset="BTC",
            from_at=datetime.fromtimestamp((end - D) / 1000, timezone.utc),
            to_at=datetime.fromtimestamp(end / 1000, timezone.utc),
        )
        old = await read_flow(session, **kwargs, as_of=at)
        stale = await read_flow(session, **kwargs, as_of=later)
        absent = await read_flow(session, **kwargs, as_of=at - timedelta(microseconds=1))
    assert old.status == "ready" and stale.status == "stale" and stale.record == old.record
    assert absent.status == "unavailable" and absent.record is None
