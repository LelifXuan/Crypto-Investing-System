from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from app.core.config import settings
from app.core.paths import app_paths
from app.schemas.btc_derivatives_sources import (
    LiveSnapshotEnvelope,
    ProviderStatus,
    SourceProbeResponse,
)
from app.services.btc_derivatives.archive import NATIVE_HISTORY_TYPE, DerivativesArchive
from app.services.btc_derivatives.cached_oi_projection import quarantine_snapshot_oi
from app.services.btc_derivatives.contract_oi_archive import read_native_oi_history
from app.services.btc_derivatives.contract_oi_history import pair_contract_oi
from app.services.btc_derivatives.history_read_model import retain_history_point
from app.services.btc_derivatives.price_oi_pairing import select_price_oi_window
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION, snapshot_clock
from app.services.btc_derivatives.sources.adapters import (
    AdapterResult,
    PublicProviderAdapter,
)
from app.services.btc_derivatives.sources.backoff import SourceBackoff
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.history_inputs import HISTORY_VERSION
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.perpetual_retention import (
    retain_perpetuals,
    usable_perpetual,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

OPTION_PRIORITY = ("deribit", "okx", "bybit")
logger = logging.getLogger(__name__)


class LiveCollector:
    def __init__(
        self,
        *,
        cache: LiveSourceCache | None = None,
        http: SourceHttpClient | None = None,
        archive: DerivativesArchive | None = None,
    ) -> None:
        self.cache = cache or LiveSourceCache()
        self.http = http or SourceHttpClient(
            timeout_seconds=settings.btc_derivatives_timeout_seconds,
            provider_concurrency=settings.btc_derivatives_provider_concurrency,
            failure_threshold=settings.btc_derivatives_circuit_failure_threshold,
            circuit_seconds=settings.btc_derivatives_circuit_cooldown_seconds,
            backoff=SourceBackoff(
                (
                    self.cache.root.parent / "btc_derivatives_source_control"
                    if cache is not None
                    else app_paths.data_dir / "btc_derivatives_source_control"
                )
                / "request_backoff.json",
                legacy_health_path=self.cache.health_path,
            ),
        )
        archive_root = (
            self.cache.root.parent / "derivatives_archive"
            if cache is not None
            else app_paths.data_dir / "derivatives_archive"
        )
        self.archive = archive or DerivativesArchive(
            archive_root,
            quota_bytes=settings.btc_derivatives_archive_quota_bytes,
        )
        self.archive.migrate_legacy(self.cache.root)
        self.adapters = {
            key: PublicProviderAdapter(spec, self.http, self.cache)
            for key, spec in PROVIDER_REGISTRY.items()
        }

    def statuses(self, results: list[AdapterResult] | None = None) -> list[ProviderStatus]:
        result_map = {item.provider: item for item in (results or [])}
        cached_health = {item.get("provider"): item for item in self.cache.read_health()}
        statuses: list[ProviderStatus] = []
        for key, spec in PROVIDER_REGISTRY.items():
            result = result_map.get(key)
            state = self.http.state(key)
            guard = self.http.backoff
            restricted = guard.active(key)
            endpoints = guard.endpoints(key)
            if result is None and key in cached_health:
                cached = ProviderStatus.model_validate(cached_health[key])
                cached.retry_after_at = restricted.until if restricted else None
                cached.backoff_reason = guard.load_error or (
                    restricted.reason if restricted else "endpoint_backoff" if endpoints else None
                )
                cached.endpoint_retry_after = endpoints
                if state.is_open() or restricted or guard.load_error:
                    cached.status = "circuit_open"
                    cached.circuit_open_until = max(
                        [
                            value
                            for value in (
                                state.open_until,
                                restricted.until if restricted else None,
                            )
                            if value is not None
                        ],
                        default=None,
                    )
                else:
                    cached.circuit_open_until = None
                    if cached.status == "circuit_open":
                        cached.status = "partial" if cached.endpoint_success else "failed"
                    if endpoints and cached.status == "ok":
                        cached.status = "partial"
                statuses.append(cached)
                continue
            if state.is_open() or restricted or guard.load_error:
                status = "circuit_open"
            elif (
                result
                and result.endpoint_success == result.endpoint_total
                and not result.missing_fields
                and not endpoints
            ):
                status = "ok"
            elif result and result.endpoint_success:
                status = "partial"
            elif result:
                status = "failed"
            else:
                status = "unknown"
            statuses.append(
                ProviderStatus(
                    provider=key,
                    status=status,
                    capabilities=list(spec.capabilities),
                    latency_ms=result.latency_ms if result else state.latency_ms,
                    last_attempt_at=state.last_attempt_at,
                    last_success_at=state.last_success_at,
                    last_error=(
                        "; ".join(result.errors) if result and result.errors else state.last_error
                    ),
                    circuit_open_until=max(
                        [
                            value
                            for value in (
                                state.open_until,
                                restricted.until if restricted else None,
                            )
                            if value is not None
                        ],
                        default=None,
                    ),
                    retry_after_at=restricted.until if restricted else None,
                    backoff_reason=guard.load_error
                    or (
                        restricted.reason
                        if restricted
                        else "endpoint_backoff"
                        if endpoints
                        else None
                    ),
                    endpoint_retry_after=endpoints,
                    endpoint_success=result.endpoint_success if result else 0,
                    endpoint_total=result.endpoint_total if result else len(spec.endpoints),
                    missing_fields=result.missing_fields if result else [],
                )
            )
        return statuses

    async def collect(self, *, force: bool = False) -> LiveSnapshotEnvelope:
        if not settings.btc_derivatives_live_enabled:
            return LiveSnapshotEnvelope(
                snapshot_state="data_insufficient",
                source_status=self.statuses(),
                missing_reasons=["真实数据采集已禁用"],
            )
        results = await asyncio.gather(
            *(adapter.collect(force=force) for adapter in self.adapters.values())
        )
        primary = next(
            (
                provider
                for provider in OPTION_PRIORITY
                if any(
                    item.provider == provider
                    and any((quote.open_interest or 0) > 0 for quote in item.options)
                    for item in results
                )
            ),
            None,
        )
        if primary is None:
            # Missing OI must not discard independently usable IV or native quotes.
            primary = next(
                (
                    provider
                    for provider in OPTION_PRIORITY
                    if any(
                        item.provider == provider
                        and any(
                            quote.iv is not None
                            or any(
                                getattr(quote, field) is not None
                                for field in ("native_bid", "native_ask", "native_mark")
                            )
                            for quote in item.options
                        )
                        for item in results
                    )
                ),
                None,
            )
        options = next((item.options for item in results if item.provider == primary), [])
        observed_perps = [perp for item in results for perp in item.perps]
        now = datetime.now(timezone.utc)
        old_envelope = None
        try:
            previous = self.cache.read_snapshot(settings.btc_derivatives_hard_stale_max_seconds)
            if previous:
                old_envelope = quarantine_snapshot_oi(LiveSnapshotEnvelope.model_validate(previous))
        except (ValueError, TypeError):
            logger.warning("perpetual_previous_snapshot_invalid; keeping current observations")
        perps = retain_perpetuals(
            observed_perps,
            old_envelope.perps if old_envelope else [],
            as_of=now,
            max_age_seconds=settings.btc_derivatives_hard_stale_max_seconds,
        )
        fresh_history = next(
            (item.history for item in results if item.provider == "binance_futures"), []
        )
        statuses = self.statuses(results)
        for status in statuses:
            rows = [row for row in perps if row.provider == status.provider]
            if any(row.retained_fields for row in rows):
                status.cache_state = (
                    "partial_retained"
                    if any(usable_perpetual(row, fresh=True) for row in rows)
                    else "retained"
                )
        price_oi_windows = [window for result in results for window in result.price_oi_windows]
        if not price_oi_windows:
            previous = self.cache.read_snapshot(settings.btc_derivatives_stale_max_seconds)
            if previous:
                try:
                    old = LiveSnapshotEnvelope.model_validate(previous)
                    price_oi_windows = [
                        window.model_copy(update={"availability": "stale"})
                        for window in old.price_oi_windows
                    ]
                except ValueError:
                    logger.warning("price_oi_previous_snapshot_invalid; keeping other live sources")
        self.cache.write_health([item.model_dump(mode="json") for item in statuses])
        price_oi_windows = [
            window
            for window in price_oi_windows
            if select_price_oi_window([window], as_of=now) is not None
        ]
        fresh_usable = (
            bool(options)
            or any(usable_perpetual(row, fresh=True) for row in perps)
            or any(window.availability == "ready" for window in price_oi_windows)
        )
        usable = bool(options or price_oi_windows) or any(usable_perpetual(row) for row in perps)
        # Only the collection/publication path reads historical quantities. GETs
        # and research contexts continue to consume the published comparison.
        historical_oi = await asyncio.to_thread(read_native_oi_history, self.archive.root, perps)
        perps = pair_contract_oi(perps, historical_oi, as_of=now)
        data_at = snapshot_clock(options=options, perps=perps, windows=price_oi_windows, as_of=now)
        fresh_usable = fresh_usable and data_at is not None
        envelope = LiveSnapshotEnvelope(
            snapshot_state="live" if fresh_usable else "stale" if usable else "data_insufficient",
            data_timestamp=data_at,
            data_clock_version=SNAPSHOT_CLOCK_VERSION,
            options=options,
            perps=perps,
            price_history=self._merge_price_history(fresh_history),
            price_oi_windows=price_oi_windows,
            source_status=statuses,
            primary_option_provider=primary,
            missing_reasons=[] if usable else ["所有公开数据源当前均不可用"],
        )
        if fresh_usable:
            self.cache.write_snapshot(envelope.model_dump(mode="json"))
        if fresh_usable:
            captured_at = now
            if options and primary:
                self.archive.append(
                    provider=primary,
                    underlying="BTC",
                    data_type="option_chain_15m",
                    captured_at=captured_at,
                    records=[item.model_dump(mode="json") for item in options],
                )
            for item in results:
                if item.provider in OPTION_PRIORITY and item.provider != primary and item.options:
                    self.archive.append(
                        provider=item.provider,
                        underlying="BTC",
                        data_type="option_chain_1h",
                        captured_at=captured_at.replace(minute=0, second=0, microsecond=0),
                        records=[quote.model_dump(mode="json") for quote in item.options],
                    )
            fresh_perps = [row for row in observed_perps if usable_perpetual(row)]
            if fresh_perps:
                self.archive.append(
                    provider="multi_provider",
                    underlying="BTC",
                    data_type="perp_snapshot_15m",
                    captured_at=captured_at,
                    records=[item.model_dump(mode="json") for item in fresh_perps],
                )
            for window in price_oi_windows:
                if window.availability == "ready":
                    self.archive.append(
                        provider=window.provider,
                        underlying="BTC",
                        data_type="price_oi_window_1h",
                        captured_at=captured_at,
                        records=[window.model_dump(mode="json")],
                    )
            self.archive.maintain(now=captured_at)
            # 2026-07-23: persist the price_history cumulative cache so
            # the time-series chart on the BTC derivatives page fills in
            # gaps over time. Done after the snapshot is written so a
            # cache failure does not block the live snapshot.
            self._persist_price_history(results, cache_history=envelope.price_history)
        return envelope

    async def snapshot(
        self,
        *,
        force: bool = False,
        allow_network: bool = True,
    ) -> LiveSnapshotEnvelope:
        if not force:
            fresh = self.cache.read_snapshot(30)
            if fresh:
                return quarantine_snapshot_oi(LiveSnapshotEnvelope.model_validate(fresh))
            stale = self.cache.read_snapshot(settings.btc_derivatives_stale_max_seconds)
            if stale:
                envelope = LiveSnapshotEnvelope.model_validate(stale)
                envelope.snapshot_state = "stale"
                envelope.source_status = self.statuses()
                envelope.missing_reasons = ["实时快照过期，正在使用最近真实缓存"]
                return quarantine_snapshot_oi(envelope)
            hard_stale = self.cache.read_snapshot(settings.btc_derivatives_hard_stale_max_seconds)
            if hard_stale:
                envelope = LiveSnapshotEnvelope.model_validate(hard_stale)
                envelope.snapshot_state = "stale"
                envelope.source_status = self.statuses()
                envelope.missing_reasons = ["实时快照超过软时效，正在使用 2 小时内的最近真实缓存"]
                return quarantine_snapshot_oi(envelope)
            if not allow_network:
                return LiveSnapshotEnvelope(
                    snapshot_state="data_insufficient",
                    source_status=self.statuses(),
                    missing_reasons=["尚无真实缓存，请触发刷新任务"],
                )
        live = await self.collect(force=force)
        if live.snapshot_state == "live":
            return live
        stale = self.cache.read_snapshot(settings.btc_derivatives_stale_max_seconds)
        if stale:
            envelope = LiveSnapshotEnvelope.model_validate(stale)
            envelope.snapshot_state = "stale"
            envelope.source_status = live.source_status
            envelope.missing_reasons = ["实时采集失败，正在使用 15 分钟内的最近真实缓存"]
            return quarantine_snapshot_oi(envelope)
        hard_stale = self.cache.read_snapshot(settings.btc_derivatives_hard_stale_max_seconds)
        if hard_stale:
            envelope = LiveSnapshotEnvelope.model_validate(hard_stale)
            envelope.snapshot_state = "stale"
            envelope.source_status = live.source_status
            envelope.missing_reasons = ["实时采集失败，正在使用 2 小时内的最近真实缓存"]
            return quarantine_snapshot_oi(envelope)
        return live

    async def probe(self) -> SourceProbeResponse:
        endpoints = [
            item
            for group in await asyncio.gather(
                *(adapter.probe() for adapter in self.adapters.values())
            )
            for item in group
        ]
        statuses = self.statuses()
        self.cache.write_health([item.model_dump(mode="json") for item in statuses])
        return SourceProbeResponse(
            generated_at=datetime.now(timezone.utc),
            providers=statuses,
            endpoints=endpoints,
        )

    # 2026-07-23: cumulative cache for price_history. Each per-day row
    # from binance_futures' result.history is appended to the existing
    # LiveSourceCache + DerivativesArchive so the time-series chart on
    # the BTC derivatives page fills in gaps over time. Mirrors the
    # existing key_level_history flow.
    PRICE_HISTORY_SERIES_KEY = "binance_futures:BTC"

    def _persist_price_history(self, results, *, cache_history=None) -> None:
        """Append each per-day row from binance_futures' result.history
        to the cumulative cache and the archive. Idempotent: re-adding
        the same (day, series_key) replaces the older row."""
        history = next(
            (item.history for item in results if item.provider == "binance_futures"),
            [],
        )
        if not history:
            return
        view = {row["timestamp"]: row for row in (cache_history or history)}
        self.cache.append_daily_many(
            [
                {**view.get(row["timestamp"], row), "series_key": self.PRICE_HISTORY_SERIES_KEY}
                for row in history
            ]
        )
        # Persist the most recent daily snapshot to the archive so it
        # survives a cache rebuild.
        latest = max(
            history,
            key=lambda item: str(item.get("timestamp") or ""),
        )
        captured_at = datetime.now(timezone.utc)
        if all(row.get("history_contract_version") == HISTORY_VERSION for row in history):
            self.archive.append(
                provider="binance_futures",
                underlying="BTC",
                data_type=NATIVE_HISTORY_TYPE,
                captured_at=captured_at,
                records=history,
            )
        self.archive.append(
            provider="binance_futures",
            underlying="BTC",
            data_type="daily_metrics",
            captured_at=captured_at,
            records=[
                {
                    **latest,
                    "series_key": self.PRICE_HISTORY_SERIES_KEY,
                    "archive_captured_at": captured_at.isoformat(),
                }
            ],
        )

    def _merge_price_history(self, fresh_history) -> list[dict]:
        """Merge the fresh upstream response with the cumulative cache to
        produce a complete time-series. Dedupes by (timestamp,
        series_key). When upstream returns a partial response, the cache
        fills in older days. The freshest value wins for overlapping
        days (so today's partial update replaces yesterday's stale
        cache).

        2026-07-25: when an OI/price row appears after a run of
        all-null rows for the same fields, mark it with
        ``series_resumed_after_gap=True``. The chart layer turns that
        flag into a small vertical reference annotation so a user
        doesn't mistake the resume for a "突变" data artifact.
        """
        cached = [
            row
            for row in self.cache.read_history()
            if row.get("series_key") == self.PRICE_HISTORY_SERIES_KEY
        ]
        merged: dict[str, dict] = {}
        # Cache entries go in first; fresh entries overwrite on the same
        # day so the most recent value wins.
        for row in cached:
            day = str(row.get("timestamp") or "")
            if day:
                merged[day] = row
        for row in fresh_history:
            day = str(row.get("timestamp") or "")
            if not day:
                continue
            entry = retain_history_point(
                merged.get(day), {**row, "series_key": self.PRICE_HISTORY_SERIES_KEY}
            )
            merged[day] = entry

        sorted_rows = sorted(
            merged.values(),
            key=lambda item: str(item.get("timestamp") or ""),
        )
        if not sorted_rows:
            return sorted_rows
        # Track the fields that, when reappearing after nulls, mean
        # the chart line must resume. We check the key OI/price/funding
        # surface only — not metadata fields like series_key.
        resumable_fields = (
            "aggregate_oi_usd",
            "spot_price",
            "funding_rate",
            "funding_zscore",
        )
        RESUME_GAP_THRESHOLD = 3
        null_runs: dict[str, int] = {field: 0 for field in resumable_fields}
        for row in sorted_rows:
            for field in resumable_fields:
                value = row.get(field)
                is_null = (
                    value is None
                    or value == ""
                    or (
                        isinstance(value, float) and value != value  # NaN
                    )
                )
                # Only flag the FIRST non-null observation after a run of
                # nulls; subsequent valid points keep the legacy behavior.
                if not is_null and null_runs[field] >= RESUME_GAP_THRESHOLD:
                    row[f"{field}_resumed_after_gap"] = True
                null_runs[field] = null_runs[field] + 1 if is_null else 0
        return sorted_rows
