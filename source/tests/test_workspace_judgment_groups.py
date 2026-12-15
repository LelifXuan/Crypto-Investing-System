"""Structure observations are independent of scan window, plan ids and page cuts."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_trading_workspace_publication import (
    AS_OF,
    SCOPE,
    _candles,
    _instrument,
)
from test_trading_workspace_publication import (
    database as publication_database_fixture,
)

from app.services.trading_workspace import service
from app.services.trading_workspace.judgment_changes import read_comparison
from app.services.trading_workspace.judgment_groups import structure_for
from app.services.trading_workspace.judgment_history import InvalidHistoryCursor, read_judgment_page
from app.services.trading_workspace.profiles import get_profile
from app.services.trading_workspace.projection import (
    TRIGGER_PROJECTION_VERSION,
    build_published_view,
)
from app.services.trading_workspace.publication import (
    PublicationStore,
    build_publication_draft,
    recompute_snapshot_id,
)
from app.services.trading_workspace.setups import (
    Direction,
    SetupEvaluation,
    SetupProvenance,
    SetupType,
    StructureLevel,
)

publication_database = publication_database_fixture


def evaluate(monkeypatch, *, offset=0, point=4, confirmation=6, step=0, price="105", clocks=True):
    candles = _candles(30)[offset:]
    if clocks:
        for candle in candles:
            candle["closed_at"] = candle["ts_open"] + timedelta(days=1)
    as_of = AS_OF + timedelta(minutes=step)
    evaluation = SetupEvaluation(
        setup=SetupType.BREAKOUT_RETEST,
        direction=Direction.LONG,
        state="watching",
        reason="awaiting_breakout",
        anchor=StructureLevel.of(
            kind="resistance",
            price=Decimal(price),
            bar_index=point - offset,
            confirmed_at_index=confirmation - offset,
        ),
        provenance=SetupProvenance(
            as_of=as_of,
            market="crypto",
            instrument_id="btc-usdt-perp",
            primary_horizon="daily",
            bar_interval="1d",
            profile_version="fixture",
            bars_used=len(candles),
        ),
    )
    monkeypatch.setattr(service, "evaluate_setups", lambda inputs: (evaluation,))
    return service.evaluate_workspace(
        instrument=_instrument(), profile=get_profile("crypto_daily"), as_of=as_of, candles=candles
    )


def draft(result, step):
    return build_publication_draft(result, input_version=str(step), input_sequence=step)


def test_anchor_in_snapshot_and_legacy_replay(monkeypatch):
    one = evaluate(monkeypatch)
    two = evaluate(monkeypatch, point=5)
    assert one.snapshot_id != two.snapshot_id
    assert one.snapshot_id != evaluate(monkeypatch, confirmation=7).snapshot_id
    assert one.opportunities[0].episode_id == two.opportunities[0].episode_id
    assert evaluate(monkeypatch, clocks=False).evaluations[0].review_anchor is None
    assert (
        one.evaluations[0].review_anchor
        == evaluate(monkeypatch, offset=2, price="105.00").evaluations[0].review_anchor
    )
    rows = list(draft(one, 1).identity_rows)
    assert recompute_snapshot_id(rows, as_of=AS_OF) == one.snapshot_id
    rows[0].pop("review_anchor")
    rows[0]["projection_version"] = TRIGGER_PROJECTION_VERSION
    ev = one.evaluations[0]
    old = build_published_view(
        evaluations=[(ev, "btc-usdt-perp", "daily", ev.setup.value)],
        as_of=AS_OF,
        projection_version=TRIGGER_PROJECTION_VERSION,
    )
    assert recompute_snapshot_id(rows, as_of=AS_OF) == old.snapshot_id


async def page(db, **options):
    opts = dict(
        instrument_id="btc-usdt-perp",
        horizon="daily",
        through=None,
        phase=None,
        cursor=None,
        limit=1,
        grouped=True,
    )
    return await read_judgment_page(db, **{**opts, **options})


@pytest.mark.asyncio
async def test_scans_group_before_paging_and_retain_every_version(
    publication_database, monkeypatch
):
    database = publication_database
    store = PublicationStore(database=database)
    await store.ensure_schema()
    for i, options in enumerate(
        [dict(clocks=False), dict(), dict(point=5), dict(offset=1), dict(offset=2)]
    ):
        candidate = draft(evaluate(monkeypatch, step=i, **options), i + 1)
        await store.publish(candidate, view_key=SCOPE.view_key)
        assert not (await store.publish(candidate, view_key=SCOPE.view_key)).changed
    one = await page(database)
    assert one.counts.versions == 5
    assert one.counts.verified_structures == 2
    assert one.counts.without_anchor == 1
    assert one.counts.republished == 1
    assert one.counts.substantive == 3
    assert one.rows[0].structure.versions == 3
    two = await page(database, cursor=one.next_cursor)
    assert two.rows[0].structure.versions == 1
    assert two.next_cursor is None and two.counts == one.counts
    sid = one.rows[0].structure.structure_id
    members = await page(database, grouped=False, structure_id=sid, limit=10)
    assert len(members.rows) == 3
    assert [x.structure_version for x in members.rows] == [3, 2, 1]
    assert one.rows[0].structure_version == 3
    more = await page(database, grouped=False, structure_id=sid, cursor=members.rows[0].judgment_id)
    assert more.rows[0].structure_version == 2
    assert all(x.structure.structure_id == sid for x in members.rows)
    assert (await page(database, grouped=False)).counts is None
    with pytest.raises(InvalidHistoryCursor):
        await page(database, cursor=members.rows[1].judgment_id)
    async with database.session() as session:
        rows = (
            (await session.execute(text("SELECT * FROM tw_judgment ORDER BY rowid")))
            .mappings()
            .all()
        )
    assert (await read_comparison(database, rows[2])).status == "different_episode"
    assert (await read_comparison(database, rows[-1])).status == "ready"
    assert one.rows[0].structure.first_judgment_id == rows[1]["judgment_id"]
    assert one.counts.first_observations == {"pending": 2}
    assert one.counts.resolved == 0

    # Original trigger, other anchor invalidated, later revision expired.
    # The later revision must not replace the original in the ratio.
    async with database.writer_session() as session:
        for index, kind in [(1, "triggered"), (2, "invalidated"), (4, "expired_no_trigger")]:
            jid = rows[index]["judgment_id"]
            trigger = kind == "triggered"
            await session.execute(
                text("""UPDATE tw_judgment_tracking SET
                status=:status,phase=:phase,terminal_kind=:kind WHERE judgment_id=:jid"""),
                dict(
                    jid=jid,
                    status="idle" if trigger else "terminal",
                    phase="triggered" if trigger else "terminal",
                    kind=None if trigger else kind,
                ),
            )
            await session.execute(
                text("""INSERT INTO tw_judgment_event(
                event_id,judgment_id,opportunity_id,instrument_id,horizon,kind,bar_open_at,
                bar_close_at,bar_open_ms,price_source,observed_at)
                SELECT :kind,judgment_id,opportunity_id,instrument_id,horizon,:kind,
                datetime(published_at,'+1 day')||'Z',datetime(published_at,'+2 days')||'Z',
                1,'fixture',datetime(published_at,'+2 days')||'Z' FROM tw_judgment
                WHERE judgment_id=:jid"""),
                dict(jid=jid, kind=kind),
            )
    latest = await page(database, phase="terminal")
    assert latest.rows[0].label == "到期未触发"
    assert latest.rows[0].structure_version == 3
    subset = await page(database, grouped=False, structure_id=sid, phase="triggered")
    assert subset.rows[0].structure_version == 1
    assert latest.rows[0].structure.first_observation == "triggered"
    assert latest.counts.first_observations == {"triggered": 1, "invalidated": 1}
    assert latest.counts.resolved == 2
    assert (await page(database, cursor=latest.next_cursor)).counts == latest.counts
    assert (await page(database, grouped=False, structure_id=sid, limit=1)).counts == latest.counts


def test_bad_evidence_is_never_inferred_from_price_or_episode():
    row = dict(
        judgment_id="current",
        instrument_id="btc",
        horizon="daily",
        setup="breakout_retest",
        direction="long",
        as_of=AS_OF.isoformat(),
    )
    anchor = dict(
        version="structure-close-v1",
        price="105.0000000000000000000000000000001",
        kind="support",
        bar_close="2026-01-01T00:00:00Z",
        confirmed_close="2026-01-02T00:00:00Z",
    )

    def parse(**patch):
        return structure_for(dict(row, supporting_json=json.dumps({"anchor": {**anchor, **patch}})))

    assert parse().structure_id != parse(price="105").structure_id
    assert parse(price="105.000").structure_id == parse(price="105").structure_id
    for patch in (
        dict(price=105.0),
        dict(price="NaN"),
        dict(price="1e99999"),
        dict(version="next"),
        dict(confirmed_close="2027-01-01T00:00:00Z"),
        dict(bar_close="2026-01-01"),
        dict(confirmed_close="2025-01-01T00:00:00Z"),
    ):
        assert parse(**patch) is None
    for raw in [None, "{}", "{", "null", "[]"]:
        assert structure_for(dict(row, supporting_json=raw)) is None


@pytest.mark.parametrize(
    ("kind", "status", "event", "timing", "expected"),
    [
        ("path_ambiguous", "terminal", "triggered", "after_publication", "ambiguous"),
        ("expired_no_trigger", "terminal", "expired_no_trigger", "after_publication", "expired"),
        ("stop_hit", "terminal", "stop_hit", "after_publication", "unknown"),
        ("target_hit", "terminal", "triggered", "overlaps_publication", "timing_uncertain"),
        ("target_hit", "terminal", "triggered", "before_publication", "timing_uncertain"),
        ("target_hit", "terminal", "triggered", "after_publication", "triggered"),
        (None, "paused", None, "unknown", "unknown"),
    ],
)
def test_first_event_classification(kind, status, event, timing, expected):
    from app.services.trading_workspace.judgment_groups import _first_observation

    row = dict(terminal_kind=kind, status=status, event_kind=event, event_source="fixture")
    assert _first_observation(row, timing) == expected
    assert _first_observation({**row, "event_source": None}, timing) == "unknown"
