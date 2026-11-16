from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from app.db.models.market import StrategyDecision, StrategyDecisionOutcome
from app.repositories.market_repository import MarketRepository
from app.services.strategy_signal.rule_version import UNIFIED_MODEL_VERSION
from app.services.strategy_unified.pcr_provenance import pcr_direction, verified_pcr_value

RETURN_WINDOWS = (1, 3, 6, 12, 24)
ROUND_TRIP_COST = Decimal("0.001")
VALIDATION_VERSION = "strategy-shadow-validation-v3"
OUTCOME_VERSION = "shadow-outcome-v3"
MODEL_VERSIONS = {
    "active": UNIFIED_MODEL_VERSION,
    "shadow": "auditable-rules-v3-shadow",
}


def _valid_shadow_evidence(decision: StrategyDecision) -> bool:
    """A consumed PCR must retain its own complete, consistent source proof."""
    evidence = getattr(decision, "evidence_json", None)
    if not isinstance(evidence, list):
        return False
    for signal in evidence:
        if not isinstance(signal, Mapping) or not isinstance(signal.get("indicator_key"), str):
            return False
        if signal["indicator_key"] != "put_call_oi_ratio":
            continue
        usage = signal.get("usage_status")
        if usage in {"excluded", "diagnostic"}:
            continue
        if usage not in {"used", "downgrade", "block"}:
            return False
        metadata = signal.get("metadata")
        proof = metadata.get("option_aggregate") if isinstance(metadata, Mapping) else None
        value = verified_pcr_value(proof)
        if value is None or signal.get("direction") != pcr_direction(value):
            return False
    return True


def _finite_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        value = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation):
        return None
    return value if value.is_finite() else None


def _outcome_return(outcome: StrategyDecisionOutcome) -> Decimal | None:
    """Use only an internally consistent combined cost assumption, never real fees."""
    attribution = getattr(outcome, "attribution_json", None)
    if (
        not isinstance(attribution, Mapping)
        or attribution.get("outcome_version") != OUTCOME_VERSION
    ):
        return None
    cost = attribution.get("cost_assumption")
    if not isinstance(cost, Mapping) or cost.get("kind") != "combined_round_trip_fraction":
        return None
    fraction = _finite_decimal(cost.get("fraction"))
    net = _finite_decimal(cost.get("net_return"))
    gross = _finite_decimal(getattr(outcome, "bars_6_return", None))
    if (
        fraction != ROUND_TRIP_COST
        or net is None
        or gross is None
        or net != gross - ROUND_TRIP_COST
        or cost.get("fee_fraction") is not None
        or cost.get("slippage_fraction") is not None
    ):
        return None
    return net


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _span_days(rows: list[StrategyDecision]) -> float:
    dates = [_utc(item.decision_ts) for item in rows]
    return (max(dates) - min(dates)).total_seconds() / 86400 if len(dates) >= 2 else 0.0


def _paired_cohort(modes: dict[str, list[tuple]]) -> tuple[bool, int]:
    """Different input samples must not qualify as a model comparison."""
    keys = {}
    for mode, rows in modes.items():
        hashes = [getattr(decision, "input_hash", None) for decision, _ in rows]
        if not hashes or any(not isinstance(item, str) or not item for item in hashes):
            return False, 0
        if len(set(hashes)) != len(hashes):
            return False, 0
        keys[mode] = dict(zip(hashes, (decision for decision, _ in rows), strict=True))
    common = keys["active"].keys() & keys["shadow"].keys()
    paired = keys["active"].keys() == keys["shadow"].keys()
    for key in common:
        active, shadow = keys["active"][key], keys["shadow"][key]
        if (
            _span_days([active, shadow]) != 0
            or not getattr(active, "instrument_id", None)
            or active.instrument_id != getattr(shadow, "instrument_id", None)
            or getattr(active, "timeframe", None) != "4h"
            or active.timeframe != getattr(shadow, "timeframe", None)
            or not isinstance(getattr(active, "current_price", None), Decimal)
            or not active.current_price.is_finite()
            or active.current_price <= 0
            or not isinstance(getattr(shadow, "current_price", None), Decimal)
            or not shadow.current_price.is_finite()
            or active.current_price != getattr(shadow, "current_price", None)
        ):
            paired = False
    return paired, len(common)


def project_cached_shadow_validation(payload: dict[str, Any]) -> dict[str, Any]:
    """Withdraw an old validation result on the read copy, preserving its snapshot."""
    shadow = payload.get("shadow_evaluation")
    validation = shadow.get("validation") if isinstance(shadow, Mapping) else None
    if (
        not isinstance(validation, Mapping)
        or validation.get("contract_version") == VALIDATION_VERSION
    ):
        return payload
    if validation.get("status") == "collecting" and set(validation) <= {"status", "reason"}:
        return payload
    return {
        **payload,
        "shadow_evaluation": {
            **shadow,
            "validation": {"status": "collecting", "reason": "legacy_validation_unverified"},
        },
    }


class ShadowValidationService:
    """Evaluate active and shadow decisions using candles strictly after creation."""

    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def prepare_outcomes(
        self, instrument_id: str = "btc-usdt-perp", *, limit: int = 2000
    ) -> tuple[list[StrategyDecisionOutcome], dict[str, int]]:
        """Compute outside the writer; the caller publishes in a short transaction."""
        decisions = await self.repository.list_strategy_decisions(
            instrument_id=instrument_id,
            timeframe="4h",
            limit=limit,
        )
        completed = (
            await self.repository.existing_strategy_decision_outcome_ids(
                [item.decision_id for item in decisions], outcome_version=OUTCOME_VERSION
            )
            if decisions
            else set()
        )
        prepared = []
        pending = 0
        for decision in decisions:
            if decision.decision_id in completed:
                continue
            outcome = await self._outcome_for(decision)
            if outcome is None:
                pending += 1
                continue
            prepared.append(outcome)
        return prepared, {"created": 0, "pending": pending, "total": len(decisions)}

    async def _outcome_for(
        self, decision: StrategyDecision, *, now: datetime | None = None
    ) -> StrategyDecisionOutcome | None:
        direction = str(decision.direction or "").upper()
        entry = decision.current_price
        decision_ts = getattr(decision, "decision_ts", None)
        if (
            direction not in {"LONG", "SHORT"}
            or not isinstance(entry, Decimal)
            or not entry.is_finite()
            or entry <= 0
            or not isinstance(decision_ts, datetime)
            or decision.timeframe != "4h"
        ):
            return None
        decision_ts = _utc(decision_ts)
        now = _utc(now or datetime.now(UTC))
        candles = await self.repository.list_candles_filtered(
            instrument_id=decision.instrument_id,
            timeframe=decision.timeframe,
            from_ts=decision_ts,
            ascending=True,
            limit=64,
        )
        future = []
        for candle in candles:
            timestamp = getattr(candle, "ts_open", None)
            if not isinstance(timestamp, datetime):
                return None
            timestamp = _utc(timestamp)
            if timestamp > decision_ts and timestamp + timedelta(hours=4) <= now:
                future.append(candle)
        if len(future) < max(RETURN_WINDOWS):
            return None
        future = future[: max(RETURN_WINDOWS)]
        expected = datetime.fromtimestamp(
            (int(decision_ts.timestamp()) // (4 * 3600) + 1) * (4 * 3600), tz=UTC
        )
        source = getattr(future[0], "source", None)
        if not isinstance(source, str) or not source.strip():
            return None
        for index, candle in enumerate(future):
            if _utc(candle.ts_open) != expected + timedelta(hours=4 * index):
                return None
            if getattr(candle, "source", None) != source:
                return None
            prices = [getattr(candle, key, None) for key in ("open", "high", "low", "close")]
            if any(
                not isinstance(price, Decimal) or not price.is_finite() or price <= 0
                for price in prices
            ):
                return None
            opened, high, low, close = prices
            if low > min(opened, close) or high < max(opened, close) or low > high:
                return None
        side = Decimal("1") if direction == "LONG" else Decimal("-1")
        returns: dict[int, Decimal] = {}
        highs: list[Decimal] = []
        lows: list[Decimal] = []
        for window in RETURN_WINDOWS:
            close = Decimal(str(future[window - 1].close))
            returns[window] = ((close - entry) / entry * side).quantize(
                Decimal("0.00000001"), rounding=ROUND_HALF_UP
            )
        for candle in future[: max(RETURN_WINDOWS)]:
            highs.append(Decimal(str(candle.high)))
            lows.append(Decimal(str(candle.low)))
        if direction == "LONG":
            mfe = max((high - entry) / entry for high in highs)
            mae = min((low - entry) / entry for low in lows)
        else:
            mfe = max((entry - low) / entry for low in lows)
            mae = min((entry - high) / entry for high in highs)
        six_bar_net = returns[6] - ROUND_TRIP_COST
        return StrategyDecisionOutcome(
            decision_id=decision.decision_id,
            bars_1_return=returns[1],
            bars_3_return=returns[3],
            bars_6_return=returns[6],
            bars_12_return=returns[12],
            bars_24_return=returns[24],
            # This is one combined assumption, not separately observed fees or slippage.
            fee_adjusted_return=None,
            slippage_adjusted_return=None,
            mfe=mfe.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
            mae=mae.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
            stop_hit_first=None,
            take_profit_hit_first=None,
            confirmation_hit=returns[6] > 0,
            invalidation_hit=None,
            review_label="direction_hit" if returns[6] > 0 else "direction_miss",
            attribution_json={
                "outcome_version": OUTCOME_VERSION,
                "source": source,
                "first_open": _utc(future[0].ts_open).isoformat(),
                "last_close": (_utc(future[-1].ts_open) + timedelta(hours=4)).isoformat(),
                "captured_at": now.isoformat(),
                "finality": "scheduled_close_only",
                "point_in_time_status": "not_established",
                "input_candles": [
                    {
                        "ts_open": _utc(candle.ts_open).isoformat(),
                        **{
                            key: str(getattr(candle, key))
                            for key in ("open", "high", "low", "close")
                        },
                    }
                    for candle in future
                ],
                "evaluation_window": "6x4h",
                "cost_assumption": {
                    "kind": "combined_round_trip_fraction",
                    "fraction": str(ROUND_TRIP_COST),
                    "fee_fraction": None,
                    "slippage_fraction": None,
                    "net_return": str(six_bar_net),
                },
                "bar_times_after_decision": True,
            },
        )

    async def build_report(
        self,
        instrument_id: str = "btc-usdt-perp",
        *,
        update_outcomes: bool = False,
        limit: int = 5000,
    ) -> dict[str, Any]:
        if update_outcomes:
            raise ValueError("shadow_outcome_requires_writer_transaction")
        update = None
        decisions = await self.repository.list_strategy_decisions(
            instrument_id=instrument_id,
            timeframe="4h",
            limit=limit,
        )
        outcomes = (
            await self.repository.list_strategy_decision_outcomes(
                decision_ids=[item.decision_id for item in decisions],
                outcome_version=OUTCOME_VERSION,
                limit=limit,
            )
            if decisions
            else []
        )
        by_id = {}
        ambiguous = set()
        for item in outcomes:
            attribution = getattr(item, "attribution_json", None)
            if (
                not isinstance(attribution, Mapping)
                or attribution.get("outcome_version") != OUTCOME_VERSION
            ):
                continue
            if item.decision_id in by_id:
                ambiguous.add(item.decision_id)
            else:
                by_id[item.decision_id] = item
        for decision_id in ambiguous:
            by_id.pop(decision_id, None)
        modes: dict[str, list[tuple[StrategyDecision, StrategyDecisionOutcome]]] = {
            "active": [],
            "shadow": [],
        }
        cohorts: dict[str, list[StrategyDecision]] = {"active": [], "shadow": []}
        excluded_shadow = 0
        now = datetime.now(UTC)
        for decision in decisions:
            payload = decision.payload_json or {}
            if not isinstance(payload, Mapping):
                continue
            mode = str(payload.get("evaluation_mode") or "")
            timestamp = getattr(decision, "decision_ts", None)
            if (
                mode not in modes
                or getattr(decision, "model_version", None) != MODEL_VERSIONS[mode]
            ):
                continue
            if not isinstance(timestamp, datetime):
                if mode == "shadow":
                    excluded_shadow += 1
                continue
            timestamp = _utc(timestamp)
            if timestamp > now or (mode == "shadow" and not _valid_shadow_evidence(decision)):
                if mode == "shadow":
                    excluded_shadow += 1
                continue
            cohorts[mode].append(decision)
            outcome = by_id.get(decision.decision_id)
            if outcome is not None and _outcome_return(outcome) is not None:
                modes[mode].append((decision, outcome))
        metrics = {mode: self._metrics(rows) for mode, rows in modes.items()}
        active_span = _span_days(cohorts["active"])
        shadow_span = _span_days(cohorts["shadow"])
        safety_results = [item.payload_json.get("safety_gate_passed") for item in cohorts["shadow"]]
        safety_rate = (
            sum(safety_results) / len(safety_results)
            if safety_results and all(isinstance(item, bool) for item in safety_results)
            else None
        )
        active = metrics["active"]
        shadow = metrics["shadow"]
        paired, paired_count = _paired_cohort(modes)

        def compare(key: str, *, lower_is_better: bool = False) -> bool:
            left, right = shadow[key], active[key]
            if not paired or left is None or right is None:
                return False
            return left <= right if lower_is_better else left >= right

        comparisons = {
            "hit_rate_not_worse": compare("direction_hit_rate"),
            "brier_not_worse": compare("brier_score", lower_is_better=True),
            "expected_return_not_worse": compare("net_expected_return"),
            "drawdown_not_worse": compare("max_drawdown", lower_is_better=True),
            "reversals_within_limit": paired
            and shadow["reversal_count"] <= active["reversal_count"] * 1.1,
        }
        gates = {
            # Two decision timestamps cannot establish complete price history.
            "history_90_days": False,
            "shadow_30_days": shadow_span >= 30,
            "shadow_120_decisions": shadow["evaluated_decisions"] >= 120,
            "safety_gate_100pct": safety_rate == 1.0,
            "matched_sample_cohort": paired,
            **comparisons,
        }
        return {
            "contract_version": VALIDATION_VERSION,
            "outcome_version": OUTCOME_VERSION,
            "instrument_id": instrument_id,
            "generated_at": now.isoformat(),
            "status": "eligible_for_manual_cutover" if all(gates.values()) else "collecting",
            "cutover_mode": "manual",
            "coverage_days": round(active_span, 2),
            "active_span_days": round(active_span, 2),
            "shadow_span_days": round(shadow_span, 2),
            "excluded_shadow_decisions": excluded_shadow,
            "paired_sample_count": paired_count,
            "safety_gate_pass_rate": round(safety_rate, 6) if safety_rate is not None else None,
            "calibration_status": "probability_not_available",
            "history_coverage_status": "unverified",
            "metrics": metrics,
            "gates": gates,
            "update": update,
        }

    @staticmethod
    def _metrics(
        rows: list[tuple[StrategyDecision, StrategyDecisionOutcome]],
    ) -> dict[str, Any]:
        if not rows:
            return {
                "evaluated_decisions": 0,
                "direction_hit_rate": None,
                "brier_score": None,
                "net_expected_return": None,
                "max_drawdown": None,
                "reversal_count": 0,
            }
        ordered = sorted(rows, key=lambda item: _utc(item[0].decision_ts))
        returns = [_outcome_return(item[1]) for item in ordered]
        if any(value is None for value in returns):
            raise ValueError("shadow_outcome_return_unavailable")
        hits = [
            Decimal("1") if _finite_decimal(item[1].bars_6_return) > 0 else Decimal("0")
            for item in ordered
        ]
        directions = [str(item[0].direction or "").upper() for item in ordered]
        reversals = sum(
            current != previous
            for previous, current in zip(directions, directions[1:], strict=False)
            if previous in {"LONG", "SHORT"} and current in {"LONG", "SHORT"}
        )
        return {
            "evaluated_decisions": len(ordered),
            "direction_hit_rate": round(float(sum(hits) / len(hits)), 6),
            # Evidence-quality scores are not calibrated probabilities.
            "brier_score": None,
            "net_expected_return": round(float(sum(returns) / len(returns)), 8),
            # Six-bar observations may overlap; compounding them invents an equity path.
            "max_drawdown": None,
            "reversal_count": reversals,
        }
