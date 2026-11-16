"""Old native weekly feeds remain valid independent pre-release observations."""

from datetime import timedelta

from test_research_macro_parser import NOW, synthetic_row
from test_research_macro_publication import macro as macro
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.services.research_macro_native_forecasts import known_native_forecasts
from app.services.research_macro_pairing import pre_basis


async def test_native_originals_are_read_without_new_fetch_or_write(macro, publisher):
    service, state = macro
    await service.sync("ff_forecasts")
    initial = await counts(publisher)
    calls = state["requests"]
    rows, errors, limited = await known_native_forecasts(
        publisher.database, publisher.documents, "cpi", NOW
    )
    assert len(rows) == 1 and not errors and not limited
    value = rows[0]
    assert value.known_at == NOW and value.source_kind == "native_weekly_feed"
    assert value.reference_month is None and value.period_basis == "scheduled_event_link"
    assert value.source_published_at is None and value.source_snapshot_at is None
    assert value.source_attempt_id and pre_basis(value, value.scheduled_at) == "system_observed"
    assert state["requests"] == calls and await counts(publisher) == initial
    before = await known_native_forecasts(
        publisher.database, publisher.documents, "cpi", NOW - timedelta(microseconds=1)
    )
    assert before[0] == []


async def test_bad_original_feed_cannot_be_blessed_by_normalized_row(macro, publisher):
    service, state = macro
    await service.sync("ff_forecasts")
    rows, _, _ = await known_native_forecasts(publisher.database, publisher.documents, "cpi", NOW)
    assert rows
    publisher.documents._path(rows[0].source_document_sha256).write_bytes(b"corrupt TEST FIXTURE")
    values, errors, _ = await known_native_forecasts(
        publisher.database, publisher.documents, "cpi", NOW
    )
    assert not values and errors == 1


async def test_old_pre_event_observation_survives_later_week_refresh(macro, publisher):
    service, state = macro
    await service.sync("ff_forecasts")
    first = (await known_native_forecasts(publisher.database, publisher.documents, "cpi", NOW))[0][
        0
    ]
    state["at"] += timedelta(days=7)
    state["rows"] = [
        {**synthetic_row(), "date": (first.scheduled_at + timedelta(days=30)).isoformat()}
    ]
    # A following weekly export no longer lists the prior release. It cannot
    # erase the independent original used by a later actual/forecast comparison.
    state["rows"][0]["date"] = (state["at"] + timedelta(days=1)).isoformat()
    await service.sync("ff_forecasts")
    values, errors, _ = await known_native_forecasts(
        publisher.database, publisher.documents, "cpi", state["at"]
    )
    assert not errors and first in values
