"""Do not promote a price touch of a previously triggered setup to a new signal."""

import asyncio
import hashlib
import json
from datetime import timedelta

import pytest
from sqlalchemy import text
from test_trading_workspace_api import PLANS_URL, _archive_rows, _u2_plan_payload, _U2Harness
from test_trading_workspace_judgment_tracking import _bars, _insert_judgment
from test_trading_workspace_publication import database as publication_database_fixture
from test_workspace_judgment_groups import page
from test_workspace_reservation_guard import draft, reserve
from test_workspace_trigger_semantics import START, _seed_triggered, evaluation_and_bars

from app.services.trading_workspace.opportunity_read import current_validity, review_trigger_path
from app.services.trading_workspace.publication import JudgmentTracker, PublicationStore
from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

publication_database = publication_database_fixture


@pytest.mark.asyncio
async def test_worker_retouch_persists_without_new_signal_and_no_later_upgrade(
    publication_database, monkeypatch
):
    db = publication_database
    store = PublicationStore(database=db)
    await store.ensure_schema()
    # The latest revision is watching but must not replace the original member.
    for n, (state, price) in enumerate(
        [("triggered", "105"), ("armed", "106"), ("closed", "107"), ("watching", "105")]
    ):
        jid = f"s{n}#opp-1"
        await _insert_judgment(db, judgment_id=jid, state=state, as_of=START + timedelta(minutes=n))
        anchor = dict(
            version="structure-close-v1",
            kind="resistance",
            price=price,
            bar_close="2026-10-01T00:00:00Z",
            confirmed_close="2026-10-04T00:00:00Z",
        )
        async with db.writer_session() as session:
            await session.execute(
                text("UPDATE tw_judgment SET supporting_json=:evidence WHERE judgment_id=:jid"),
                dict(evidence=json.dumps(dict(anchor=anchor)), jid=jid),
            )
    tracker = JudgmentTracker(store)
    worker = TradingJudgmentTrackerWorker(tracker=tracker)

    async def archived(*args, **kwargs):
        return _bars([("2026-11-02", "104", "100", "103")])

    monkeypatch.setattr(worker, "_load_bars", archived)
    before = await page(db, limit=3)
    assert before.counts.prior_tracking == {"pending": 1}
    assert before.counts.resolved == 0
    assert (await worker.run_once())["events"] == 4
    assert (await worker.run_once())["events"] == 0
    assert len(await tracker.events("s0#opp-1")) == 1
    selected = await page(db)
    assert selected.counts.first_observations == {
        "previously_triggered": 1,
        "triggered": 1,
        "not_waiting": 1,
    }
    assert selected.counts.resolved == 1
    assert selected.counts.prior_tracking == {"triggered": 1}
    latest = selected.rows[0]
    assert latest.state == "watching"
    assert latest.structure.first_judgment_id == "s0#opp-1"
    assert latest.structure.first_tracking == "triggered"
    history = await page(db, grouped=False, limit=10)
    original = next(v for v in history.rows if v.judgment_id == "s0#opp-1")
    assert original.label == "已触及入场区，追踪中"
    assert latest.label == "已触发，追踪中"
    assert latest.structure.first_observation == "previously_triggered"
    assert (await page(db, cursor=selected.next_cursor)).counts == selected.counts
    assert (await page(db, phase="triggered")).counts == selected.counts
    assert (
        await page(db, grouped=False, structure_id=latest.structure.structure_id)
    ).counts == selected.counts


@pytest.mark.parametrize(
    "damage",
    [
        {"reason": "trigger_reassessment_due"},
        {"terminal_kind": "target_hit"},
        {"terminal_at": "2026-11-02T00:00:00Z"},
        {"bars_checked": True},
        {"bars_checked": -1},
        {"input_bar_count": 1},
        {"checked_through": "2026-11-02T00:00:01Z"},
        {"checked_through": "2026-11-02"},
        {"reference_close_at": "2026-11-02T00:00:00Z", "reference_close": "101", "elapsed_bars": 9},
    ],
)
def test_inconsistent_verification_is_never_eligible(damage):
    evaluation, bars = evaluation_and_bars()
    proof = review_trigger_path(evaluation, bars)
    item = dict(
        primary_horizon="daily",
        state="triggered",
        triggered_at=START.isoformat(),
        trigger_review={**proof, **damage},
    )
    validity = current_validity(item, {"status": "idle", "phase": "triggered"}, inputs_current=True)
    assert (
        validity["status"] == "unverified" and validity["reason"] == "trigger_review_inconsistent"
    )


@pytest.mark.parametrize("terminal", [True, False])
def test_reentry_does_not_restart_original_observation(terminal):
    evaluation, bars = evaluation_and_bars(("100", "98") if terminal else ("100",) * 21)
    review = review_trigger_path(evaluation, bars)
    item = dict(
        primary_horizon="daily",
        state="triggered",
        triggered_at=START.isoformat(),
        trigger_review=review,
    )
    validity = current_validity(item, {"status": "idle", "phase": "triggered"}, inputs_current=True)
    assert validity["status"] == ("terminal" if terminal else "unverified")
    if not terminal:
        assert validity["reason"] == "trigger_reassessment_due"
        review.update(status="verified", reason="trigger_path_checked")
        assert current_validity(item, inputs_current=True)["status"] == "unverified"


@pytest.mark.parametrize(
    "corruption", ["digest", "due", "terminal", "duplicate", "cutoff", "horizon"]
)
def test_conflicting_publication_cannot_authorize_new_plan_or_reservation(
    tmp_path, monkeypatch, corruption
):
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget()
        body = _seed_triggered(h, _archive_rows(20, bar_interval="1d"), monkeypatch, verified=True)
        ids = dict(opportunity_id="opp-2", snapshot_id="snap-2")
        key = draft(h, "before", **ids)
        item = body["opportunities"][0]
        if corruption == "due":
            item["trigger_review"]["reason"] = "trigger_reassessment_due"
        elif corruption == "terminal":
            item["trigger_review"]["terminal_kind"] = "target_hit"
        elif corruption == "duplicate":
            body["opportunities"].append(item)
        elif corruption == "horizon":
            item["primary_horizon"] = "weekly"
        elif corruption == "cutoff":
            body["as_of"] = START.isoformat()
        raw = json.dumps(body)
        digest = hashlib.sha256(raw.encode()).hexdigest() if corruption != "digest" else "wrong"

        async def simulate_corruption():
            async with h.mgr.writer_session() as session:
                await session.execute(
                    text(
                        "UPDATE tw_publication SET body_json=:raw, body_sha256=:digest "
                        "WHERE pub_id='pub-2'"
                    ),
                    dict(raw=raw, digest=digest),
                )

        asyncio.run(simulate_corruption())
        denied = h.client.post(PLANS_URL, json=_u2_plan_payload(idempotency_key="after", **ids))
        for response in [denied, reserve(h, key)]:
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["code"] == "plan_current_validity_unverified"
        assert h.plan_count() == 1
        assert h.ledger_count() == 0
