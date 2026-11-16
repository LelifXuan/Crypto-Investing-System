"""Refresh schemas must describe the same operation the REST router dispatches."""

import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api.dependencies import CurrentUser, get_current_user, get_db_writer_session
from app.api.router import api_router
from app.api.v1.endpoints import indicators, monitoring
from app.services.analysis_reference_contract import AnalysisInputUnavailable

OLD = "/api/v1/indicators/refresh"
OBSERVATIONS = "/api/v1/indicators/observations/refresh"


@pytest.fixture
def context(monkeypatch):
    app = FastAPI()
    app.include_router(api_router)
    user = CurrentUser("u", "t", "analyst", ["analyst"], True)
    session = object()

    async def writer():
        yield session

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db_writer_session] = writer
    calculate = AsyncMock(return_value=[])
    bundle = AsyncMock(return_value=None)
    sync = AsyncMock(
        return_value=[SimpleNamespace(run_id="run-1", indicator_key="ema", rows_written=3)]
    )
    queue, invalidate = AsyncMock(), AsyncMock()
    monkeypatch.setattr(indicators.IndicatorService, "calculate_all", calculate)
    monkeypatch.setattr(indicators.AnalysisBundleService, "refresh_bundle", bundle)
    monkeypatch.setattr(monitoring.IndicatorMonitoringService, "sync_technical", sync)
    monkeypatch.setattr(indicators.precompute_service, "enqueue_hint", queue)
    monkeypatch.setattr(monitoring.shared_query_cache, "invalidate_prefix", invalidate)
    return SimpleNamespace(
        app=app,
        user=user,
        calculate=calculate,
        bundle=bundle,
        sync=sync,
        queue=queue,
        invalidate=invalidate,
    )


def test_openapi_refresh_contracts_have_distinct_paths_and_operation_ids(context):
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        schema = context.app.openapi()
    assert not [str(v.message) for v in seen if "Duplicate Operation ID" in str(v.message)]
    paths = schema["paths"]
    old = paths[OLD]["post"]
    observation = paths[OBSERVATIONS]["post"]
    assert old["requestBody"]["required"] is True
    assert old["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "IndicatorCalculateRequest"
    )
    assert old["responses"]["200"]["content"]["application/json"]["schema"]["type"] == "array"
    assert observation["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("MonitoringSyncResponse")
    operations = [
        operation["operationId"]
        for path in paths.values()
        for method, operation in path.items()
        if method in {"get", "post", "put", "patch", "delete", "options", "head"}
    ]
    assert len(operations) == len(set(operations))


async def test_legacy_refresh_still_calculates_and_returns_raw_values(context):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=context.app), base_url="http://test"
    ) as client:
        response = await client.post(
            OLD, json={"instrument_id": "btc-usdt-perp", "timeframe": "4h", "fetch_limit": 120}
        )
    assert response.status_code == 200 and response.json() == []
    context.calculate.assert_awaited_once()
    assert context.calculate.await_args.kwargs["fetch_limit"] == 120
    context.bundle.assert_awaited_once_with("btc-usdt-perp", "4h", "default", sync_inputs=False)
    context.sync.assert_not_awaited()
    assert context.queue.await_args.args[0].reason == "indicators_refresh"


@pytest.mark.parametrize(
    "path,body,params,expected",
    [
        (
            OBSERVATIONS,
            None,
            {"instrument_id": "eth-usdt-perp", "timeframe": "1d"},
            ("eth-usdt-perp", "1d"),
        ),
        (
            OBSERVATIONS,
            {"instrument_id": "okb-usdt-perp", "timeframe": "4h"},
            {"instrument_id": "eth-usdt-perp"},
            ("okb-usdt-perp", "4h"),
        ),
        ("/api/v1/indicators/backfill", None, {}, ("btc-usdt-perp", "1h")),
    ],
)
async def test_monitoring_refresh_and_backfill_dispatch_only_to_observation_sync(
    context, path, body, params, expected
):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=context.app), base_url="http://test"
    ) as client:
        response = await client.post(path, json=body, params=params)
    assert response.status_code == 200 and response.json() == {
        "runs": [{"run_id": "run-1", "indicator_key": "ema", "rows_written": 3}]
    }
    context.sync.assert_awaited_once_with(instrument_id=expected[0], timeframe=expected[1])
    context.calculate.assert_not_awaited()
    context.invalidate.assert_awaited_once_with("monitoring:observations:")


@pytest.mark.parametrize("path", [OLD, OBSERVATIONS])
async def test_refresh_requires_write_role(context, path):
    context.user.roles[:] = ["viewer"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=context.app), base_url="http://test"
    ) as client:
        response = await client.post(
            path, json={"instrument_id": "btc-usdt-perp", "timeframe": "4h"}
        )
    assert response.status_code == 403
    context.calculate.assert_not_awaited()
    context.sync.assert_not_awaited()


async def test_empty_legacy_body_does_not_fall_through_to_monitoring(context):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=context.app), base_url="http://test"
    ) as client:
        response = await client.post(OLD)
    assert response.status_code == 422
    context.calculate.assert_not_awaited()
    context.sync.assert_not_awaited()


async def test_legacy_missing_closed_input_retains_explicit_unavailable_response(context):
    context.bundle.side_effect = AnalysisInputUnavailable("no_closed_candles")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=context.app), base_url="http://test"
    ) as client:
        response = await client.post(
            OLD, json={"instrument_id": "btc-usdt-perp", "timeframe": "4h"}
        )
    assert response.status_code == 503 and response.json()["code"] == "no_closed_candles"
    context.queue.assert_not_awaited()
    context.sync.assert_not_awaited()
