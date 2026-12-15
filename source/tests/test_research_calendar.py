"""Official schedules have known-time and precision, never inferred release facts."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output
from test_research_reasoning import view as price_fixture
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research
from app.services.macro_calendar import SCHEDULE_PATH
from app.services.research_archive_inventory import inventory_archive
from app.services.research_calendar import research_calendar
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


def calendar(at):
    return research_calendar(as_of=at, now=at)


def test_known_cutoff_excludes_later_source_and_never_exposes_future_rows(tmp_path):
    before = calendar(datetime(2026, 10, 1, tzinfo=UTC))
    assert before.status == "not_known"
    assert before.source_text == "" and not before.events and not before.coverage
    doc = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
    doc["sources"][0]["verified_at"] = "2026-11-01T00:00:00+00:00"
    path = tmp_path / "partial.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    at = datetime(2026, 10, 20, tzinfo=UTC)
    view = research_calendar(as_of=at, now=at, path=path)
    assert len(view.coverage) == 3
    assert "us_cpi" not in {e.event_key for e in view.events}
    assert "us_cpi" not in view.source_text
    assert view.source_digest == hashlib.sha256(view.source_text.encode()).hexdigest()


@pytest.mark.parametrize(
    "at,expected",
    [
        ("2027-01-07T00:00:00+00:00", "2027-01-08T13:30:00+00:00"),
        ("2027-04-01T00:00:00+00:00", "2027-04-02T12:30:00+00:00"),
    ],
)
def test_dst_is_source_date_aware_and_no_release_values_are_invented(at, expected):
    view = calendar(datetime.fromisoformat(at))
    event = next(e for e in view.events if e.event_key == "us_nfp")
    assert event.scheduled_at.isoformat() == expected
    assert (
        event.release_status
        == event.consensus_status
        == event.surprise_status
        == "source_unavailable"
    )
    assert "actual_value" not in event.model_dump()
    assert len(view.coverage) == 4 and len(view.events) <= 12
    assert sum(c.scheduled_count for c in view.coverage) == 58


def test_date_only_is_a_local_day_interval_without_a_fabricated_announcement_time():
    view = calendar(datetime(2026, 10, 28, 13, tzinfo=UTC))
    event = next(e for e in view.events if e.event_key == "fomc")
    assert event.scheduled_at is None and event.time_precision == "date"
    assert event.local_day_start.isoformat() == "2026-10-28T04:00:00+00:00"
    assert event.local_day_end.isoformat() == "2026-10-29T04:00:00+00:00"
    assert event.status == "scheduled"


@pytest.mark.parametrize("defect", ["naive", "future", "unverified", "duplicates"])
def test_unknown_clock_or_untrusted_family_fails_closed(tmp_path, defect):
    at = datetime(2026, 10, 20, tzinfo=UTC)
    if defect in {"naive", "future"}:
        with pytest.raises(ValueError, match="cutoff_not_known"):
            research_calendar(
                as_of=at.replace(tzinfo=None) if defect == "naive" else at + timedelta(seconds=1),
                now=at,
            )
        return
    doc = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
    if defect == "unverified":
        doc["sources"][0]["source_url"] = "https://example.com/pretend-official"
    else:
        doc["sources"][1] = doc["sources"][0]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="source_(unverified|family_invalid)"):
        research_calendar(as_of=at, now=at, path=path)


async def calendar_request(publisher):
    request = await capture_request(publisher, observed=False)
    at = datetime(2026, 11, 6, 13, tzinfo=UTC)
    state = request.inputs
    state["data"]["generated_at"] = at.isoformat()
    for view in state["data"]["prices"]:
        view["status"] = "stale"
    state["calendar"] = calendar(at).model_dump(mode="json")
    return request.model_copy(update={"output": reading_output(state)}), at


async def test_frozen_calendar_source_and_explanation_survive_current_source_changes(
    publisher, tmp_path, monkeypatch
):
    request, at = await calendar_request(publisher)
    result = request.output
    assert result["version"] == "research-reading-v28"
    assert "美国非农，2026-11-06 13:30 UTC" in result["macroTakeaway"]
    assert request.inputs["calendar"]["calendar_id"] in result["inputIds"]
    reader = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="analyst")
    assert not any(i.startswith("research-calendar:") for i in receipt.fact_ids)
    monkeypatch.setattr(
        "app.services.research_reading_inputs.research_calendar",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("replay must not read current source")
        ),
    )
    detail = await reader.get(receipt.reading_id, "local")
    assert detail.artifact.request.inputs["calendar"][
        "source_text"
    ] == SCHEDULE_PATH.read_bytes().decode("utf-8")
    assert reading_output(detail.artifact.request.inputs) == result
    assert inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues == ()


@pytest.mark.parametrize("defect", ["source_text", "scheduled_at", "future"])
async def test_captured_calendar_clock_source_or_projection_changes_are_rejected(publisher, defect):
    request, at = await calendar_request(publisher)
    view = request.inputs["calendar"]
    if defect == "source_text":
        view["source_text"] += " "
    elif defect == "scheduled_at":
        next(e for e in view["events"] if e["event_key"] == "us_nfp")["scheduled_at"] = (
            "2026-11-06T14:30:00Z"
        )
    else:
        view["as_of"] = (at + timedelta(seconds=1)).isoformat()
    request = request.model_copy(update={"output": reading_output(request.inputs)})
    with pytest.raises(ReadingError, match="calendar_(projection_changed|clock_invalid)"):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            request, tenant_id="local", actor_id="analyst"
        )


async def test_calendar_rest_is_read_only_viewer_accessible_and_explicit_on_failure(
    api, monkeypatch
):
    client, workbench, app = api
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="v", tenant_id="local", username="v", roles=["viewer"], is_active=True
    )
    response = await client.get(
        "/api/v1/research/calendar", params={"as_of": "2026-10-19T20:00:00Z"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "schedule_only"
    assert not workbench.jobs._jobs
    assert "/api/v1/research/calendar" in app.openapi()["paths"]
    for stamp in ["2026-10-19T00:00:00", "2099-01-01T00:00:00Z"]:
        assert (
            await client.get("/api/v1/research/calendar", params={"as_of": stamp})
        ).status_code == 422
    monkeypatch.setattr(
        research,
        "research_calendar",
        lambda **kwargs: (_ for _ in ()).throw(OSError("test unavailable")),
    )
    failed = await client.get("/api/v1/research/calendar")
    assert failed.status_code == 503
    assert failed.json()["detail"] == "research_calendar_source_unavailable"


@pytest.mark.parametrize(
    "stamp,phrase,changes_next",
    [
        ("2026-11-06T13:00:00+00:00", "美国非农，2026-11-06 13:30 UTC", True),
        ("2026-11-06T13:31:00+00:00", "美国CPI，2026-11-10 13:30 UTC", True),
        ("2026-11-06T18:00:00+00:00", "美国CPI，2026-11-10 13:30 UTC", False),
        ("2026-10-28T13:00:00+00:00", "今日已列事件：FOMC", True),
        ("2026-10-20T13:00:00+00:00", "下一已列事件", False),
        ("2029-01-01T00:00:00+00:00", "—", False),
    ],
)
def test_event_context_changes_next_check_without_changing_trend_or_scenarios(
    stamp, phrase, changes_next
):
    at = datetime.fromisoformat(stamp)
    prices = [price_fixture("1d"), price_fixture("4h")]
    for price in prices:
        price["snapshot"]["analysis"]["available_at"] = stamp
        price["snapshot"]["analysis"]["event_time_ms"] = int(at.timestamp() * 1000)
    state = {"asset": "BTC", "product": "SPOT", "data": {"generated_at": stamp, "prices": prices}}
    before = reading_output(state)
    state["calendar"] = calendar(at).model_dump(mode="json")
    after = reading_output(state)
    assert phrase in after["macroTakeaway"]
    assert (before["next"] != after["next"]) == changes_next
    for key in ["regime", "title", "tone", "availability", "scenarios"]:
        assert before[key] == after[key]
    state["calendarError"] = True
    stale = reading_output(state)
    assert ("上次排期" in stale["macroTakeaway"]) == (phrase != "—")
    assert stale["next"] == before["next"]
    state["calendarError"] = False
    state["calendar"]["as_of"] = (at + timedelta(seconds=1)).isoformat()
    future = reading_output(state)
    assert future["next"] == before["next"]
    assert not any(r["id"] == "macro_calendar" for r in future["reasons"])
