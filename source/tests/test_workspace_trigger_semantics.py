"""Historical confirmation, bounded review and current plan eligibility differ."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from test_trading_workspace_api import (
    PLANS_URL,
    _archive_rows,
    _seed_judgment,
    _u2_plan_payload,
    _U2Harness,
)
from test_trading_workspace_service import _candles, _instrument, _profile

from app.services.trading_workspace.opportunity_read import (
    annotate_opportunity_reads,
    current_validity,
    review_trigger_path,
)
from app.services.trading_workspace.projection import build_published_view
from app.services.trading_workspace.publication import (
    _identity_rows_from_evaluations,
    build_publication_draft,
    recompute_snapshot_id,
)

ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 11, 1, tzinfo=UTC)


def evaluation_and_bars(lows=("100", "100"), *, target="120", gap=False):
    bars = [
        SimpleNamespace(
            closed_at=START + timedelta(days=index + (1 if gap and index else 0)),
            high=Decimal("110"),
            low=Decimal(low),
            close=Decimal("105"),
        )
        for index, low in enumerate(lows)
    ]
    evaluation = SimpleNamespace(
        state="triggered",
        trigger_bar_index=0,
        triggered_at=START,
        direction="long",
        geometry=SimpleNamespace(
            entry_zone_low=Decimal("100"),
            entry_zone_high=Decimal("102"),
            protective_stop=Decimal("99"),
            target=Decimal(target) if target else None,
        ),
        provenance=SimpleNamespace(
            as_of=bars[-1].closed_at, bar_interval="1d", primary_horizon="daily"
        ),
    )
    return evaluation, bars


def test_new_confirmation_can_be_verified_without_inventing_entry_path():
    evaluation, bars = evaluation_and_bars(("90",))
    # The confirmation bar's earlier low cannot become a post-confirmation stop.
    review = review_trigger_path(evaluation, bars)
    assert review["status"] == "verified" and review["bars_checked"] == 0
    opportunity = dict(
        trigger_review=review,
        triggered_at=START.isoformat(),
        state="triggered",
        primary_horizon="daily",
    )
    assert current_validity(opportunity, inputs_current=True)["status"] == "verified"
    assert current_validity(opportunity, inputs_current=False)["status"] == "unverified"


@pytest.mark.parametrize("target,expected", [("120", "stop_hit"), ("108", "path_ambiguous")])
def test_historical_terminal_path_is_preserved(target, expected):
    evaluation, bars = evaluation_and_bars(("100", "98", "105"), target=target)
    review = review_trigger_path(evaluation, bars)
    assert review["status"] == "terminal"
    assert review["terminal_kind"] == expected and review["bars_checked"] == 1
    assert review["terminal_at"] == "2026-11-02T00:00:00Z"
    assert evaluation.state == "triggered"  # immutable original fact unchanged


def test_missing_clock_gap_and_old_window_never_qualify():
    evaluation, bars = evaluation_and_bars()
    evaluation.triggered_at = None
    assert review_trigger_path(evaluation, bars)["reason"] == "trigger_time_unknown"
    evaluation, bars = evaluation_and_bars(gap=True)
    assert review_trigger_path(evaluation, bars)["reason"] == "trigger_path_gap"
    evaluation, bars = evaluation_and_bars(("100",) * 21)
    review = review_trigger_path(evaluation, bars)
    assert review["status"] == "unverified" and review["reason"] == "trigger_reassessment_due"


def test_post_publication_cursor_alone_never_proves_historical_coverage():
    tracking = {"status": "idle", "phase": "triggered", "last_checked_at": START.isoformat()}
    result = current_validity({}, tracking, inputs_current=True)
    assert result["status"] == "unverified" and result["last_checked_at"]


def test_source_close_clock_is_preserved_and_missing_clock_is_not_as_of(monkeypatch):
    from app.services.trading_workspace import service
    from app.services.trading_workspace.setups import (
        Direction,
        PlanGeometry,
        SetupEvaluation,
        SetupProvenance,
        SetupType,
    )

    candles = _candles(3)
    as_of = candles[-1]["ts_open"] + timedelta(days=1)
    for candle in candles:
        candle["closed_at"] = candle["ts_open"] + timedelta(days=1)
    evaluation = SetupEvaluation(
        setup=SetupType.BREAKOUT_RETEST,
        direction=Direction.LONG,
        state="triggered",
        reason="triggered",
        trigger_bar_index=1,
        geometry=PlanGeometry(
            entry_zone_low=Decimal("100"),
            entry_zone_high=Decimal("102"),
            protective_stop=Decimal("99"),
            target=Decimal("120"),
            complete=True,
        ),
        provenance=SetupProvenance(
            as_of=as_of,
            market="crypto",
            instrument_id="btc-usdt-perp",
            primary_horizon="daily",
            bar_interval="1d",
            profile_version="fixture",
            bars_used=3,
        ),
    )
    monkeypatch.setattr(service, "evaluate_setups", lambda inputs: (evaluation,))
    result = service.evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=as_of,
        candles=candles,
    )
    assert result.opportunities[0].triggered_at == candles[1]["closed_at"]
    assert result.opportunities[0].triggered_at != as_of
    assert result.opportunities[0].trigger_review.status == "verified"
    published = result.as_dict()
    item = published["opportunities"][0]
    assert (
        current_validity(
            item, inputs_current=True, expected_as_of=published["as_of"], expected_horizon="daily"
        )["status"]
        == "verified"
    )
    assert (
        current_validity(
            item, inputs_current=True, expected_as_of=published["as_of"], expected_horizon="weekly"
        )["status"]
        == "unverified"
    )
    for candle in candles:
        del candle["closed_at"]
    unknown = service.evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=as_of,
        candles=candles,
    )
    assert unknown.opportunities[0].triggered_at is None
    assert unknown.opportunities[0].trigger_review.reason == "trigger_time_unknown"
    assert unknown.snapshot_id != result.snapshot_id


def test_projection_identity_keeps_v1_replay_and_addresses_v2_clocks():
    from app.services.trading_workspace.service import evaluate_workspace

    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=START + timedelta(days=60),
        candles=_candles(30),
        trend="up",
    )
    identity = _identity_rows_from_evaluations(result.evaluations)
    assert recompute_snapshot_id(identity, as_of=result.as_of) == result.snapshot_id
    build_publication_draft(result, input_version="fixture", input_sequence=1)
    legacy = [
        {
            k: v
            for k, v in row.items()
            if k not in {"projection_version", "triggered_at", "trigger_review"}
        }
        for row in identity
    ]
    expected = build_published_view(
        evaluations=[
            (e, e.provenance.instrument_id, e.provenance.primary_horizon, e.setup.value)
            for e in result.evaluations
        ],
        as_of=result.as_of,
        projection_version="trading-workspace-projection-v1",
    )
    assert recompute_snapshot_id(legacy, as_of=result.as_of) == expected.snapshot_id
    assert expected.snapshot_id != result.snapshot_id


def _seed_triggered(harness, rows, monkeypatch, *, verified):
    from app.api.v1.endpoints import trading_workspace as api

    evaluation, bars = evaluation_and_bars()
    review = review_trigger_path(evaluation, bars)
    review["input_bar_count"] = len(rows)
    opportunity = {
        "opportunity_id": "opp-2",
        "state": "triggered",
        "triggered_at": START.isoformat(),
        "primary_horizon": "daily",
    }
    if verified:
        opportunity["trigger_review"] = review
    body = {"snapshot_id": "snap-2", "opportunities": [opportunity], "as_of": review["as_of"]}

    async def seed():
        async with harness.mgr.writer_session() as session:
            await session.execute(
                text(
                    "INSERT INTO tw_judgment (judgment_id,snapshot_id,view_key,"
                    "instrument_id,horizon,opportunity_id,state,trigger_json,"
                    "invalidation_json,as_of,published_at) VALUES "
                    "('snap-2#opp-2','snap-2','btc-usdt-perp|daily|crypto_daily','btc-usdt-perp',"
                    "'daily','opp-2','triggered','{}','{}','2026-11-01','2026-11-01')"
                )
            )
            await session.execute(
                text(
                    "INSERT INTO tw_publication (pub_id,view_key,snapshot_id,"
                    "input_version,input_sequence,contract_version,body_json,"
                    "body_sha256,identity_json,identity_sha256,created_at) VALUES "
                    "('pub-2','btc-usdt-perp|daily|crypto_daily','snap-2',:iv,1,'v1',:body,:digest,'[]','test','2026-11-01')"
                ),
                {
                    "iv": api._workspace_input_identity(rows)[0],
                    "body": json.dumps(body),
                    "digest": hashlib.sha256(json.dumps(body).encode()).hexdigest(),
                },
            )
            await session.execute(
                text(
                    "INSERT INTO tw_publish_head VALUES "
                    "('btc-usdt-perp|daily|crypto_daily','pub-2',1,:iv,1,'2026-11-01')"
                ),
                {"iv": api._workspace_input_identity(rows)[0]},
            )

    asyncio.run(seed())
    monkeypatch.setattr(api, "_freshness", lambda *a, **kw: {"state": "fresh"})

    async def load(*args):
        return rows

    monkeypatch.setattr(api, "_load_candles", load)
    return body


@pytest.mark.parametrize("state", ["watching", "armed"])
def test_terminal_tracking_blocks_only_new_plans_for_the_exact_judgment(
    tmp_path, monkeypatch, state
):
    with _U2Harness(tmp_path, monkeypatch) as h:
        for snapshot in ("one", "two"):
            _seed_judgment(
                h, opportunity_id="repeat", snapshot_id=snapshot, state=state, episode_id="same"
            )
        h.declare_budget("10000")
        payload = _u2_plan_payload(
            opportunity_id="repeat", snapshot_id="one", idempotency_key="before"
        )
        created = h.client.post(PLANS_URL, json=payload)
        assert created.status_code == 200, created.text
        plan_id = created.json()["plan_id"]
        assert h.client.get(f"{PLANS_URL}/{plan_id}").json()["episode_id"] == "same"
        assert h.client.post(f"{PLANS_URL}/{plan_id}/reserve").status_code == 200

        async def expire():
            async with h.mgr.writer_session() as session:
                await session.execute(
                    text(
                        "INSERT INTO tw_judgment_tracking "
                        "(judgment_id,opportunity_id,instrument_id,horizon,"
                        "status,phase,terminal_kind,updated_at) "
                        "VALUES ('one#repeat','repeat','btc-usdt-perp','daily',"
                        "'terminal','terminal',"
                        "'expired_no_trigger','2026-11-19')"
                    )
                )

        asyncio.run(expire())
        assert h.client.post(PLANS_URL, json=payload).json()["replayed"]
        conflict = h.client.post(PLANS_URL, json={**payload, "episode_id": "other"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "plan_idempotency_conflict"
        after = {**payload, "idempotency_key": "after", "current_validity": {"status": "verified"}}
        blocked = h.client.post(PLANS_URL, json=after)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "plan_opportunity_terminal"
        assert h.plan_count() == 1
        released = h.client.post(f"{PLANS_URL}/{plan_id}/release")
        assert released.json()["budget_after"]["available_risk"] == "10000"
        other = h.client.post(PLANS_URL, json={**after, "snapshot_id": "two", "episode_id": "same"})
        assert other.status_code == 200 and h.plan_count() == 2


@pytest.mark.parametrize("state", ["expired", "invalidated", "closed"])
def test_published_terminal_state_blocks_without_tracking_cursor(tmp_path, monkeypatch, state):
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judgment(h, opportunity_id="ended", snapshot_id="snap", state=state)
        payload = _u2_plan_payload(
            opportunity_id="ended", snapshot_id="snap", idempotency_key="ended"
        )
        response = h.client.post(PLANS_URL, json=payload)
        assert response.status_code == 409 and h.plan_count() == 0
        assert response.json()["detail"]["code"] == "plan_opportunity_terminal"


@pytest.mark.parametrize(
    "override",
    [
        {"instrument_id": "eth-usdt-perp"},
        {"horizon": "weekly"},
        {"market": "traditional"},
        {"episode_id": "different"},
    ],
)
def test_plan_refuses_cross_scope_even_when_the_opportunity_id_exists(
    tmp_path, monkeypatch, override
):
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judgment(
            h, opportunity_id="known", snapshot_id="snap", state="watching", episode_id="original"
        )
        payload = _u2_plan_payload(
            opportunity_id="known", snapshot_id="snap", idempotency_key="scope"
        )
        response = h.client.post(PLANS_URL, json={**payload, **override})
        assert response.status_code == 409 and h.plan_count() == 0
        assert response.json()["detail"]["code"] == "plan_scope_mismatch"


def test_plan_blocks_old_unknown_but_allows_verified_and_preserves_idempotency(
    tmp_path, monkeypatch
):
    with _U2Harness(tmp_path, monkeypatch) as h:
        rows = _archive_rows(20, bar_interval="1d")
        _seed_triggered(h, rows, monkeypatch, verified=True)
        payload = _u2_plan_payload(
            opportunity_id="opp-2", snapshot_id="snap-2", idempotency_key="verified"
        )
        accepted = h.client.post("/api/v1/trading-workspace/plans", json=payload)
        assert accepted.status_code == 200, accepted.text
        rows[-1]["volume"] = Decimal("999999")  # same bar identity revision
        replay = h.client.post("/api/v1/trading-workspace/plans", json=payload)
        assert replay.status_code == 200 and replay.json()["replayed"]
        blocked = h.client.post(
            "/api/v1/trading-workspace/plans", json={**payload, "idempotency_key": "new"}
        )
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "plan_current_validity_unverified"
        assert h.plan_count() == 1


def test_read_never_inherits_another_snapshots_terminal(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:
        body = _seed_triggered(h, _archive_rows(20, bar_interval="1d"), monkeypatch, verified=False)

        async def read():
            async with h.mgr.writer_session() as session:
                await session.execute(
                    text(
                        "INSERT INTO tw_judgment_tracking "
                        "(judgment_id,opportunity_id,instrument_id,horizon,"
                        "status,phase,terminal_kind,updated_at) VALUES "
                        "('snap-1#opp-1','opp-2','btc-usdt-perp','daily','terminal','terminal','stop_hit','2026-11-01')"
                    )
                )
            payload = {"opportunities": list(body["opportunities"])}
            async with h.mgr.session() as session:
                await annotate_opportunity_reads(
                    session,
                    payload,
                    snapshot_id="snap-2",
                    view_key="btc-usdt-perp|daily|crypto_daily",
                    inputs_current=True,
                )
            return payload

        payload = asyncio.run(read())
        assert payload["opportunities"][0]["current_validity"]["status"] == "unverified"
        assert "current_validity" not in body["opportunities"][0]
        response = h.client.post(
            "/api/v1/trading-workspace/plans",
            json=_u2_plan_payload(
                opportunity_id="opp-2", snapshot_id="snap-2", idempotency_key="unknown"
            ),
        )
        assert response.status_code == 409 and h.plan_count() == 0


@pytest.mark.parametrize("blocker", ["stale", "terminal"])
def test_verified_proof_cannot_override_source_staleness_or_exact_terminal(
    tmp_path, monkeypatch, blocker
):
    from app.api.v1.endpoints import trading_workspace as api

    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_triggered(h, _archive_rows(20, bar_interval="1d"), monkeypatch, verified=True)
        if blocker == "stale":
            monkeypatch.setattr(api, "_freshness", lambda *a, **kw: {"state": "stale"})
        else:

            async def mark_terminal():
                async with h.mgr.writer_session() as session:
                    await session.execute(
                        text(
                            "INSERT INTO tw_judgment_tracking "
                            "(judgment_id,opportunity_id,instrument_id,horizon,"
                            "status,phase,terminal_kind,updated_at) VALUES "
                            "('snap-2#opp-2','opp-2','btc-usdt-perp','daily',"
                            "'terminal','terminal','stop_hit','2026-11-01')"
                        )
                    )

            asyncio.run(mark_terminal())
        response = h.client.post(
            "/api/v1/trading-workspace/plans",
            json=_u2_plan_payload(
                opportunity_id="opp-2", snapshot_id="snap-2", idempotency_key="blocked"
            ),
        )
        assert response.status_code == 409 and h.plan_count() == 0


@pytest.mark.asyncio
async def test_same_inputs_legacy_trigger_enqueues_review_instead_of_claiming_current(monkeypatch):
    from app.api.v1.endpoints import trading_workspace as api

    rows = _archive_rows(20, bar_interval="1d")
    served = SimpleNamespace(
        market={"opportunities": [{"state": "triggered"}]},
        input_version=api._workspace_input_identity(rows)[0],
    )

    class Refresh:
        calls = 0

        async def served_view(self, key):
            return served

        async def request(self, *args):
            self.calls += 1
            return "receipt"

    async def load(*args):
        return rows

    monkeypatch.setattr(api, "_load_candles", load)
    monkeypatch.setattr(api, "_freshness", lambda *a, **kw: {"state": "fresh"})
    refresh = Refresh()
    result = await api._workspace_refresh_if_due(
        refresh, None, "btc-usdt-perp", "crypto", "daily", "1d", 20, _profile()
    )
    assert result[0] is served and result[-1] == "receipt" and refresh.calls == 1


def test_frontend_historical_and_verified_readouts(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required")
    script = tmp_path / "semantics.mjs"
    script.write_text(
        """
import {pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';
const view = await import(pathToFileURL(process.argv[2]));
const plan = await import(pathToFileURL(process.argv[3]));
const opportunity = {state:'triggered',direction:'long',setup:'breakout_retest',
  trigger:{entry_zone_low:'100',entry_zone_high:'101',target:'120'},
  invalidation:{protective_stop:'99'},blocked_reasons:[]};
const selection = {activeRow:{opportunity},instrument:{asset:'BTC'},snapshotId:'snap',
  publishedView:{snapshot_id:'snap'},plan:null};
let html = view.renderConditionsPanel({},selection);
assert(html.includes('曾触发') && html.includes('当前有效性待核验'));
assert(html.includes('旧快照未留存触发时刻'));
assert(!plan.describePlanEligibility(selection).eligible);
opportunity.current_validity = {status:'verified',checked_through:'2026-11-02T00:00:00Z',
  last_checked_at:'2026-11-02T00:01:00Z'};
assert(plan.describePlanEligibility(selection).eligible);
html = view.renderConditionsPanel({},selection);
assert(html.includes('已核验至最近完整 K 线'));
opportunity.current_validity = {status:'terminal',terminal_kind:'stop_hit'};
assert(!plan.describePlanEligibility(selection).eligible);
assert(view.renderConditionsPanel({},selection).includes('后续已触及保护位'));
""",
        encoding="utf-8",
    )
    subprocess.run(
        [
            node,
            str(script),
            str(ROOT / "app/static/pages/trading_workspace/view.js"),
            str(ROOT / "app/static/pages/trading_workspace/plan_controls.js"),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
