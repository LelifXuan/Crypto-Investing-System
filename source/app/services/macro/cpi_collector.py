"""Unattended two-series CPI collection for the default public research worker."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from app.core.ids import new_id
from app.db.models.market import IndicatorDefinition, IndicatorRun, MacroSourceHealth
from app.monitoring.loader import load_indicator_catalog
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    expires_at_for_page,
    macro_overview_cache_key,
)
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro.cpi import CPI_YEARLY_SOURCES, prepare_yearly_cpi
from app.services.macro.provider_registry import MacroProviderRegistry
from app.services.macro_overview import MacroOverviewService

logger = logging.getLogger("uvicorn.error")
JOB_KEY = "macro:cpi-yearly-v1:both"


class CpiOverviewCollector:
    def __init__(self, database, *, clock=None, registry=None):
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.registry = registry or MacroProviderRegistry()

    async def refresh_if_due(self, jobs):
        async with self.database.session() as session:
            health = await MarketRepository(session).list_macro_source_health(
                provider_key="cpi_public"
            )
        now = self.clock()
        previous = next((row for row in health if row.source_key == JOB_KEY), None)
        if previous:
            checked = (
                previous.last_failure_at if previous.status == "error" else previous.last_success_at
            )
            if checked:
                checked = checked.replace(tzinfo=UTC) if checked.tzinfo is None else checked
                interval = (
                    timedelta(minutes=5) if previous.status == "error" else timedelta(hours=6)
                )
                if checked <= now < checked + interval:
                    return None
        return jobs.enqueue(scope="macro_cpi_overview", dedupe_key=JOB_KEY, operation=self.sync)

    async def sync(self):
        now = self.clock()
        async with self.database.session() as session:
            repo = MarketRepository(session)
            definitions = {
                key: await repo.get_indicator_definition(key) for key in CPI_YEARLY_SOURCES
            }
            periods = {key: await repo.latest_observation(key) for key in CPI_YEARLY_SOURCES}
        keys = [
            key for key in CPI_YEARLY_SOURCES if not definitions[key] or definitions[key].is_enabled
        ]
        # No database writer is held during either network request/fallback.
        prepared = await asyncio.gather(
            *(
                prepare_yearly_cpi(
                    self.registry,
                    key,
                    now=now,
                    minimum_period=periods[key].observation_ts
                    if periods[key] and periods[key].value_num is not None
                    else None,
                )
                for key in keys
            )
        )
        ready = bool(keys) and all(item.reading is not None for item in prepared)
        any_read = any(item.reading is not None for item in prepared)
        async with self.database.writer_session() as session:
            at = self.clock()
            repo = MarketRepository(session)
            service = IndicatorMonitoringService(repo)
            for key, item in zip(keys, prepared, strict=True):
                definition = await repo.get_indicator_definition(key)
                if definition is None:
                    row = next(
                        row for row in load_indicator_catalog() if row["indicator_key"] == key
                    )
                    definition = await repo.upsert_indicator_definition(
                        IndicatorDefinition(
                            indicator_key=key,
                            display_name=row["display_name"],
                            category="macro",
                            family="inflation",
                            source_provider=row["source_provider"],
                            source_kind=row["source_kind"],
                            calc_engine=row["calc_engine"],
                            calc_params_json=row["calc_params"],
                            supported_assets_json=row["supported_assets"],
                            supported_timeframes_json=row["supported_timeframes"],
                            output_fields_json=row["output_fields"],
                            signal_states_json=row["signal_states"],
                            default_thresholds_json=row["default_thresholds"],
                            use_cases_json=row["use_cases"],
                            is_enabled=True,
                        )
                    )
                if not definition.is_enabled:
                    continue
                run = await repo.add_indicator_run(
                    IndicatorRun(
                        run_id=new_id("run"),
                        indicator_key=key,
                        scope_type="global",
                        scope_ref="global",
                        status="running",
                        trigger_type="scheduler",
                        trigger_ref=JOB_KEY,
                        started_at=now,
                        stats_json={},
                    )
                )
                observations = await service.publish_cpi_yearly(definition, run.run_id, item)
                await repo.finish_indicator_run(
                    run.run_id,
                    status="succeeded" if item.reading else "failed",
                    rows_written=len(observations) if item.reading else 0,
                    finished_at=at,
                    error_code=None if item.reading else "cpi_source_unavailable",
                )
            if any_read:
                overview = await MacroOverviewService(repo).build_overview(now=at)
                values = [
                    item.observation_ts.replace(tzinfo=UTC)
                    if item.observation_ts.tzinfo is None
                    else item.observation_ts.astimezone(UTC)
                    for layer in overview.layers
                    for item in layer.indicators
                    if item.observation_ts
                ]
                await repo.upsert_page_snapshot_cache(
                    cache_key=macro_overview_cache_key(),
                    page_type="macro",
                    payload_json={"overview": overview.model_dump(mode="json")},
                    status="ready",
                    cache_state="fresh",
                    snapshot_at=at,
                    data_ts=max(values) if values else None,
                    expires_at=expires_at_for_page("macro", at),
                    source_updated_at=at,
                    source_version=CACHE_SOURCE_VERSION,
                    meta_json={"kind": "macro_overview", "collector": JOB_KEY},
                )
            old = next(
                (
                    row
                    for row in await repo.list_macro_source_health(provider_key="cpi_public")
                    if row.source_key == JOB_KEY
                ),
                None,
            )
            await repo.upsert_macro_source_health(
                MacroSourceHealth(
                    provider_key="cpi_public",
                    source_key=JOB_KEY,
                    status="live" if ready else "error",
                    message=None if ready else "cpi_source_unavailable",
                    last_success_at=at if ready else old.last_success_at if old else None,
                    last_failure_at=None if ready else at,
                    payload_json={"keys": keys},
                )
            )
        logger.info("macro CPI overview collection ready=%s series=%d", ready, len(keys))
        if not ready:
            raise ValueError("cpi_source_unavailable")
        return {"cache_key": macro_overview_cache_key()}
