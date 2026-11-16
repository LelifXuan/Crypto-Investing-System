from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from sqlalchemy import select

from app.core.decimal_utils import D
from app.db.models.market import (
    StrategySignal,
    StrategySignalOutcome,
    StrategySignalReviewObservation,
)
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.services.strategy_signal.observation_evidence import (
    OBSERVATION_VERSION,
    has_valid_evidence,
    is_observable_signal,
    make_evidence,
    validated_candles,
)
from app.services.strategy_signal.review_storage import (
    freeze_review_observation,
    review_storage_available,
)

_RETURN_QUANTUM = Decimal("0.00000001")


class StrategyOutcomeEngine:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def update_signal_outcomes(
        self,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        stmt = select(StrategySignal).where(
            StrategySignal.signal_type == "market_strategy_signal",
            StrategySignal.direction.in_(["long", "short"]),
        )
        if instrument_id:
            stmt = stmt.where(StrategySignal.instrument_id == instrument_id)
        if timeframe:
            stmt = stmt.where(StrategySignal.timeframe == timeframe)
        stmt = stmt.order_by(StrategySignal.signal_ts.desc()).limit(limit)
        result = await self.repository.session.execute(stmt)
        signals = list(result.scalars().all())

        if signals and not await review_storage_available(self.repository.session):
            return {
                "status": "migration_required",
                "updated": 0,
                "skipped": len(signals),
                "total": len(signals),
            }

        updated = 0
        skipped = 0
        for signal in signals:
            versioned = await self._get_versioned_observation(signal)
            if versioned is not None:
                # Even a damaged published observation is not overwritten.
                # Readers will exclude it until a new version is available.
                skipped += 1
                continue
            legacy = await self._get_existing_outcome(
                signal.signal_key, signal.timeframe, signal.signal_ts
            )
            if legacy is not None and self.is_verified_observation(signal, legacy):
                # Already verified in the previous table; retain it without
                # generating a second copy under the same calculation rule.
                skipped += 1
                continue
            outcome = await self.build_outcome_for_signal(signal)
            if outcome is not None:
                # An unverified legacy outcome remains intact. The new record
                # explicitly describes a post-hoc hypothetical observation.
                self.repository.session.add(freeze_review_observation(outcome))
                updated += 1
            else:
                skipped += 1

        if updated > 0:
            await self.repository.session.flush()

        return {"status": "ready", "updated": updated, "skipped": skipped, "total": len(signals)}

    async def build_outcome_for_signal(
        self, signal: StrategySignal
    ) -> StrategySignalOutcome | None:
        if not is_observable_signal(signal):
            return None
        entry = D(signal.entry_price)
        as_of = datetime.now(UTC)

        candles = await self.repository.list_candles_filtered(
            instrument_id=signal.instrument_id,
            timeframe=signal.timeframe,
            limit=200,
            from_ts=signal.signal_ts,
            ascending=True,
        )
        windows = [1, 3, 6, 12, 24]
        candles = validated_candles(signal, candles, as_of=as_of)
        if not candles:
            return None
        result = self._build_full_outcome(signal, candles, entry, windows)
        if result.outcome_status == "active" and not result.payload_json.get("hit_order"):
            result.outcome_status = "window_expired"
        result.payload_json["observation_evidence"] = make_evidence(signal, candles, as_of=as_of)
        return result

    def _build_full_outcome(
        self,
        signal: StrategySignal,
        candles: list,
        entry: Decimal,
        windows: list[int],
    ) -> StrategySignalOutcome:
        with localcontext() as context:
            context.prec = 80
            return self._calculate_full_outcome(signal, candles, entry, windows)

    def is_verified_observation(self, signal, outcome) -> bool:
        """Recheck both the frozen inputs and their published derived values."""
        if not has_valid_evidence(signal, outcome):
            return False
        try:
            rows = [
                CandleRead.model_validate(row)
                for row in outcome.payload_json["observation_evidence"]["candles"]
            ]
            expected = self._build_full_outcome(signal, rows, signal.entry_price, [1, 3, 6, 12, 24])
            if expected.outcome_status == "active" and not expected.payload_json.get("hit_order"):
                expected.outcome_status = "window_expired"
            columns = (
                "entry_ref_price",
                "outcome_status",
                "bars_1",
                "bars_3",
                "bars_6",
                "bars_12",
                "bars_24",
                "return_1",
                "return_3",
                "return_6",
                "return_12",
                "return_24",
                "mfe",
                "mae",
                "stop_hit_first",
                "take_profit_hit_first",
            )
            return all(
                getattr(outcome, name) == getattr(expected, name) for name in columns
            ) and all(
                (outcome.payload_json or {}).get(name) == expected.payload_json.get(name)
                for name in ("hit_order", "sl_hit_bar", "tp_hit_bar")
            )
        except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
            return False

    def _calculate_full_outcome(
        self,
        signal: StrategySignal,
        candles: list,
        entry: Decimal,
        windows: list[int],
    ) -> StrategySignalOutcome:
        entry = D(entry)
        side = Decimal("1") if signal.direction == "long" else Decimal("-1")
        stop = D(signal.stop_loss_price)
        tp1 = D(signal.take_profit_price)
        tp2 = D(signal.metadata_json.get("take_profit_2")) if signal.metadata_json else Decimal("0")

        closes = [D(getattr(c, "close", c[-1] if isinstance(c, list) else 0)) for c in candles]
        highs = [D(getattr(c, "high", c[-1] if isinstance(c, list) else 0)) for c in candles]
        lows = [D(getattr(c, "low", c[-1] if isinstance(c, list) else 0)) for c in candles]

        window_returns = {}
        for w in windows:
            idx = min(w, len(candles)) - 1
            if idx >= 0:
                future_close = closes[idx]
                ret = side * (future_close - entry) / entry if entry > 0 else Decimal("0")
                window_returns[f"bars_{w}"] = idx + 1
                window_returns[f"return_{w}"] = ret.quantize(
                    _RETURN_QUANTUM, rounding=ROUND_HALF_UP
                )
            else:
                window_returns[f"bars_{w}"] = 0
                window_returns[f"return_{w}"] = None

        if signal.direction == "long":
            mfe = max((h - entry) / entry for h in highs)
            mae = min((low_val - entry) / entry for low_val in lows)
            sl_hit = any(low_val <= stop for low_val in lows) if stop > 0 else False
            tp1_hit = any(h >= tp1 for h in highs) if tp1 > 0 else False
            tp2_hit = any(h >= tp2 for h in highs) if tp2 > 0 else False
        else:
            mfe = max((entry - low_val) / entry for low_val in lows)
            mae = min((entry - h) / entry for h in highs)
            sl_hit = any(h >= stop for h in highs) if stop > 0 else False
            tp1_hit = any(low_val <= tp1 for low_val in lows) if tp1 > 0 else False
            tp2_hit = any(low_val <= tp2 for low_val in lows) if tp2 > 0 else False

        payload: dict[str, Any] = {}
        status = "active"
        stop_first = None
        tp_first = None
        ambiguous = False

        if sl_hit and (tp1_hit or tp2_hit):
            sl_bars = self._first_hit_bar(signal.direction, candles, "stop", stop)
            tp_bars = self._first_hit_bar(signal.direction, candles, "tp", tp1 if tp1 > 0 else tp2)
            if sl_bars == tp_bars and sl_bars is not None:
                ambiguous = True
                status = "active"
                payload["hit_order"] = "ambiguous_same_bar"
            elif sl_bars is not None and (tp_bars is None or sl_bars < tp_bars):
                stop_first = True
                tp_first = False
                status = "stop_hit"
            else:
                stop_first = False
                tp_first = True
                status = "tp1_hit" if tp1_hit else "tp2_hit"
        elif sl_hit:
            stop_first = True
            status = "stop_hit"
        elif tp1_hit:
            tp_first = True
            status = "tp1_hit"
        elif tp2_hit:
            tp_first = True
            status = "tp2_hit"

        if ambiguous:
            payload["sl_hit_bar"] = sl_bars
            payload["tp_hit_bar"] = tp_bars

        return StrategySignalOutcome(
            signal_key=signal.signal_key,
            signal_type=signal.signal_type,
            recommendation_id=signal.recommendation_id,
            instrument_id=signal.instrument_id,
            timeframe=signal.timeframe,
            signal_ts=signal.signal_ts,
            direction=signal.direction,
            entry_ref_price=entry,
            outcome_status=status,
            bars_1=window_returns.get("bars_1"),
            bars_3=window_returns.get("bars_3"),
            bars_6=window_returns.get("bars_6"),
            bars_12=window_returns.get("bars_12"),
            bars_24=window_returns.get("bars_24"),
            return_1=D(str(window_returns["return_1"]))
            if window_returns.get("return_1") is not None
            else None,
            return_3=D(str(window_returns["return_3"]))
            if window_returns.get("return_3") is not None
            else None,
            return_6=D(str(window_returns["return_6"]))
            if window_returns.get("return_6") is not None
            else None,
            return_12=D(str(window_returns["return_12"]))
            if window_returns.get("return_12") is not None
            else None,
            return_24=D(str(window_returns["return_24"]))
            if window_returns.get("return_24") is not None
            else None,
            mfe=mfe.quantize(_RETURN_QUANTUM, rounding=ROUND_HALF_UP),
            mae=mae.quantize(_RETURN_QUANTUM, rounding=ROUND_HALF_UP),
            stop_hit_first=stop_first,
            take_profit_hit_first=tp_first,
            payload_json=payload,
        )

    @staticmethod
    def _first_hit_bar(direction: str, candles: list, hit_type: str, price: Decimal) -> int | None:
        for i, c in enumerate(candles):
            high = D(getattr(c, "high", 0))
            low = D(getattr(c, "low", 0))
            if direction == "long":
                if hit_type == "stop" and low <= price:
                    return i + 1
                if hit_type == "tp" and high >= price:
                    return i + 1
            else:
                if hit_type == "stop" and high >= price:
                    return i + 1
                if hit_type == "tp" and low <= price:
                    return i + 1
        return None

    async def _get_existing_outcome(
        self,
        signal_key: str,
        timeframe: str,
        signal_ts,
    ) -> StrategySignalOutcome | None:
        result = await self.repository.session.execute(
            select(StrategySignalOutcome)
            .where(
                StrategySignalOutcome.signal_key == signal_key,
                StrategySignalOutcome.timeframe == timeframe,
                StrategySignalOutcome.signal_ts == signal_ts,
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _get_versioned_observation(
        self, signal: StrategySignal
    ) -> StrategySignalReviewObservation | None:
        result = await self.repository.session.execute(
            select(StrategySignalReviewObservation).where(
                StrategySignalReviewObservation.signal_key == signal.signal_key,
                StrategySignalReviewObservation.signal_type == signal.signal_type,
                StrategySignalReviewObservation.instrument_id == signal.instrument_id,
                StrategySignalReviewObservation.timeframe == signal.timeframe,
                StrategySignalReviewObservation.signal_ts == signal.signal_ts,
                StrategySignalReviewObservation.observation_version == OBSERVATION_VERSION,
            )
        )
        return result.scalar_one_or_none()
