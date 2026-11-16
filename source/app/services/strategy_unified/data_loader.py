# ruff: noqa: E501
from __future__ import annotations

import asyncio
from typing import Any, Mapping

from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import normalize_instrument_id, normalize_timeframe_for_cache
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import strategy_bundle_cache_key
from app.services.market_context import MarketContextBuilder
from app.services.strategy_signal.errors import StrategyInputUnavailable
from app.services.strategy_signal.input_contract import is_usable_price
from app.services.strategy_signal.service import StrategySignalService

from .contracts import TIMEFRAME_SPECS, uniq
from .write_journal import InputIdentityLedger, InputIdentityRecorder


class UnifiedDataLoader:
    def __init__(
        self,
        repository: MarketRepository,
        write_journal: Any | None = None,
        session_source: Any | None = None,
    ) -> None:
        self.repository = repository
        self.write_journal = write_journal
        # T5：非空且 write_journal 非空时，每周期开独立只读 session（AGENTS
        # §九.3：六周期读取独立 session、并发上限默认 3）；空时（precompute
        # 兼容通道整体持 writer 会话）保持共享单 session 串行。
        self.session_source = session_source
        # 同一重算一份输入身份面：基础 repository 是 recorder 时共享它的 ledger，
        # 否则退化到 loader 级共享 ledger。
        self._ledger = getattr(repository, "ledger", None) or InputIdentityLedger()
        self.context_builder = MarketContextBuilder(repository)
        self.strategy_service = StrategySignalService(repository, write_journal=write_journal)

    async def load(self, instrument_id: str, *, force: bool = False) -> dict[str, Any]:
        instrument = normalize_instrument_id(instrument_id)
        contexts: dict[str, Any] = {}
        bundles: dict[str, dict[str, Any]] = {}
        resolved_states: list[str] = []
        independent_sessions = self.write_journal is not None and self.session_source is not None
        # SQLAlchemy AsyncSession is not safe for concurrent flushes: the
        # shared-session lane stays serial; the T5 lane bounds its independent
        # per-horizon read sessions to 3 concurrent horizons.
        semaphore = asyncio.Semaphore(3 if independent_sessions else 1)
        database_failed = False

        async def load_spec(spec) -> tuple[str, Any, dict[str, Any], str]:
            nonlocal database_failed
            cache_tf = normalize_timeframe_for_cache(spec.cache)
            async with semaphore:
                if database_failed:
                    return spec.logical, {}, self._missing_bundle(instrument, cache_tf), "error"
                try:
                    if independent_sessions:
                        async with self.session_source.session() as session:
                            context, bundle = await self._load_horizon(
                                self._pinned(MarketRepository(session)),
                                instrument,
                                cache_tf,
                                force=force,
                            )
                    else:
                        context, bundle = await self._load_horizon(
                            self.repository,
                            instrument,
                            cache_tf,
                            force=force,
                        )
                except SQLAlchemyError:
                    database_failed = True
                    raise
            state = str(bundle.get("cache_state") or bundle.get("status") or "unknown")
            return spec.logical, context, bundle, state

        tasks = [asyncio.create_task(load_spec(spec)) for spec in TIMEFRAME_SPECS]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        for logical, context, bundle, state in results:
            contexts[logical] = context
            bundles[logical] = bundle
            resolved_states.append(state)

        return {
            "instrument_id": instrument,
            "contexts": contexts,
            "bundles": bundles,
            "refresh_state": self._refresh_state(force, resolved_states),
            "refresh_limitations": self._refresh_limitations(force, resolved_states),
        }

    def _pinned(self, repository: Any) -> Any:
        """Wrap one horizon repository so its cache reads join the shared pin面。"""
        return InputIdentityRecorder(repository, ledger=self._ledger)

    async def _load_horizon(
        self,
        repository: Any,
        instrument: str,
        cache_tf: str,
        *,
        force: bool,
    ) -> tuple[Any, dict[str, Any]]:
        """Load one horizon's context and bundle on ``repository``."""
        shared = repository is self.repository
        context_builder = self.context_builder if shared else MarketContextBuilder(repository)
        strategy_service = (
            self.strategy_service
            if shared
            else StrategySignalService(repository, write_journal=self.write_journal)
        )
        try:
            try:
                context = await context_builder.get_context(
                    instrument,
                    cache_tf,
                    cache_only=not force,
                )
            except SQLAlchemyError:
                raise
            except Exception as exc:
                context = {
                    "timeframe": cache_tf,
                    "error": str(exc),
                    "cache_meta": {"cache_state": "missing"},
                }

            bundle = await self._load_bundle(
                instrument,
                cache_tf,
                context,
                force=force,
                strategy_service=strategy_service,
            )
        except SQLAlchemyError:
            raise
        return context, bundle

    async def _load_bundle(
        self,
        instrument: str,
        timeframe: str,
        _context: Any,
        *,
        force: bool,
        strategy_service: Any | None = None,
    ) -> dict[str, Any]:
        service = self.strategy_service if strategy_service is None else strategy_service
        try:
            cached = await service.get_bundle(
                instrument,
                timeframe,
                enqueue_refresh=not force,
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:
            cached = self._missing_bundle(instrument, timeframe, error=str(exc))

        if not force:
            if self._bundle_requires_compute(cached):
                raise StrategyInputUnavailable(
                    f"strategy_bundle_unavailable:{instrument}:{timeframe}:"
                    f"{cached.get('cache_state') or 'missing'}"
                )
            return cached

        if hasattr(service, "build_bundle_uncached"):
            # Rebuilding a horizon writes setup, outcome and audit data. Even a
            # non-database exception may follow a partial write, so the owning
            # writer must roll the entire rebuild back. The read endpoint can
            # continue serving the previously published snapshot separately.
            if self.write_journal is not None:
                # 强制重算自己产出该周期的 bundle：缓存行被并发刷新只是输出
                # 竞争，不是输入变化，跳过写入前的输入身份重查。
                self.write_journal.mark_cache_key(strategy_bundle_cache_key(instrument, timeframe))
            computed = await service.build_bundle_uncached(
                instrument,
                timeframe,
            )
            return self._mark_computed(computed, state="computed")

        if not self._bundle_requires_compute(cached):
            return cached
        raise StrategyInputUnavailable(f"strategy_builder_unavailable:{instrument}:{timeframe}")

    @staticmethod
    def _bundle_requires_compute(bundle: Mapping[str, Any]) -> bool:
        status = str(bundle.get("status") or "").lower()
        cache_state = str(bundle.get("cache_state") or "").lower()
        freshness_state = str(bundle.get("freshness_state") or "").lower()
        decision = bundle.get("decision")
        missing_state = {"", "missing", "error", "updating", "stale", "expired"}
        return (
            status in missing_state
            or cache_state in missing_state
            or freshness_state in {"missing", "error", "expired"}
            or not isinstance(decision, Mapping)
            or not decision
            or not is_usable_price(bundle.get("current_price"))
        )

    @staticmethod
    def _mark_computed(bundle: Mapping[str, Any], *, state: str) -> dict[str, Any]:
        payload = dict(bundle)
        payload["status"] = payload.get("status") or "ready"
        payload["cache_state"] = state
        payload["freshness_state"] = payload.get("freshness_state") or "fresh"
        payload["refresh_enqueued"] = False
        payload["source_modules"] = uniq(
            [*(payload.get("source_modules") or []), "StrategySignalService"]
        )
        return payload

    @staticmethod
    def _missing_bundle(
        instrument: str, timeframe: str, *, error: str | None = None
    ) -> dict[str, Any]:
        payload = {
            "instrument_id": instrument,
            "timeframe": timeframe,
            "status": "missing",
            "cache_state": "missing",
            "freshness_state": "missing",
            "decision": {},
        }
        if error:
            payload["error"] = error
        return payload

    @staticmethod
    def _refresh_state(force: bool, states: list[str]) -> str:
        if force:
            return "requested"
        if any(state in {"computed", "refreshed"} for state in states):
            return "computed"
        return "cache_only"

    @staticmethod
    def _refresh_limitations(force: bool, states: list[str]) -> list[str]:
        limitations: list[str] = []
        if force:
            limitations.append(
                "force=true requested six-timeframe strategy refresh before synthesis."
            )
        else:
            limitations.append(
                "Unified strategy reads only published strategy bundles for synthesis."
            )
        if any(state in {"missing", "error", "updating"} for state in states):
            limitations.append(
                "Some timeframes still have missing or errored strategy inputs and are treated as degraded."
            )
        return limitations
