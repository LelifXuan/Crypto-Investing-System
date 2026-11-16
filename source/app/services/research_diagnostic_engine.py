"""Bounded batches over the entire registered UTC candidate grid.

No fetching, writing or live-plan construction occurs here. Every split/series
close has three paired cells, including missing inputs, purges and no-trades.
Overlapping cells remain in the inventory; a fixed, outcome-blind grid selects
the separate primary subsample. Neither view establishes statistical independence.
"""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

from pydantic import ValidationError

from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic import (
    DiagnosticArmResult,
    DiagnosticBatch,
    DiagnosticCandidate,
    DiagnosticGeometry,
    DiagnosticProtocol,
    DiagnosticReferenceGrid,
    DiagnosticSource,
)
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_opportunity import ALLOCATION_FRACTIONS
from app.services.research_diagnostic_excursions import excursion_bounds
from app.services.research_diagnostic_features import prefix_features
from app.services.research_diagnostic_outcomes import observe_price_outcome
from app.services.research_strategy_geometry import price_geometry
from app.services.research_strategy_levels import _digest
from app.services.research_strategy_path import PathInstrument, replay_price_path

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FAMILIES = ("price_breakout", "compression_breakout", "left_trial")


def _clock(stamp):
    return EPOCH + timedelta(milliseconds=stamp)


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class ReferenceScenario:
    costs: object
    quantity: Decimal = Decimal(1)


class DiagnosticEngine:
    def __init__(
        self, protocol, sources, *, evaluated_at, source_errors=None, source_references=None
    ):
        self.protocol = DiagnosticProtocol.model_validate(protocol)
        self.at = ResearchHistory.aware_utc(evaluated_at)
        if self.protocol.test.end > self.at:
            raise ValueError("diagnostic_windows_must_be_historical")
        self.protocol_hash = _digest(self.protocol)
        self.sources, self.points, self.bars = {}, {}, {}
        self.failures = dict(source_errors or {})
        references = dict(source_references or {})
        needed = {s.key for s in self.protocol.universe} | {
            s.model_copy(update={"timeframe": "1d"}).key for s in self.protocol.universe
        }
        if not (set(sources) | set(self.failures) | set(references)) <= needed:
            raise ValueError("diagnostic_source_outside_registered_scope")
        root_scopes = {}
        for key, value in sources.items():
            if value is None:
                continue
            source = DiagnosticSource.model_validate(value)
            if source.history.series.key != key:
                raise ValueError("diagnostic_source_scope_mismatch")
            if references.get(key, source.snapshot_id) != source.snapshot_id:
                raise ValueError("diagnostic_source_reference_identity_mismatch")
            if source.snapshot_id in root_scopes and root_scopes[source.snapshot_id] != key:
                raise ValueError("diagnostic_same_price_root_cannot_have_two_scopes")
            root_scopes[source.snapshot_id] = key
            self.sources[key] = source
            if max(source.ingested_at, source.published_at, source.history.received_at) > self.at:
                self.failures[key] = "source_not_known_at_evaluation"
                continue
            try:
                self.points[key] = prefix_features(source, self.protocol.formation_window_days)
                self.bars[key] = {row.ts_open: row for row in source.history.candles if row.closed}
            except ValueError:
                self.failures[key] = "source_precision_or_features_unavailable"
        self.dataset_hash = _hash(
            {
                key: dict(
                    reference=references.get(key),
                    source=_digest(self.sources[key]) if key in self.sources else None,
                    error=self.failures.get(key),
                )
                for key in sorted(needed)
            }
        )
        self.segments, offset = [], 0
        for series in self.protocol.universe:
            for name in ("development", "validation", "test"):
                window = getattr(self.protocol, name)
                count = (_epoch_ms(window.end) - _epoch_ms(window.start)) // series.duration_ms
                self.segments.append((offset, offset + count, series, name, window))
                offset += count
        if offset > 250000:
            raise ValueError("diagnostic_grid_exceeds_250000_candidates")
        self.total = offset

    def batch(self, *, offset=0, limit=64):
        if type(offset) is not int or not 0 <= offset <= self.total:
            raise ValueError("diagnostic_batch_offset_invalid")
        if type(limit) is not int or not 1 <= limit <= 128:
            raise ValueError("diagnostic_batch_limit_outside_1_128")
        # Bound per-batch path work, without dropping the remainder of the grid.
        limit = min(limit, max(1, 100000 // (3 * self.protocol.maximum_outcome_bars)))
        candidates = []
        for begin, end, series, name, window in self.segments:
            for index in range(max(begin, offset), min(end, offset + limit)):
                stamp = _epoch_ms(window.start) + (index - begin) * series.duration_ms
                candidates.append(self._candidate(index, series, name, window, stamp))
        end = offset + len(candidates)
        return DiagnosticBatch(
            protocol_hash=self.protocol_hash,
            dataset_hash=self.dataset_hash,
            evaluated_at=self.at,
            offset=offset,
            total_candidates=self.total,
            next_offset=end if end < self.total else None,
            candidates=tuple(candidates),
        )

    def _candidate(self, offset, series, split, window, stamp):
        protocol, duration = self.protocol, series.duration_ms
        horizon = stamp + protocol.maximum_outcome_bars * duration
        anchor = _epoch_ms(window.start) + protocol.embargo_bars * duration
        purged = stamp < anchor or horizon > _epoch_ms(window.end)
        selection = (
            "purged"
            if purged
            else "selected"
            if ((stamp - anchor) // duration % protocol.maximum_outcome_bars == 0)
            else "overlapping"
        )
        source = self.sources.get(series.key)
        point = self.points.get(series.key, {}).get(stamp)
        identity = _hash(
            dict(
                protocol=self.protocol_hash,
                series=series.key,
                close=stamp,
                prefix=point.prefix_hash if point else None,
            )
        )
        base = dict(
            candidate_id="diagnostic-candidate:" + identity,
            offset=offset,
            series=series,
            split=split,
            primary_selection=selection,
            decision_at=_clock(stamp),
            outcome_horizon_at=_clock(horizon),
            source_snapshot_id=source.snapshot_id if source else None,
            source_known_at=max(source.ingested_at, source.published_at, source.history.received_at)
            if source
            else None,
        )

        def all_cells(status, reason):
            return tuple(
                DiagnosticArmResult(
                    family=family,
                    status=status,
                    reason=reason,
                    net_return_percent=Decimal(0) if status == "filtered" else None,
                )
                for family in FAMILIES
            )

        if purged:
            return DiagnosticCandidate(
                **base, arms=all_cells("purged", "registered_horizon_or_embargo")
            )
        if point is None:
            reason = self.failures.get(series.key) or "missing_source_or_decision_bar"
            return DiagnosticCandidate(**base, arms=all_cells("source_unavailable", reason))
        required = protocol.formation_window_days * 86400000 // duration
        if point.count <= required or point.atr is None:
            return DiagnosticCandidate(
                **base, arms=all_cells("source_unavailable", "formation_prefix_insufficient")
            )
        primary_series = series.model_copy(update={"timeframe": "1d"})
        primary_points = self.points.get(primary_series.key, {})
        primary_close = stamp // primary_series.duration_ms * primary_series.duration_ms
        arms = {value.parameters.family: value for value in protocol.arms}
        filters = arms["price_breakout"].filters
        primary = next(
            (
                primary_points[primary_close - i * primary_series.duration_ms]
                for i in range(filters.maximum_price_lag_bars + 1)
                if primary_close - i * primary_series.duration_ms in primary_points
            ),
            None,
        )
        if (
            primary is None
            or primary.alignment == "unavailable"
            or (filters.require_trigger_alignment and point.alignment == "unavailable")
        ):
            return DiagnosticCandidate(
                **base,
                arms=all_cells("source_unavailable", "primary_or_trigger_trend_insufficient"),
            )
        if point.lower >= point.upper or point.atr <= 0:
            return DiagnosticCandidate(
                **base, arms=all_cells("filtered", "no_positive_formation_geometry")
            )
        formation = point.formation(primary.alignment, arms["compression_breakout"].filters)
        base["formation"] = formation
        base["price_outcome"] = observe_price_outcome(
            self.bars[series.key],
            formation,
            self.bars[series.key][stamp - duration].close,
            stamp=stamp,
            duration=duration,
            count=protocol.maximum_outcome_bars,
        )
        wanted = "bullish_alignment" if protocol.direction == "long" else "bearish_alignment"
        if primary.alignment != wanted or (
            filters.require_trigger_alignment and point.alignment != wanted
        ):
            return DiagnosticCandidate(
                **base, arms=all_cells("filtered", "common_direction_filter_failed")
            )
        cells = tuple(
            self._arm(arms[family], series, formation, source, stamp, horizon)
            for family in FAMILIES
        )
        return DiagnosticCandidate(**base, arms=cells)

    def _arm(self, arm, series, formation, source, stamp, horizon):
        params, family = arm.parameters, arm.parameters.family
        if family == "compression_breakout" and formation.compression_eligibility != "eligible":
            unknown = formation.compression_eligibility == "unknown"
            return DiagnosticArmResult(
                family=family,
                status="source_unavailable" if unknown else "filtered",
                reason="compression_reference_unavailable"
                if unknown
                else "compression_filter_failed",
                net_return_percent=None if unknown else Decimal(0),
            )
        grid = next(
            (item for item in self.protocol.reference_grids if item.series == series),
            DiagnosticReferenceGrid(series=series),
        )
        geometry = price_geometry(
            formation.lower,
            formation.upper,
            formation.atr,
            params,
            direction=self.protocol.direction,
            tick=grid.tick_size,
        )
        try:
            geometry = DiagnosticGeometry(
                series=series,
                prefix_hash=formation.prefix_hash,
                direction=self.protocol.direction,
                frozen_atr=formation.atr,
                **asdict(geometry),
                activation_open_ms=stamp,
                expires_close_ms=stamp + params.wait_bars * series.duration_ms,
                reference_grid=grid,
            )
        except ValidationError:
            return DiagnosticArmResult(
                family=family,
                status="filtered",
                reason="reference_geometry_invalid",
                net_return_percent=Decimal(0),
            )
        if series.product == "SPOT" and self.protocol.direction == "short":
            return DiagnosticArmResult(
                family=family,
                status="unexecutable",
                geometry=geometry,
                reason="spot_short_inventory_not_modeled",
            )
        # The reference window is an explicit counterfactual assumption. It
        # does not redate a current contract catalog or claim historical validity.
        instrument = PathInstrument(
            tick_size=grid.tick_size,
            lot_size=Decimal(1),
            base_units_per_quantity=Decimal(1),
            minimum_quantity=Decimal(0),
            minimum_notional=Decimal(0),
            maximum_market_notional=None,
            valid_from_ms=stamp,
            valid_until_ms=_epoch_ms(self.at) + series.duration_ms,
        )
        trace = replay_price_path(
            geometry,
            params,
            instrument,
            ReferenceScenario(self.protocol.costs),
            source.history.candles,
            duration=series.duration_ms,
            as_of_ms=min(horizon, _epoch_ms(self.at)),
        )
        if trace.state == "ambiguous":
            status = "ambiguous"
        elif trace.state == "insufficient_coverage":
            status = "coverage_gap"
        elif trace.state == "blocked":
            status = "unexecutable"
        elif trace.net is not None:
            status = "completed" if trace.attempts else "no_trade"
        else:
            status = "open" if trace.remaining_quantity else "waiting"
        with localcontext() as context:
            context.prec = 416
            net = (
                trace.net / trace.entry_notional_total * 100
                if (trace.net is not None and trace.entry_notional_total > 0)
                else Decimal(0)
                if status == "no_trade"
                else None
            )
            allocation = (
                self.protocol.allocation_policy.cap_percent * ALLOCATION_FRACTIONS[family]
                if trace.attempts
                else None
            )
        return DiagnosticArmResult(
            family=family,
            status=status,
            reason=trace.reason,
            geometry=geometry,
            net_return_percent=net,
            recommended_percent=allocation,
            events=trace.events,
            excursions=excursion_bounds(trace, source.history, self.protocol.direction),
        )
