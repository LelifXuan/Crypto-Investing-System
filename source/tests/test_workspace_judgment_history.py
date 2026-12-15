"""Discovery does not depend on the current snapshot or a saved plan."""

import asyncio

from sqlalchemy import text
from test_trading_workspace_api import _U2Harness

URL = "/api/v1/trading-workspace/judgments"
SCOPE = {"instrument_id": "btc-usdt-perp", "horizon": "daily"}


def _execute(h, *statements):
    async def write():
        async with h.mgr.writer_session() as session:
            for sql in statements:
                await session.execute(text(sql))

    asyncio.run(write())


def test_archive_scopes_tied_publications_and_filters_before_paging(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:

        def page(**params):
            reply = h.client.get(URL, params={**SCOPE, "limit": 1, **params})
            assert reply.status_code == 200, reply.text
            return reply.json()

        def add(jid, iid="btc-usdt-perp", hz="daily", day="18"):
            return f"""INSERT INTO tw_judgment(judgment_id,snapshot_id,view_key,instrument_id,
                horizon,opportunity_id,state,as_of,published_at)
                SELECT '{jid}','snap-{jid}',view_key,'{iid}','{hz}',opportunity_id,state,as_of,
                '2026-11-{day}T00:00:00+00:00' FROM tw_judgment WHERE judgment_id='snap-1#opp-1'"""

        _execute(
            h,
            add("old"),
            add("middle"),
            add("new", day="19"),
            add("other", iid="eth-usdt-perp"),
            add("week", hz="weekly"),
            """INSERT INTO tw_judgment_tracking(judgment_id,opportunity_id,instrument_id,horizon,
             status,terminal_kind,updated_at)
             SELECT judgment_id,opportunity_id,instrument_id,horizon,'terminal',
                'stop_hit',published_at
             FROM tw_judgment WHERE judgment_id IN ('old','middle')""",
        )
        first = page()
        assert first["next_cursor"] == "new"
        assert first["rows"][0]["phase"] == "frozen_only"
        assert "trigger_json" not in first["rows"][0]
        _execute(h, add("later", day="20"))
        assert page(cursor="new")["next_cursor"] == "middle"
        assert page(through="2026-11-18")["next_cursor"] == "middle"
        middle = page(phase="terminal")
        assert middle["rows"][0]["label"] == "已触及止损"
        last = page(phase="terminal", cursor=middle["next_cursor"])
        assert last["rows"][0]["judgment_id"] == "old"
        assert last["next_cursor"] is None
        assert page(phase="triggered")["rows"] == []
        _execute(
            h,
            "UPDATE tw_judgment_tracking SET terminal_kind='path_ambiguous' "
            "WHERE judgment_id='middle'",
            "UPDATE tw_judgment_tracking SET terminal_kind='observation_exhausted' "
            "WHERE judgment_id='old'",
            """INSERT INTO tw_judgment_event(event_id,judgment_id,opportunity_id,instrument_id,
                horizon,kind,bar_open_at,bar_close_at,bar_open_ms,observed_at)
                SELECT 'e',judgment_id,opportunity_id,instrument_id,horizon,'path_ambiguous',
                '2026-11-17T00:00:00Z','2026-11-18T00:00:00Z',1794873600000,published_at
                FROM tw_judgment WHERE judgment_id='middle'""",
        )
        revised = page(phase="terminal")
        assert revised["rows"][0]["first_event_timing"] == "before_publication"
        assert "路径歧义" in revised["rows"][0]["label"]
        assert (
            page(phase="terminal", cursor=revised["next_cursor"])["rows"][0]["label"]
            == "观察窗口用尽"
        )
        for query in [
            {"cursor": "other"},
            {"cursor": "week"},
            {"limit": 51},
            {"phase": "closed"},
            {"through": "bad"},
        ]:
            assert h.client.get(URL, params={**SCOPE, **query}).status_code == 422


def test_archive_read_never_repairs_missing_tables_or_claims_watching(tmp_path, monkeypatch):
    with _U2Harness(tmp_path, monkeypatch) as h:
        _execute(h, "DROP TABLE tw_judgment_tracking")

        def get():
            return h.client.get(URL, params=SCOPE).json()

        assert get()["availability"] == "tracking_unavailable"
        assert get()["rows"][0]["phase"] == "unknown"
        _execute(h, "DROP TABLE tw_judgment")
        assert get()["availability"] == get()["availability"] == "unavailable"
