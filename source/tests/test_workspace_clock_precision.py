"""An instant just before receipt must not observe the later archived value."""

from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest
from test_known_clock_semantics import CLOSE, OPEN, _assemble, _row
from test_trading_workspace_history_assembly import instrument

from app.api.v1.endpoints import trading_workspace as endpoint
from app.services.trading_workspace.history_assembly import (
    HistoryAssemblyError,
    build_workspace_from_history,
    closed_rows_for_workspace,
)

US = timedelta(microseconds=1)
CUT = CLOSE + 583 * US


@pytest.mark.parametrize("naive", [True, False])
@pytest.mark.parametrize("confirmed", [True, False])
def test_assembly_and_replay_keep_last_microsecond(naive, confirmed):
    stamp = CUT.replace(tzinfo=None) if naive else CUT.astimezone(timezone(timedelta(hours=8)))
    row = _row(OPEN if confirmed else stamp, stamp if confirmed else None)
    assembled = _assemble([row], now=CUT)
    assert assembled.received_at == assembled.history.received_at == CUT
    with pytest.raises(HistoryAssemblyError) as exc:
        build_workspace_from_history(
            assembled.history, instrument=instrument(), profile=None, as_of=CUT - US
        )
    assert exc.value.code == "history_not_known_at_as_of"
    assert endpoint._candle_observations([row], series_id="s")[0]["available_at"] == CUT.isoformat()


@pytest.mark.parametrize("confirmed", [True, False])
def test_future_in_same_millisecond_cannot_supply_close_or_freshness(confirmed):
    row = _row(OPEN if confirmed else CUT + US, CUT + US if confirmed else None)
    with pytest.raises(HistoryAssemblyError) as exc:
        _assemble([row], now=CUT)
    assert exc.value.code == (
        "history_received_at_unverifiable" if confirmed else "history_received_at_in_future"
    )
    assert closed_rows_for_workspace([row], bar_interval="4h", now=CUT) == []
    assert endpoint._freshness([row], interval="4h", now=CUT)["state"] != "fresh"
    assert endpoint._freshness([row], interval="4h", now=CUT + US)["state"] == "fresh"


def test_choose_earliest_post_close_per_bar_then_latest_across_window():
    later = _row(OPEN - US, CUT + US)
    later.ts_open = OPEN - timedelta(hours=4)
    other = _row(CUT, CUT + 100 * US)
    assert _assemble([later, other], now=CUT + 2 * US).received_at == CUT + US
    assert _assemble([later, other], now=CUT).received_at == CUT
    assert _assemble([other], now=CUT).received_at == CUT


def adapt(rows):
    instrument = SimpleNamespace(
        instrument_id="btc-usdt-perp",
        market="crypto",
        asset="BTC",
        venue="gateio",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        calendar_id="crypto-24x7",
    )
    return endpoint._adapt_published_to_contract(
        dict(as_of=CUT.isoformat(), gaps=[]),
        instrument=instrument,
        market="crypto",
        horizon="h4",
        interval="4h",
        closed_rows=rows,
    )


def test_previous_snapshot_does_not_borrow_price_or_freshness_from_a_newer_row():
    kept = _row(OPEN - US, CUT)
    kept.ts_open = OPEN - timedelta(hours=4)
    newer = _row(OPEN, CUT + US)
    newer.high = 9999
    payload = adapt([kept, newer])
    assert len(payload["observations"]) == 1
    old = payload["observations"][0]
    assert old["received_at"] == (OPEN - US).isoformat()
    assert old["available_at"] == CUT.isoformat()
    assert payload["price_reference"]["last_bar_close"] == OPEN.isoformat()
    assert payload["freshness"]["last_bar_close"] == OPEN.isoformat()
    assert "candle_after_analysis" in payload["gaps"]
    withheld = adapt([newer])
    assert not withheld.get("observations")
    assert withheld["freshness"]["state"] == "unknown"
    assert "candle_after_analysis" in withheld["gaps"]


@pytest.mark.asyncio
async def test_same_hash_but_truncated_analysis_is_refreshed_once(monkeypatch):
    rows = [_row(CUT, None)]
    version, seq = endpoint._workspace_input_identity(rows)
    assert endpoint._workspace_input_identity([_row(CUT - US, None)]) != (version, seq)
    served = SimpleNamespace(market={"as_of": CLOSE.isoformat()}, input_version=version)
    calls = []

    async def load(*args):
        return rows

    async def view(*args):
        return served

    async def request(scope, compute):
        calls.append(scope)
        return "rebuild"

    monkeypatch.setattr(endpoint, "_load_candles", load)
    monkeypatch.setattr(endpoint, "_freshness", lambda *a, **k: {"state": "fresh"})
    refresh = SimpleNamespace(served_view=view, request=request)

    async def read():
        return await endpoint._workspace_refresh_if_due(
            refresh,
            None,
            "btc-usdt-perp",
            "crypto",
            "h4",
            "4h",
            240,
            SimpleNamespace(profile_id="crypto_h4"),
        )

    reply = await read()
    assert reply[0] is served and reply[-1] == "rebuild"
    served.market["as_of"] = CUT.isoformat()
    assert (await read())[-1] is None
    # A late correction on the far side of a gap cannot make the current tail stale.
    previous = _row(CUT + US, None)
    previous.ts_open = OPEN - timedelta(hours=8)
    rows.insert(0, previous)
    served.input_version = endpoint._workspace_input_identity(rows)[0]
    assert (await read())[-1] is None
    assert len(calls) == 1
