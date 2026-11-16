"""A refresh job only succeeds when the service produced usable source data."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.btc_derivatives.live_service import BtcDerivativesLiveService


@pytest.mark.parametrize("state", ["data_insufficient", "stale", "live"])
async def test_refresh_job_reports_empty_result_as_failure(monkeypatch, state):
    captured = {}

    def enqueue(**kwargs):
        captured.update(kwargs)
        return {"job_id": "fixture-refresh"}

    monkeypatch.setattr(
        "app.services.btc_derivatives.live_service.refresh_job_service.enqueue", enqueue
    )
    service = BtcDerivativesLiveService(
        collector=SimpleNamespace(), dashboard_builder=SimpleNamespace()
    )
    service.dashboard = AsyncMock(return_value=SimpleNamespace(snapshot_state=state))
    service.enqueue_refresh(expiry_mode="fixed", maturity_bucket="60D")
    assert captured["scope"] == "btc_derivatives"
    if state == "data_insufficient":
        with pytest.raises(RuntimeError, match="btc_derivatives_refresh_no_usable_data"):
            await captured["operation"]()
    else:
        assert await captured["operation"]() == {"cache_key": "btc-derivatives:dashboard"}
    assert service.dashboard.await_args.kwargs["force"] is True
