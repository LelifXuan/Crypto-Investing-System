import hashlib
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_price import NOW, candle, history
from test_research_publication import Client
from test_research_publication import publisher as publisher

from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_changes import compare_publications, published_changes
from app.services.research_price import analyze_history


def snapshot(rows, n=0):
    source = history(rows)
    analysis = analyze_history(source, now=NOW + timedelta(seconds=n))
    snap = ResearchPriceSnapshot(
        snapshot_id="research-price:" + analysis["input_hash"],
        published_at=NOW + timedelta(seconds=n),
        history_document=hashlib.sha256(str(n).encode()).hexdigest(),
        analysis=analysis,
    )
    return snap, source


def compare(a, b):
    return compare_publications("attempt", NOW + timedelta(hours=1), b[0], a[0], b[1], a[1])


def test_new_closed_bars_are_separate_from_history_revisions_and_extensions():
    a = snapshot([candle(i) for i in range(200)])
    b = snapshot([candle(i) for i in range(202)], 1)
    result = compare(a, b)
    assert result.kind == "new_closed_bars" and result.new_closed_bars == 2
    assert result.revised_overlap_bars == 0 and result.expected_new_intervals == 2
    assert result.close_change == 2 and result.decision_use == "descriptive_comparison_only"
    revised = [candle(i) if i != 50 else candle(i, price="160") for i in range(200)]
    correction = compare(a, snapshot(revised, 2))
    assert correction.kind == "history_revision" and correction.revised_overlap_bars == 1
    assert correction.new_closed_bars == 0 and correction.close_change == 0
    assert "overlapping_input_revised" in correction.notes
    extension = compare(snapshot([candle(i) for i in range(10, 200)]), a)
    assert extension.kind == "history_extension" and extension.added_older_bars == 10
    assert extension.new_closed_bars == 0


def test_new_bars_and_revised_overlap_can_coexist_without_hiding_correction():
    a = snapshot([candle(i) for i in range(200)])
    b = snapshot([candle(i, price="160") if i == 50 else candle(i) for i in range(201)], 1)
    result = compare(a, b)
    assert result.new_closed_bars == result.revised_overlap_bars == 1
    assert "overlapping_input_revised" in result.notes


def test_window_loss_no_overlap_and_older_market_time_are_explicit():
    a = snapshot([candle(i) for i in range(200)])
    dropped = compare(a, snapshot([candle(i) for i in range(10, 200)], 1))
    assert dropped.kind == "window_changed" and dropped.removed_bars == 10
    distant = compare(a, snapshot([candle(i) for i in range(300, 500)], 1))
    assert distant.kind == "no_overlap" and "forward_intervals_missing" in distant.notes
    rollback = compare(snapshot([candle(i) for i in range(210)], 2), a)
    assert rollback.kind == "older_market_time" and rollback.reused_publication


def test_changed_formula_is_not_summarized_as_market_movement():
    a = snapshot([candle(i) for i in range(200)])
    b = snapshot([candle(i) for i in range(201)], 1)
    b = (
        b[0].model_copy(
            update={"analysis": b[0].analysis.model_copy(update={"formula_version": "future"})}
        ),
        b[1],
    )
    result = compare(a, b)
    assert result.kind == "formula_change" and result.close_change is None
    assert result.new_closed_bars is None and not result.levels


def test_modified_analysis_cannot_pass_matching_input_hash_alone():
    a = snapshot([candle(i) for i in range(200)])
    broken = a[0].model_copy(update={"analysis": a[0].analysis.model_copy(update={"close": "1"})})
    with pytest.raises(ValueError, match="input_mismatch"):
        compare(a, (broken, a[1]))


async def test_head_transition_survives_full_refresh_reuse_and_unchanged_reads(publisher):
    source = history([candle(i) for i in range(200)])
    series = source.series
    await publisher.refresh(series, client=Client(publisher, source))
    first, meta = await publisher.read(series)
    initial_id = meta["change_attempt_id"]
    assert (await published_changes(publisher, initial_id)).kind == "initial"
    await publisher.refresh(series, client=Client(publisher, source))
    assert (await publisher.read(series))[1]["change_attempt_id"] == initial_id
    revised = history([candle(i, price="160") if i == 50 else candle(i) for i in range(200)])
    await publisher.refresh(series, client=Client(publisher, revised))
    correction, meta = await publisher.read(series)
    changed_id = meta["change_attempt_id"]
    assert (await published_changes(publisher, changed_id)).kind == "history_revision"
    # Reuse the earlier immutable input while retaining the head it replaced.
    await publisher.refresh(series, client=Client(publisher, source))
    restored, meta = await publisher.read(series)
    assert restored == first and restored.snapshot_id != correction.snapshot_id
    returned = await published_changes(publisher, meta["change_attempt_id"])
    assert returned.from_snapshot_id == correction.snapshot_id
    assert returned.to_snapshot_id == first.snapshot_id and returned.reused_publication
    assert returned.kind == "history_revision"
    assert (await published_changes(publisher, changed_id)).to_snapshot_id == correction.snapshot_id


async def test_full_refresh_without_parent_still_compares_actual_replaced_head(publisher):
    from datetime import datetime, timezone

    from app.repositories.market_repository import MarketRepository
    from app.services.research_publication import price_cache_key

    source = history([candle(i) for i in range(200)])
    await publisher.refresh(source.series, client=Client(publisher, source))
    first = (await publisher.read(source.series))[0]
    async with publisher.database.writer_session() as session:
        head = await MarketRepository(session).get_page_snapshot_cache(
            price_cache_key(source.series)
        )
        head.meta_json = {
            **head.meta_json,
            "last_full_refresh_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
        }
    fresh = history([candle(i) for i in range(201)])
    client = Client(publisher, fresh)
    await publisher.refresh(source.series, client=client)
    current, meta = await publisher.read(source.series)
    assert client.limits == [5000] and current.parent_snapshot_id is None
    result = await published_changes(publisher, meta["change_attempt_id"])
    assert result.from_snapshot_id == first.snapshot_id
    assert result.kind == "new_closed_bars" and result.new_closed_bars == 1


def test_same_confirmed_anchor_tracks_close_side_without_claiming_an_entry():
    bars = [candle(i) for i in range(200)]
    bars[195] = bars[195].model_copy(update={"high": Decimal("315")})
    result = compare(snapshot(bars), snapshot(bars + [candle(200, price="320")], 1))
    resistance = next(level for level in result.levels if level.role == "resistance")
    assert resistance.kind == "close_side_changed"
    assert resistance.before.anchor_open_ms == resistance.after.anchor_open_ms
    assert resistance.after.price == Decimal("315")
    assert result.decision_use == "descriptive_comparison_only"
