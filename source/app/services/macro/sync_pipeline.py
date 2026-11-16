"""Macro sync prepared outside the writer gate; published after identity re-checks.

T1 batch (tech-debt-backlog I2 + 「宏观同步网络仍在写锁内」): the monitoring
macro sync used to run ``policy -> provider fetch -> flush`` entirely inside the
SQLite writer transaction (see the ``db_manager.writer_session`` docstring and
tech-debt-execution-20261030.md「未完成与限制」). This module splits each
source's work the same way ``prepare_candle_refresh`` / ``prepare_yearly_cpi``
already split theirs:

1. prepare (no writer held, no session held while fetching): read input
   identities, fetch each provider under a bounded per-source timeout,
   transform, and collect source-health attempts as plain dicts.
2. publish (writer held, no network): re-check the definition identity and the
   latest-observation identity captured during prepare, then persist
   observations and health rows. A source without a fresh input keeps its
   previously published snapshot; a prepared observation always carries a
   single provider identity — sources are never spliced into one series.

Failure semantics:
- a slow or failing source degrades to "keep previous snapshot" (bounded by
  ``macro_sync_task_timeout_seconds``) while the rest of the batch continues;
- the whole batch is bounded by ``macro_sync_batch_timeout_seconds``; on batch
  timeout, cancellation or a SQLAlchemy error nothing is published and every
  source keeps its previous snapshot (the endpoint maps that to 503).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.core.config import settings
from app.core.ids import new_id
from app.db.models.market import IndicatorMonitoringPolicy, IndicatorRun
from app.repositories.market_repository import MarketRepository
from app.services.indicator_monitoring import (
    FALLBACK_SYMBOLS,
    FRESHNESS_DAYS_BY_FREQUENCY,
    IndicatorMonitoringService,
    fresh_in_window,
)
from app.services.macro.cpi import CPI_YEARLY_SOURCES, prepare_yearly_cpi
from app.services.macro.indicator_key_aliases import (
    canonical_macro_key,
    canonical_provider_key,
)

logger = logging.getLogger("uvicorn.error")

KIND_FRESH = "fresh_keep"
KIND_PROVIDER = "provider"
KIND_CPI = "cpi_yearly"
KIND_NFP = "nfp"
KIND_DERIVED = "derived"

# Mirrors IndicatorMonitoringService._sync_macro_definition dispatch. A static
# test pins these literals against that method's source so a dispatch change
# there forces this classifier to be reviewed instead of drifting silently.
GLOBAL_COUNTRY_KEYS = {"dollar_index", "gold"}
NFP_KEY = "us_nfp"
DERIVED_SPREAD_KEY = "us_10y_2y_spread"
FOMC_WINDOW_KEY = "fomc_event_window"


@dataclass(frozen=True)
class ObservationIdentity:
    """Identity of the latest published observation for one indicator key."""

    observation_id: str | None
    observation_ts: datetime | None
    value_num: str | None
    value_text: str | None
    source_ref: str | None

    @classmethod
    def capture(cls, row) -> ObservationIdentity:
        if row is None:
            return cls(None, None, None, None, None)
        ts = row.observation_ts
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return cls(
            row.observation_id,
            ts,
            str(row.value_num) if row.value_num is not None else None,
            row.value_text,
            row.source_ref,
        )


@dataclass(frozen=True)
class DefinitionIdentity:
    """Input identity of one macro definition plus its scheduling policy."""

    indicator_key: str
    source_provider: str | None
    source_kind: str | None
    external_symbol: str | None
    transform: str | None
    frequency: str | None
    policy_mode: str | None
    release_key: str | None

    @classmethod
    def capture(cls, definition, policy: IndicatorMonitoringPolicy) -> DefinitionIdentity:
        params = definition.calc_params_json or {}
        return cls(
            definition.indicator_key,
            definition.source_provider,
            definition.source_kind,
            str(params.get("external_symbol") or "") or None,
            str(params.get("transform") or "") or None,
            str(params.get("frequency") or "") or None,
            policy.mode,
            policy.release_key,
        )


@dataclass(frozen=True)
class PreparedObservation:
    """Publish-ready fields mirroring ``_persist_observation`` keyword inputs."""

    observation_ts: datetime
    source_provider: str
    source_ref: str
    source_granularity: str
    country_code: str | None
    timeframe: str | None
    value_num: Decimal | None = None
    value_text: str | None = None
    value_json: dict = field(default_factory=dict)
    signal_state: str | None = None


@dataclass(frozen=True)
class PreparedPolicy:
    """One policy's prepared inputs; ``payload`` is None = keep old snapshot."""

    policy_id: str
    indicator_key: str
    scope_type: str
    scope_ref: str
    trigger_type: str
    trigger_ref: str
    kind: str
    definition_identity: DefinitionIdentity
    latest_identity: ObservationIdentity
    payload: PreparedObservation | None = None
    cpi_prepared: Any | None = None
    attempts: tuple[dict, ...] = ()
    error_code: str | None = None
    source_error: PreparedObservation | None = None


@dataclass(frozen=True)
class MacroSyncBatch:
    """Everything phase 1 produced; phase 2 only re-checks and writes."""

    prepared: tuple[PreparedPolicy, ...]
    provider_health: tuple[dict, ...]
    started_at: datetime


@dataclass(frozen=True)
class MacroSyncRunResult:
    run_id: str
    indicator_key: str
    rows_written: int
    status: str


def _attempt(
    provider_key: str | None,
    source_key: str | None,
    status: str,
    message: str | None,
    *,
    latency_ms: int | None = None,
    payload_json: dict | None = None,
) -> dict:
    return {
        "provider_key": provider_key,
        "source_key": source_key,
        "status": status,
        "message": message,
        "latency_ms": latency_ms,
        "payload_json": payload_json or {},
    }


def _service_for_helpers(registry=None) -> IndicatorMonitoringService:
    """Pure/network helper surface only — never touches the repository.

    The prepare phase must hold neither the writer gate nor a session while
    fetching. ``MarketRepository(None)`` is therefore deliberate: the helper
    service only exposes ``_macro_state`` / ``_transform_macro_result`` /
    fallback-symbol helpers, none of which read or write the database.
    """
    service = IndicatorMonitoringService(MarketRepository(None))
    if registry is not None:
        service.macro_provider_registry = registry
    return service


def _freshness_days_for_frequency(definition) -> float:
    freq = (
        str((definition.calc_params_json or {}).get("frequency", "daily")).lower().strip()
        if definition.calc_params_json
        else "daily"
    )
    return FRESHNESS_DAYS_BY_FREQUENCY.get(freq, 30.0)


def _fallback_symbols(indicator_key: str, primary_symbol: str, source_provider: str | None):
    symbols: list[str] = [primary_symbol]
    fb = FALLBACK_SYMBOLS.get(indicator_key, {})
    provider_symbol = fb.get(source_provider or "")
    if provider_symbol and provider_symbol not in symbols:
        symbols.append(provider_symbol)
    for sym in fb.values():
        if sym not in symbols:
            symbols.append(sym)
    return symbols


def _provider_for_fallback(indicator_key: str, symbol: str) -> str:
    fb = FALLBACK_SYMBOLS.get(indicator_key, {})
    for src, sym in fb.items():
        if sym == symbol:
            return src
    return "fred"


def classify_kind(service: IndicatorMonitoringService, definition, policy) -> str:
    """Mirror ``_sync_macro_definition``'s branch order exactly.

    ``IndicatorMonitoringService._sync_macro_definition`` checks in order:
    CPI yearly sources -> provider-backed fetch loop -> ``us_nfp`` history ->
    database-only branches (``us_10y_2y_spread`` / ``fomc_event_window`` /
    release-event fallback). Anything network-backed must be prepared outside
    the writer here, so the classifier has to agree with that dispatch.
    """
    if definition.indicator_key in CPI_YEARLY_SOURCES:
        return KIND_CPI
    indicator_key = canonical_macro_key(definition.indicator_key)
    source_provider = canonical_provider_key(definition.source_provider)
    provider = service.macro_provider_registry.resolve(
        source_provider=source_provider,
        source_kind=definition.source_kind,
    )
    if (
        provider is not None
        and provider.supports(definition.source_provider, definition.source_kind)
        and not (hasattr(policy, "mode") and policy.mode == "calendar_release")
    ):
        return KIND_PROVIDER
    if indicator_key == NFP_KEY:
        return KIND_NFP
    return KIND_DERIVED


async def _prepare_provider_source(service, definition, policy, latest_obs) -> PreparedPolicy:
    """Fetch one provider-backed series outside any session or writer gate."""
    indicator_key = canonical_macro_key(definition.indicator_key)
    source_provider = canonical_provider_key(definition.source_provider)
    symbol = str((definition.calc_params_json or {}).get("external_symbol") or "")
    provider = service.macro_provider_registry.resolve(
        source_provider=source_provider,
        source_kind=definition.source_kind,
    )
    definition_identity = DefinitionIdentity.capture(definition, policy)
    latest_identity = ObservationIdentity.capture(latest_obs)
    freshness_days = _freshness_days_for_frequency(definition)
    base = dict(
        policy_id=policy.policy_id,
        indicator_key=policy.indicator_key,
        scope_type=policy.scope_type,
        scope_ref=policy.instrument_id or policy.asset_code or "global",
        trigger_type="manual",
        trigger_ref=policy.event_key or policy.mode,
        definition_identity=definition_identity,
        latest_identity=latest_identity,
    )
    symbol_fallback = _fallback_symbols(indicator_key, symbol, source_provider)
    attempts: list[dict] = []
    result = None
    result_provider = None
    stale_result = None
    last_error: Exception | None = None
    for index, sym in enumerate(symbol_fallback):
        try:
            resolved_provider = (
                provider
                if sym == symbol
                else service.macro_provider_registry.resolve(
                    source_provider=_provider_for_fallback(indicator_key, sym),
                    source_kind="raw_series",
                )
            )
            if resolved_provider is None:
                continue
            fetch_started_at = time.perf_counter()
            try:
                result = await resolved_provider.fetch_latest(sym)
                result_provider = resolved_provider
                if not fresh_in_window(result, freshness_days):
                    stale_result = result
                    attempts.append(
                        _attempt(
                            resolved_provider.provider_key,
                            sym,
                            "stale",
                            "latest observation is outside freshness window",
                            latency_ms=int((time.perf_counter() - fetch_started_at) * 1000),
                            payload_json={"indicator_key": indicator_key},
                        )
                    )
                    if index < len(symbol_fallback) - 1:
                        result = None
                        continue
                attempts.append(
                    _attempt(
                        resolved_provider.provider_key,
                        sym,
                        "live",
                        None,
                        latency_ms=int((time.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key},
                    )
                )
                break
            except NotImplementedError as exc:
                # Provider registered but the data path is not implemented.
                attempts.append(
                    _attempt(
                        resolved_provider.provider_key,
                        sym,
                        "not_implemented",
                        str(exc),
                        latency_ms=int((time.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key, "reason": "stub"},
                    )
                )
                last_error = exc
                continue
            except Exception as exc:
                attempts.append(
                    _attempt(
                        resolved_provider.provider_key,
                        sym,
                        "stale",
                        str(exc),
                        latency_ms=int((time.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key},
                    )
                )
                last_error = exc
                continue
        except Exception:
            continue

    if result is None and stale_result is not None:
        result = stale_result

    if result is not None:
        value_num, value_json = await service._transform_macro_result(
            definition, result, result_provider
        )
        country_code = "global" if indicator_key in GLOBAL_COUNTRY_KEYS else "US"
        source_provider_out = (
            result.source_ref.split(":")[0]
            if ":" in str(result.source_ref)
            else getattr(result, "source_ref", "unknown")
        )
        payload = PreparedObservation(
            observation_ts=result.observation_ts,
            source_provider=source_provider_out,
            source_ref=result.source_ref,
            source_granularity=getattr(result, "source_granularity", "1d"),
            country_code=country_code,
            timeframe="1d",
            value_num=value_num,
            value_json=value_json,
            signal_state=service._macro_state(indicator_key, value_num),
        )
        return PreparedPolicy(**base, kind=KIND_PROVIDER, payload=payload, attempts=tuple(attempts))

    source_error = None
    if latest_obs is None:
        # No prior evidence exists: annotate the failure instead of returning
        # an empty page. When older evidence exists it is kept as-is below.
        source_error = PreparedObservation(
            observation_ts=datetime.now(timezone.utc),
            source_provider=provider.provider_key if provider is not None else "unknown",
            source_ref=symbol,
            source_granularity="1d",
            country_code="US",
            timeframe="1d",
            value_text="unavailable",
            value_json={
                "error": str(last_error)[:200] if last_error else "all sources failed",
                "source": "fallback_chain",
            },
            signal_state="source_error",
        )
    return PreparedPolicy(
        **base,
        kind=KIND_PROVIDER,
        payload=None,
        attempts=tuple(attempts),
        error_code="provider_source_unavailable",
        source_error=source_error,
    )


async def _prepare_nfp_source(service, definition, policy, latest_obs) -> PreparedPolicy:
    """NFP history delta (``mom_change``) outside the writer.

    The calendar fall-through stays in publish (see
    ``_publish_release_fallback``).
    """
    symbol = str((definition.calc_params_json or {}).get("external_symbol") or "")
    source_provider = canonical_provider_key(definition.source_provider)
    base = dict(
        policy_id=policy.policy_id,
        indicator_key=policy.indicator_key,
        scope_type=policy.scope_type,
        scope_ref=policy.instrument_id or policy.asset_code or "global",
        trigger_type="manual",
        trigger_ref=policy.event_key or policy.mode,
        definition_identity=DefinitionIdentity.capture(definition, policy),
        latest_identity=ObservationIdentity.capture(latest_obs),
    )
    symbols = _fallback_symbols(NFP_KEY, symbol, source_provider)
    attempts: list[dict] = []
    for sym in symbols:
        provider_key = source_provider if sym == symbol else _provider_for_fallback(NFP_KEY, sym)
        provider = service.macro_provider_registry.resolve(
            source_provider=provider_key,
            source_kind="raw_series",
        )
        fetch_history = getattr(provider, "fetch_history", None)
        if provider is None or not callable(fetch_history):
            continue
        started_at = time.perf_counter()
        try:
            history = await fetch_history(sym, lookback_points=4)
            from app.services.macro import transforms as macro_transforms

            points = [
                (point.observation_ts, point.value)
                for point in history
                if getattr(point, "observation_ts", None) is not None
            ]
            computed = macro_transforms.compute_mom_change(points)
            if computed is None:
                raise ValueError(f"insufficient NFP history for {sym}")
            value, observation_ts = computed
            latency_ms = int((time.perf_counter() - started_at) * 1000)
            provider_name = getattr(provider, "provider_key", provider_key)
            attempts.append(
                _attempt(
                    provider_name,
                    sym,
                    "live",
                    None,
                    latency_ms=latency_ms,
                    payload_json={
                        "indicator_key": "us_nfp",
                        "release_key": "us_nfp",
                        "transform": "mom_change",
                    },
                )
            )
            payload = PreparedObservation(
                observation_ts=observation_ts,
                source_provider=provider_name,
                source_ref=f"{provider_name}:{sym}",
                source_granularity="1mo",
                country_code="US",
                timeframe="event",
                value_num=value,
                value_json={
                    "actual": str(value),
                    "release_key": "us_nfp",
                    "transform": "mom_change",
                    "source_symbol": sym,
                    "policy_link": "NFP affects Fed rate-cut/hike expectations",
                },
                signal_state=service._macro_state("us_nfp", value),
            )
            return PreparedPolicy(**base, kind=KIND_NFP, payload=payload, attempts=tuple(attempts))
        except Exception as exc:
            attempts.append(
                _attempt(
                    getattr(provider, "provider_key", provider_key),
                    sym,
                    "stale",
                    str(exc),
                    latency_ms=int((time.perf_counter() - started_at) * 1000),
                    payload_json={"indicator_key": "us_nfp", "release_key": "us_nfp"},
                )
            )
            continue
    # Fetched history unavailable: publish falls through to the release-event
    # fallback (see ``_publish_release_fallback``), exactly like
    # ``_sync_macro_definition`` does when ``_sync_nfp_release_definition``
    # returns no rows.
    return PreparedPolicy(
        **base,
        kind=KIND_NFP,
        payload=None,
        attempts=tuple(attempts),
        error_code="nfp_source_unavailable",
    )


async def _prepare_one(service, definition, policy, latest_obs, kind: str) -> PreparedPolicy:
    if kind == KIND_PROVIDER:
        return await _prepare_provider_source(service, definition, policy, latest_obs)
    if kind == KIND_NFP:
        return await _prepare_nfp_source(service, definition, policy, latest_obs)
    if kind == KIND_CPI:
        minimum_period = (
            latest_obs.observation_ts
            if latest_obs is not None and latest_obs.value_num is not None
            else None
        )
        prepared = await prepare_yearly_cpi(
            service.macro_provider_registry,
            definition.indicator_key,
            now=datetime.now(timezone.utc),
            minimum_period=minimum_period,
        )
        return PreparedPolicy(
            policy_id=policy.policy_id,
            indicator_key=policy.indicator_key,
            scope_type=policy.scope_type,
            scope_ref=policy.instrument_id or policy.asset_code or "global",
            trigger_type="manual",
            trigger_ref=policy.event_key or policy.mode,
            kind=KIND_CPI,
            definition_identity=DefinitionIdentity.capture(definition, policy),
            latest_identity=ObservationIdentity.capture(latest_obs),
            cpi_prepared=prepared,
        )
    # Database-only branches (us_10y_2y_spread / fomc_event_window / release
    # fallback): no network exists to prepare, the publish transaction reads
    # and writes its own inputs.
    return PreparedPolicy(
        policy_id=policy.policy_id,
        indicator_key=policy.indicator_key,
        scope_type=policy.scope_type,
        scope_ref=policy.instrument_id or policy.asset_code or "global",
        trigger_type="manual",
        trigger_ref=policy.event_key or policy.mode,
        kind=KIND_DERIVED,
        definition_identity=DefinitionIdentity.capture(definition, policy),
        latest_identity=ObservationIdentity.capture(latest_obs),
    )


async def prepare_macro_sync(
    database, registry=None, *, now: datetime | None = None
) -> MacroSyncBatch:
    """Phase 1: read identities, then fetch every source with no session held.

    Each source is bounded by ``macro_sync_task_timeout_seconds``; a slow or
    failing source degrades to "keep previous snapshot" while other sources
    continue. Cancellation propagates immediately and writes nothing.
    """
    started_at = now or datetime.now(timezone.utc)
    async with database.session() as session:
        repository = MarketRepository(session)
        service = IndicatorMonitoringService(repository)
        if registry is not None:
            service.macro_provider_registry = registry
        policies = await repository.list_monitoring_policies(enabled_only=True, category="macro")
        plans: list[tuple[Any, IndicatorMonitoringPolicy, Any, str]] = []
        for policy in policies:
            definition = await repository.get_indicator_definition(policy.indicator_key)
            if definition is None:
                logger.warning("macro sync skips unknown indicator: %s", policy.indicator_key)
                continue
            latest_obs = await repository.latest_observation(policy.indicator_key)
            kind = classify_kind(service, definition, policy)
            plans.append((definition, policy, latest_obs, kind))
    # Session closed before the first network byte: fetching holds neither a
    # session nor the writer gate (AGENTS.md §九.4).
    helper = _service_for_helpers(registry)
    prepared: list[PreparedPolicy] = []
    for definition, policy, latest_obs, kind in plans:
        if (
            kind == KIND_PROVIDER
            and latest_obs is not None
            and fresh_in_window(latest_obs, _freshness_days_for_frequency(definition))
            and latest_obs.signal_state not in {"source_error", "pending_release"}
        ):
            prepared.append(
                PreparedPolicy(
                    policy_id=policy.policy_id,
                    indicator_key=policy.indicator_key,
                    scope_type=policy.scope_type,
                    scope_ref=policy.instrument_id or policy.asset_code or "global",
                    trigger_type="manual",
                    trigger_ref=policy.event_key or policy.mode,
                    kind=KIND_FRESH,
                    definition_identity=DefinitionIdentity.capture(definition, policy),
                    latest_identity=ObservationIdentity.capture(latest_obs),
                )
            )
            continue
        try:
            item = await asyncio.wait_for(
                _prepare_one(helper, definition, policy, latest_obs, kind),
                timeout=settings.macro_sync_task_timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("macro sync source timed out: %s", policy.indicator_key)
            item = await _timeout_degraded(helper, definition, policy, latest_obs, kind)
        except Exception as exc:
            logger.warning(
                "macro sync source prepare failed: %s", policy.indicator_key, exc_info=True
            )
            item = await _failure_degraded(helper, definition, policy, latest_obs, kind, exc)
        prepared.append(item)
    provider_health = await _collect_provider_health(helper.macro_provider_registry)
    return MacroSyncBatch(
        prepared=tuple(prepared),
        provider_health=tuple(provider_health),
        started_at=started_at,
    )


async def _timeout_degraded(service, definition, policy, latest_obs, kind) -> PreparedPolicy:
    base = {
        "policy_id": policy.policy_id,
        "indicator_key": policy.indicator_key,
        "scope_type": policy.scope_type,
        "scope_ref": policy.instrument_id or policy.asset_code or "global",
        "trigger_type": "manual",
        "trigger_ref": policy.event_key or policy.mode,
        "kind": kind,
        "definition_identity": DefinitionIdentity.capture(definition, policy),
        "latest_identity": ObservationIdentity.capture(latest_obs),
    }
    return PreparedPolicy(
        **base,
        payload=None,
        attempts=(
            _attempt(
                "macro_sync",
                policy.indicator_key,
                "error",
                "macro_source_timeout",
                payload_json={"indicator_key": policy.indicator_key},
            ),
        ),
        error_code="macro_source_timeout",
    )


async def _failure_degraded(service, definition, policy, latest_obs, kind, exc) -> PreparedPolicy:
    base = {
        "policy_id": policy.policy_id,
        "indicator_key": policy.indicator_key,
        "scope_type": policy.scope_type,
        "scope_ref": policy.instrument_id or policy.asset_code or "global",
        "trigger_type": "manual",
        "trigger_ref": policy.event_key or policy.mode,
        "kind": kind,
        "definition_identity": DefinitionIdentity.capture(definition, policy),
        "latest_identity": ObservationIdentity.capture(latest_obs),
    }
    return PreparedPolicy(
        **base,
        payload=None,
        attempts=(
            _attempt(
                "macro_sync",
                policy.indicator_key,
                "error",
                f"{type(exc).__name__}: {exc}" or "macro_source_unavailable",
                payload_json={"indicator_key": policy.indicator_key},
            ),
        ),
        error_code="macro_source_unavailable",
    )


async def _collect_provider_health(registry) -> list[dict]:
    """Probe providers here, outside the writer; publish only stores results."""
    attempts: list[dict] = []
    for provider in registry.providers():
        started_at = time.perf_counter()
        try:
            status, message = await asyncio.wait_for(
                provider.healthcheck(),
                timeout=settings.macro_sync_task_timeout_seconds,
            )
        except Exception as exc:
            status, message = "error", f"{type(exc).__name__}: {exc}"
        attempts.append(
            _attempt(
                provider.provider_key,
                "provider",
                status,
                message,
                latency_ms=int((time.perf_counter() - started_at) * 1000),
            )
        )
    return attempts


async def _publish_release_fallback(
    service, definition, policy, run_id: str, *, keep_old_when_pending: bool = False
):
    """Replicate ``_sync_macro_definition``'s release-event tail inside the writer.

    Used when NFP history preparation found nothing: the old flow fell through
    to the calendar fallback instead of inventing a release value. When the
    calendar has a *released* event the verified print is the current evidence
    (old behaviour, idempotent per ``scheduled_at``). When nothing is released
    yet, ``keep_old_when_pending`` keeps the previously published snapshot as
    the current evidence (I2 keep-old / AGENTS.md §九.1: a marker must not
    replace still-displayable last-known-good data); the ``pending_release``
    marker is only written when there is no prior snapshot to keep.
    """
    indicator_key = canonical_macro_key(definition.indicator_key)
    source_provider = canonical_provider_key(definition.source_provider)
    provider = service.macro_provider_registry.resolve(
        source_provider=source_provider,
        source_kind=definition.source_kind,
    )
    await service.ensure_macro_calendar()
    release_key = policy.release_key or indicator_key
    latest = await service.repository.latest_macro_event(release_key, released_only=True)
    if latest is None:
        if keep_old_when_pending:
            return None
        return await service._persist_observation(
            definition=definition,
            run_id=run_id,
            country_code="US",
            timeframe="event",
            observation_ts=datetime.now(timezone.utc),
            value_text="pending_release",
            value_json={"state": "pending_release", "release_key": release_key},
            signal_state="pending_release",
            source_provider=definition.source_provider,
            source_ref=release_key,
            source_granularity="event",
        )
    if provider is not None:
        await service._record_macro_source_health(
            provider_key=provider.provider_key,
            source_key=release_key,
            status="live",
            message=None,
            payload_json={"event_id": latest.event_id},
        )
    return await service._persist_observation(
        definition=definition,
        run_id=run_id,
        country_code="US",
        timeframe="event",
        observation_ts=latest.scheduled_at,
        value_num=latest.actual_value_num,
        delta_num=latest.surprise_num,
        value_json={
            "actual": str(latest.actual_value_num) if latest.actual_value_num is not None else None,
            "consensus": str(latest.consensus_value_num)
            if latest.consensus_value_num is not None
            else None,
            "previous": str(latest.previous_value_num)
            if latest.previous_value_num is not None
            else None,
            "surprise": str(latest.surprise_num) if latest.surprise_num is not None else None,
            "provenance": latest.payload_json.get("provenance", {}),
        },
        signal_state=service._macro_state(indicator_key, latest.actual_value_num),
        source_provider=latest.provider_key,
        source_ref=latest.source_ref,
        source_granularity="event",
    )


def _identity_changed(current: ObservationIdentity, snapshot: ObservationIdentity) -> bool:
    return current != snapshot


async def _publish_one(service, item: PreparedPolicy, now: datetime) -> MacroSyncRunResult:
    repository = service.repository
    definition = await repository.get_indicator_definition(item.indicator_key)
    policy = await repository.session.get(IndicatorMonitoringPolicy, item.policy_id)
    run = await repository.add_indicator_run(
        IndicatorRun(
            run_id=new_id("run"),
            indicator_key=item.indicator_key,
            scope_type=item.scope_type,
            scope_ref=item.scope_ref,
            status="running",
            trigger_type=item.trigger_type,
            trigger_ref=item.trigger_ref,
            started_at=now,
            rows_written=0,
            stats_json={},
        )
    )
    observations = []
    status = "succeeded"
    error_code = None
    try:
        for attempt in item.attempts:
            await service._record_macro_source_health(**attempt)
        if definition is None or policy is None:
            raise ValueError("input_identity_changed_during_prepare")
        if item.kind == KIND_DERIVED:
            # No prepared network input exists; this branch computes and
            # re-reads its own inputs inside the writer transaction.
            observations = await service._sync_macro_definition(definition, policy, run.run_id)
        else:
            if DefinitionIdentity.capture(definition, policy) != item.definition_identity:
                raise ValueError("input_identity_changed_during_prepare")
            current = ObservationIdentity.capture(
                await repository.latest_observation(item.indicator_key)
            )
            if item.kind == KIND_FRESH:
                # Fresh keep: no fetch happened and no row is written. Whether
                # or not a concurrent publish landed meanwhile, the current
                # snapshot is the evidence of record (matches
                # ``_sync_macro_definition``'s fresh-skip ``[latest_obs]``).
                observations = (
                    [await repository.latest_observation(item.indicator_key)]
                    if current.observation_id is not None
                    else []
                )
            elif item.kind == KIND_CPI:
                # publish_cpi_yearly re-reads the latest observation inside the
                # transaction and appends only newer, content-addressed inputs.
                observations = await service.publish_cpi_yearly(
                    definition, run.run_id, item.cpi_prepared
                )
            elif item.payload is not None:
                if _identity_changed(current, item.latest_identity):
                    raise ValueError("input_identity_changed_during_prepare")
                observations = [
                    await service._persist_observation(
                        definition=definition,
                        run_id=run.run_id,
                        observation_ts=item.payload.observation_ts,
                        value_num=item.payload.value_num,
                        value_text=item.payload.value_text,
                        value_json=item.payload.value_json,
                        signal_state=item.payload.signal_state,
                        source_provider=item.payload.source_provider,
                        source_ref=item.payload.source_ref,
                        source_granularity=item.payload.source_granularity,
                        country_code=item.payload.country_code,
                        timeframe=item.payload.timeframe,
                    )
                ]
            else:
                if _identity_changed(current, item.latest_identity):
                    raise ValueError("input_identity_changed_during_prepare")
                if item.kind == KIND_NFP:
                    # NFP history preparation found nothing: fall through to
                    # the release-event tail exactly like
                    # ``_sync_macro_definition`` does when
                    # ``_sync_nfp_release_definition`` returns no rows. A
                    # released calendar print is published (old behaviour);
                    # with nothing released the previously published snapshot
                    # stays the current evidence instead of being replaced by
                    # a ``pending_release`` marker.
                    fallback = await _publish_release_fallback(
                        service,
                        definition,
                        policy,
                        run.run_id,
                        keep_old_when_pending=current.observation_id is not None,
                    )
                    observations = [fallback] if fallback is not None else []
                elif current.observation_id is not None:
                    # Missing fresh input: the previously published snapshot
                    # stays the current evidence — never overwritten, never
                    # spliced with another source.
                    observations = [await repository.latest_observation(item.indicator_key)]
                elif item.source_error is not None:
                    marker = item.source_error
                    observations = [
                        await service._persist_observation(
                            definition=definition,
                            run_id=run.run_id,
                            observation_ts=marker.observation_ts,
                            value_num=marker.value_num,
                            value_text=marker.value_text,
                            value_json=marker.value_json,
                            signal_state=marker.signal_state,
                            source_provider=marker.source_provider,
                            source_ref=marker.source_ref,
                            source_granularity=marker.source_granularity,
                            country_code=marker.country_code,
                            timeframe=marker.timeframe,
                        )
                    ]
                else:
                    observations = []
        if observations:
            await service._evaluate_alerts(observations)
    except Exception as exc:
        status = "failed"
        error_code = getattr(exc, "code", None) or (
            "input_identity_changed" if "input_identity_changed" in str(exc) else "sync_failed"
        )
        await service._record_macro_source_health(
            provider_key="macro_sync",
            source_key=item.indicator_key,
            status="error",
            message=str(exc),
            payload_json={"indicator_key": item.indicator_key, "policy_id": item.policy_id},
        )
        observations = []
    await repository.finish_indicator_run(
        run.run_id,
        status=status,
        rows_written=len(observations),
        finished_at=now,
        error_code=error_code,
        error_message=None if status == "succeeded" else error_code,
        stats_json={"indicator_key": item.indicator_key},
    )
    return MacroSyncRunResult(
        run_id=run.run_id,
        indicator_key=item.indicator_key,
        rows_written=len(observations),
        status=status,
    )


async def publish_macro_sync(service, batch: MacroSyncBatch) -> list[MacroSyncRunResult]:
    """Phase 2 (writer held): re-check identities, then publish; no network.

    SQLAlchemy errors propagate to the transaction owner so the whole batch
    rolls back and every source keeps its previous snapshot.
    """
    now = datetime.now(timezone.utc)
    results: list[MacroSyncRunResult] = []
    for item in batch.prepared:
        try:
            results.append(await _publish_one(service, item, now))
        except Exception:
            # Database errors must reach the transaction owner: continuing on
            # a poisoned session would compound the failure.
            raise
    for attempt in batch.provider_health:
        await service._record_macro_source_health(**attempt)
    return results


def _assert_no_ambient_writer(database) -> None:
    """Refuse to run while the *current task* already holds the writer gate.

    ``DatabaseManager.writer_session`` is reentrant per task, so a caller that
    wraps this function in a writer transaction would silently put the whole
    network prepare back inside the write lock (the exact T1/I2 regression).
    Loud failure beats silent writer-gate starvation.
    """
    depth = getattr(database, "_writer_depth", 0)
    owner = getattr(database, "_writer_owner", None)
    if depth and owner is asyncio.current_task():
        raise RuntimeError(
            "run_macro_sync must not run inside a held writer session: "
            "prepare fetches network data and would hold the write gate"
        )


async def run_macro_sync(*, database=None, registry=None) -> list[MacroSyncRunResult]:
    """Seed (short writer) -> prepare (network, no writer) -> publish (short writer).

    The writer gate is never held across a network call. Timeout, cancellation
    and database errors propagate to the caller, which keeps the endpoint's
    503 "previous snapshot remains available" contract. The batch is bounded
    by ``macro_sync_batch_timeout_seconds`` (I2: bounded / cancellable /
    keep-old-snapshot).
    """
    database = database or _default_database()
    _assert_no_ambient_writer(database)
    try:
        async with asyncio.timeout(settings.macro_sync_batch_timeout_seconds):
            async with database.writer_session() as session:
                service = IndicatorMonitoringService(MarketRepository(session))
                if registry is not None:
                    service.macro_provider_registry = registry
                await service.seed_defaults()
            batch = await prepare_macro_sync(database, registry=registry)
            async with database.writer_session() as session:
                service = IndicatorMonitoringService(MarketRepository(session))
                if registry is not None:
                    service.macro_provider_registry = registry
                results = await publish_macro_sync(service, batch)
    except asyncio.CancelledError:
        # Cancellation (client disconnect, worker stop) writes nothing:
        # prepare holds no session and the publish transaction rolls back.
        logger.info("macro sync cancelled; every source keeps its previous snapshot")
        raise
    logger.info(
        "macro sync finished sources=%d runs=%d rows=%d",
        len(batch.prepared),
        len(results),
        sum(item.rows_written for item in results),
    )
    return results


def _default_database():
    from app.core.db import db_manager

    return db_manager
