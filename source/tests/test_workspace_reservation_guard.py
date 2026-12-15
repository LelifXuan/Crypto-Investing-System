"""Reservation must still be authorized at the time budget is consumed."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_trading_workspace_api import (
    PLANS_URL,
    _archive_rows,
    _seed_judgment,
    _u2_plan_payload,
    _U2Harness,
)
from test_workspace_trigger_semantics import _seed_triggered


def draft(h, key, **kw):
    r = h.client.post(PLANS_URL, json=_u2_plan_payload(idempotency_key=key, **kw))
    assert r.status_code == 200, r.text
    return r.json()["plan_id"]


def reserve(h, key, risk="400", margin="400"):
    return h.client.post(
        f"{PLANS_URL}/{key}/reserve", json={"risk_amount": risk, "margin_amount": margin}
    )


def release(h, key):
    r = h.client.post(f"{PLANS_URL}/{key}/release")
    assert r.status_code == 200, r.text
    return r.json()["budget_after"]


def terminal(h, judgment_id, opportunity_id):
    async def write():
        async with h.mgr.writer_session() as session:
            await session.execute(
                text(
                    "INSERT INTO tw_judgment_tracking "
                    "(judgment_id,opportunity_id,instrument_id,horizon,status,phase,terminal_kind,updated_at)"
                    " VALUES (:jid,:oid,'btc-usdt-perp','daily','terminal',"
                    "'terminal','stop_hit','2026-11-19')"
                ),
                {"jid": judgment_id, "oid": opportunity_id},
            )

    asyncio.run(write())


@pytest.mark.parametrize("axis", ["risk", "margin"])
def test_shrink_after_release_respects_unreleased_facts(tmp_path, monkeypatch, axis):
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("1000")
        a, b, c = [draft(h, k) for k in "abc"]
        assert reserve(h, a).status_code == 200
        assert reserve(h, b).status_code == 200
        release(h, a)
        assert Decimal(h.declare_budget("500")["available_" + axis]) == 100
        amounts = {"risk": "0", "margin": "0", axis: "300"}
        denied = reserve(h, c, **amounts)
        assert denied.status_code == 409, denied.text
        assert denied.json()["detail"]["code"] == "plan_budget_exhausted"
        assert h.ledger_rows(c) == []
        accepted = reserve(h, c, "100", "100")
        assert (
            accepted.status_code == 200
            and Decimal(accepted.json()["budget_after"]["available_risk"]) == 0
        )
        assert Decimal(release(h, b)["available_risk"]) == 400
        assert Decimal(release(h, c)["available_margin"]) == 500


def test_existing_overcommit_blocks_new_reservation_but_allows_release(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget()
        a, b = draft(h, "a"), draft(h, "b")
        assert reserve(h, a, "800", "60").status_code == 200
        after = h.declare_budget("500")
        assert Decimal(after["available_risk"]) == -300
        assert reserve(h, b, "1", "1").status_code == 409
        assert reserve(h, a, "800", "60").json()["replayed"]
        assert h.ledger_count() == 1
        assert Decimal(release(h, a)["available_risk"]) == 500
        assert reserve(h, b, "1", "1").status_code == 200


@pytest.mark.parametrize("state", ["watching", "armed", "triggered"])
def test_expired_draft_no_longer_reserves_while_release_and_replay_work(
    tmp_path, monkeypatch, state
):
    with _U2Harness(tmp_path, monkeypatch) as h:
        if state == "triggered":
            _seed_triggered(h, _archive_rows(20, bar_interval="1d"), monkeypatch, verified=True)
        else:
            _seed_judgment(h, opportunity_id="opp-2", snapshot_id="snap-2", state=state)
        h.declare_budget()
        a, b = [draft(h, k, opportunity_id="opp-2", snapshot_id="snap-2") for k in "ab"]
        assert reserve(h, a).status_code == 200
        terminal(h, "snap-2#opp-2", "opp-2")
        assert reserve(h, a).json()["replayed"]
        blocked = reserve(h, b)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] in {
            "plan_opportunity_terminal",
            "plan_current_validity_unverified",
        }
        assert h.ledger_rows(b) == [] and h.ledger_count() == 1
        assert h.client.get(f"{PLANS_URL}/{b}").json()["status"] == "draft"
        assert Decimal(release(h, a)["available_margin"]) == 10000


def test_same_bar_revision_invalidates_previously_verified_draft(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:
        rows = _archive_rows(20, bar_interval="1d")
        _seed_triggered(h, rows, monkeypatch, verified=True)
        h.declare_budget()
        key = draft(h, "one", opportunity_id="opp-2", snapshot_id="snap-2")
        rows[-1]["volume"] = Decimal("999999")
        blocked = reserve(h, key)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "plan_current_validity_unverified"
        assert h.ledger_count() == 0


@pytest.mark.parametrize("invalid", [False, 1.1, "Inf", "nan", "abc"])
def test_invalid_reserve_amount_is_a_client_error(tmp_path, monkeypatch, invalid):
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget()
        key = draft(h, "amount")
        for field in ("risk", "margin"):
            response = reserve(h, key, **{field: invalid})
            assert response.status_code == 400
            assert response.json()["detail"]["field"] == field + "_amount"
        assert h.ledger_count() == 0


def test_cancellation_keeps_small_active_amounts(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("2000000000000000")
        a, b, c = [draft(h, key) for key in "abc"]
        assert reserve(h, a, "1000000000000000", "0").status_code == 200
        assert reserve(h, b, "0.0000000000001", "0").status_code == 200
        after = release(h, a)
        assert Decimal(after["reserved_risk"]) == Decimal("0.0000000000001")
        assert Decimal(after["available_risk"]) == Decimal("1999999999999999.9999999999999")
        assert reserve(h, c, "2000000000000000", "0").status_code == 409
