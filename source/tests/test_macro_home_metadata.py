"""Macro home metadata preserves values and only targets the macro queue."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import monitoring
from app.core.config import settings
from app.services.macro_overview import MacroOverviewService
from app.services.precompute import PrecomputeService


class Repository:
    def __init__(self, cache=None):
        self.cache = cache

    async def get_page_snapshot_cache(self, _key):
        return self.cache

    async def list_latest_observations_by_key(self, **_kwargs):
        return []

    async def list_indicator_definitions(self, **_kwargs):
        return []

    async def list_macro_events(self, **_kwargs):
        return []

    async def latest_observation(self, _key):
        return None

    async def list_candles(self, *_args, **_kwargs):
        return []


@pytest.mark.parametrize("state", ["fresh", "stale", "missing"])
async def test_macro_metadata_keeps_original_payload_and_dedupes_targeted_job(monkeypatch, state):
    now = datetime.now(timezone.utc)
    repo = Repository()
    original = await MacroOverviewService(repo).build_overview(now=now)
    payload = original.model_dump(mode="json")
    if state != "missing":
        repo.cache = SimpleNamespace(
            payload_json={"overview": payload},
            cache_state="ready",
            status="ready",
            # SQLite's naive UTC timestamp must be serialized with UTC identity.
            snapshot_at=now.replace(tzinfo=None),
            expires_at=now + timedelta(minutes=10 if state == "fresh" else -10),
        )
    worker = PrecomputeService()
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(monitoring, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(monitoring, "precompute_service", worker)
    a = await monitoring.get_macro_overview(session=None, _=None)
    b = await monitoring.get_macro_overview(session=None, _=None)
    assert a.freshness_state == b.freshness_state == state
    assert a.total_score is None and a.status == "unavailable"
    # None is an unavailable scoring result, never a fabricated neutral 50.
    assert a.layers == original.layers
    if state == "fresh":
        assert a.refresh_task_key is b.refresh_task_key is None
        assert a.snapshot_at == now
    else:
        assert a.refresh_task_key == b.refresh_task_key
        assert a.refresh_task_key
        task = await worker.task_status(a.refresh_task_key)
        assert task.status == "queued" and task.task_type == "macro"
    assert payload == original.model_dump(mode="json")


async def test_macro_task_disabled_is_explicit_without_discarding_readable_data(monkeypatch):
    now = datetime.now(timezone.utc)
    repo = Repository()
    original = await MacroOverviewService(repo).build_overview(now=now)
    monkeypatch.setattr(settings, "precompute_enabled", False)
    monkeypatch.setattr(monitoring, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(monitoring, "precompute_service", PrecomputeService())
    result = await monitoring.get_macro_overview(session=None, _=None)
    assert result.freshness_state == "missing" and result.refresh_task_key is None
    assert result.layers == original.layers
