"""Regression: a capped Sina response must not strand a longer legacy cache."""

import hashlib
import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from test_etf_auto_history import isolated_history as isolated_history

from app.api.v1.endpoints import ashare_etf
from app.core.config import settings
from app.integrations import cn_etf_history
from app.schemas.etf_simulation import EtfSimulationRequest
from app.services.ashare_etf_history import EtfHistoryService
from app.services.etf_history_refresh import EtfHistoryAutoRefresh
from app.services.refresh_jobs import RefreshJobService


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 4, tzinfo=tz)


def _source_rows():
    latest = date(2026, 11, 3)
    first = latest - timedelta(days=1099)
    return [
        {
            "day": (first + timedelta(days=i)).isoformat(),
            "open": "1.234",
            "high": "1.235",
            "low": "1.233",
            "close": "1.234",
            "volume": "100",
        }
        for i in range(1100)
    ]


def _seed_legacy(root, code, rows):
    older = rows[:-76]
    payload = {
        "code": code,
        "market": "SH" if code.startswith("5") else "SZ",
        "secid": ("1." if code.startswith("5") else "0.") + code,
        "name": None,
        "source": "sina_kline",
        "coverage_start": older[0]["day"],
        "coverage_end": older[-1]["day"],
        "last_updated": "2026-08-24T14:00:00+00:00",
        "points": [
            {
                "date": item["day"],
                "open": item["open"],
                "high": item["high"],
                "low": item["low"],
                "close": item["close"],
                "volume": item["volume"],
                "amount": None,
                "amplitude_pct": None,
            }
            for item in older
        ],
    }
    path = root / f"{code}.json"
    path.write_text(json.dumps(payload), encoding="utf8")
    return path.read_bytes()


def _fake_sina(monkeypatch, rows, requests):
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, *, params):
            requests.append(dict(params))
            request = httpx.Request("GET", url, params=params)
            count = int(params["datalen"])
            return httpx.Response(200, json=rows[-count:], request=request)

    monkeypatch.setattr(cn_etf_history, "datetime", FixedDatetime)
    monkeypatch.setattr(cn_etf_history, "client_for_source", FakeClient)


async def test_legacy_1024_bars_can_be_fully_replaced_with_new_source_history(
    isolated_history, monkeypatch
):
    rows = _source_rows()
    original = _seed_legacy(isolated_history, "561560", rows)
    requests = []
    _fake_sina(monkeypatch, rows, requests)
    service = EtfHistoryService(client=cn_etf_history.SinaFundKlineClient())
    snapshot = await service.get_snapshot(
        "561560", from_date=date(2020, 1, 1), to_date=date(2026, 11, 3), strict_fetch=True
    )
    assert snapshot.coverage_start == date.fromisoformat(rows[0]["day"])
    assert snapshot.coverage_end == date(2026, 11, 3)
    assert len(snapshot.points) == 1100
    assert {p.price_adjustment for p in snapshot.points} == {"unadjusted"}
    assert {p.source for p in snapshot.points} == {"sina_kline"}
    assert int(requests[0]["datalen"]) >= (date(2026, 11, 4) - date(2020, 1, 1)).days
    digest = hashlib.sha256(original).hexdigest()
    assert (
        isolated_history / "source" / "history_archive" / "561560" / f"{digest}.json"
    ).read_bytes() == original


async def test_background_refresh_moves_the_published_curve_beyond_august(
    isolated_history, monkeypatch, caplog
):
    rows = _source_rows()
    codes = (*ashare_etf.ALL_HALO_CODES, ashare_etf.CASHFLOW_CODE)
    for code in codes:
        _seed_legacy(isolated_history, code, rows)
    requests = []
    _fake_sina(monkeypatch, rows, requests)
    jobs = RefreshJobService()
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(ashare_etf, "etf_history_auto_refresh", EtfHistoryAutoRefresh(jobs))
    monkeypatch.setattr(
        ashare_etf,
        "_build_history_service",
        lambda: EtfHistoryService(client=cn_etf_history.SinaFundKlineClient()),
    )
    caplog.set_level("INFO", logger="app.services.etf_history_refresh")
    payload = EtfSimulationRequest(from_month=date(2024, 1, 1), to_date=date(2026, 11, 3))
    try:
        before = await ashare_etf._simulation(payload)
        assert before.series and before.series[-1].date < date(2026, 9, 1)
        assert before.meta.history_refresh_job
        receipt = await jobs.wait(before.meta.history_refresh_job.job_id, timeout_seconds=30)
        assert receipt.status == "success", receipt.error
        after = await ashare_etf._simulation(payload)
        assert after.meta.price_basis == "unadjusted"
        assert all(
            item.coverage_end == date(2026, 11, 3) for item in after.meta.history_sources.values()
        )
        assert after.meta.history_snapshot_id != before.meta.history_snapshot_id
        assert after.series and after.series[-1].date > date(2026, 10, 1)
        assert len(requests) == 7
        assert any(
            "etf_history_refresh_completed" in record.getMessage() for record in caplog.records
        )
    finally:
        await jobs.shutdown()


async def test_request_window_is_based_on_today_even_if_requested_end_is_old(monkeypatch):
    requests = []
    _fake_sina(monkeypatch, _source_rows(), requests)
    client = cn_etf_history.SinaFundKlineClient()
    await client.fetch_history("561560", beg=date(2020, 1, 1), end=date(2021, 1, 1))
    assert int(requests[0]["datalen"]) >= (date(2026, 11, 4) - date(2020, 1, 1)).days


async def test_source_limit_preserves_the_existing_history(isolated_history, monkeypatch):
    rows = _source_rows()
    original = _seed_legacy(isolated_history, "561560", rows)
    requests = []
    _fake_sina(monkeypatch, rows, requests)
    client = cn_etf_history.SinaFundKlineClient()
    client.MAX_BARS = 1024
    service = EtfHistoryService(client=client)
    with pytest.raises(ValueError, match="etf_history_replacement_incomplete"):
        await service.get_snapshot(
            "561560", from_date=date(2020, 1, 1), to_date=date(2026, 11, 3), strict_fetch=True
        )
    assert int(requests[0]["datalen"]) == 1024
    assert (isolated_history / "561560.json").read_bytes() == original
