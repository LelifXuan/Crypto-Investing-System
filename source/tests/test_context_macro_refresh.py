"""The desktop-light macro job collects before entering snapshot publication."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.workers import precompute_worker as module


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_macro_collection_runs_outside_writer_and_failure_preserves_snapshot(
    monkeypatch, fails
):
    events = []
    held = False

    @asynccontextmanager
    async def writer():
        nonlocal held
        held = True
        events.append("writer")
        yield object()
        held = False

    @asynccontextmanager
    async def reader():
        assert not held
        events.append("read")
        yield object()

    database = SimpleNamespace(writer_session=writer, session=reader)

    async def collect(*, database):
        assert not held
        events.append("collect")
        if fails:
            raise TimeoutError("source timeout")

    async def overview(self):
        assert not held
        return "prepared overview"

    async def publish(repository, task, **kwargs):
        assert held
        assert kwargs["macro_overview"] == "prepared overview"
        events.append("publish")

    monkeypatch.setattr(module, "db_manager", database)
    monkeypatch.setattr("app.services.macro.sync_pipeline.run_macro_sync", collect)
    monkeypatch.setattr("app.services.macro_overview.MacroOverviewService.build_overview", overview)
    monkeypatch.setattr(module.precompute_service, "_execute_task", publish)
    if fails:
        with pytest.raises(TimeoutError):
            await module.PrecomputeWorker()._run_task(SimpleNamespace(page_type="macro"))
        assert events == ["collect"]
    else:
        await module.PrecomputeWorker()._run_task(SimpleNamespace(page_type="macro"))
        assert events == ["collect", "read", "writer", "publish"]
