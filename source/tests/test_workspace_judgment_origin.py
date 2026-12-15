"""One original setup clock per archived version, separate from later observation."""

import hashlib
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_trading_workspace_publication import database as publication_database_fixture
from test_workspace_trigger_semantics import START, evaluation_and_bars

from app.services.trading_workspace.judgment_origin import _origin, read_origins, review_at_close
from app.services.trading_workspace.publication import PublicationStore

publication_database = publication_database_fixture


def review(lows=("100", "100"), *, gap=False, explicit=True):
    evaluation, bars = evaluation_and_bars(lows, gap=gap)
    return review_at_close(evaluation, bars, input_bar_count=99, explicit_closes=explicit)


def test_terminal_clock_does_not_truncate_age_or_conflate_input_count():
    result = review(("100", "98", "101", "100"))
    assert result["bars_checked"] == 1
    assert result["terminal_kind"] == "stop_hit"
    assert result["input_bar_count"] == 99
    assert result["elapsed_bars"] == 3
    assert result["reference_close"] == "105"
    assert result["terminal_at"] != result["reference_close_at"]
    assert review(("100",))["elapsed_bars"] == 0
    assert review(gap=True)["elapsed_bars"] is None
    assert "reference_close_at" not in review(explicit=False)


def sample(sid="snap", price="105"):
    common = dict(
        opportunity_id="opp",
        episode_id="ep",
        state="triggered",
        direction="long",
        setup="trend_pullback",
    )
    trigger = dict(entry_zone_low="100", entry_zone_high="102")
    path = dict(review(), reference_close=price)
    as_of = path["as_of"]
    item = dict(
        **common,
        primary_horizon="daily",
        triggered_at=START.isoformat(),
        trigger=trigger,
        trigger_review=path,
    )
    body = dict(snapshot_id=sid, as_of=as_of, opportunities=[item])
    row = dict(
        **common,
        judgment_id=sid + "#opp",
        snapshot_id=sid,
        view_key="btc-usdt-perp|daily|crypto_daily",
        horizon="daily",
        trigger_json=json.dumps(trigger),
        as_of=as_of,
        published_at=(START + timedelta(days=2)).isoformat(),
    )
    return row, body


def extract(row, body):
    raw = json.dumps(body)
    return _origin(row, raw, hashlib.sha256(raw.encode()).hexdigest())


@pytest.mark.parametrize(
    "price,position,delta,pct",
    [
        ("98.82", "below", "1.18", "1.18"),
        ("100", "inside", "0", "0"),
        ("101.111", "inside", "0", "0"),
        ("102", "inside", "0", "0"),
        ("105", "above", "3", "2.94"),
    ],
)
def test_decimal_gap_uses_near_edge_and_includes_boundaries(price, position, delta, pct):
    observed = extract(*sample(price=price))
    assert observed.position == position
    assert observed.distance == Decimal(delta)
    assert observed.distance_pct == Decimal(pct)
    assert observed.model_dump(mode="json")["review"]["reference_close"] == price


def test_legacy_confirmation_survives_without_price_and_price_never_uses_another_zone():
    row, body = sample()
    row["trigger_json"] = '{"entry_zone_low":"100","entry_zone_high":"103"}'
    assert extract(row, body).position is None
    path = body["opportunities"][0]["trigger_review"]
    for key in ("reference_close_at", "reference_close", "elapsed_bars"):
        del path[key]
    old = extract(row, body)
    assert old.triggered_at == START
    assert old.review.bars_checked == 1
    assert old.distance is None
    assert "elapsed_bars" not in old.model_dump(mode="json")["review"]
    del body["opportunities"][0]["triggered_at"]
    assert extract(row, body) is None


@pytest.mark.parametrize(
    "error", ["wrong", "mismatch", "future", "naive", "corrupt", "duplicate", "clock", "count"]
)
def test_no_inference_from_unrelated_or_invalid_snapshots(error):
    row, body = sample()
    item = body["opportunities"][0]
    if error == "wrong":
        body["snapshot_id"] = "other"
    elif error == "mismatch":
        item["episode_id"] = "other"
    elif error == "future":
        item["triggered_at"] = row["published_at"]
    elif error == "naive":
        item["triggered_at"] = "2026-01-01"
    elif error == "corrupt":
        assert _origin(row, json.dumps(body), "wrong") is None
        return
    elif error == "duplicate":
        body["opportunities"].append(item)
    elif error == "clock":
        item["trigger_review"]["reference_close_at"] = row["published_at"]
    else:
        item["trigger_review"]["elapsed_bars"] = 0
    assert extract(row, body) is None


@pytest.mark.asyncio
async def test_one_bound_query_for_archived_publications_without_current_head(publication_database):
    db = publication_database
    rows = []
    assert await read_origins(db, [sample()[0]]) == {}
    await PublicationStore(database=db).ensure_schema()
    async with db.writer_session() as session:
        for key, price in [("old", "90"), ("new", "108"), ("unselected", "99")]:
            row, body = sample(key, price)
            rows.append(row)
            raw = json.dumps(body)
            await session.execute(
                text(
                    "INSERT INTO tw_publication (pub_id,view_key,snapshot_id,input_version,"
                    "input_sequence,contract_version,body_json,body_sha256,identity_json,"
                    "identity_sha256,created_at) VALUES "
                    "(:pub,:view_key,:snapshot_id,'test',1,'v1',:raw,:sha,'[]','test',:as_of)"
                ),
                dict(
                    **row,
                    raw=raw,
                    sha=hashlib.sha256(raw.encode()).hexdigest(),
                    pub=row["view_key"] + "#" + key,
                ),
            )
    origins = await read_origins(db, rows[:2])
    assert {k: v.position for k, v in origins.items()} == {"old#opp": "below", "new#opp": "above"}
    assert await read_origins(db, [dict(rows[0], state="watching")]) == {}
