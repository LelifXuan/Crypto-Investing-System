from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import logging
import time as time_module
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from io import StringIO
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.decimal_utils import DECIMAL_ZERO, D
from app.core.ids import new_id
from app.core.macro_provenance import verified_schedule
from app.db.models.market import (
    IndicatorAlertEvent,
    IndicatorAlertRule,
    IndicatorDefinition,
    IndicatorMonitoringPolicy,
    IndicatorObservation,
    IndicatorRun,
    MacroSourceHealth,
)
from app.monitoring.loader import (
    load_alert_rules,
    load_indicator_catalog,
    load_refresh_policies,
)
from app.quant.directional import DMI_FORMULA_VERSION
from app.quant.indicators import (
    BBANDS_FORMULA_VERSION,
    RSI_FORMULA_VERSION,
    adx_wilder_series,
    atr_ema_series,
    atr_wilder_series,
    bbands_series,
    ema_series,
    macd_series,
    obv_series,
    rsi_wilder_series,
    sma_series,
)
from app.repositories.market_repository import MarketRepository
from app.services.contract_snapshot import ContractSnapshotService
from app.services.macro import transforms as macro_transforms
from app.services.macro.indicator_key_aliases import (
    canonical_macro_key,
    canonical_provider_key,
)
from app.services.macro.provider_registry import MacroProviderRegistry
from app.services.macro_calendar import official_calendar_events
from app.services.market import MarketService
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    PreparedCandleRefresh,
    apply_candle_refresh,
    prepare_candle_refresh,
)
from app.services.microstructure import (
    TradeSample,
    aggregate_cvd_delta,
    summarize_depth_slippage,
    summarize_open_interest,
)
from app.services.onchain.router import OnchainProviderRouter

UTC = timezone.utc
logger = logging.getLogger(__name__)


MICROSTRUCTURE_KEYS = {
    "cvd_delta",
    "open_interest_notional",
    "depth_liquidity",
    "slippage_bps",
}


FRESHNESS_DAYS_BY_FREQUENCY = {
    "intraday": 0.5,
    "daily": 3,
    "weekly": 14,
    "monthly": 45,
    "quarterly": 120,
    "fomc": 60,
    "irregular": 30,
    "event": 60,
}

FALLBACK_SYMBOLS = {
    "us_cpi_yoy": {"fred": "CPIAUCSL"},
    "us_core_cpi_yoy": {"fred": "CPILFESL"},
    "us_nfp": {"fred": "PAYEMS"},
    "us_unemployment_rate": {"fred": "UNRATE"},
    "us_10y_yield": {"fred": "DGS10"},
    "us_5y_yield": {"fred": "DGS5", "twelvedata": "DGS5"},
    "real_yield_5y": {"fred": "DFII5", "tradingeconomics_web": "US 5Y TIPS"},
    "real_yield_10y": {"fred": "DFII10"},
    "us_2y_yield": {"fred": "DGS2"},
    "us_dff": {"fred": "DFF"},
    "dollar_index": {"fred": "DTWEXBGS"},
    "wti_crude": {"gateio_rwa": "CL_USDT", "fred": "DCOILWTICO", "twelvedata": "WTI"},
    "vix": {"gateio_rwa": "VIX_USDT", "fred": "VIXCLS", "twelvedata": "VIX"},
    "hy_oas": {"fred": "BAMLH0A0HYM2"},
    "tga": {"fred": "WTREGEN"},
    "on_rrp": {"fred": "RRPONTSYD"},
    "ism_mfg_pmi": {"fred": "NAPM"},
    "ism_srv_pmi": {},
    "gold": {"gateio_rwa": "XAUT_USDT"},
    "qqq": {"gateio_rwa": "NAS100_USDT", "tiingo": "QQQ", "twelvedata": "QQQ"},
    "spy": {"gateio_rwa": "SPX500_USDT", "tiingo": "SPY", "twelvedata": "SPY"},
    "hyg": {"tiingo": "HYG", "twelvedata": "HYG", "alphavantage": "TIME_SERIES_DAILY:HYG"},
    "btc_usdt": {"gateio": "BTC_USDT"},
    "eth_usdt": {"gateio": "ETH_USDT"},
    "usd_cny": {"twelvedata": "USD/CNY", "alphavantage": "FX_DAILY:USD:CNY"},
}


def fresh_in_window(observation, max_age_days: float) -> bool:
    if observation is None or observation.observation_ts is None:
        return False
    now = datetime.now(timezone.utc)
    if observation.observation_ts.tzinfo is None:
        obs_ts = observation.observation_ts.replace(tzinfo=UTC)
    else:
        obs_ts = observation.observation_ts
    age_seconds = (now - obs_ts).total_seconds()
    return age_seconds <= max_age_days * 86400


@dataclass(slots=True)
class SyncResult:
    run_id: str
    indicator_key: str
    rows_written: int
    observations: list[IndicatorObservation]


# Contract-price derived technical indicators; their only network input is the
# Gate.io futures contract snapshot (see _cached_contract).
TECHNICAL_CONTRACT_KEYS = frozenset(
    {
        "mark_price",
        "index_price",
        "funding_rate",
        "basis_rate",
        "price_to_mark_deviation",
        "price_to_index_deviation",
        "funding_rate_zscore",
        "basis_rate_zscore",
    }
)


class PrefetchGapError(RuntimeError):
    """A prepared batch is missing a provider input; never fetch under the writer.

    Raised from the strict apply pass when the pre-populated batch cache misses
    a key. Falling through to the provider would put a network call inside the
    SQLite writer transaction (AGENTS.md §九.4), so a gap aborts the batch and
    the caller retries from a fresh lock-free fetch.
    """


class _DeferredDatasetCacheRepository:
    """Serve reads while buffering computed-dataset-cache writes for replay.

    ``ContractSnapshotService.get_snapshot`` couples its provider fetch with a
    computed-dataset-cache publication. A lock-free fetch phase must not write,
    so the publication kwargs are captured here and replayed inside the apply
    transaction by :meth:`IndicatorMonitoringService.apply_technical_sync`.
    """

    def __init__(self, inner: MarketRepository) -> None:
        self._inner = inner
        self.pending: list[dict] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def upsert_computed_dataset_cache(self, **kwargs: Any) -> None:
        self.pending.append(kwargs)


@dataclass(slots=True)
class MacroPreparedFetch:
    """Provider/network outcome for one macro policy, computed without a writer.

    ``kind`` mirrors the ``_sync_macro_definition`` branch that produced it:
    ``cpi`` (``prepare_yearly_cpi`` payload), ``provider`` (fallback-chain
    outcome), ``nfp`` (mom-change outcome) or ``local`` (no network needed; the
    whole branch runs inside the apply transaction).
    """

    kind: str
    payload: Any = None
    health_rows: list[MacroSourceHealth] = field(default_factory=list)


@dataclass(slots=True)
class MacroProviderOutcome:
    """Fetch result for the fallback-chain provider branch.

    ``short_circuit`` marks a still-fresh latest observation (no provider call
    was needed); ``result is None and not short_circuit`` is the all-sources
    failed path. ``value_num`` / ``value_json`` already include the transform.
    """

    short_circuit: bool = False
    result: Any = None
    value_num: Decimal | None = None
    value_json: dict | None = None
    had_latest_obs: bool = False
    last_error: Exception | None = None
    provider_key: str = "unknown"


@dataclass(slots=True)
class NfpFetchOutcome:
    value: Decimal
    observation_ts: datetime
    provider_name: str
    symbol: str


@dataclass(slots=True)
class PreparedTechnicalSync:
    """Lock-free fetch batch for :meth:`IndicatorMonitoringService.apply_technical_sync`.

    ``batch`` is the pre-populated ``_technical_batch_cache`` so the apply pass
    never reaches for a provider again; ``candle_refresh`` entries are published
    with :func:`apply_candle_refresh` re-checks before any observation write.
    """

    policies: list[IndicatorMonitoringPolicy]
    batch: dict[str, dict]
    candle_refresh: dict[tuple[str, str], PreparedCandleRefresh]
    market_references: dict[str, tuple[str, str, str | None]]
    skipped_candle_keys: tuple[tuple[str, str], ...] = ()
    contract_cache_rows: tuple[dict, ...] = ()


@dataclass(slots=True)
class PreparedPolicySync:
    policy: IndicatorMonitoringPolicy
    definition: IndicatorDefinition
    prepared: MacroPreparedFetch | Any | None = None


@dataclass(slots=True)
class PreparedSyncBatch:
    """Mixed-category batch for :meth:`apply_due_policies` and friends."""

    items: list[PreparedPolicySync]
    technical: PreparedTechnicalSync | None
    healthcheck_rows: list[MacroSourceHealth] = field(default_factory=list)
    defillama_outcome: Any = None
    defillama_error: str | None = None
    due_at: datetime | None = None


class IndicatorMonitoringService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository
        self.market_service = MarketService(repository)
        self.contract_snapshot_service = ContractSnapshotService(
            repository,
            market_service=self.market_service,
        )
        self.macro_provider_registry = MacroProviderRegistry()
        self.onchain_provider_router = OnchainProviderRouter()
        self._technical_batch_cache: dict | None = None
        # While a lock-free fetch phase is active, provider health rows are
        # collected here instead of being written; the apply transaction then
        # flushes them together with the observations.
        self._pending_health_sink: list[MacroSourceHealth] | None = None
        # Set in the apply pass of a prepared technical batch: a batch-cache
        # miss means a prefetch gap and must never fall through to the network
        # while the writer lock is held.
        self._batch_cache_strict: bool = False

    def _freshness_days_for_frequency(self, definition) -> float:
        freq = (
            str(definition.calc_params_json.get("frequency", "daily")).lower().strip()
            if definition.calc_params_json
            else "daily"
        )
        return FRESHNESS_DAYS_BY_FREQUENCY.get(freq, 30.0)

    def _get_fallback_symbols(
        self,
        indicator_key: str,
        primary_symbol: str,
        source_provider: str | None = None,
    ) -> list[str]:
        symbols: list[str] = [primary_symbol]
        fb = FALLBACK_SYMBOLS.get(indicator_key, {})
        provider_symbol = fb.get(source_provider or "")
        if provider_symbol and provider_symbol not in symbols:
            symbols.append(provider_symbol)
        for sym in fb.values():
            if sym not in symbols:
                symbols.append(sym)
        return symbols

    def _provider_for_fallback(self, indicator_key: str, symbol: str) -> str:
        fb = FALLBACK_SYMBOLS.get(indicator_key, {})
        for src, sym in fb.items():
            if sym == symbol:
                return src
        return "fred"

    async def seed_defaults(self, default_instrument_id: str = "btc-usdt-perp") -> None:
        for row in load_indicator_catalog():
            await self.repository.upsert_indicator_definition(
                IndicatorDefinition(
                    indicator_key=row["indicator_key"],
                    display_name=row["display_name"],
                    category=row["category"],
                    family=row["family"],
                    source_provider=row["source_provider"],
                    source_kind=row["source_kind"],
                    calc_engine=row["calc_engine"],
                    calc_params_json=row.get("calc_params", {}),
                    supported_assets_json=row.get("supported_assets", []),
                    supported_timeframes_json=row.get("supported_timeframes", []),
                    output_fields_json=row.get("output_fields", []),
                    signal_states_json=row.get("signal_states", []),
                    default_thresholds_json=row.get("default_thresholds", {}),
                    use_cases_json=row.get("use_cases", []),
                    is_enabled=bool(row.get("is_enabled", True)),
                )
            )

        # 2026-07-25 (Fix B): each YAML entry that targets
        # `scope_type: instrument` without specifying instrument_id
        # used to default to one hard-coded default. Now we expand to
        # all enabled instruments in the DB so the strategy page's
        # multi-instrument scan has real indicator_features for every
        # (instrument, timeframe) pair, not just btc-usdt-perp.
        instruments = await self.repository.list_instruments()
        instrument_ids = [i.instrument_id for i in instruments if getattr(i, "instrument_id", None)]
        if not instrument_ids:
            instrument_ids = [default_instrument_id]

        for row in load_refresh_policies():
            scope_type = row.get("scope_type", "global")
            yaml_instrument_id = row.get("instrument_id")
            # When the YAML entry is instrument-scoped without an
            # explicit instrument_id, fan out across all enabled
            # instruments. Existing single-instrument entries
            # (where instrument_id is already set) are left alone.
            if scope_type == "instrument" and yaml_instrument_id is None:
                target_instrument_ids = instrument_ids
            elif scope_type == "instrument" and yaml_instrument_id:
                target_instrument_ids = [yaml_instrument_id]
            else:
                target_instrument_ids = [None]  # global policy
            for instrument_id in target_instrument_ids:
                await self.repository.upsert_monitoring_policy(
                    IndicatorMonitoringPolicy(
                        policy_id=self._stable_id(
                            "pol",
                            row["indicator_key"],
                            scope_type,
                            instrument_id or "",
                            row.get("asset_code") or "",
                            row.get("timeframe") or "",
                        ),
                        indicator_key=row["indicator_key"],
                        scope_type=scope_type,
                        instrument_id=instrument_id,
                        asset_code=row.get("asset_code"),
                        timeframe=row.get("timeframe"),
                        mode=row["mode"],
                        interval_seconds=row.get("interval_seconds"),
                        cron_expr=row.get("cron_expr"),
                        timezone=row.get("timezone"),
                        event_key=row.get("event_key"),
                        calendar_source=row.get("calendar_source"),
                        release_key=row.get("release_key"),
                        fallback_interval_seconds=row.get("fallback_interval_seconds"),
                        priority=int(row.get("priority", 5)),
                        is_enabled=True,
                        next_run_at=datetime.now(timezone.utc),
                    )
                )

        for row in load_alert_rules():
            await self.repository.upsert_alert_rule(
                IndicatorAlertRule(
                    rule_key=row["rule_key"],
                    indicator_key=row["indicator_key"],
                    enabled=bool(row.get("enabled", True)),
                    severity=row["severity"],
                    category=row["category"],
                    scope_type=row["scope_type"],
                    condition_type=row["condition_type"],
                    comparator=row.get("comparator"),
                    threshold_num=D(row["threshold_num"])
                    if row.get("threshold_num") is not None
                    else None,
                    lower_threshold_num=D(row["lower_threshold_num"])
                    if row.get("lower_threshold_num") is not None
                    else None,
                    upper_threshold_num=D(row["upper_threshold_num"])
                    if row.get("upper_threshold_num") is not None
                    else None,
                    state_value=row.get("state_value"),
                    percentile_ref_window_points=row.get("percentile_ref_window_points"),
                    consecutive_points=row.get("consecutive_points"),
                    dedupe_window_seconds=int(row.get("dedupe_window_seconds", 300)),
                    cooldown_seconds=int(row.get("cooldown_seconds", 300)),
                    action_channels_json=row.get("action_channels", ["db", "api", "ui"]),
                    message_template=row["message_template"],
                    extra_config_json=row.get("extra_config", {}),
                )
            )

        await self.ensure_macro_calendar()

    async def run_due_policies(self, as_of: datetime | None = None) -> list[SyncResult]:
        now = as_of or datetime.now(timezone.utc)
        results: list[SyncResult] = []
        policies = await self.repository.list_monitoring_policies(
            enabled_only=True, due_only=True, as_of=now
        )
        for policy in policies:
            try:
                results.append(await self.run_policy(policy, trigger_type="scheduler"))
            finally:
                await self.repository.update_monitoring_policy_schedule(
                    policy.policy_id,
                    last_run_at=now,
                    next_run_at=self._next_run(policy, now),
                )
        return results

    async def run_policy(
        self,
        policy: IndicatorMonitoringPolicy,
        trigger_type: str = "manual",
        *,
        prepared: MacroPreparedFetch | None = None,
    ) -> SyncResult:
        definition = await self.repository.get_indicator_definition(policy.indicator_key)
        if definition is None:
            raise ValueError(f"unknown indicator: {policy.indicator_key}")
        run = await self.repository.add_indicator_run(
            IndicatorRun(
                run_id=new_id("run"),
                indicator_key=policy.indicator_key,
                scope_type=policy.scope_type,
                scope_ref=policy.instrument_id or policy.asset_code or "global",
                status="running",
                trigger_type=trigger_type,
                trigger_ref=policy.event_key or policy.mode,
                started_at=datetime.now(timezone.utc),
                rows_written=0,
                stats_json={},
            )
        )
        try:
            observations = await self._sync_definition(
                definition, policy, run.run_id, prepared=prepared
            )
            await self._evaluate_alerts(observations)
            await self.repository.finish_indicator_run(
                run.run_id,
                status="succeeded",
                rows_written=len(observations),
                finished_at=datetime.now(timezone.utc),
                stats_json={"indicator_key": policy.indicator_key},
            )
            return SyncResult(
                run_id=run.run_id,
                indicator_key=policy.indicator_key,
                rows_written=len(observations),
                observations=observations,
            )
        except SQLAlchemyError:
            # The enclosing session must roll back and close; a failed flush
            # cannot safely be followed by another write on the same session.
            raise
        except Exception as exc:
            await self.repository.finish_indicator_run(
                run.run_id,
                status="failed",
                rows_written=0,
                error_code="sync_failed",
                error_message=str(exc),
                finished_at=datetime.now(timezone.utc),
                stats_json={},
            )
            raise

    async def sync_macro(self) -> list[SyncResult]:
        """Bound the entire batch as well as each individual provider request."""
        async with asyncio.timeout(settings.macro_sync_batch_timeout_seconds):
            return await self._sync_macro_policies()

    async def _sync_macro_policies(self) -> list[SyncResult]:
        """Sequentially sync all enabled macro policies.

        Serial on purpose (2026-08-18): the previous concurrent rewrite ran
        each policy in a fresh `IndicatorMonitoringService` with its own DB
        session. That broke two invariants:
        - callers / tests that monkeypatch this instance's provider methods
          (e.g. ``_fred_latest``) lost the patch — the fresh instances used
          the real network and hung on unreachable providers;
        - every policy that wrote contended on the SQLite single-writer lock,
          the same write-storm the opportunity scanner hit.

        A timeout or database error ends the transaction so its owner can
        roll back and close it. Ordinary provider failures can record health
        in the still-healthy transaction without contending with themselves.
        """
        policies = await self.repository.list_monitoring_policies(
            enabled_only=True, category="macro"
        )
        results: list[SyncResult] = []

        for policy in policies:
            try:
                # 单任务超时：某个 provider 请求挂起时，任务被强制取消而不是
                # 永久占死同步循环。
                r = await asyncio.wait_for(
                    self.run_policy(policy, trigger_type="manual"),
                    timeout=settings.macro_sync_task_timeout_seconds,
                )
                results.append(r)
                logger.info(
                    "macro sync policy complete: %s rows=%s",
                    policy.indicator_key,
                    r.rows_written,
                )
            except asyncio.TimeoutError:
                logger.warning("macro sync policy timed out: %s", policy.indicator_key)
                raise
            except SQLAlchemyError:
                raise
            except Exception as exc:
                logger.warning("macro sync policy failed: %s", policy.indicator_key, exc_info=True)
                await self._record_provider_failure(policy, exc)
        await self._refresh_macro_source_health()
        return results

    async def sync_onchain(self) -> list[SyncResult]:
        # Strategy layer path: ensure DefiLlama indicator definitions exist,
        # collect a public snapshot through ``OnchainProviderRouter`` and persist
        # observations even when no ``IndicatorMonitoringPolicy`` row is
        # registered for category=onchain.
        from app.services.onchain.policy_adapter import (
            collect_via_router,
            ensure_defillama_definitions,
            persist_drafts,
        )

        results: list[SyncResult] = []
        try:
            await ensure_defillama_definitions(self.repository)
            outcome = await collect_via_router(self.onchain_provider_router)
            written = await persist_drafts(self.repository, outcome.drafts)
            meta_obs = [
                IndicatorObservation(
                    observation_id=f"sync-meta-{__import__('uuid').uuid4().hex[:8]}",
                    dedupe_key=f"__onchain_defillama__|{outcome.meta['fetched_at']}",
                    indicator_key="defi_total_tvl",
                    category="onchain",
                    observation_ts=datetime.now(UTC),
                    value_num=None,
                    value_json={
                        "meta": True,
                        "status": outcome.meta["status"],
                        "missing_keys": outcome.meta["missing_keys"],
                        "warnings": outcome.meta["warnings"],
                        "written": written,
                    },
                    source_provider="defillama",
                    source_ref="defillama:__sync_meta__",
                    source_granularity="daily",
                    quality_score=Decimal("100"),
                )
            ]
            results.append(
                SyncResult(
                    run_id=f"defillama-{outcome.meta['fetched_at']}",
                    indicator_key="__onchain_defillama__",
                    rows_written=written,
                    observations=meta_obs,
                )
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:  # noqa: BLE001 - defensive guard, see AGENTS.md §六
            logger.warning("defillama policy adapter failed: %s", exc, exc_info=True)
            results.append(
                SyncResult(
                    run_id=f"defillama-error-{datetime.now(UTC).isoformat()}",
                    indicator_key="__onchain_defillama__",
                    rows_written=0,
                    observations=[
                        IndicatorObservation(
                            observation_id=f"sync-meta-{__import__('uuid').uuid4().hex[:8]}",
                            dedupe_key="__onchain_defillama__|error",
                            indicator_key="defi_total_tvl",
                            category="onchain",
                            observation_ts=datetime.now(UTC),
                            value_num=None,
                            value_json={"meta": True, "error": str(exc)},
                            source_provider="defillama",
                            source_ref="defillama:__sync_error__",
                            source_granularity="daily",
                            quality_score=Decimal("0"),
                        )
                    ],
                )
            )

        # Legacy path: still run any registered monitoring policies for parity.
        for policy in await self.repository.list_monitoring_policies(
            enabled_only=True, category="onchain"
        ):
            results.append(await self.run_policy(policy, trigger_type="manual"))
        return results

    async def sync_technical(
        self,
        instrument_id: str,
        timeframe: str | None = None,
        *,
        include_microstructure: bool = True,
    ) -> list[SyncResult]:
        results: list[SyncResult] = []
        policies = [
            policy
            for policy in await self.repository.list_monitoring_policies(
                enabled_only=True, instrument_id=instrument_id, category="technical"
            )
            if (not timeframe or policy.timeframe in {None, timeframe})
            and (include_microstructure or policy.indicator_key not in MICROSTRUCTURE_KEYS)
        ]
        self._technical_batch_cache = {
            "candles": {},
            "futures_ref": {},
            "contract": {},
            "trades": {},
            "contract_stats": {},
            "order_book": {},
            "history": {},
        }
        try:
            for policy in policies:
                results.append(await self.run_policy(policy, trigger_type="manual"))
        finally:
            self._technical_batch_cache = None
        return results

    # ------------------------------------------------------------------
    # Lock-free fetch / writer-gated apply pairs (告警/结构批模式).
    #
    # ``prepare_*`` runs on a read session: provider calls only, with provider
    # health rows buffered in ``_pending_health_sink``. ``apply_*`` runs inside
    # the SQLite writer gate (AGENTS.md §九.4) and performs no network I/O:
    # the strict batch cache raises :class:`PrefetchGapError` instead of ever
    # falling through to a provider.
    # ------------------------------------------------------------------

    async def prepare_technical_sync(
        self,
        instrument_id: str,
        timeframe: str | None = None,
        *,
        include_microstructure: bool = True,
    ) -> PreparedTechnicalSync:
        policies = [
            policy
            for policy in await self.repository.list_monitoring_policies(
                enabled_only=True, instrument_id=instrument_id, category="technical"
            )
            if (not timeframe or policy.timeframe in {None, timeframe})
            and (include_microstructure or policy.indicator_key not in MICROSTRUCTURE_KEYS)
        ]
        return await self._prepare_technical_batch(policies)

    async def _prepare_technical_batch(
        self, policies: list[IndicatorMonitoringPolicy]
    ) -> PreparedTechnicalSync:
        """Populate the batch cache outside the writer, in policy order.

        First-wins bucket semantics mirror the sequential inline path: a
        contract-key policy stores the snapshot-shaped dict, a microstructure
        policy stores the raw contract dict, and whichever policy touches the
        ``contract`` bucket first owns the key.
        """
        batch: dict[str, dict] = {
            "candles": {},
            "futures_ref": {},
            "contract": {},
            "trades": {},
            "contract_stats": {},
            "order_book": {},
            "history": {},
        }
        candle_refresh: dict[tuple[str, str], PreparedCandleRefresh] = {}
        skipped_candle_keys: list[tuple[str, str]] = []
        market_references: dict[str, tuple[str, str, str | None]] = {}
        contract_rows: list[dict] = []
        runnable: list[IndicatorMonitoringPolicy] = []
        for policy in policies:
            instrument_id = policy.instrument_id or "btc-usdt-perp"
            timeframe = policy.timeframe or "1h"
            indicator_key = policy.indicator_key
            try:
                if instrument_id not in market_references:
                    ref = await self._gate_futures_ref(instrument_id)
                    market_references[instrument_id] = (
                        ref.product_type,
                        ref.symbol,
                        ref.settle,
                    )
                    batch["futures_ref"][instrument_id] = ref
                if indicator_key in TECHNICAL_CONTRACT_KEYS:
                    await self._prefetch_contract_snapshot(batch, contract_rows, instrument_id)
                elif indicator_key in MICROSTRUCTURE_KEYS:
                    await self._prefetch_microstructure(batch, instrument_id, indicator_key)
                else:
                    candle_key = (instrument_id, timeframe)
                    if candle_key not in candle_refresh and candle_key not in skipped_candle_keys:
                        try:
                            prepared_candles = await prepare_candle_refresh(
                                self.repository, instrument_id, timeframe, 240
                            )
                        except CandleRefreshUnavailable:
                            skipped_candle_keys.append(candle_key)
                        else:
                            candle_refresh[candle_key] = prepared_candles
                            batch["candles"][f"{instrument_id}:{timeframe}:240"] = list(
                                prepared_candles.candles
                            )
                    if candle_key in skipped_candle_keys:
                        # Provider unavailable for this series; skip the
                        # dependent policy rather than abort the batch.
                        continue
            except Exception:
                logger.warning(
                    "technical prefetch failed for %s; policy skipped",
                    policy.indicator_key,
                    exc_info=True,
                )
                continue
            runnable.append(policy)
        return PreparedTechnicalSync(
            policies=runnable,
            batch=batch,
            candle_refresh=candle_refresh,
            market_references=market_references,
            skipped_candle_keys=tuple(skipped_candle_keys),
            contract_cache_rows=tuple(contract_rows),
        )

    async def _prefetch_contract_snapshot(
        self, batch: dict[str, dict], captured: list[dict], instrument_id: str
    ) -> None:
        ref = batch["futures_ref"][instrument_id]
        settle = ref.settle or settings.gateio_default_settle
        key = f"{settle}:{ref.symbol}"
        if key in batch["contract"]:
            return
        # The snapshot service couples its fetch with a computed-dataset-cache
        # publication; the proxy defers that write for the apply transaction.
        proxy = _DeferredDatasetCacheRepository(self.repository)
        snapshot = await ContractSnapshotService(
            proxy, market_service=self.market_service
        ).get_snapshot(instrument_id, force=True)
        captured.extend(proxy.pending)
        batch["contract"][key] = {
            "mark_price": snapshot.get("mark_price"),
            "index_price": snapshot.get("index_price"),
            "last_price": snapshot.get("last_price"),
            "funding_rate": snapshot.get("funding_rate"),
        }

    async def _prefetch_microstructure(
        self, batch: dict[str, dict], instrument_id: str, indicator_key: str
    ) -> None:
        ref = batch["futures_ref"][instrument_id]
        settle = ref.settle or settings.gateio_default_settle
        contract_key = f"{settle}:{ref.symbol}"
        if contract_key not in batch["contract"]:
            batch["contract"][
                contract_key
            ] = await self.market_service.gate_client.get_futures_contract(
                settle,
                ref.symbol,
            )
        if indicator_key == "cvd_delta":
            trades_key = f"{settle}:{ref.symbol}:100"
            if trades_key not in batch["trades"]:
                batch["trades"][
                    trades_key
                ] = await self.market_service.gate_client.list_futures_trades(
                    settle=settle,
                    contract=ref.symbol,
                    limit=100,
                )
        elif indicator_key == "open_interest_notional":
            stats_key = f"{settle}:{ref.symbol}:5m:2"
            if stats_key not in batch["contract_stats"]:
                batch["contract_stats"][
                    stats_key
                ] = await self.market_service.gate_client.get_futures_contract_stats(
                    settle=settle,
                    contract=ref.symbol,
                    interval="5m",
                    limit=2,
                )
        else:
            book_key = f"{settle}:{ref.symbol}:50"
            if book_key not in batch["order_book"]:
                batch["order_book"][
                    book_key
                ] = await self.market_service.gate_client.get_futures_order_book(
                    settle=settle,
                    contract=ref.symbol,
                    limit=50,
                    with_id=True,
                )

    async def apply_technical_sync(
        self,
        prepared: PreparedTechnicalSync,
        *,
        trigger_type: str = "manual",
        schedule_due_at: datetime | None = None,
    ) -> list[SyncResult]:
        """Publish a prepared technical batch under the writer gate; no network."""
        for instrument_id, identity in prepared.market_references.items():
            try:
                ref = await self._gate_futures_ref(instrument_id)
            except SQLAlchemyError:
                raise
            except Exception as error:
                raise CandleRefreshUnavailable("instrument_mapping_changed") from error
            if (ref.product_type, ref.symbol, ref.settle) != identity:
                raise CandleRefreshUnavailable("instrument_mapping_changed")
        # Candle publication re-checks identity and values before any write.
        for candle_key, refresh in prepared.candle_refresh.items():
            persisted = tuple(await apply_candle_refresh(self.repository, refresh))
            prepared.batch["candles"][f"{candle_key[0]}:{candle_key[1]}:240"] = list(persisted)
        # Replay the computed-dataset-cache publications captured at fetch time.
        for row in prepared.contract_cache_rows:
            await self.repository.upsert_computed_dataset_cache(**row)
        previous_cache = self._technical_batch_cache
        previous_strict = self._batch_cache_strict
        self._technical_batch_cache = prepared.batch
        self._batch_cache_strict = True
        try:
            results: list[SyncResult] = []
            for policy in prepared.policies:
                try:
                    results.append(await self.run_policy(policy, trigger_type=trigger_type))
                finally:
                    if schedule_due_at is not None:
                        await self.repository.update_monitoring_policy_schedule(
                            policy.policy_id,
                            last_run_at=schedule_due_at,
                            next_run_at=self._next_run(policy, schedule_due_at),
                        )
            return results
        finally:
            self._technical_batch_cache = previous_cache
            self._batch_cache_strict = previous_strict

    async def _prepare_macro_definition(
        self,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
    ) -> MacroPreparedFetch:
        """Mirror ``_sync_macro_definition``'s branch selection; fetch only."""
        from app.services.macro.cpi import CPI_YEARLY_SOURCES, prepare_yearly_cpi

        if definition.indicator_key in CPI_YEARLY_SOURCES:
            latest = await self.repository.latest_observation(definition.indicator_key)
            payload = await prepare_yearly_cpi(
                self.macro_provider_registry,
                definition.indicator_key,
                now=datetime.now(UTC),
                minimum_period=latest.observation_ts
                if latest and latest.value_num is not None
                else None,
            )
            return MacroPreparedFetch(kind="cpi", payload=payload)
        indicator_key = canonical_macro_key(definition.indicator_key)
        source_provider = canonical_provider_key(definition.source_provider)
        provider = self.macro_provider_registry.resolve(
            source_provider=source_provider,
            source_kind=definition.source_kind,
        )
        if (
            provider is not None
            and provider.supports(definition.source_provider, definition.source_kind)
            and not (hasattr(policy, "mode") and policy.mode == "calendar_release")
        ):
            symbol = str(definition.calc_params_json.get("external_symbol"))
            latest_obs = await self.repository.latest_observation(indicator_key)
            freshness_days = self._freshness_days_for_frequency(definition)
            if (
                latest_obs is not None
                and fresh_in_window(latest_obs, freshness_days)
                and latest_obs.signal_state not in {"source_error", "pending_release"}
            ):
                return MacroPreparedFetch(
                    kind="provider",
                    payload=MacroProviderOutcome(short_circuit=True, had_latest_obs=True),
                )
            outcome = await self._fetch_provider_outcome(
                definition,
                indicator_key,
                symbol,
                source_provider,
                provider,
                freshness_days,
                latest_obs=latest_obs,
            )
            return MacroPreparedFetch(kind="provider", payload=outcome)
        if indicator_key == "us_nfp":
            return MacroPreparedFetch(kind="nfp", payload=await self._fetch_nfp_outcome(definition))
        return MacroPreparedFetch(kind="local")

    async def _prepare_onchain_definition(
        self, definition: IndicatorDefinition
    ) -> MacroPreparedFetch | None:
        """Fetch the on-chain metric; local (degraded/demo) branches need none."""
        if definition.source_provider == "defillama":
            result = await self.onchain_provider_router.fetch_metric(definition.indicator_key)
            return MacroPreparedFetch(kind="defillama", payload=result)
        return None

    async def prepare_macro_sync(self) -> PreparedSyncBatch:
        """Fetch every enabled macro policy without a writer; health rows buffer."""
        policies = await self.repository.list_monitoring_policies(
            enabled_only=True, category="macro"
        )
        sink: list[MacroSourceHealth] = []
        previous_sink = self._pending_health_sink
        self._pending_health_sink = sink
        items: list[PreparedPolicySync] = []
        try:
            for policy in policies:
                try:
                    definition = await self.repository.get_indicator_definition(
                        policy.indicator_key
                    )
                    if definition is None:
                        raise ValueError(f"unknown indicator: {policy.indicator_key}")
                    prepared_fetch = await asyncio.wait_for(
                        self._prepare_macro_definition(definition, policy),
                        timeout=settings.macro_sync_task_timeout_seconds,
                    )
                except asyncio.TimeoutError:
                    logger.warning("macro sync policy timed out: %s", policy.indicator_key)
                    raise
                except SQLAlchemyError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "macro sync policy failed: %s", policy.indicator_key, exc_info=True
                    )
                    await self._record_provider_failure(policy, exc)
                    continue
                items.append(
                    PreparedPolicySync(
                        policy=policy, definition=definition, prepared=prepared_fetch
                    )
                )
            await self._refresh_macro_source_health()
        finally:
            self._pending_health_sink = previous_sink
        return PreparedSyncBatch(items=items, technical=None, healthcheck_rows=sink)

    async def apply_macro_sync(self, batch: PreparedSyncBatch) -> list[SyncResult]:
        """Commit a prepared macro batch under the writer gate; no network."""
        await self._flush_health_rows(batch.healthcheck_rows)
        results: list[SyncResult] = []
        for item in batch.items:
            try:
                result = await self.run_policy(
                    item.policy, trigger_type="manual", prepared=item.prepared
                )
            except SQLAlchemyError:
                raise
            except Exception as exc:
                logger.warning(
                    "macro sync policy failed: %s", item.policy.indicator_key, exc_info=True
                )
                await self._record_provider_failure(item.policy, exc)
                continue
            results.append(result)
            logger.info(
                "macro sync policy complete: %s rows=%s",
                item.policy.indicator_key,
                result.rows_written,
            )
        return results

    async def prepare_onchain_sync(self) -> PreparedSyncBatch:
        """Collect DefiLlama and the legacy on-chain policies without a writer."""
        from app.services.onchain.policy_adapter import collect_via_router

        sink: list[MacroSourceHealth] = []
        previous_sink = self._pending_health_sink
        self._pending_health_sink = sink
        items: list[PreparedPolicySync] = []
        outcome = None
        error: str | None = None
        try:
            for policy in await self.repository.list_monitoring_policies(
                enabled_only=True, category="onchain"
            ):
                definition = await self.repository.get_indicator_definition(policy.indicator_key)
                if definition is None:
                    raise ValueError(f"unknown indicator: {policy.indicator_key}")
                items.append(
                    PreparedPolicySync(
                        policy=policy,
                        definition=definition,
                        prepared=await self._prepare_onchain_definition(definition),
                    )
                )
            try:
                outcome = await collect_via_router(self.onchain_provider_router)
            except SQLAlchemyError:
                raise
            except Exception as exc:  # noqa: BLE001 - defensive guard, see AGENTS.md §六
                logger.warning("defillama policy adapter failed: %s", exc, exc_info=True)
                error = str(exc)
        finally:
            self._pending_health_sink = previous_sink
        return PreparedSyncBatch(
            items=items,
            technical=None,
            healthcheck_rows=sink,
            defillama_outcome=outcome,
            defillama_error=error,
        )

    async def apply_onchain_sync(self, batch: PreparedSyncBatch) -> list[SyncResult]:
        """Commit a prepared on-chain batch under the writer gate; no network."""
        from app.services.onchain.policy_adapter import (
            ensure_defillama_definitions,
            persist_drafts,
        )

        await self._flush_health_rows(batch.healthcheck_rows)
        results: list[SyncResult] = []
        error_text = batch.defillama_error
        outcome = batch.defillama_outcome
        if error_text is None and outcome is not None:
            try:
                await ensure_defillama_definitions(self.repository)
                written = await persist_drafts(self.repository, outcome.drafts)
                meta_obs = [
                    IndicatorObservation(
                        observation_id=f"sync-meta-{__import__('uuid').uuid4().hex[:8]}",
                        dedupe_key=f"__onchain_defillama__|{outcome.meta['fetched_at']}",
                        indicator_key="defi_total_tvl",
                        category="onchain",
                        observation_ts=datetime.now(UTC),
                        value_num=None,
                        value_json={
                            "meta": True,
                            "status": outcome.meta["status"],
                            "missing_keys": outcome.meta["missing_keys"],
                            "warnings": outcome.meta["warnings"],
                            "written": written,
                        },
                        source_provider="defillama",
                        source_ref="defillama:__sync_meta__",
                        source_granularity="daily",
                        quality_score=Decimal("100"),
                    )
                ]
                results.append(
                    SyncResult(
                        run_id=f"defillama-{outcome.meta['fetched_at']}",
                        indicator_key="__onchain_defillama__",
                        rows_written=written,
                        observations=meta_obs,
                    )
                )
            except SQLAlchemyError:
                raise
            except Exception as exc:  # noqa: BLE001 - defensive guard, see AGENTS.md §六
                logger.warning("defillama policy adapter failed: %s", exc, exc_info=True)
                error_text = str(exc)
        if error_text is not None:
            results.append(
                SyncResult(
                    run_id=f"defillama-error-{datetime.now(UTC).isoformat()}",
                    indicator_key="__onchain_defillama__",
                    rows_written=0,
                    observations=[
                        IndicatorObservation(
                            observation_id=f"sync-meta-{__import__('uuid').uuid4().hex[:8]}",
                            dedupe_key="__onchain_defillama__|error",
                            indicator_key="defi_total_tvl",
                            category="onchain",
                            observation_ts=datetime.now(UTC),
                            value_num=None,
                            value_json={"meta": True, "error": error_text},
                            source_provider="defillama",
                            source_ref="defillama:__sync_error__",
                            source_granularity="daily",
                            quality_score=Decimal("0"),
                        )
                    ],
                )
            )
        # Legacy path: still run any registered monitoring policies for parity.
        for item in batch.items:
            results.append(
                await self.run_policy(item.policy, trigger_type="manual", prepared=item.prepared)
            )
        return results

    async def prepare_due_policies(self, as_of: datetime | None = None) -> PreparedSyncBatch:
        """Lock-free fetch for every due policy, grouped per category."""
        now = as_of or datetime.now(timezone.utc)
        policies = await self.repository.list_monitoring_policies(
            enabled_only=True, due_only=True, as_of=now
        )
        sink: list[MacroSourceHealth] = []
        previous_sink = self._pending_health_sink
        self._pending_health_sink = sink
        items: list[PreparedPolicySync] = []
        technical_policies: list[IndicatorMonitoringPolicy] = []
        try:
            for policy in policies:
                definition = await self.repository.get_indicator_definition(policy.indicator_key)
                if definition is None:
                    raise ValueError(f"unknown indicator: {policy.indicator_key}")
                if definition.category == "technical":
                    technical_policies.append(policy)
                    continue
                if definition.category == "macro":
                    prepared_fetch = await self._prepare_macro_definition(definition, policy)
                else:
                    prepared_fetch = await self._prepare_onchain_definition(definition)
                items.append(
                    PreparedPolicySync(
                        policy=policy, definition=definition, prepared=prepared_fetch
                    )
                )
        finally:
            self._pending_health_sink = previous_sink
        technical = (
            await self._prepare_technical_batch(technical_policies) if technical_policies else None
        )
        return PreparedSyncBatch(
            items=items, technical=technical, healthcheck_rows=sink, due_at=now
        )

    async def apply_due_policies(self, batch: PreparedSyncBatch) -> list[SyncResult]:
        """Commit a prepared due-policy batch under the writer gate; no network."""
        now = batch.due_at or datetime.now(timezone.utc)
        await self._flush_health_rows(batch.healthcheck_rows)
        results: list[SyncResult] = []
        for item in batch.items:
            try:
                results.append(
                    await self.run_policy(
                        item.policy, trigger_type="scheduler", prepared=item.prepared
                    )
                )
            finally:
                await self.repository.update_monitoring_policy_schedule(
                    item.policy.policy_id,
                    last_run_at=now,
                    next_run_at=self._next_run(item.policy, now),
                )
        if batch.technical is not None:
            results.extend(
                await self.apply_technical_sync(
                    batch.technical, trigger_type="scheduler", schedule_due_at=now
                )
            )
        return results

    def _batch_bucket(self, bucket: str) -> dict:
        if self._technical_batch_cache is None:
            return {}
        return self._technical_batch_cache.setdefault(bucket, {})

    async def _cached_gate_futures_ref(self, instrument_id: str):
        bucket = self._batch_bucket("futures_ref")
        if instrument_id in bucket:
            return bucket[instrument_id]
        ref = await self._gate_futures_ref(instrument_id)
        bucket[instrument_id] = ref
        return ref

    async def _cached_contract(self, instrument_id: str):
        ref = await self._cached_gate_futures_ref(instrument_id)
        settle = ref.settle or settings.gateio_default_settle
        key = f"{settle}:{ref.symbol}"
        bucket = self._batch_bucket("contract")
        if key not in bucket:
            self._require_prefetched("contract", key)
            snapshot = await self.contract_snapshot_service.get_snapshot(instrument_id, force=True)
            bucket[key] = {
                "mark_price": snapshot.get("mark_price"),
                "index_price": snapshot.get("index_price"),
                "last_price": snapshot.get("last_price"),
                "funding_rate": snapshot.get("funding_rate"),
            }
        return ref, bucket[key]

    async def _cached_candles(self, instrument_id: str, timeframe: str, limit: int = 240):
        key = f"{instrument_id}:{timeframe}:{limit}"
        bucket = self._batch_bucket("candles")
        if key not in bucket:
            self._require_prefetched("candles", key)
            bucket[key] = await self.market_service.sync_candles_from_provider(
                instrument_id=instrument_id,
                timeframe=timeframe,
                limit=limit,
                persist=True,
            )
        return bucket[key]

    def _require_prefetched(self, bucket: str, key: str) -> None:
        """Guard provider fallback while a prepared batch is being applied.

        The strict apply pass runs under the SQLite writer gate; a cache miss
        there is a prefetch gap and must never fall through to the network.
        """
        if self._batch_cache_strict:
            raise PrefetchGapError(f"{bucket}:{key}")

    async def ensure_macro_calendar(self) -> None:
        """Seed verified publication dates only; past dates do not imply release.

        This local operation performs no network I/O under the writer lock.
        Missing release values and survey forecasts stay explicitly missing.
        """
        if getattr(self, "_official_calendar_seeded", False):
            return
        events = official_calendar_events()
        for event in events:
            await self.repository.upsert_macro_event(event)
        self._official_calendar_seeded = True
        logger.info("official_macro_schedule_seeded: events=%d release_values=0", len(events))

    async def _sync_definition(
        self,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
        run_id: str,
        *,
        prepared: MacroPreparedFetch | None = None,
    ) -> list[IndicatorObservation]:
        if definition.category == "technical":
            return await self._sync_technical_definition(definition, policy, run_id)
        if definition.category == "macro":
            return await self._sync_macro_definition(definition, policy, run_id, prepared=prepared)
        return await self._sync_onchain_definition(definition, policy, run_id, prepared=prepared)

    async def _sync_technical_definition(
        self,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
        run_id: str,
    ) -> list[IndicatorObservation]:
        instrument_id = policy.instrument_id or "btc-usdt-perp"
        timeframe = policy.timeframe or "1h"
        indicator_key = definition.indicator_key

        if indicator_key in {
            "mark_price",
            "index_price",
            "funding_rate",
            "basis_rate",
            "price_to_mark_deviation",
            "price_to_index_deviation",
            "funding_rate_zscore",
            "basis_rate_zscore",
        }:
            ref, contract = await self._cached_contract(instrument_id)
            mark = D(contract.get("mark_price") or contract.get("last_price"))
            index_price = D(contract.get("index_price") or contract.get("last_price") or mark)
            last_price = D(contract.get("last_price") or mark)
            funding_rate = D(contract.get("funding_rate") or "0")
            basis_rate = ((mark - index_price) / index_price) if index_price else DECIMAL_ZERO
            values = {
                "mark_price": mark,
                "index_price": index_price,
                "funding_rate": funding_rate,
                "basis_rate": basis_rate,
                "price_to_mark_deviation": ((last_price - mark) / mark) if mark else DECIMAL_ZERO,
                "price_to_index_deviation": ((last_price - index_price) / index_price)
                if index_price
                else DECIMAL_ZERO,
            }
            if indicator_key in {"funding_rate_zscore", "basis_rate_zscore"}:
                base_key = "funding_rate" if indicator_key.startswith("funding") else "basis_rate"
                history = await self.repository.list_indicator_observations(
                    base_key, instrument_id=instrument_id, limit=60
                )
                series = [D(item.value_num) for item in history if item.value_num is not None] + [
                    values[base_key]
                ]
                value_num = self._zscore(series)
            else:
                value_num = values[indicator_key]
            obs = await self._persist_observation(
                definition=definition,
                run_id=run_id,
                instrument_id=instrument_id,
                timeframe=policy.timeframe or "5s",
                observation_ts=datetime.now(timezone.utc),
                value_num=value_num,
                value_json={
                    "last_price": str(last_price),
                    "mark_price": str(mark),
                    "index_price": str(index_price),
                },
                signal_state=self._technical_state(indicator_key, value_num),
                source_provider="gateio",
                source_ref=f"futures.contract:{ref.symbol}",
                source_granularity=policy.timeframe or "5s",
            )
            return [obs]

        if indicator_key in {
            "cvd_delta",
            "open_interest_notional",
            "depth_liquidity",
            "slippage_bps",
        }:
            return await self._sync_microstructure_definition(
                definition=definition,
                policy=policy,
                run_id=run_id,
                instrument_id=instrument_id,
                timeframe=timeframe,
            )

        candles = await self._cached_candles(instrument_id, timeframe, 240)
        if not candles:
            return []
        closes = [D(item.close) for item in candles]
        highs = [D(item.high) for item in candles]
        lows = [D(item.low) for item in candles]
        volumes = [D(item.volume) for item in candles]
        ts = candles[-1].ts_open
        value_num: Decimal | None = None
        value_json: dict = {}
        if indicator_key == "ema_20":
            result = ema_series(closes, 20)
            value_num = result.value
            value_json = self._indicator_meta(result)
        elif indicator_key == "ema_50":
            result = ema_series(closes, 50)
            value_num = result.value
            value_json = self._indicator_meta(result)
        elif indicator_key == "ema_200":
            result = ema_series(closes, 200)
            value_num = result.value
            value_json = self._indicator_meta(result)
        elif indicator_key == "adx_14":
            result = adx_wilder_series(highs, lows, closes, 14)
            value_num = result["adx"].current_value
            value_json = {
                **self._indicator_meta(result["adx"]),
                "formula_version": DMI_FORMULA_VERSION,
                "observation_contract": "dmi-immutable-v1",
                "input_hash": hashlib.sha256(
                    json.dumps(
                        [
                            [str(getattr(row, key)) for key in ("ts_open", "high", "low", "close")]
                            for row in candles
                        ],
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                "availability": "ready" if value_num is not None else "unavailable",
                "plus_di": str(result["plus_di"].current_value)
                if result["plus_di"].current_value is not None
                else None,
                "minus_di": str(result["minus_di"].current_value)
                if result["minus_di"].current_value is not None
                else None,
                "dx": str(result["dx"].current_value)
                if result["dx"].current_value is not None
                else None,
            }
        elif indicator_key == "macd_12_26_9":
            result = macd_series(closes)
            value_num = result.histogram.value
            value_json = {
                **self._indicator_meta(result.histogram),
                "macd": str(result.macd.value),
                "signal": str(result.signal.value),
                "hist": str(result.histogram.value),
            }
        elif indicator_key == "rsi_14":
            result = rsi_wilder_series(closes, 14)
            value_num = result.current_value
            value_json = {
                **self._indicator_meta(result),
                "formula_version": RSI_FORMULA_VERSION,
                "observation_contract": "rsi-immutable-v1",
                "input_hash": hashlib.sha256(
                    json.dumps(
                        [[str(row.ts_open), str(row.close)] for row in candles],
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                "availability": "ready" if value_num is not None else "unavailable",
            }
        elif indicator_key == "atr_14":
            result = atr_wilder_series(highs, lows, closes, 14)
            value_num = result.value
            value_json = {**self._indicator_meta(result), "variant": "wilder"}
        elif indicator_key == "natr_14":
            result = atr_wilder_series(highs, lows, closes, 14)
            atr = result.value
            value_num = (atr / closes[-1] * Decimal("100")) if closes[-1] else DECIMAL_ZERO
            value_json = {**self._indicator_meta(result), "variant": "wilder", "atr": str(atr)}
        elif indicator_key == "bbands_20_2":
            result = bbands_series(closes)
            value_num = result.middle.current_value

            def as_text(item):
                return str(item.current_value) if item.current_value is not None else None

            value_json = {
                **self._indicator_meta(result.middle),
                "formula_version": BBANDS_FORMULA_VERSION,
                "observation_contract": "bbands-immutable-v1",
                "input_hash": hashlib.sha256(
                    json.dumps(
                        [[str(row.ts_open), str(row.close)] for row in candles],
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                "availability": "ready" if value_num is not None else "unavailable",
                "upper": as_text(result.upper),
                "middle": as_text(result.middle),
                "lower": as_text(result.lower),
                "bandwidth": as_text(result.bandwidth),
                "percent_b": as_text(result.percent_b),
            }
        elif indicator_key == "obv":
            result = obv_series(closes, volumes)
            value_num = result.value
            value_json = self._indicator_meta(result)
        elif indicator_key == "volume_surge_ratio":
            baseline = sma_series(volumes, 20).value
            value_num = (volumes[-1] / baseline) if baseline else DECIMAL_ZERO
        obs = await self._persist_observation(
            definition=definition,
            run_id=run_id,
            instrument_id=instrument_id,
            timeframe=timeframe,
            observation_ts=ts,
            value_num=value_num,
            value_json=value_json,
            signal_state=self._technical_state(indicator_key, value_num, value_json),
            source_provider="gateio",
            source_ref="candles",
            source_granularity=timeframe,
        )
        if indicator_key == "natr_14":
            history = await self.repository.list_indicator_observations(
                "natr_14", instrument_id=instrument_id, timeframe=timeframe, limit=90
            )
            series = [D(item.value_num) for item in history if item.value_num is not None] + (
                [value_num] if value_num is not None else []
            )
            obs.percentile_num = self._percentile_rank(series, value_num or DECIMAL_ZERO)
        return [obs]

    async def _sync_microstructure_definition(
        self,
        *,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
        run_id: str,
        instrument_id: str,
        timeframe: str,
    ) -> list[IndicatorObservation]:
        ref = await self._cached_gate_futures_ref(instrument_id)
        settle = ref.settle or settings.gateio_default_settle
        contract_bucket = self._batch_bucket("contract")
        contract_key = f"{settle}:{ref.symbol}"
        if contract_key not in contract_bucket:
            self._require_prefetched("contract", contract_key)
            contract_bucket[
                contract_key
            ] = await self.market_service.gate_client.get_futures_contract(
                settle,
                ref.symbol,
            )
        contract = contract_bucket[contract_key]
        mark = D(contract.get("mark_price") or contract.get("last_price"))
        multiplier = D(contract.get("quanto_multiplier") or "1")
        ts = datetime.now(timezone.utc)
        key = definition.indicator_key

        if key == "cvd_delta":
            trades_bucket = self._batch_bucket("trades")
            trades_key = f"{settle}:{ref.symbol}:100"
            if trades_key not in trades_bucket:
                self._require_prefetched("trades", trades_key)
                trades_bucket[
                    trades_key
                ] = await self.market_service.gate_client.list_futures_trades(
                    settle=settle,
                    contract=ref.symbol,
                    limit=100,
                )
            trades = trades_bucket[trades_key]
            previous = await self.repository.latest_observation(
                "cvd_delta",
                instrument_id=instrument_id,
                timeframe=timeframe,
            )
            previous_cvd = (
                D((previous.value_json or {}).get("cvd") or "0") if previous else DECIMAL_ZERO
            )
            summary = aggregate_cvd_delta(
                [TradeSample(price=item.price, size=item.size, side=item.side) for item in trades],
                previous_cvd=previous_cvd,
            )
            value_json = {
                "buy_volume": str(summary.buy_volume),
                "sell_volume": str(summary.sell_volume),
                "delta": str(summary.delta),
                "cvd": str(summary.cvd),
                "trade_count": summary.trade_count,
                "contract": ref.symbol,
            }
            value_num = summary.delta
            if summary.delta > 0:
                signal_state = "buy_delta"
            elif summary.delta < 0:
                signal_state = "sell_delta"
            else:
                signal_state = "neutral"
            source_ref = f"futures.trades:{ref.symbol}"
        elif key == "open_interest_notional":
            stats_bucket = self._batch_bucket("contract_stats")
            stats_key = f"{settle}:{ref.symbol}:5m:2"
            if stats_key not in stats_bucket:
                self._require_prefetched("contract_stats", stats_key)
                stats_bucket[
                    stats_key
                ] = await self.market_service.gate_client.get_futures_contract_stats(
                    settle=settle,
                    contract=ref.symbol,
                    interval="5m",
                    limit=2,
                )
            stats = stats_bucket[stats_key]
            latest_oi = stats[-1].open_interest if stats else DECIMAL_ZERO
            previous_oi = stats[-2].open_interest if len(stats) >= 2 else None
            summary = summarize_open_interest(
                latest_oi,
                mark,
                previous_open_interest=previous_oi,
                contract_multiplier=multiplier,
            )
            value_json = {
                "open_interest": str(summary.open_interest),
                "open_interest_notional": str(summary.open_interest_notional),
                "open_interest_change": str(summary.open_interest_change)
                if summary.open_interest_change is not None
                else None,
                "open_interest_change_pct": str(summary.open_interest_change_pct)
                if summary.open_interest_change_pct is not None
                else None,
                "mark_price": str(mark),
                "contract": ref.symbol,
            }
            value_num = summary.open_interest_notional
            signal_state = (
                "rising"
                if (summary.open_interest_change or DECIMAL_ZERO) > 0
                else "falling"
                if (summary.open_interest_change or DECIMAL_ZERO) < 0
                else "neutral"
            )
            source_ref = f"futures.contract_stats:{ref.symbol}"
        else:
            book_bucket = self._batch_bucket("order_book")
            book_key = f"{settle}:{ref.symbol}:50"
            if book_key not in book_bucket:
                self._require_prefetched("order_book", book_key)
                book_bucket[
                    book_key
                ] = await self.market_service.gate_client.get_futures_order_book(
                    settle=settle,
                    contract=ref.symbol,
                    limit=50,
                    with_id=True,
                )
            book = book_bucket[book_key]
            summary = summarize_depth_slippage(
                book.bids,
                book.asks,
                notional=Decimal("10000"),
            )
            value_json = {
                "spread_bps": str(summary.spread_bps),
                "depth_10bps": str(summary.depth_10bps),
                "depth_50bps": str(summary.depth_50bps),
                "depth_100bps": str(summary.depth_100bps),
                "buy_slippage_bps": str(summary.buy_slippage_bps)
                if summary.buy_slippage_bps is not None
                else None,
                "sell_slippage_bps": str(summary.sell_slippage_bps)
                if summary.sell_slippage_bps is not None
                else None,
                "contract": ref.symbol,
            }
            value_num = summary.depth_50bps if key == "depth_liquidity" else summary.spread_bps
            signal_state = "thin" if summary.depth_50bps <= Decimal("50000") else "normal"
            if key == "slippage_bps" and (
                (summary.buy_slippage_bps or DECIMAL_ZERO) >= Decimal("20")
                or (summary.sell_slippage_bps or DECIMAL_ZERO) >= Decimal("20")
            ):
                signal_state = "wide"
            source_ref = f"futures.order_book:{ref.symbol}"

        obs = await self._persist_observation(
            definition=definition,
            run_id=run_id,
            instrument_id=instrument_id,
            timeframe=timeframe,
            observation_ts=ts,
            value_num=value_num,
            value_json=value_json,
            signal_state=signal_state,
            source_provider="gateio",
            source_ref=source_ref,
            source_granularity=policy.timeframe or "1m",
        )
        return [obs]

    async def _gate_futures_ref(self, instrument_id: str):
        instrument = await self.repository.get_instrument(instrument_id)
        if instrument is None:
            raise ValueError(f"instrument not found: {instrument_id}")
        ref = MarketService.resolve_gate_reference(instrument)
        if ref.product_type != "futures":
            raise ValueError(f"instrument is not a Gate.io futures contract: {instrument_id}")
        return ref

    async def _fetch_provider_outcome(
        self,
        definition: IndicatorDefinition,
        indicator_key: str,
        symbol: str,
        source_provider: str,
        provider,
        freshness_days: float,
        *,
        latest_obs: Any | None = None,
    ) -> MacroProviderOutcome:
        """Walk the fallback chain and apply the transform; no writer work here.

        Shared by the legacy inline path and the lock-free prepare phase.
        Provider health rows pass through ``_record_macro_source_health``, which
        buffers them while a fetch phase is active so no write happens before
        the apply transaction.
        """
        symbol_fallback = self._get_fallback_symbols(
            indicator_key,
            symbol,
            source_provider,
        )
        result = None
        result_provider = None
        stale_result = None
        last_error = None
        for index, sym in enumerate(symbol_fallback):
            try:
                resolved_provider = (
                    provider
                    if sym == symbol
                    else self.macro_provider_registry.resolve(
                        source_provider=self._provider_for_fallback(indicator_key, sym),
                        source_kind="raw_series",
                    )
                )
                if resolved_provider is None:
                    continue
                fetch_started_at = time_module.perf_counter()
                try:
                    result = await resolved_provider.fetch_latest(sym)
                    result_provider = resolved_provider
                    if not fresh_in_window(result, freshness_days):
                        stale_result = result
                        await self._record_macro_source_health(
                            provider_key=resolved_provider.provider_key,
                            source_key=sym,
                            status="stale",
                            message="latest observation is outside freshness window",
                            latency_ms=int((time_module.perf_counter() - fetch_started_at) * 1000),
                            payload_json={"indicator_key": indicator_key},
                        )
                        if index < len(symbol_fallback) - 1:
                            result = None
                            continue
                    await self._record_macro_source_health(
                        provider_key=resolved_provider.provider_key,
                        source_key=sym,
                        status="live",
                        message=None,
                        latency_ms=int((time_module.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key},
                    )
                    break
                except NotImplementedError as exc:
                    # 2026-07-23: provider is registered but the
                    # data path is not implemented. Distinct from
                    # stale (which means data is old/may recover).
                    await self._record_macro_source_health(
                        provider_key=resolved_provider.provider_key,
                        source_key=sym,
                        status="not_implemented",
                        message=str(exc),
                        latency_ms=int((time_module.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key, "reason": "stub"},
                    )
                    last_error = exc
                    continue
                except SQLAlchemyError:
                    raise
                except Exception as exc:
                    await self._record_macro_source_health(
                        provider_key=resolved_provider.provider_key,
                        source_key=sym,
                        status="stale",
                        message=str(exc),
                        latency_ms=int((time_module.perf_counter() - fetch_started_at) * 1000),
                        payload_json={"indicator_key": indicator_key},
                    )
                    last_error = exc
                    continue
            except SQLAlchemyError:
                raise
            except Exception:
                continue

        if result is None and stale_result is not None:
            result = stale_result

        if result is None:
            return MacroProviderOutcome(
                short_circuit=False,
                result=None,
                had_latest_obs=latest_obs is not None,
                last_error=last_error,
                provider_key=getattr(provider, "provider_key", "unknown"),
            )
        value_num, value_json = await self._transform_macro_result(
            definition,
            result,
            result_provider,
        )
        return MacroProviderOutcome(
            short_circuit=False,
            result=result,
            value_num=value_num,
            value_json=value_json,
            had_latest_obs=latest_obs is not None,
            last_error=last_error,
            provider_key=getattr(result_provider, "provider_key", "unknown"),
        )

    async def _sync_macro_definition(
        self,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
        run_id: str,
        *,
        prepared: MacroPreparedFetch | None = None,
    ) -> list[IndicatorObservation]:
        # Check the actual definition, not its scoring alias: cpi_mom shares
        # an old scoring alias with us_cpi_yoy but remains a different metric.
        from app.services.macro.cpi import CPI_YEARLY_SOURCES

        if definition.indicator_key in CPI_YEARLY_SOURCES:
            if prepared is not None and prepared.kind == "cpi":
                # Lock-free fetch already produced the yearly reading chain.
                return await self.publish_cpi_yearly(definition, run_id, prepared.payload)
            return await self._sync_cpi_yearly_definition(definition, run_id)
        indicator_key = canonical_macro_key(definition.indicator_key)
        source_provider = canonical_provider_key(definition.source_provider)
        provider = self.macro_provider_registry.resolve(
            source_provider=source_provider,
            source_kind=definition.source_kind,
        )
        if (
            provider is not None
            and provider.supports(definition.source_provider, definition.source_kind)
            and not (hasattr(policy, "mode") and policy.mode == "calendar_release")
        ):
            symbol = str(definition.calc_params_json.get("external_symbol"))
            latest_obs = await self.repository.latest_observation(indicator_key)
            freshness_days = self._freshness_days_for_frequency(definition)
            if (
                latest_obs is not None
                and fresh_in_window(latest_obs, freshness_days)
                and latest_obs.signal_state not in {"source_error", "pending_release"}
            ):
                return [latest_obs]
            if prepared is not None and prepared.kind == "provider":
                # Lock-free fetch already walked the fallback chain.
                outcome = prepared.payload
            else:
                outcome = await self._fetch_provider_outcome(
                    definition,
                    indicator_key,
                    symbol,
                    source_provider,
                    provider,
                    freshness_days,
                    latest_obs=latest_obs,
                )
            result = outcome.result

            if result is not None:
                value_num, value_json = outcome.value_num, outcome.value_json
                country_code = "global" if indicator_key in {"dollar_index", "gold"} else "US"
                obs = await self._persist_observation(
                    definition=definition,
                    run_id=run_id,
                    country_code=country_code,
                    timeframe="1d",
                    observation_ts=result.observation_ts,
                    value_num=value_num,
                    value_json=value_json,
                    signal_state=self._macro_state(indicator_key, value_num),
                    source_provider=(
                        result.source_ref.split(":")[0]
                        if ":" in str(result.source_ref)
                        else getattr(result, "source_ref", "unknown")
                    ),
                    source_ref=result.source_ref,
                    source_granularity=getattr(result, "source_granularity", "1d"),
                )
                return [obs]

            if latest_obs is not None:
                return [latest_obs]
            obs = await self._persist_observation(
                definition=definition,
                run_id=run_id,
                country_code="US",
                timeframe="1d",
                observation_ts=datetime.now(timezone.utc),
                value_text="unavailable",
                value_json={
                    "error": str(outcome.last_error)[:200]
                    if outcome.last_error
                    else "all sources failed",
                    "source": "fallback_chain",
                },
                signal_state="source_error",
                source_provider=provider.provider_key,
                source_ref=symbol,
                source_granularity="1d",
            )
            return [obs]
        if indicator_key == "us_10y_2y_spread":
            ten = await self.repository.latest_observation("us_10y_yield")
            two = await self.repository.latest_observation("us_2y_yield")
            if ten is None or two is None or ten.value_num is None or two.value_num is None:
                return []
            value = D(ten.value_num) - D(two.value_num)
            obs = await self._persist_observation(
                definition=definition,
                run_id=run_id,
                country_code="US",
                timeframe="1d",
                observation_ts=max(ten.observation_ts, two.observation_ts),
                value_num=value,
                value_json={"ten": str(ten.value_num), "two": str(two.value_num)},
                signal_state=self._macro_state(indicator_key, value),
                source_provider="derived",
                source_ref="us_10y_yield/us_2y_yield",
                source_granularity="1d",
            )
            return [obs]
        await self.ensure_macro_calendar()
        if indicator_key == "fomc_event_window":
            events = await self.repository.list_macro_events(event_key="fomc", limit=24)
            events = [
                event
                for event in events
                if verified_schedule(event.payload_json)
                and event.payload_json["provenance"].get("time_precision") == "minute"
            ]
            now = datetime.now(timezone.utc)
            current_state = "inactive" if events else "source_unavailable"
            event_ts = now
            for event in events:
                scheduled_at = (
                    event.scheduled_at
                    if event.scheduled_at.tzinfo
                    else event.scheduled_at.replace(tzinfo=UTC)
                )
                delta = (scheduled_at - now).total_seconds()
                if 0 <= delta <= 24 * 3600:
                    current_state = "pre_event"
                    event_ts = scheduled_at
                    break
                if -6 * 3600 <= delta < 0:
                    current_state = "post_event"
                    event_ts = scheduled_at
                    break
            obs = await self._persist_observation(
                definition=definition,
                run_id=run_id,
                country_code="US",
                timeframe="event",
                observation_ts=event_ts,
                value_text=current_state,
                value_json={
                    "state": current_state,
                    "status": "available" if events else "source_unavailable",
                    "score_excluded": not bool(events),
                    "provenance": events[0].payload_json["provenance"] if events else {},
                },
                signal_state=current_state,
                source_provider="federal_reserve",
                source_ref="fomc_calendar",
                source_granularity="event",
            )
            return [obs]

        if indicator_key == "us_nfp":
            if prepared is not None and prepared.kind == "nfp":
                # The lock-free fetch already resolved the mom-change series;
                # a None payload means every source failed, so fall through to
                # the calendar-release path exactly like a failed inline fetch.
                refreshed = (
                    await self._publish_nfp_outcome(definition, run_id, prepared.payload)
                    if prepared.payload is not None
                    else []
                )
            else:
                refreshed = await self._sync_nfp_release_definition(definition, run_id)
            if refreshed:
                return refreshed

        release_key = policy.release_key or indicator_key
        latest = await self.repository.latest_macro_event(release_key, released_only=True)
        if latest is None:
            obs = await self._persist_observation(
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
            return [obs]
        if provider is not None:
            await self._record_macro_source_health(
                provider_key=provider.provider_key,
                source_key=release_key,
                status="live",
                message=None,
                payload_json={"event_id": latest.event_id},
            )
        obs = await self._persist_observation(
            definition=definition,
            run_id=run_id,
            country_code="US",
            timeframe="event",
            observation_ts=latest.scheduled_at,
            value_num=latest.actual_value_num,
            delta_num=latest.surprise_num,
            value_json={
                "actual": str(latest.actual_value_num)
                if latest.actual_value_num is not None
                else None,
                "consensus": str(latest.consensus_value_num)
                if latest.consensus_value_num is not None
                else None,
                "previous": str(latest.previous_value_num)
                if latest.previous_value_num is not None
                else None,
                "surprise": str(latest.surprise_num) if latest.surprise_num is not None else None,
                "provenance": latest.payload_json.get("provenance", {}),
            },
            signal_state=self._macro_state(indicator_key, latest.actual_value_num),
            source_provider=latest.provider_key,
            source_ref=latest.source_ref,
            source_granularity="event",
        )
        return [obs]

    async def _sync_cpi_yearly_definition(
        self, definition: IndicatorDefinition, run_id: str
    ) -> list[IndicatorObservation]:
        from app.services.macro.cpi import prepare_yearly_cpi

        latest = await self.repository.latest_observation(definition.indicator_key)
        prepared = await prepare_yearly_cpi(
            self.macro_provider_registry,
            definition.indicator_key,
            now=datetime.now(UTC),
            minimum_period=latest.observation_ts
            if latest and latest.value_num is not None
            else None,
        )
        return await self.publish_cpi_yearly(definition, run_id, prepared)

    async def publish_cpi_yearly(self, definition, run_id, prepared):
        """Commit prepared inputs without network work inside the writer gate."""
        from app.services.macro.cpi import CONTRACT

        for attempt in prepared.attempts:
            await self._record_macro_source_health(
                **attempt,
                payload_json={"indicator_key": definition.indicator_key, "transform": "yoy_pct"},
            )
        latest = await self.repository.latest_observation(definition.indicator_key)
        reading = prepared.reading
        if reading is None:
            logger.warning("CPI yearly source history unavailable: %s", definition.indicator_key)
            return [latest] if latest is not None and latest.value_num is not None else []
        if latest is not None and latest.value_num is not None:
            stamp = latest.observation_ts
            stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp
            if stamp > reading.observation_ts:
                return [latest]
        source_ref = (
            f"https://fred.stlouisfed.org/series/{prepared.symbol}"
            if prepared.provider == "fred"
            else f"https://data.bls.gov/timeseries/{prepared.symbol}"
        )
        observation = IndicatorObservation(
            observation_id=new_id("obs"),
            dedupe_key=f"{definition.indicator_key}|{CONTRACT}|{reading.metadata['input_hash']}",
            indicator_key=definition.indicator_key,
            category="macro",
            country_code="US",
            timeframe="1mo",
            observation_ts=reading.observation_ts,
            effective_start_ts=reading.observation_ts,
            value_num=reading.value,
            value_json=reading.metadata,
            signal_state=self._macro_state(definition.indicator_key, reading.value),
            source_provider=prepared.provider,
            source_ref=source_ref,
            source_granularity="1mo",
            quality_score=Decimal(settings.monitoring_default_quality_score),
            run_id=run_id,
            inserted_at=datetime.now(UTC),
        )
        return [await self.repository.append_cpi_observation(observation)]

    async def _fetch_nfp_outcome(self, definition: IndicatorDefinition) -> NfpFetchOutcome | None:
        """Fetch the NFP mom-change series without any writer work.

        Health rows are buffered while a fetch phase is active; the caller
        persists the observation (and nothing else) inside its transaction.
        """
        symbol = str((definition.calc_params_json or {}).get("external_symbol") or "")
        source_provider = canonical_provider_key(definition.source_provider)
        symbols = self._get_fallback_symbols("us_nfp", symbol, source_provider)
        last_error: Exception | None = None
        for sym in symbols:
            provider_key = (
                source_provider if sym == symbol else self._provider_for_fallback("us_nfp", sym)
            )
            provider = self.macro_provider_registry.resolve(
                source_provider=provider_key,
                source_kind="raw_series",
            )
            fetch_history = getattr(provider, "fetch_history", None)
            if provider is None or not callable(fetch_history):
                continue
            started_at = time_module.perf_counter()
            try:
                history = await fetch_history(sym, lookback_points=4)
                points = [
                    (point.observation_ts, point.value)
                    for point in history
                    if getattr(point, "observation_ts", None) is not None
                ]
                computed = macro_transforms.compute_mom_change(points)
                if computed is None:
                    raise ValueError(f"insufficient NFP history for {sym}")
                value, observation_ts = computed
                latency_ms = int((time_module.perf_counter() - started_at) * 1000)
                provider_name = getattr(provider, "provider_key", provider_key)
                await self._record_macro_source_health(
                    provider_key=provider_name,
                    source_key=sym,
                    status="live",
                    message=None,
                    latency_ms=latency_ms,
                    payload_json={
                        "indicator_key": "us_nfp",
                        "release_key": "us_nfp",
                        "transform": "mom_change",
                    },
                )
                return NfpFetchOutcome(
                    value=value,
                    observation_ts=observation_ts,
                    provider_name=provider_name,
                    symbol=sym,
                )
            except SQLAlchemyError:
                raise
            except Exception as exc:
                last_error = exc
                await self._record_macro_source_health(
                    provider_key=getattr(provider, "provider_key", provider_key),
                    source_key=sym,
                    status="stale",
                    message=str(exc),
                    latency_ms=int((time_module.perf_counter() - started_at) * 1000),
                    payload_json={"indicator_key": "us_nfp", "release_key": "us_nfp"},
                )
                continue
        logger.warning("NFP release sync failed: %s", last_error)
        return None

    async def _publish_nfp_outcome(
        self,
        definition: IndicatorDefinition,
        run_id: str,
        outcome: NfpFetchOutcome,
    ) -> list[IndicatorObservation]:
        # A revised monthly series delta is a genuine observation,
        # not the original release print or its announcement time.
        # Keep it in observations; calendar values require independent
        # publication evidence and must not inherit a guessed date.
        obs = await self._persist_observation(
            definition=definition,
            run_id=run_id,
            country_code="US",
            timeframe="event",
            observation_ts=outcome.observation_ts,
            value_num=outcome.value,
            value_json={
                "actual": str(outcome.value),
                "release_key": "us_nfp",
                "transform": "mom_change",
                "source_symbol": outcome.symbol,
                "policy_link": "NFP affects Fed rate-cut/hike expectations",
            },
            signal_state=self._macro_state("us_nfp", outcome.value),
            source_provider=outcome.provider_name,
            source_ref=f"{outcome.provider_name}:{outcome.symbol}",
            source_granularity="1mo",
        )
        return [obs]

    async def _sync_nfp_release_definition(
        self,
        definition: IndicatorDefinition,
        run_id: str,
    ) -> list[IndicatorObservation]:
        outcome = await self._fetch_nfp_outcome(definition)
        if outcome is None:
            return []
        return await self._publish_nfp_outcome(definition, run_id, outcome)

    async def _transform_macro_result(self, definition, result, provider):
        transform = str((definition.calc_params_json or {}).get("transform") or "")
        metadata = dict(result.metadata or {})
        if (
            transform not in {"mom_pct", "yoy_pct", "mom_change", "weekly_diff_rolling_4w"}
            or provider is None
        ):
            return result.value, metadata
        fetch_history = getattr(provider, "fetch_history", None)
        if not callable(fetch_history):
            return result.value, metadata
        symbol = str((definition.calc_params_json or {}).get("external_symbol") or "")
        if not symbol:
            return result.value, metadata
        try:
            history = await fetch_history(symbol, lookback_points=14)
        except Exception:
            return result.value, metadata
        points = [
            (point.observation_ts, point.value)
            for point in history
            if point.observation_ts is not None
        ]
        if transform == "mom_pct":
            computed = macro_transforms.compute_mom_pct(points)
        elif transform == "mom_change":
            computed = macro_transforms.compute_mom_change(points)
        elif transform == "weekly_diff_rolling_4w":
            computed = macro_transforms.compute_weekly_diff_rolling_4w(points, window=4)
        else:
            computed = macro_transforms.compute_yoy_pct(points)
        if computed is None:
            return result.value, metadata
        value, transformed_at = computed
        metadata.update(
            {
                "raw_value": str(result.value),
                "transform_applied": transform,
                "transform_source": f"{symbol}_{transform}",
                "transformed_at": transformed_at.isoformat(),
            }
        )
        return value, metadata

    async def _record_macro_source_health(
        self,
        *,
        provider_key: str,
        source_key: str,
        status: str,
        message: str | None,
        latency_ms: int | None = None,
        payload_json: dict | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        row = MacroSourceHealth(
            provider_key=provider_key,
            source_key=source_key,
            status=status,
            message=message,
            last_success_at=now if status in {"live", "healthy"} else None,
            last_failure_at=now if status in {"stale", "error", "pending"} and message else None,
            latency_ms=latency_ms,
            payload_json=payload_json or {},
        )
        if self._pending_health_sink is not None:
            # Lock-free fetch phase: buffer instead of writing; the apply
            # transaction flushes these rows together with the observations.
            self._pending_health_sink.append(row)
            return
        await self.repository.upsert_macro_source_health(row)

    async def _record_provider_failure(self, policy, exc) -> None:
        try:
            await self._record_macro_source_health(
                provider_key="macro_sync",
                source_key=policy.indicator_key,
                status="error",
                message=str(exc),
                payload_json={
                    "indicator_key": policy.indicator_key,
                    "policy_id": policy.policy_id,
                },
            )
        except SQLAlchemyError:
            raise
        except Exception:
            logger.warning(
                "macro sync health record failed: %s", policy.indicator_key, exc_info=True
            )

    async def _flush_health_rows(self, rows: list[MacroSourceHealth]) -> None:
        for row in rows:
            await self.repository.upsert_macro_source_health(row)

    async def _refresh_macro_source_health(self) -> None:
        for provider in self.macro_provider_registry.providers():
            status, message = await provider.healthcheck()
            await self._record_macro_source_health(
                provider_key=provider.provider_key,
                source_key="provider",
                status=status,
                message=message,
            )

    async def _sync_onchain_definition(
        self,
        definition: IndicatorDefinition,
        policy: IndicatorMonitoringPolicy,
        run_id: str,
        *,
        prepared: MacroPreparedFetch | None = None,
    ) -> list[IndicatorObservation]:
        now = datetime.now(timezone.utc)
        asset_code = policy.asset_code or (definition.supported_assets_json or ["BTC"])[0]
        if definition.source_provider == "defillama":
            if prepared is not None and prepared.kind == "defillama":
                # Lock-free fetch already collected the metric.
                result = prepared.payload
            else:
                result = await self.onchain_provider_router.fetch_metric(definition.indicator_key)
            raw_value = result.get("value")
            value = Decimal(str(raw_value)) if raw_value is not None else None
            if value is None:
                return [
                    await self._persist_observation(
                        definition=definition,
                        run_id=run_id,
                        observation_ts=now,
                        value_num=None,
                        value_json={
                            "source": "defillama",
                            "status": result.get("status", "degraded"),
                            "missing_fields": result.get("missing_fields") or [],
                            "score_excluded": True,
                        },
                        signal_state="degraded",
                        source_provider="defillama",
                        source_ref=f"defillama:{definition.indicator_key}",
                        source_granularity=policy.timeframe or "1d",
                        asset_code=asset_code,
                        quality_score=Decimal("0"),
                    )
                ]
            return [
                await self._persist_observation(
                    definition=definition,
                    run_id=run_id,
                    observation_ts=now,
                    value_num=value,
                    value_json={
                        "value": str(value),
                        "source": "defillama",
                        "status": result.get("status", "live"),
                        "all_metrics": result.get("indicators") or {},
                    },
                    signal_state="neutral",
                    source_provider="defillama",
                    source_ref=f"defillama:{definition.indicator_key}",
                    source_granularity=policy.timeframe or "1d",
                    asset_code=asset_code,
                    quality_score=Decimal(settings.monitoring_default_quality_score),
                )
            ]
        if not settings.enable_demo_onchain:
            observation = await self._persist_observation(
                definition=definition,
                run_id=run_id,
                observation_ts=now,
                value_num=None,
                value_json={
                    "source": definition.source_provider,
                    "status": "degraded",
                    "missing_reason": "onchain_provider_not_configured",
                    "score_excluded": True,
                },
                signal_state="degraded",
                source_provider=definition.source_provider,
                source_ref=f"unavailable:{definition.indicator_key}:{asset_code}",
                source_granularity=policy.timeframe or "1d",
                asset_code=asset_code,
                quality_score=Decimal("0"),
            )
            return [observation]
        value = self._demo_onchain_value(definition.indicator_key, asset_code, now)
        observation = await self._persist_observation(
            definition=definition,
            run_id=run_id,
            observation_ts=now,
            value_num=value,
            value_json={
                "value": str(value),
                "source": "demo_onchain",
                "demo_only": True,
                "score_excluded": True,
            },
            signal_state=self._onchain_state(definition.indicator_key, value),
            source_provider=definition.source_provider,
            source_ref=f"demo:{definition.indicator_key}:{asset_code}",
            source_granularity=policy.timeframe or "1d",
            asset_code=asset_code,
            quality_score=Decimal("0"),
        )
        return [observation]

    async def _persist_observation(
        self,
        *,
        definition: IndicatorDefinition,
        run_id: str,
        observation_ts: datetime,
        value_num: Decimal | None = None,
        value_text: str | None = None,
        value_json: dict | None = None,
        baseline_num: Decimal | None = None,
        delta_num: Decimal | None = None,
        zscore_num: Decimal | None = None,
        percentile_num: Decimal | None = None,
        signal_state: str | None = None,
        signal_score: Decimal | None = None,
        source_provider: str,
        source_ref: str,
        source_granularity: str,
        instrument_id: str | None = None,
        asset_code: str | None = None,
        country_code: str | None = None,
        timeframe: str | None = None,
        is_preliminary: bool = False,
        quality_score: Decimal | None = None,
    ) -> IndicatorObservation:
        observation = IndicatorObservation(
            observation_id=new_id("obs"),
            dedupe_key="|".join(
                [
                    definition.indicator_key,
                    instrument_id or "",
                    asset_code or "",
                    country_code or "",
                    timeframe or "",
                    observation_ts.isoformat(),
                ]
            ),
            indicator_key=definition.indicator_key,
            category=definition.category,
            instrument_id=instrument_id,
            asset_code=asset_code,
            country_code=country_code,
            timeframe=timeframe,
            observation_ts=observation_ts,
            effective_start_ts=observation_ts,
            effective_end_ts=None,
            value_num=value_num,
            value_text=value_text,
            value_json=value_json or {},
            baseline_num=baseline_num,
            delta_num=delta_num,
            zscore_num=zscore_num,
            percentile_num=percentile_num,
            signal_state=signal_state,
            signal_score=signal_score,
            source_provider=source_provider,
            source_ref=source_ref,
            source_granularity=source_granularity,
            is_preliminary=is_preliminary,
            quality_score=quality_score
            if quality_score is not None
            else Decimal(settings.monitoring_default_quality_score),
            run_id=run_id,
        )
        if (value_json or {}).get("observation_contract") in {
            "dmi-immutable-v1",
            "bbands-immutable-v1",
            "rsi-immutable-v1",
        }:
            # New formula/input revisions append alongside the old observation.
            # Re-running an identical calculation returns its original record.
            observation.dedupe_key += f"|{value_json['formula_version']}|{value_json['input_hash']}"
            # SQLite CURRENT_TIMESTAMP has only second precision; preserve
            # the recording order of same-second formula/input revisions.
            observation.inserted_at = datetime.now(UTC)
        return await self.repository.add_or_update_observation(observation)

    async def _evaluate_alerts(self, observations: list[IndicatorObservation]) -> None:
        for observation in observations:
            payload = observation.value_json or {}
            if payload.get("is_immature") or payload.get("lookback_ready") is False:
                continue
            if payload.get("demo_only") or payload.get("score_excluded"):
                continue
            rules = await self.repository.list_alert_rules(
                enabled_only=True, indicator_key=observation.indicator_key
            )
            for rule in rules:
                if not self._rule_matches(rule, observation):
                    continue
                window_seconds = int(rule.dedupe_window_seconds or 300)
                epoch = int(observation.observation_ts.timestamp())
                window_bucket = (epoch // window_seconds) * window_seconds
                scope = observation.instrument_id or observation.asset_code or "global"
                dedupe_key = "|".join(
                    [
                        rule.rule_key,
                        scope,
                        observation.timeframe or "",
                        str(window_bucket),
                    ]
                )
                cooldown = int(rule.cooldown_seconds or 300)
                recent = await self.repository.latest_alert_event(
                    rule_key=rule.rule_key,
                    scope=scope,
                    timeframe=observation.timeframe or "",
                )
                if recent is not None:
                    triggered_at = (
                        recent.triggered_at
                        if recent.triggered_at.tzinfo
                        else recent.triggered_at.replace(tzinfo=UTC)
                    )
                    age = (datetime.now(timezone.utc) - triggered_at).total_seconds()
                    if age < cooldown:
                        continue
                await self.repository.add_alert_event(
                    IndicatorAlertEvent(
                        alert_event_id=new_id("alr"),
                        rule_key=rule.rule_key,
                        indicator_key=rule.indicator_key,
                        observation_id=observation.observation_id,
                        severity=rule.severity,
                        status="open",
                        instrument_id=observation.instrument_id,
                        asset_code=observation.asset_code,
                        timeframe=observation.timeframe,
                        triggered_at=datetime.now(timezone.utc),
                        resolved_at=None,
                        dedupe_key=dedupe_key,
                        title=rule.rule_key,
                        message=rule.message_template.format(
                            instrument_id=observation.instrument_id or "",
                            asset_code=observation.asset_code or "",
                        ),
                        event_payload_json={
                            "indicator_key": observation.indicator_key,
                            "value_num": str(observation.value_num)
                            if observation.value_num is not None
                            else None,
                            "signal_state": observation.signal_state,
                        },
                    )
                )

    def _rule_matches(self, rule: IndicatorAlertRule, observation: IndicatorObservation) -> bool:
        field = str(rule.extra_config_json.get("value_field") or "value_num")
        value = getattr(observation, field, None)
        if rule.condition_type == "state_equals":
            return observation.signal_state == rule.state_value
        if (
            rule.condition_type == "abs_threshold"
            and value is not None
            and rule.threshold_num is not None
        ):
            return abs(D(value)) >= D(rule.threshold_num)
        if (
            rule.condition_type == "threshold"
            and value is not None
            and rule.threshold_num is not None
        ):
            return self._compare(D(value), str(rule.comparator or "gte"), D(rule.threshold_num))
        if (
            rule.condition_type == "percentile_band"
            and observation.percentile_num is not None
            and rule.upper_threshold_num is not None
        ):
            return D(observation.percentile_num) >= D(rule.upper_threshold_num)
        if (
            rule.condition_type == "consecutive_threshold"
            and observation.value_num is not None
            and rule.threshold_num is not None
        ):
            return self._compare(
                D(observation.value_num), str(rule.comparator or "lt"), D(rule.threshold_num)
            )
        return False

    async def _fred_latest(self, symbol: str) -> tuple[datetime, Decimal]:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(settings.fred_public_csv_url, params={"id": symbol})
            response.raise_for_status()
        rows = list(csv.DictReader(StringIO(response.text)))
        if not rows:
            raise ValueError(f"no fred rows for {symbol}")
        date_field = next(
            (
                key
                for key in rows[0].keys()
                if str(key).strip().lower() in {"date", "observation_date"}
            ),
            None,
        )
        if date_field is None:
            raise ValueError(f"no date column for {symbol}")
        value_field = (
            symbol
            if symbol in rows[0]
            else next(
                (
                    key
                    for key in rows[0].keys()
                    if str(key).strip().lower() == str(symbol).strip().lower()
                ),
                None,
            )
        )
        if value_field is None:
            raise ValueError(f"no value column for {symbol}")
        for row in reversed(rows):
            value = row.get(value_field)
            if not value or value == ".":
                continue
            date_value = row.get(date_field)
            if not date_value:
                continue
            return datetime.fromisoformat(f"{date_value}T00:00:00+00:00"), D(value)
        raise ValueError(f"no fred observation for {symbol}")

    @staticmethod
    def _demo_onchain_value(indicator_key: str, asset_code: str, now: datetime) -> Decimal:
        seed = int(
            hashlib.md5(
                f"{indicator_key}:{asset_code}:{now.date().isoformat()}".encode("utf-8")
            ).hexdigest()[:8],
            16,
        )
        base = Decimal(seed % 1000) / Decimal("100")
        ranges = {
            "btc_mvrv": Decimal("0.8") + (base / Decimal("4")),
            "eth_mvrv": Decimal("0.9") + (base / Decimal("5")),
            "btc_sth_mvrv": Decimal("0.7") + (base / Decimal("6")),
            "btc_lth_mvrv": Decimal("1.1") + (base / Decimal("7")),
            "btc_exchange_net_position_change": Decimal("-5000") + Decimal(seed % 10000),
            "eth_exchange_net_position_change": Decimal("-3000") + Decimal(seed % 6000),
            "btc_active_addresses": Decimal("900000") + Decimal(seed % 150000),
            "eth_active_addresses": Decimal("500000") + Decimal(seed % 100000),
        }
        return ranges.get(indicator_key, base)

    @staticmethod
    def _technical_state(
        indicator_key: str, value: Decimal | None, payload: dict | None = None
    ) -> str:
        payload = payload or {}
        if payload.get("is_immature") or payload.get("lookback_ready") is False:
            return "immature"
        if value is None:
            return "unavailable" if indicator_key in {"adx_14", "rsi_14"} else "neutral"
        if indicator_key.startswith("ema_"):
            return "bullish"
        if indicator_key == "rsi_14":
            if value <= Decimal("30"):
                return "oversold"
            if value >= Decimal("70"):
                return "overbought"
            return "neutral"
        if indicator_key == "adx_14":
            if value >= Decimal("25"):
                return "strong_trend"
            if value < Decimal("20"):
                return "weak_trend"
            return "developing_trend"
        if indicator_key == "natr_14":
            if value >= Decimal("3"):
                return "expanded"
            if value <= Decimal("1"):
                return "compressed"
            return "normal"
        if indicator_key == "volume_surge_ratio":
            if value >= Decimal("2"):
                return "extreme"
            if value >= Decimal("1.3"):
                return "elevated"
            return "normal"
        if indicator_key == "macd_12_26_9":
            hist = D((payload or {}).get("hist", value))
            return "positive_hist" if hist >= DECIMAL_ZERO else "negative_hist"
        return "normal"

    @staticmethod
    def _macro_state(indicator_key: str, value: Decimal | None) -> str:
        if value is None:
            return "neutral"
        if indicator_key == "us_10y_2y_spread" and value is not None:
            if value <= Decimal("-0.5"):
                return "deep_inversion"
            if value < DECIMAL_ZERO:
                return "inversion"
            return "steepening"
        if indicator_key in {"us_dff", "us_2y_yield", "us_10y_yield", "ust_10y_yield"}:
            if value >= Decimal("4.5"):
                return "rising"
            if value <= Decimal("3.5"):
                return "falling"
            return "neutral"
        if indicator_key in {"us_cpi_yoy", "us_core_cpi_yoy"} and value is not None:
            return "heating" if value >= Decimal("3") else "cooling"
        if indicator_key in {"ism_mfg_pmi", "ism_srv_pmi"} and value is not None:
            return "expansion" if value >= Decimal("50") else "contraction"
        if indicator_key == "hy_oas":
            if value >= Decimal("5"):
                return "wide"
            if value <= Decimal("3.5"):
                return "tight"
            return "neutral"
        if indicator_key in {"financial_conditions", "tga"}:
            if value >= Decimal("1"):
                return "tight"
            if value <= DECIMAL_ZERO:
                return "loose"
            return "neutral"
        if indicator_key == "on_rrp":
            if value >= Decimal("500"):
                return "rising"
            if value <= Decimal("100"):
                return "falling"
            return "neutral"
        if indicator_key == "dollar_index":
            if value >= Decimal("120"):
                return "strengthening"
            if value <= Decimal("110"):
                return "weakening"
            return "neutral"
        if indicator_key == "gold":
            if value >= Decimal("2300"):
                return "strong"
            if value <= Decimal("1800"):
                return "soft"
            return "neutral"
        if indicator_key == "vix":
            if value >= Decimal("22"):
                return "stressed"
            if value <= Decimal("16"):
                return "calm"
            return "neutral"
        return "neutral"

    @staticmethod
    def _onchain_state(indicator_key: str, value: Decimal) -> str:
        if indicator_key.endswith("mvrv"):
            if value < Decimal("1"):
                return "undervalued"
            if value >= Decimal("3.5"):
                return "overheated"
            return "neutral"
        if "exchange_net_position_change" in indicator_key:
            return "outflow_dominant" if value < DECIMAL_ZERO else "inflow_dominant"
        if "active_addresses" in indicator_key:
            return "expanding" if value >= Decimal("1000000") else "normal"
        return "neutral"

    @staticmethod
    def _next_run(policy: IndicatorMonitoringPolicy, now: datetime) -> datetime:
        interval = (
            policy.interval_seconds
            or policy.fallback_interval_seconds
            or settings.monitoring_scheduler_poll_seconds
        )
        return now + timedelta(seconds=interval)

    @staticmethod
    def _compare(left: Decimal, comparator: str, right: Decimal) -> bool:
        if comparator == "gte":
            return left >= right
        if comparator == "gt":
            return left > right
        if comparator == "lt":
            return left < right
        if comparator == "lte":
            return left <= right
        if comparator == "eq":
            return left == right
        return False

    @staticmethod
    def _sma(values: list[Decimal], window: int) -> Decimal:
        return sma_series(values, window).value

    @staticmethod
    def _ema(values: list[Decimal], window: int) -> Decimal:
        return ema_series(values, window).value

    @staticmethod
    def _rsi(values: list[Decimal], window: int) -> Decimal | None:
        return rsi_wilder_series(values, window).current_value

    @staticmethod
    def _tr(high: Decimal, low: Decimal, prev_close: Decimal) -> Decimal:
        return max(high - low, abs(high - prev_close), abs(low - prev_close))

    def _atr(
        self, highs: list[Decimal], lows: list[Decimal], closes: list[Decimal], window: int
    ) -> Decimal:
        return atr_wilder_series(highs, lows, closes, window).value

    def _atr_ema(
        self, highs: list[Decimal], lows: list[Decimal], closes: list[Decimal], window: int
    ) -> Decimal:
        return atr_ema_series(highs, lows, closes, window).value

    @staticmethod
    def _obv(closes: list[Decimal], volumes: list[Decimal]) -> Decimal:
        if not closes:
            return DECIMAL_ZERO
        obv = DECIMAL_ZERO
        for idx in range(1, len(closes)):
            if closes[idx] > closes[idx - 1]:
                obv += volumes[idx]
            elif closes[idx] < closes[idx - 1]:
                obv -= volumes[idx]
        return obv

    def _macd(self, closes: list[Decimal]) -> tuple[Decimal, Decimal, Decimal]:
        result = macd_series(closes)
        return result.macd.value, result.signal.value, result.histogram.value

    def _bbands(
        self, closes: list[Decimal]
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
        result = bbands_series(closes)
        return (
            result.upper.current_value,
            result.middle.current_value,
            result.lower.current_value,
            result.bandwidth.current_value,
            result.percent_b.current_value,
        )

    def _adx(
        self, highs: list[Decimal], lows: list[Decimal], closes: list[Decimal], window: int
    ) -> Decimal | None:
        return adx_wilder_series(highs, lows, closes, window)["adx"].current_value

    @staticmethod
    def _indicator_meta(result) -> dict:
        return {
            "warmup": result.warmup,
            "lookback_ready": result.lookback_ready,
            "is_immature": result.is_immature,
        }

    @staticmethod
    def _zscore(values: list[Decimal]) -> Decimal:
        if len(values) < 2:
            return DECIMAL_ZERO
        mean = sum(values, DECIMAL_ZERO) / Decimal(len(values))
        variance = sum(((item - mean) ** 2 for item in values), DECIMAL_ZERO) / Decimal(len(values))
        std = variance.sqrt()
        if std == 0:
            return DECIMAL_ZERO
        return (values[-1] - mean) / std

    @staticmethod
    def _percentile_rank(values: list[Decimal], target: Decimal) -> Decimal:
        if not values:
            return DECIMAL_ZERO
        lower = sum(1 for value in values if value <= target)
        return Decimal(lower) / Decimal(len(values)) * Decimal("100")

    @staticmethod
    def _mid_month_release(year: int, month: int, day: int) -> datetime:
        return datetime.combine(
            date(year, month, min(day, monthrange(year, month)[1])), time(13, 30), tzinfo=UTC
        )

    @staticmethod
    def _first_business_day(year: int, month: int, hour: int) -> datetime:
        current = date(year, month, 1)
        while current.weekday() >= 5:
            current += timedelta(days=1)
        return datetime.combine(current, time(hour, 0), tzinfo=UTC)

    @staticmethod
    def _third_business_day(year: int, month: int, hour: int) -> datetime:
        current = date(year, month, 1)
        count = 0
        while True:
            if current.weekday() < 5:
                count += 1
                if count == 3:
                    return datetime.combine(current, time(hour, 0), tzinfo=UTC)
            current += timedelta(days=1)

    @staticmethod
    def _first_weekday_release(year: int, month: int, weekday: int) -> datetime:
        current = date(year, month, 1)
        while current.weekday() != weekday:
            current += timedelta(days=1)
        eastern = ZoneInfo("America/New_York")
        local_release = datetime.combine(current, time(8, 30), tzinfo=eastern)
        return local_release.astimezone(UTC)

    @staticmethod
    def _stable_id(prefix: str, *parts: str) -> str:
        digest = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:16]
        return f"{prefix}_{digest}"
