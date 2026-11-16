"""Bounded observation supplement to an explicit publication and known-time read."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.repositories.research_observations import bucket_record, published_capture
from app.repositories.research_repository import ResearchRepository
from app.schemas.research_observations import (
    ClosedPriceWindow,
    MetricWindow,
    ResearchSnapshotObservations,
)
from app.services.research_classic import build_classic_inputs
from app.services.research_flow import read_flow
from app.services.research_historical_inputs import build_historical_research
from app.services.research_horizons import read_weekly_context
from app.services.research_indicator_context import build_indicator_context_inputs
from app.services.research_input_scope import input_scope
from app.services.research_momentum import build_momentum_inputs
from app.services.research_structure_observations import structural_retests
from app.services.research_temporal import ConditionContextError, build_condition_context

UTC = timezone.utc
CONTRACTS = {
    "oi": ("aggregate_oi_usd_4h", "USD", "provider_aggregate"),
    "funding": ("okx_funding_rate_4h", "percentage_points", "OKX_USDT_SWAP"),
    "liquidation": ("selected_venues_liquidation_usd_4h", "USD", "Binance,OKX,Bybit"),
}


class ResearchObservationError(ValueError):
    def __init__(self, code, status=503):
        super().__init__(code)
        self.status = status


def supported(value):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("research_window_numeric_invalid")
    digits = value.as_tuple()
    if len(digits.digits) > 64 or abs(digits.exponent) > 64:
        raise ValueError("research_window_numeric_outside_precision")
    return value


def changes(before, after, *, relative=True):
    before, after = supported(before), supported(after)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 256, ROUND_HALF_EVEN
        delta = after - before
        percent = (
            (delta / before * 100).quantize(Decimal("0.000001"))
            if relative and before != 0
            else None
        )
    return delta, percent


def price_window(analysis, bars):
    after = bars[-1]
    if after.close != analysis.close or after.ts_open != analysis.last_open_ms:
        raise ValueError("research_window_price_input_mismatch")
    base = dict(to_close_ms=analysis.event_time_ms, after_close=after.close)
    if len(bars) < 2:
        return ClosedPriceWindow(**base, status="insufficient_history")
    before = bars[-2]
    base.update(
        from_close_ms=before.ts_open + analysis.series.duration_ms, before_close=before.close
    )
    if after.ts_open - before.ts_open != analysis.series.duration_ms:
        return ClosedPriceWindow(**base, status="noncontiguous")
    delta, percent = changes(before.close, after.close)
    return ClosedPriceWindow(**base, status="paired", delta=delta, percent_change=percent)


def metric_window(slot, before, after, availability, from_ms, to_ms):
    name, unit, scope = CONTRACTS[slot]
    data = dict(slot=slot, before=before, after=after, availability=availability, change_unit=unit)
    if to_ms - from_ms != 14_400_000:
        return MetricWindow(
            **data, status="missing_bucket", error_code="research_window_noncontiguous"
        )
    for record, expected_ms in ((before, from_ms), (after, to_ms)):
        if record is None:
            continue
        fact = record.fact
        if (
            (fact.metric, fact.unit, fact.metadata.get("scope")) != (name, unit, scope)
            or fact.metadata.get("interval") != "4h"
            or fact.metadata.get("bar_close_ms") != expected_ms
            or fact.metadata.get("bar_open_ms") != expected_ms - 14_400_000
            or fact.formula_version != "coinglass-v4-reported-v1"
            or fact.quality != "reported"
            or (slot == "funding" and fact.metadata.get("settlement_payment") is not False)
        ):
            return MetricWindow(**data, status="scope_mismatch")
    if not before or not after:
        return MetricWindow(**data, status="missing_bucket")
    if slot == "liquidation":
        # Keep the sides independent in the original facts; total delta only
        # describes already-reported liquidations in two closed intervals.
        with localcontext() as ctx:
            ctx.prec = 256
            quantities = []
            for record in (before, after):
                values = record.fact.values
                long = supported(values.get("aggregated_long_liquidation_usd"))
                short = supported(values.get("aggregated_short_liquidation_usd"))
                if min(long, short) < 0:
                    raise ValueError("research_window_negative_liquidation")
                quantities.append(long + short)
    else:
        quantities = [supported(record.fact.values.get("close")) for record in (before, after)]
        if slot == "oi" and min(quantities) < 0:
            raise ValueError("research_window_negative_oi")
    delta, percent = changes(*quantities, relative=slot != "funding")
    return MetricWindow(**data, status="paired", delta=delta, percent_change=percent)


def source_availability(attempt, event_at, as_of):
    if not attempt:
        return "not_observed"
    if attempt.get("status") == "source_unavailable":
        return "source_unavailable"
    try:
        checked = datetime.fromisoformat(attempt["checked_at"])
        if checked.tzinfo is None or checked.utcoffset() is None or checked > as_of:
            raise ValueError("invalid_source_clock")
        expected = ((int(as_of.timestamp()) - 90) // 14400) * 14400
        if event_at.timestamp() < expected:
            return "stale"
        return (
            "ready"
            if attempt["status"] == "ready" and as_of - checked < timedelta(minutes=15)
            else "stale"
        )
    except (KeyError, TypeError, ValueError):
        return "not_observed"


class ResearchObservationService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(UTC))

    async def read(
        self,
        *,
        asset,
        product,
        snapshot_id,
        as_of,
        include_context=False,
        day_snapshot_id=None,
        include_historical=False,
        include_momentum=False,
        include_classic=False,
        include_indicator_context=False,
        include_horizons=False,
    ):
        if include_historical and not include_context:
            raise ResearchObservationError("research_historical_context_required", 422)
        if day_snapshot_id and not (
            include_context
            or include_momentum
            or include_classic
            or include_indicator_context
            or include_horizons
        ):
            raise ResearchObservationError("research_condition_flag_required", 422)
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ResearchObservationError("research_observation_aware_cutoff_required", 422)
        as_of = as_of.astimezone(UTC)
        if as_of > self.clock():
            raise ResearchObservationError("research_observation_cutoff_in_future", 422)
        publications = input_scope(self.publications)
        try:
            snapshot = await publications.snapshot(snapshot_id, as_of=as_of)
            if snapshot is None:
                raise ResearchObservationError("research_observation_snapshot_not_known", 404)
            series = snapshot.analysis.series
            if (series.asset, series.product, series.timeframe) != (asset, product, "4h"):
                raise ResearchObservationError("research_observation_market_mismatch", 422)
            history = await publications.history(snapshot)
            analysis = snapshot.analysis
            bars = [
                b
                for b in history.candles
                if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms
            ]
            price = price_window(analysis, bars)
            retests = await asyncio.to_thread(structural_retests, analysis, bars)
        except ResearchObservationError:
            raise
        except (ValueError, TypeError, OSError) as exc:
            raise ResearchObservationError("research_observation_price_input_invalid") from exc
        metrics = []
        flow = None
        if price.status == "paired":
            # These are exact market buckets at the current KNOWN cutoff, not
            # historical knowledge cutoffs; backfilled facts remain visible only
            # after their actual first read and recording.
            from_at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=price.from_close_ms)
            to_at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=price.to_close_ms)
            async with publications.database.session_factory() as session:
                for slot, (name, unit, _) in CONTRACTS.items():
                    before = after = None
                    try:
                        capture = await published_capture(
                            session, asset=asset, slot=slot, metric=name, as_of=as_of
                        )
                        if capture is None:
                            metrics.append(
                                MetricWindow(
                                    slot=slot,
                                    availability="not_observed",
                                    status="publication_unavailable",
                                    change_unit=unit,
                                )
                            )
                            continue
                        before = await bucket_record(
                            session,
                            capture=capture,
                            asset=asset,
                            metric=name,
                            event_at=from_at,
                            as_of=as_of,
                        )
                        after = await bucket_record(
                            session,
                            capture=capture,
                            asset=asset,
                            metric=name,
                            event_at=to_at,
                            as_of=as_of,
                        )
                        attempt = await ResearchRepository(session).source_attempt_as_of(
                            f"coinglass:{asset}:{slot}", as_of=as_of
                        )
                        availability = (
                            "stale"
                            if capture["degraded"]
                            else source_availability(attempt, to_at, as_of)
                        )
                        metric = metric_window(
                            slot,
                            before,
                            after,
                            availability,
                            price.from_close_ms,
                            price.to_close_ms,
                        )
                        metric = metric.model_copy(
                            update={
                                "publication_attempt_id": capture["attempt_id"],
                                "observed_at": capture["recorded_at"],
                            }
                        )
                    except (ValueError, TypeError, KeyError):
                        metric = MetricWindow(
                            slot=slot,
                            before=before,
                            after=after,
                            availability="not_observed",
                            status="invalid_fact",
                            change_unit=unit,
                            error_code="research_window_fact_invalid",
                        )
                    metrics.append(metric)
                flow = await read_flow(
                    session, asset=asset, from_at=from_at, to_at=to_at, as_of=as_of
                )
        ids = [r.fact_id for m in metrics for r in (m.before, m.after) if r is not None]
        if flow and flow.record:
            ids.append(flow.record.fact_id)
        context = None
        if include_context:
            try:
                context = await build_condition_context(
                    publications,
                    snapshot,
                    history,
                    price,
                    as_of=as_of,
                    day_snapshot_id=day_snapshot_id,
                )
            except ConditionContextError as exc:
                raise ResearchObservationError(str(exc), exc.status) from exc
            except (ValueError, TypeError, OSError) as exc:
                raise ResearchObservationError("research_condition_input_invalid") from exc
        historical = None
        classic = None
        if include_classic:
            try:
                classic = await build_classic_inputs(
                    publications,
                    snapshot,
                    history,
                    as_of=as_of,
                    day_snapshot_id=day_snapshot_id,
                )
            except (ValueError, TypeError, OSError) as exc:
                status = 422 if str(exc) == "research_classic_daily_market_mismatch" else 503
                raise ResearchObservationError("research_classic_input_invalid", status) from exc
        momentum = None
        if include_momentum:
            try:
                momentum = await build_momentum_inputs(
                    publications,
                    snapshot,
                    history,
                    as_of=as_of,
                    day_snapshot_id=day_snapshot_id,
                )
            except (ValueError, TypeError, OSError) as exc:
                status = 422 if str(exc) == "research_momentum_daily_market_mismatch" else 503
                raise ResearchObservationError("research_momentum_input_invalid", status) from exc
        indicator_context = None
        if include_indicator_context:
            try:
                indicator_context = await build_indicator_context_inputs(
                    publications,
                    snapshot,
                    history,
                    as_of=as_of,
                    day_snapshot_id=day_snapshot_id,
                )
            except (ValueError, TypeError, OSError) as exc:
                status = 422 if str(exc) == "research_indicator_daily_market_mismatch" else 503
                raise ResearchObservationError(
                    "research_indicator_context_input_invalid", status
                ) from exc
        weekly = None
        if include_horizons:
            try:
                weekly = await read_weekly_context(
                    publications, snapshot, day_snapshot_id=day_snapshot_id, as_of=as_of
                )
            except (ValueError, TypeError, OSError) as exc:
                status = 422 if str(exc) == "research_weekly_daily_market_mismatch" else 503
                raise ResearchObservationError("research_weekly_input_invalid", status) from exc
        if include_historical:
            historical = await build_historical_research(
                publications,
                snapshot,
                history,
                context,
                now=self.clock(),
                include_momentum=include_momentum,
                include_classic=include_classic,
                include_indicator_context=include_indicator_context,
                include_horizons=include_horizons,
            )
        return ResearchSnapshotObservations(
            snapshot_id=snapshot.snapshot_id,
            input_hash=analysis.input_hash,
            series=series,
            as_of=as_of,
            price=price,
            retests=retests,
            metrics=metrics,
            fact_ids=tuple(dict.fromkeys(ids)),
            flow=flow,
            condition_context=context,
            momentum=momentum,
            classic=classic,
            indicator_context=indicator_context,
            weekly_context=weekly,
            historical_research=historical,
        )
