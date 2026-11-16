"""Review refresh identities are scoped without ambiguous string joins."""

import asyncio

import pytest

from app.services.refresh_jobs import RefreshJobService
from app.services.strategy_signal import review_refresh


@pytest.mark.asyncio
async def test_distinct_review_filters_do_not_share_an_active_job(monkeypatch):
    jobs = RefreshJobService()
    monkeypatch.setattr(review_refresh, "refresh_job_service", jobs)
    monkeypatch.setattr(review_refresh, "_attempts", {})
    release = asyncio.Event()

    async def blocked(_instrument, _timeframe):
        await release.wait()
        return {}

    monkeypatch.setattr(review_refresh, "_refresh", blocked)
    try:
        first = review_refresh.ensure_review_refresh("a:b", "c")
        second = review_refresh.ensure_review_refresh("a", "b:c")
        same = review_refresh.ensure_review_refresh("a:b", "c")
        assert first.job_id != second.job_id
        assert first.job_id == same.job_id
    finally:
        release.set()
        await jobs.shutdown()
