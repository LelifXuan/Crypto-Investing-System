"""Review frozen changes without reassigning tracked facts or inferring a missing link."""

import asyncio
import json
from decimal import localcontext

import pytest
from sqlalchemy import text
from test_trading_workspace_api import _U2Harness

from app.services.trading_workspace.judgment_changes import compare_conditions

URL = "/api/v1/trading-workspace/opportunities/opp-1/judgments"
SCOPE = {"instrument_id": "btc-usdt-perp", "horizon": "daily", "limit": 1}


def fields(rows):
    return {f.field: f for f in rows}


def test_decimal_comparison_uses_frozen_scales_and_preserves_target_order():
    left = dict(
        trigger_json='{"entry_zone_low":"1.00000000000000000000000000001","chase_limit":"2.0"}',
        invalidation_json='{"protective_stop":"9E-9"}',
        targets_json='["3","4"]',
        expires_at="2026-01-01T00:00:00Z",
        state="armed",
    )
    right = dict(
        trigger_json='{"entry_zone_low":"1.00000000000000000000000000002","chase_limit":"2"}',
        invalidation_json='{"protective_stop":"0.000000008"}',
        targets_json='["4","3"]',
        expires_at="2026-01-01T01:00:00+01:00",
        state="triggered",
    )
    with localcontext() as ctx:
        ctx.prec = 4
        rows = fields(compare_conditions(left, right))
    assert rows["trigger.entry_zone_low"].price_delta == "1E-29"
    assert rows["invalidation.protective_stop"].price_delta == "-1E-9"
    assert rows["trigger.chase_limit"].before == "2.0"
    assert rows["trigger.chase_limit"].status == "same"
    assert rows["targets"].status == "changed" and rows["targets"].before == ["3", "4"]
    assert rows["state"].status == "changed"
    assert rows["expires_at"].status == "same"


@pytest.mark.parametrize("legacy", [None, "bad", '["9","NaN"]', "[false]", "{}", "[null]"])
def test_bad_target_is_not_removal(legacy):
    old = dict(trigger_json="bad", invalidation_json="{}", targets_json=legacy)
    new = dict(
        trigger_json='{"entry_zone_low":"0"}',
        invalidation_json='{"protective_stop":false}',
        targets_json="[]",
    )
    result = fields(compare_conditions(old, new))
    assert result["targets"].before is None and result["targets"].after == []
    assert result["targets"].status == "unknown"
    assert result["trigger.entry_zone_low"].after == "0"
    assert result["trigger.entry_zone_low"].status == "unknown"
    assert result["invalidation.protective_stop"].price_delta is None


async def add(
    h,
    key,
    prior,
    *,
    iid="btc-usdt-perp",
    episode=None,
    stamp="18",
    kind="substantive",
    targets=None,
):
    async with h.mgr.writer_session() as db:
        await db.execute(
            text("""
            INSERT INTO tw_judgment (judgment_id, snapshot_id, view_key, instrument_id, horizon,
                opportunity_id, episode_id, state, trigger_json, invalidation_json, targets_json,
                as_of, published_at, prior_judgment_id, revision_kind)
            SELECT :key,:snap,view_key,:iid,horizon,opportunity_id,:episode,state,trigger_json,
                invalidation_json,:targets,as_of,:stamp,:prior,:kind FROM tw_judgment
            WHERE judgment_id='snap-1#opp-1'"""),
            dict(
                key=key,
                snap="snap-" + key,
                iid=iid,
                episode=episode,
                targets=json.dumps(targets or []),
                stamp=f"2026-11-{stamp}T00:00:01+00:00",
                prior=prior,
                kind=kind,
            ),
        )


def test_snapshot_comparison_is_explicit_not_adjacent_and_does_not_extend_tracking_scope(
    tmp_path, monkeypatch
):
    with _U2Harness(tmp_path, monkeypatch) as h:

        async def seed():
            await add(h, "a", None, kind="initial", targets=["123.450"])
            await add(h, "skipped", "a", targets=["999"])
            await add(h, "b", "a", targets=["123.45"])
            await add(h, "new", "b", stamp="19", targets=["130"])

        asyncio.run(seed())
        reply = h.client.get(URL, params={**SCOPE, "snapshot_id": "snap-b"})
        assert reply.status_code == 200, reply.text
        body = reply.json()
        diff = body["comparison"]
        assert diff["judgment_id"] == "b" and diff["prior_judgment_id"] == "a"
        target = next(r for r in diff["fields"] if r["field"] == "targets")
        assert target["status"] == "same" and target["before"] == ["123.450"]
        assert [r["judgment_id"] for r in body["judgments"]] == ["b"]
        assert body["lifecycle"]["judgment_id"] == "b"
        assert len(body["chain"]) == 1 and not body["tracked"]["events"]
        latest = h.client.get(URL, params=SCOPE).json()
        assert latest["comparison"]["prior_judgment_id"] == "b"
        assert latest["comparison"]["judgment_id"] == "new"


def test_legacy_and_broken_links_are_not_guessed(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:

        async def seed():
            await add(h, "a", None, kind="initial")
            await add(h, "other", None, iid="other")
            await add(h, "cross", "other")
            await add(h, "phase", "a", episode="other")
            await add(h, "missing", "gone")
            await add(h, "future", "newer")
            await add(h, "newer", "a", stamp="20")
            await add(h, "self", "self")
            await add(h, "repeat", "a", kind="republished")

        asyncio.run(seed())
        cases = {
            "1": "unlinked",
            "a": "initial",
            "cross": "unavailable",
            "phase": "different_episode",
            "missing": "unavailable",
            "future": "unavailable",
            "self": "unavailable",
            "repeat": "ready",
        }
        for key, status in cases.items():
            result = h.client.get(URL, params={**SCOPE, "snapshot_id": "snap-" + key}).json()
            diff = result["comparison"]
            assert diff["status"] == status
            assert bool(diff["fields"]) == (status == "ready")


def test_mirrored_single_target_changes_once_but_independent_target_is_not_hidden():
    left = dict(trigger_json='{"target":"88.50"}', targets_json='["88.5"]')
    right = dict(trigger_json='{"target":"97"}', targets_json='["97"]')
    summary = fields(compare_conditions(left, right))
    assert summary["targets"].status == "changed"
    assert "trigger.target" not in summary
    right["targets_json"] = '["94","103"]'
    assert fields(compare_conditions(left, right))["trigger.target"].price_delta == "8.50"
    right.update(trigger_json='{"target":null}', targets_json="[]")
    removed = fields(compare_conditions(left, right))
    assert removed["targets"].status == "changed" and removed["targets"].after == []
    assert "trigger.target" not in removed
