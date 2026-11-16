from __future__ import annotations

from app.repositories.market_repository import MarketRepository
from app.services.closed_candles import REFERENCE_INPUT_CONTRACT, input_hash, select_closed_window
from app.services.computed_dataset_cache import ComputedDatasetCacheService
from app.services.market_data_bundle import MarketDataBundleService


class IndicatorMatrixService:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository
        self.dataset_cache = ComputedDatasetCacheService(repository)
        self.market_data = MarketDataBundleService(repository)

    async def get_matrix(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        limit: int,
        persist_cache: bool = True,
    ) -> dict:
        cache_options = {} if persist_cache else {"persist_cache": False}
        market_bundle = await self.market_data.get_bundle(
            instrument_id=instrument_id,
            timeframe=timeframe,
            limit=limit,
            allow_stale=True,
            refresh=False,
            **cache_options,
        )
        candles = market_bundle.get("candles", [])
        core = await self.dataset_cache.get_or_build_indicator_series(
            instrument_id=instrument_id,
            timeframe=timeframe,
            candles=candles,
            indicator_group="core",
            **cache_options,
        )
        secondary = await self.dataset_cache.get_or_build_indicator_series(
            instrument_id=instrument_id,
            timeframe=timeframe,
            candles=candles,
            indicator_group="secondary",
            **cache_options,
        )
        maturity = {
            "vegas_576": "ready" if len(candles) >= 576 else "immature",
            "vegas_676": "ready" if len(candles) >= 676 else "immature",
        }
        return {
            "instrument_id": instrument_id,
            "timeframe": market_bundle.get("cache_timeframe", timeframe),
            "source_max_ts": market_bundle.get("source_max_ts"),
            "cache_state": market_bundle.get("cache_state", "missing"),
            "series": {
                **core,
                **secondary,
            },
            "maturity": maturity,
        }

    async def get_closed_matrix(self, *, instrument_id, timeframe, candles, as_of):
        window = select_closed_window(candles, timeframe, as_of=as_of)
        if (
            not window.candles
            or len(window.candles) != len(candles)
            or window.quality != "continuous"
            or any(
                c.instrument_id != instrument_id
                or c.timeframe not in {timeframe, "1M" if timeframe == "30d" else timeframe}
                for c in window.candles
            )
        ):
            raise ValueError("indicator_closed_window_unverified")
        digest = input_hash(instrument_id, timeframe, window.candles)
        groups = {}
        for group in ("core", "secondary"):
            groups[group] = await self.dataset_cache.get_or_build_indicator_series(
                instrument_id=instrument_id,
                timeframe=timeframe,
                candles=window.candles,
                indicator_group=group,
                input_contract=REFERENCE_INPUT_CONTRACT,
                closed_input_hash=digest,
            )
        return {"core": groups["core"], "secondary": groups["secondary"], "input_hash": digest}
