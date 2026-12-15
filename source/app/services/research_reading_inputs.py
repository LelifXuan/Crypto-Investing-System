"""Verify captured inputs against immutable facts and explicit known-time clocks.

Browser availability/error flags describe what the browser received. They are
kept for replay, not promoted to independently verified market availability.
"""

import asyncio
from datetime import datetime

from app.db.models.eventing import EventStore
from app.repositories.research_repository import EVENT_TYPE, _record
from app.schemas.research import (
    CoinGlassEvidenceView,
    ResearchEvidenceView,
    ResearchSeries,
)
from app.schemas.research_calendar import ResearchCalendarView
from app.schemas.research_classic import ResearchClassicClassification
from app.schemas.research_compression_reading import ResearchCompressionReading
from app.schemas.research_divergence_evolution_reading import ResearchDivergenceEvolutionReading
from app.schemas.research_divergence_reading import ResearchDivergenceReading
from app.schemas.research_dynamic_horizons import DynamicHorizonReading
from app.schemas.research_eth_staking import ETHStakingView
from app.schemas.research_eth_withdrawals import ETHWithdrawalView
from app.schemas.research_horizons import ResearchHorizonReading
from app.schemas.research_indicator_context import (
    ResearchIndicatorContextClassification,
)
from app.schemas.research_liquidity import LiquidityMarket, ResearchLiquidityView
from app.schemas.research_macro import ResearchMacroView
from app.schemas.research_macro_reading import ResearchMacroReleaseReading
from app.schemas.research_model_context import ResearchModelContext
from app.schemas.research_observations import ResearchSnapshotObservations
from app.schemas.research_onchain import ResearchOnchainView
from app.schemas.research_participation_reading import ResearchParticipationReading
from app.schemas.research_price import ResearchPriceView
from app.schemas.research_primary_context import ResearchPrimaryContext
from app.services.refresh_jobs import RefreshJobService
from app.services.research_calendar import research_calendar
from app.services.research_capture_pool import capture_inputs
from app.services.research_chart import build_research_chart
from app.services.research_compression_capture import compression_dependencies, verify_compression
from app.services.research_divergence_capture import verify_divergence_context
from app.services.research_divergence_evolution_capture import (
    evolution_dependencies,
    verify_divergence_evolution,
)
from app.services.research_dynamic_horizons import dynamic_reason, dynamic_roles
from app.services.research_eth_staking import ETHStakingService
from app.services.research_eth_withdrawals import ETHWithdrawalService
from app.services.research_liquidity import ResearchLiquidityService
from app.services.research_macro import ResearchMacroService
from app.services.research_macro_capture import (
    macro_dependencies,
    verify_macro_releases,
)
from app.services.research_macro_reading import context_text as macro_context_text
from app.services.research_model_capture import verify_model_context
from app.services.research_observations import ResearchObservationService
from app.services.research_onchain import ResearchOnchainService
from app.services.research_participation_capture import (
    participation_dependencies,
    verify_participation,
)
from app.services.research_reading_rules import historical_dependencies
from app.services.research_supply_schedule import published_schedule
from app.services.research_technical import trend_systems


class ReadingError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def need(condition, code):
    if not condition:
        raise ReadingError("research_reading_" + code)


async def verify_inputs(publications, request, now, *, tenant_id=None):
    if request.output.get("version") in {"research-reading-v27", "research-reading-v28"}:
        from app.services.research_fomc_capture import verify_fomc_inputs

        try:
            return await verify_fomc_inputs(
                publications, request, now, verify_inputs, tenant_id=tenant_id
            )
        except ReadingError:
            raise
        except (ValueError, TypeError, KeyError) as error:
            raise ReadingError("research_reading_fomc_inputs_invalid") from error
    try:
        state = capture_inputs(request)
    except (ValueError, TypeError, KeyError) as exc:
        raise ReadingError("research_reading_capture_pool_invalid") from exc
    output = request.output
    participation_version = output.get("version") == "research-reading-v26"
    compression_version = output.get("version") in {"research-reading-v25", "research-reading-v26"}
    evolution_version = output.get("version") in {
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    divergence_version = output.get("version") in {
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    dynamic_version = output.get("version") in {
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    macro_release_version = output.get("version") in {
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    model_version = output.get("version") in {
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    horizon_version = output.get("version") in {
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    primary_version = output.get("version") in {
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    context_version = output.get("version") in {
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    classic_version = output.get("version") in {
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    momentum_version = output.get("version") in {
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    historical_version = output.get("version") in {
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    temporal_version = output.get("version") in {
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    background_version = output.get("version") in {
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    situation_version = output.get("version") in {
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    flow_version = output.get("version") in {
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    withdrawal_version = output.get("version") in {
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    staking_version = output.get("version") in {
        "research-reading-v8",
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    macro_version = output.get("version") in {
        "research-reading-v7",
        "research-reading-v8",
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    onchain_version = output.get("version") in {
        "research-reading-v6",
        "research-reading-v7",
        "research-reading-v8",
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    calendar_version = output.get("version") in {
        "research-reading-v5",
        "research-reading-v6",
        "research-reading-v7",
        "research-reading-v8",
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    liquidity_version = output.get("version") in {
        "research-reading-v4",
        "research-reading-v5",
        "research-reading-v6",
        "research-reading-v7",
        "research-reading-v8",
        "research-reading-v9",
        "research-reading-v10",
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    need(
        set(state)
        - ({"participation", "participationError"} if participation_version else set())
        - (
            {"compression", "compressionError", "compressionEpisodes", "compressionEpisodeErrors"}
            if compression_version
            else set()
        )
        - ({"divergenceEvolution", "divergenceEvolutionError"} if evolution_version else set())
        - ({"divergences", "divergenceErrors"} if divergence_version else set())
        - ({"classicModels", "classicModelsErrors"} if model_version else set())
        - ({"macroReleases", "macroReleasesError"} if macro_release_version else set())
        == {
            "asset",
            "product",
            "timeframe",
            "data",
            "chart",
            "coinglass",
            "evidence",
            "observations",
            "priceReadError",
            "coinglassError",
            "evidenceError",
            "observationsError",
        }
        | ({"liquidity", "liquidityError"} if liquidity_version else set())
        | ({"calendar", "calendarError"} if calendar_version else set())
        | ({"onchain", "onchainError"} if onchain_version else set())
        | ({"macroContext", "macroContextError"} if macro_version else set())
        | ({"ethStaking", "ethStakingError"} if staking_version else set())
        | ({"ethWithdrawals", "ethWithdrawalsError"} if withdrawal_version else set()),
        # Global forecasts have their own observation schema. They are never
        # included as actual EvidenceFact values or given future-known clocks.
        "input_fields_invalid",
    )
    asset, product = state["asset"], state["product"]
    ResearchSeries(asset=asset, product=product, timeframe=state["timeframe"])
    need(
        all(
            type(state[k]) is bool
            for k in (
                "priceReadError",
                "coinglassError",
                "evidenceError",
                "observationsError",
            )
            + (("liquidityError",) if liquidity_version else ())
            + (("calendarError",) if calendar_version else ())
            + (("onchainError",) if onchain_version else ())
            + (("macroContextError",) if macro_version else ())
            + (("ethStakingError",) if staking_version else ())
            + (("ethWithdrawalsError",) if withdrawal_version else ())
        ),
        "error_flags_invalid",
    )
    data = state["data"]
    need(
        isinstance(data, dict)
        and set(data) == {"product", "generated_at", "prices"}
        and data["product"] == product,
        "workbench_scope_invalid",
    )
    cutoff = datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    need(cutoff.tzinfo is not None and cutoff <= now, "cutoff_not_known")
    need(
        isinstance(data["prices"], list) and len(data["prices"]) == 2,
        "daily_and_4h_required",
    )
    snapshots, price_ids = {}, []
    for raw in data["prices"]:
        need(
            set(raw) == {"series", "status", "snapshot", "trend_systems"},
            "price_view_fields_invalid",
        )
        view = ResearchPriceView.model_validate(raw)
        need(
            view.series.asset == asset and view.series.product == product,
            "price_scope_invalid",
        )
        need(view.series.timeframe not in snapshots, "duplicate_timeframe")
        snapshots[view.series.timeframe] = view.snapshot
        if view.snapshot is None:
            need(
                view.trend_systems is None and view.status != "ready",
                "missing_price_claimed_ready",
            )
            continue
        snap = await publications.snapshot(view.snapshot.snapshot_id, as_of=cutoff)
        need(
            snap is not None and snap == view.snapshot and snap.analysis.series == view.series,
            "price_identity_or_clock_invalid",
        )
        need(
            view.trend_systems == trend_systems(snap.analysis),
            "trend_projection_invalid",
        )
        expected = (
            (int(cutoff.timestamp() * 1000) - 90000) // view.series.duration_ms
        ) * view.series.duration_ms
        need(
            view.status != "ready" or snap.analysis.event_time_ms >= expected,
            "old_price_claimed_ready",
        )
        price_ids.append(snap.snapshot_id)
    need(set(snapshots) == {"1d", "4h"}, "daily_and_4h_required")

    records, attempt_ids, context_ids = [], set(), set()
    macro_fact_ids, forecast_ids = set(), set()
    if state["coinglass"] is not None:
        cg = CoinGlassEvidenceView.model_validate(state["coinglass"])
        need(
            cg.asset == asset
            and len(cg.sources) <= (5 if flow_version else 4)
            and len({s.metric for s in cg.sources}) == len(cg.sources),
            "coinglass_scope_invalid",
        )
        records.extend(s.record for s in cg.sources if s.record)
    if state["evidence"] is not None:
        evidence = ResearchEvidenceView.model_validate(state["evidence"])
        need(
            evidence.asset == asset and len(evidence.records) <= 20,
            "public_scope_invalid",
        )
        records.extend(evidence.records)
        if evidence.supply_schedule:
            async with publications.database.session_factory() as session:
                schedule = await published_schedule(session, as_of=now)
            need(
                asset == "HYPE" and evidence.supply_schedule == schedule,
                "schedule_identity_invalid",
            )
    if state["observations"] is not None:
        bundle = ResearchSnapshotObservations.model_validate(state["observations"])
        need(momentum_version or bundle.momentum is None, "momentum_version_invalid")
        need(classic_version or bundle.classic is None, "classic_version_invalid")
        need(
            context_version or bundle.indicator_context is None,
            "indicator_context_version_invalid",
        )
        if bundle.indicator_context and bundle.indicator_context.daily_snapshot_id is not None:
            need(
                snapshots["1d"] is not None
                and bundle.indicator_context.daily_snapshot_id == snapshots["1d"].snapshot_id,
                "indicator_context_daily_identity_invalid",
            )
        if bundle.classic and bundle.classic.daily_snapshot_id is not None:
            need(
                snapshots["1d"] is not None
                and bundle.classic.daily_snapshot_id == snapshots["1d"].snapshot_id,
                "classic_daily_identity_invalid",
            )
        if bundle.momentum and bundle.momentum.daily_snapshot_id is not None:
            need(
                snapshots["1d"] is not None
                and bundle.momentum.daily_snapshot_id == snapshots["1d"].snapshot_id,
                "momentum_daily_identity_invalid",
            )
        need(horizon_version or bundle.weekly_context is None, "weekly_version_invalid")
        if bundle.weekly_context:
            need(
                snapshots["1d"] is not None
                and bundle.weekly_context.source_snapshot_id == snapshots["1d"].snapshot_id,
                "weekly_daily_identity_invalid",
            )
        context = bundle.condition_context
        if context:
            need(temporal_version, "condition_version_invalid")
            need(
                bundle.as_of == cutoff
                and context.day_snapshot_id
                == (snapshots["1d"].snapshot_id if snapshots["1d"] else None),
                "condition_daily_or_clock_invalid",
            )
        need(
            snapshots["4h"] is not None
            and bundle.snapshot_id == snapshots["4h"].snapshot_id
            and bundle.series.asset == asset
            and bundle.series.product == product
            and bundle.as_of <= cutoff,
            "observations_scope_or_clock_invalid",
        )
        actual = await ResearchObservationService(publications, clock=lambda: now).read(
            asset=asset,
            product=product,
            snapshot_id=bundle.snapshot_id,
            as_of=bundle.as_of,
            include_context=context is not None,
            include_historical=historical_version and bundle.historical_research is not None,
            include_momentum=momentum_version and bundle.momentum is not None,
            include_classic=classic_version and bundle.classic is not None,
            include_indicator_context=context_version and bundle.indicator_context is not None,
            include_horizons=horizon_version and bundle.weekly_context is not None,
            day_snapshot_id=(
                context.day_snapshot_id
                if context
                else bundle.momentum.daily_snapshot_id
                if bundle.momentum
                else bundle.classic.daily_snapshot_id
                if bundle.classic
                else bundle.indicator_context.daily_snapshot_id
                if bundle.indicator_context
                else bundle.weekly_context.source_snapshot_id
                if bundle.weekly_context
                else None
            ),
        )
        need(actual == bundle, "observations_changed")
        if context:
            historical = context.historical
            context_ids.update(
                f.source_snapshot_id for f in (historical.four_hour, historical.daily) if f
            )
            attempt_ids.update(
                i for i in (historical.four_hour_attempt_id, historical.daily_attempt_id) if i
            )
        attempt_ids.update(
            m.publication_attempt_id for m in bundle.metrics if m.publication_attempt_id
        )
        records.extend(r for m in bundle.metrics for r in (m.before, m.after) if r)
        if bundle.flow and bundle.flow.record:
            need(flow_version, "flow_version_invalid")
            records.append(bundle.flow.record)
            if bundle.flow.publication_attempt_id:
                attempt_ids.add(bundle.flow.publication_attempt_id)
    if liquidity_version and state["liquidity"] is not None:
        liquidity = ResearchLiquidityView.model_validate(state["liquidity"])
        need(
            liquidity.asset == asset and liquidity.product == product and liquidity.as_of <= cutoff,
            "liquidity_scope_or_clock_invalid",
        )
        actual = await ResearchLiquidityService(
            publications.database, publications.documents, clock=lambda: now
        ).view(
            LiquidityMarket(asset=asset, product=product),
            RefreshJobService(),
            allow_refresh=False,
            as_of=liquidity.as_of,
        )
        need(actual == liquidity, "liquidity_projection_changed")
        records.extend(source.record for source in liquidity.sources if source.record)
        records.extend(liquidity.persistence.observations)
        attempt_ids.update(source.attempt_id for source in liquidity.sources if source.attempt_id)
    if onchain_version and state["onchain"] is not None:
        onchain = ResearchOnchainView.model_validate(state["onchain"])
        need(
            onchain.asset == asset and onchain.as_of <= cutoff,
            "onchain_scope_or_clock_invalid",
        )
        actual_onchain = await ResearchOnchainService(
            publications.database, publications.documents, clock=lambda: now
        ).view(asset, RefreshJobService(), as_of=onchain.as_of, allow_refresh=False)
        need(actual_onchain == onchain, "onchain_projection_changed")
        records.extend(onchain.records)
        if onchain.publication_attempt_id:
            attempt_ids.add(onchain.publication_attempt_id)
    if staking_version and state["ethStaking"] is not None:
        staking = ETHStakingView.model_validate(state["ethStaking"])
        need(
            staking.asset == asset and staking.as_of <= cutoff,
            "eth_staking_scope_or_clock_invalid",
        )
        actual_staking = await ETHStakingService(
            publications.database, publications.documents, clock=lambda: now
        ).view(asset, RefreshJobService(), as_of=staking.as_of, allow_refresh=False)
        need(actual_staking == staking, "eth_staking_projection_changed")
        records.extend(staking.records)
        if staking.publication_attempt_id:
            attempt_ids.add(staking.publication_attempt_id)
    if withdrawal_version and state["ethWithdrawals"] is not None:
        withdrawals = ETHWithdrawalView.model_validate(state["ethWithdrawals"])
        need(
            withdrawals.asset == asset and withdrawals.as_of <= cutoff,
            "eth_withdrawal_scope_or_clock_invalid",
        )
        actual_withdrawals = await ETHWithdrawalService(
            publications.database, publications.documents, clock=lambda: now
        ).view(asset, RefreshJobService(), as_of=withdrawals.as_of, allow_refresh=False)
        need(actual_withdrawals == withdrawals, "eth_withdrawal_projection_changed")
        records.extend(withdrawals.records)
        if withdrawals.publication_attempt_id:
            attempt_ids.add(withdrawals.publication_attempt_id)
    if macro_version and state["macroContext"] is not None:
        macro = ResearchMacroView.model_validate(state["macroContext"])
        need(
            macro.scope == "GLOBAL" and macro.as_of <= cutoff,
            "macro_scope_or_clock_invalid",
        )
        actual_macro = await ResearchMacroService(
            publications.database, publications.documents, clock=lambda: now
        ).view(RefreshJobService(), as_of=macro.as_of, allow_refresh=False)
        need(actual_macro == macro, "macro_projection_changed")
        for source in macro.sources:
            records.extend(source.facts)
            macro_fact_ids.update(r.fact_id for r in source.facts)
            forecast_ids.update(r.forecast_id for r in source.forecasts)
            if source.publication_attempt_id:
                attempt_ids.add(source.publication_attempt_id)
    expected_macro, macro_text = None, None
    if macro_release_version:
        try:
            expected_macro = await verify_macro_releases(publications, state, cutoff, now)
            macro_text = macro_context_text(state, expected_macro)
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_macro_release_inputs_invalid") from exc
    need(
        len({r.fact_id for r in records}) <= (48 if macro_version else 40),
        "too_many_facts",
    )
    dependencies = historical_dependencies(request)
    historical_ids = set().union(*dependencies.values())
    known_ids, all_ids = (
        set(price_ids) | context_ids | attempt_ids | forecast_ids | historical_ids,
        set(),
    )
    if macro_release_version:
        known_ids.update(set().union(*map(set, macro_dependencies(request).values())))
    if evolution_version:
        try:
            known_ids.update(set().union(*map(set, evolution_dependencies(request).values())))
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_divergence_evolution_inputs_invalid") from exc
    if compression_version:
        try:
            known_ids.update(set().union(*map(set, compression_dependencies(request).values())))
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_compression_inputs_invalid") from exc
    if participation_version:
        try:
            known_ids.update(set().union(*map(set, participation_dependencies(request).values())))
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_participation_inputs_invalid") from exc
    if calendar_version and state["calendar"] is not None:
        calendar = ResearchCalendarView.model_validate(state["calendar"])
        need(calendar.as_of <= cutoff, "calendar_clock_invalid")
        actual_calendar = research_calendar(as_of=calendar.as_of, now=now)
        need(calendar == actual_calendar, "calendar_projection_changed")
        if calendar.status == "schedule_only":
            known_ids.add(calendar.calendar_id)
    async with publications.database.session_factory() as session:
        for record in records:
            row = await session.get(EventStore, record.fact_id)
            need(
                row is not None and row.event_type == EVENT_TYPE and _record(row) == record,
                "fact_identity_invalid",
            )
            need(
                (
                    record.fact.asset == asset
                    or record.fact.asset == "GLOBAL"
                    and record.fact_id in macro_fact_ids
                )
                and max(record.recorded_at, record.fact.available_at, record.fact.event_time)
                <= now,
                "fact_scope_or_clock_invalid",
            )
            all_ids.add(record.fact_id)
            if max(record.recorded_at, record.fact.available_at, record.fact.event_time) <= cutoff:
                known_ids.add(record.fact_id)
    # Chart-only display points/cursor/window are omitted. Preserve exactly the
    # 4H technical selection used by the reading, including manual Fib anchors.
    chart = state["chart"]
    if chart is not None:
        need(
            set(chart) == {"snapshot_id", "input_hash", "series", "technical"},
            "chart_fields_invalid",
        )
        four = snapshots["4h"]
        need(
            four is not None
            and chart["snapshot_id"] == four.snapshot_id
            and chart["input_hash"] == four.analysis.input_hash
            and ResearchSeries.model_validate(chart["series"]) == four.analysis.series,
            "chart_scope_invalid",
        )
        history = await publications.history(four)
        fib = chart.get("technical", {}).get("fibonacci", {})
        anchors = (
            [a["key"] for a in fib.get("anchors", [])] if fib.get("selection") == "manual" else None
        )
        actual_chart = await asyncio.to_thread(build_research_chart, four, history, 20, anchors)
        need(
            actual_chart.technical.model_dump(mode="json") == chart["technical"],
            "chart_projection_invalid",
        )

    need(
        output.get("asset") == asset and output.get("product") == product,
        "output_scope_invalid",
    )
    required = (
        {
            "version",
            "asset",
            "product",
            "regime",
            "title",
            "implication",
            "next",
            "tone",
            "availability",
            "scenarios",
            "reasons",
            "auxiliary",
            "fundingTakeaway",
            "windowStatus",
            "windowRecords",
            "windowSources",
            "inputIds",
            "boundary",
            "evidenceClock",
        }
        | ({"liquidityTakeaway"} if liquidity_version else set())
        | ({"macroTakeaway"} if calendar_version else set())
        | ({"onchainTakeaway"} if onchain_version else set())
        | ({"macroContextTakeaway"} if macro_version else set())
        | ({"ethStakingTakeaway"} if staking_version else set())
        | ({"ethWithdrawalTakeaway"} if withdrawal_version else set())
        | ({"situation"} if situation_version else set())
        | ({"conditionChanges"} if temporal_version else set())
        | ({"scenarioChanges"} if historical_version else set())
        | ({"momentumTakeaway"} if momentum_version else set())
        | ({"classicTakeaway"} if classic_version else set())
        | ({"indicatorContextTakeaway"} if context_version else set())
        | ({"primaryContext"} if primary_version else set())
        | ({"horizonContext"} if horizon_version else set())
        | ({"modelChanges"} if model_version else set())
        | ({"macroReleases"} if macro_release_version else set())
        | ({"divergenceContext"} if divergence_version else set())
        | ({"divergenceEvolutionContext"} if evolution_version else set())
        | ({"compressionContext"} if compression_version else set())
        | ({"participationContext"} if participation_version else set())
    )
    need(
        required <= set(output) and set(output) <= required | {"fundingTakeawayTime", "windowSpan"},
        "output_fields_invalid",
    )
    if macro_release_version:
        try:
            projection = ResearchMacroReleaseReading.model_validate(output["macroReleases"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_macro_release_output_invalid") from exc
        need(projection == expected_macro, "macro_release_output_changed")
        need(
            output["macroTakeaway"] == macro_text["summary"],
            "macro_release_summary_changed",
        )
        need(
            output["macroContextTakeaway"]
            == " ".join(filter(None, (projection.summary, macro_text["policySummary"]))),
            "macro_release_context_summary_changed",
        )
        need(
            isinstance(output["reasons"], list)
            and all(isinstance(r, dict) for r in output["reasons"]),
            "macro_release_reasons_invalid",
        )
        rows = [r for r in output["reasons"] if r.get("id") == "macro_releases"]
        need(len(rows) == bool(macro_text["details"]), "macro_release_reason_missing")
        if rows:
            need(
                rows[0].get("text") == macro_text["details"]
                and rows[0].get("refs") == macro_text["references"]
                and rows[0].get("label") == "宏观公布、所存预期与价格反应",
                "macro_release_reason_changed",
            )
    if model_version:
        try:
            models = ResearchModelContext.model_validate(output["modelChanges"])
            expected_models = await verify_model_context(publications, state, cutoff, now)
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_model_context_invalid") from exc
        need(models == expected_models, "model_output_changed")
        need(
            all(set(row.references) <= known_ids for row in (models.fourHour, models.daily)),
            "model_references_not_known",
        )
    if divergence_version:
        try:
            expected_divergence = await verify_divergence_context(
                publications, state, output["horizonContext"], cutoff, now
            )
            divergence = ResearchDivergenceReading.model_validate(output["divergenceContext"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_divergence_inputs_invalid") from exc
        need(divergence == expected_divergence, "divergence_output_changed")
        rows = [r for r in output["reasons"] if r.get("id") == "divergence"]
        need(len(rows) == bool(divergence.summary), "divergence_reason_missing")
        if rows:
            need(
                rows[0]
                == dict(
                    id="divergence",
                    label="背离、位置与价格验证",
                    text=divergence.summary,
                    refs=list(divergence.references),
                    time=state["data"]["generated_at"],
                ),
                "divergence_reason_changed",
            )
    if evolution_version:
        try:
            expected_evolution = await verify_divergence_evolution(
                publications, state, output["divergenceContext"], cutoff, now
            )
            evolution = ResearchDivergenceEvolutionReading.model_validate(
                output["divergenceEvolutionContext"]
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_divergence_evolution_inputs_invalid") from exc
        need(evolution == expected_evolution, "divergence_evolution_output_changed")
        rows = [r for r in output["reasons"] if r.get("id") == "divergence-evolution"]
        need(len(rows) == bool(evolution.summary), "divergence_evolution_reason_missing")
        if rows:
            need(
                rows[0]
                == dict(
                    id="divergence-evolution",
                    label="周线触位与背离变化",
                    text=evolution.summary,
                    refs=list(evolution.references),
                    time=state["data"]["generated_at"],
                ),
                "divergence_evolution_reason_changed",
            )
    if compression_version:
        try:
            expected_compression = await verify_compression(
                publications, state, cutoff, now, tenant_id=tenant_id
            )
            compression = ResearchCompressionReading.model_validate(output["compressionContext"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_compression_inputs_invalid") from exc
        need(compression == expected_compression, "compression_output_changed")
        rows = [r for r in output["reasons"] if r.get("id") == "compression"]
        need(len(rows) == 1, "compression_reason_missing")
        need(
            rows[0]
            == dict(
                id="compression",
                label="区间、波动、成交与冻结箱体",
                text=compression.summary,
                refs=list(compression.references),
                time=state["data"]["generated_at"],
            ),
            "compression_reason_changed",
        )
    if participation_version:
        try:
            expected_participation = await verify_participation(publications, request, now)
            participation = ResearchParticipationReading.model_validate(
                output["participationContext"]
            )
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise ReadingError("research_reading_participation_inputs_invalid") from exc
        need(participation == expected_participation, "participation_output_changed")
        rows = [row for row in output["reasons"] if row.get("id") == "participation"]
        need(len(rows) == 1, "participation_reason_missing")
        need(
            rows[0]
            == dict(
                id="participation",
                label="同价格锚点的量能比较",
                text=participation.summary,
                refs=list(participation.references),
                time=state["data"]["generated_at"],
            ),
            "participation_reason_changed",
        )
    if primary_version:
        try:
            primary = ResearchPrimaryContext.model_validate(output["primaryContext"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_primary_context_invalid") from exc
        need(
            primary.availability
            == ("current" if output.get("availability") == "published" else "unavailable"),
            "primary_context_availability_invalid",
        )
        for timeframe, context in (("4h", primary.fourHour), ("1d", primary.daily)):
            view = next(p for p in state["data"]["prices"] if p["series"]["timeframe"] == timeframe)
            systems = view.get("trend_systems") or {}
            current = (
                systems.get("formula_version")
                in {"ema-vegas-arrangement-v3", "ema-vegas-arrangement-v4"}
                and systems.get("confirmation_basis") == "period_complete_arrangement"
                and systems.get("history_contiguous") is True
            )
            directions = {
                "bullish_alignment": "up",
                "bearish_alignment": "down",
                "mixed": "mixed",
            }
            for family in ("ema", "vegas"):
                expected = (
                    directions.get(systems.get(family + "_direction"), "unknown")
                    if (current and systems.get(family + "_maturity") == "ready")
                    else "unknown"
                )
                need(
                    getattr(context, family) == expected,
                    "primary_context_projection_invalid",
                )
        if primary.paths is not None:
            need(
                [p.side for p in primary.paths] == ["long", "short"]
                and isinstance(output.get("scenarios"), list)
                and len(output["scenarios"]) == 2
                and all(
                    {"side": scenario["side"], **scenario.get("research", {})}
                    == path.model_dump(mode="json")
                    for scenario, path in zip(output["scenarios"], primary.paths, strict=True)
                ),
                "primary_context_paths_invalid",
            )
    if horizon_version:
        try:
            horizon = (
                DynamicHorizonReading if dynamic_version else ResearchHorizonReading
            ).model_validate(output["horizonContext"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ReadingError("research_reading_horizon_context_invalid") from exc
        need(
            [r.timeframe for r in horizon.rows] == ["1w", "1d", "4h"],
            "horizon_periods_invalid",
        )
        bundle = (
            ResearchSnapshotObservations.model_validate(state["observations"])
            if state.get("observations")
            else None
        )
        week = bundle.weekly_context if bundle else None
        available = output.get("availability") == "published"
        weekly_known = (
            available
            and not state.get("observationsError")
            and week is not None
            and week.status == "ready"
            and bundle.as_of == cutoff
        )
        directions = [
            (week.ema_direction, week.vegas_direction) if weekly_known else ("unknown", "unknown")
        ]
        for frame in (primary.daily, primary.fourHour):
            directions.append((frame.ema, frame.vegas) if available else ("unknown", "unknown"))
        known = {"up", "down"}
        primary_direction = (
            directions[0][0]
            if directions[0][0] in known
            else directions[1][0]
            if directions[1][0] in known
            else "unknown"
        )
        to_side = {"up": "long", "down": "short", "unknown": "unknown"}
        tactical_direction = (
            directions[1][0]
            if directions[1][0] in known
            and primary_direction in known
            and directions[1][0] != primary_direction
            else "unknown"
        )
        expected_rows = []
        canonical_rows = []
        for index, (row, (direction, vegas)) in enumerate(
            zip(horizon.rows, directions, strict=True)
        ):
            expected_filter = (
                "no_short" if vegas == "up" else "no_long" if vegas == "down" else "none"
            )
            expected_side = (
                primary.focus
                if index == 2 and primary.focus in {"long", "short"}
                else to_side.get(direction, "unknown")
            )
            blocked = (
                expected_side == "long"
                and expected_filter == "no_long"
                or expected_side == "short"
                and expected_filter == "no_short"
            )
            need(
                (row.direction, row.vegas, row.filter, row.blocked, row.pathSide)
                == (direction, vegas, expected_filter, blocked, expected_side),
                "horizon_projection_invalid",
            )
            expected_rows.append(blocked)
            canonical_rows.append(
                dict(
                    timeframe=row.timeframe,
                    direction=direction,
                    vegas=vegas,
                    pathSide=expected_side,
                    blocked=blocked,
                )
            )
            if dynamic_version:
                view = state["data"]["prices"][1 if index == 2 else 0] if index else None
                if index:
                    view = next(
                        p
                        for p in state["data"]["prices"]
                        if p["series"]["timeframe"] == ("1d" if index == 1 else "4h")
                    )
                expected_time = (
                    week.event_time_ms
                    if not index and weekly_known
                    else None
                    if not index
                    else (view.get("snapshot") or {}).get("analysis", {}).get("event_time_ms")
                )
                need(row.eventTime == expected_time, "dynamic_horizon_clock_invalid")
        if dynamic_version:
            expected_roles = dynamic_roles(canonical_rows)
            actual_roles = {
                key: getattr(horizon, key)
                for key in (
                    "version",
                    "title",
                    "regime",
                    "primaryTimeframe",
                    "tacticalTimeframe",
                    "primarySide",
                    "tacticalSide",
                )
            }
            actual_roles["rows"] = [
                {key: getattr(row, key) for key in ("role", "motionBlocked", "pathLabel", "title")}
                for row in horizon.rows
            ]
            need(actual_roles == expected_roles, "dynamic_horizon_projection_invalid")
            role_reasons = (
                [
                    r
                    for r in output["reasons"]
                    if isinstance(r, dict) and r.get("id") == "horizon_hierarchy"
                ]
                if isinstance(output.get("reasons"), list)
                else []
            )
            need(
                len(role_reasons) == (1 if available else 0),
                "dynamic_horizon_reason_invalid",
            )
            if available:
                need(
                    role_reasons[0].get("text") == dynamic_reason(expected_roles, canonical_rows)
                    and role_reasons[0].get("label") == "交易级别与主次"
                    and role_reasons[0].get("time") == state["data"]["generated_at"],
                    "dynamic_horizon_reason_invalid",
                )
        else:
            expected_primary = (
                "unknown"
                if expected_rows[0 if directions[0][0] in known else 1]
                else to_side[primary_direction]
            )
            expected_tactical = "unknown" if expected_rows[1] else to_side[tactical_direction]
            need(
                horizon.primarySide == expected_primary
                and horizon.tacticalSide == expected_tactical,
                "horizon_roles_invalid",
            )
    if temporal_version:
        delta = output["conditionChanges"]
        need(
            isinstance(delta, dict)
            and delta.get("version") == "closed-price-transition-v1"
            and delta.get("scope") == "closed_price_conditions_only"
            and delta.get("status") in {"unavailable", "comparable", "four_hour_only"},
            "condition_output_invalid",
        )
    if historical_version:
        changes = output["scenarioChanges"]
        need(
            isinstance(changes, dict)
            and changes.get("version") == "research-scenario-transition-v1"
            and changes.get("scope") == "same_rules_known_inputs_not_saved_decision"
            and changes.get("status") in {"unavailable", "comparable", "partial"}
            and isinstance(changes.get("references"), list)
            and set(changes["references"]) <= known_ids,
            "scenario_transition_invalid",
        )
    if situation_version:
        situation = output["situation"]
        need(
            isinstance(situation, dict)
            and set(situation)
            == {
                "version",
                "availability",
                "id",
                "title",
                "explanation",
                "next",
                "support",
                "conflicts",
                "alternatives",
                "groups",
                "boundary",
            }
            | ({"nextCheck"} if background_version else set())
            and situation.get("version")
            == (
                "research-situations-v5"
                if context_version
                else "research-situations-v4"
                if classic_version
                else "research-situations-v3"
                if momentum_version
                else "research-situations-v2"
                if background_version
                else "research-situations-v1"
            )
            and situation.get("availability")
            == {
                "published": "current",
                "last_known": "stale",
                "missing": "missing",
                "unverified": "unverified",
            }.get(output.get("availability"))
            and isinstance(situation.get("groups"), dict)
            and set(situation["groups"])
            == {
                "trend",
                "structure",
                "flow",
                "activity",
                "volatility",
                "costs",
                "liquidation",
                "position",
            }
            | ({"background"} if background_version else set())
            | ({"momentum"} if momentum_version else set())
            | ({"classic"} if classic_version else set())
            | ({"indicatorContext"} if context_version else set())
            and all(
                isinstance(situation.get(key), str) and len(situation[key]) <= 3000
                for key in ("id", "title", "explanation", "next", "boundary")
            )
            and all(
                isinstance(situation.get(key), list)
                and len(situation[key]) <= 16
                and all(isinstance(text, str) and len(text) <= 3000 for text in situation[key])
                for key in ("support", "conflicts", "alternatives")
            ),
            "situation_output_invalid",
        )
        if classic_version:
            try:
                ResearchClassicClassification.model_validate(situation["groups"]["classic"])
            except (ValueError, TypeError, KeyError) as exc:
                raise ReadingError("research_reading_classic_output_invalid") from exc
        if context_version:
            try:
                ResearchIndicatorContextClassification.model_validate(
                    situation["groups"]["indicatorContext"]
                )
            except (ValueError, TypeError, KeyError) as exc:
                raise ReadingError("research_reading_indicator_context_output_invalid") from exc
        if momentum_version:
            momentum = situation["groups"]["momentum"]
            keys = {
                "rsiZone",
                "rsiChange",
                "macdLine",
                "macdHistogram",
                "macdMotion",
                "bollPosition",
                "bandwidthMotion",
            }
            need(
                isinstance(momentum, dict)
                and set(momentum)
                == {"version", "state", "fourHour", "daily", "priceChange", "summary"}
                and momentum.get("version") == "research-momentum-classification-v1"
                and momentum.get("state") in {"observed", "unknown"}
                and momentum.get("priceChange") in {"up", "down", "flat", "unknown"}
                and isinstance(momentum.get("summary"), str)
                and len(momentum["summary"]) <= 3000
                and all(
                    isinstance(momentum.get(period), dict)
                    and set(momentum[period]) == keys
                    and all(isinstance(v, str) and len(v) <= 64 for v in momentum[period].values())
                    for period in ("fourHour", "daily")
                ),
                "momentum_output_invalid",
            )
        if background_version:
            check = situation.get("nextCheck")
            background = situation["groups"]["background"]
            need(
                isinstance(check, dict)
                and set(check) == {"kind", "text"}
                and check.get("kind")
                in (
                    {"data", "structure", "event", "participation"}
                    | ({"structure_and_participation"} if primary_version else set())
                )
                and isinstance(check.get("text"), str)
                and len(check["text"]) <= 3000
                and isinstance(background, dict)
                and set(background)
                == {
                    "etf",
                    "calendar",
                    "liquidity",
                    "onchain",
                    "staking",
                    "withdrawals",
                    "supplyPlan",
                    "buyback",
                    "macro",
                    "vegas",
                    "fibonacci",
                }
                and all(
                    isinstance(group, dict) and isinstance(group.get("state"), str)
                    for group in background.values()
                ),
                "situation_background_invalid",
            )
    need(
        all(
            isinstance(output[k], str) and len(output[k]) <= 3000
            for k in ("title", "implication", "next", "boundary", "evidenceClock")
            + (("liquidityTakeaway",) if liquidity_version else ())
            + (("macroTakeaway",) if calendar_version else ())
            + (("onchainTakeaway",) if onchain_version else ())
            + (("macroContextTakeaway",) if macro_version else ())
            + (("ethStakingTakeaway",) if staking_version else ())
            + (("ethWithdrawalTakeaway",) if withdrawal_version else ())
            + (("momentumTakeaway",) if momentum_version else ())
            + (("classicTakeaway",) if classic_version else ())
        ),
        "output_text_invalid",
    )
    need(
        isinstance(output["inputIds"], list)
        and len(output["inputIds"])
        <= (
            337
            if participation_version
            else 326
            if compression_version
            else 320
            if historical_version
            else 128
            if macro_version
            else 64
            if onchain_version
            else 49
            if calendar_version
            else 48
            if liquidity_version
            else 42
        )
        and set(output["inputIds"]) <= known_ids,
        "output_references_not_known",
    )
    need(
        isinstance(output["reasons"], list)
        and len(output["reasons"])
        <= (
            39
            if participation_version
            else 38
            if compression_version
            else 37
            if evolution_version
            else 36
            if divergence_version
            else 35
            if horizon_version
            else 34
            if primary_version
            else 30
        ),
        "reasons_invalid",
    )
    for reason in output["reasons"]:
        need(
            isinstance(reason, dict)
            and isinstance(reason.get("refs"), list)
            and set(reason["refs"]) <= known_ids,
            "reason_references_not_known",
        )
        need(
            all(
                isinstance(reason.get(k), str)
                and len(reason[k])
                <= (
                    16000
                    if (
                        evolution_version
                        and reason.get("id") == "divergence-evolution"
                        or compression_version
                        and reason.get("id") == "compression"
                        or participation_version
                        and reason.get("id") == "participation"
                    )
                    and k == "text"
                    else 3000
                )
                for k in ("id", "label", "text")
            ),
            "reason_text_invalid",
        )
    need(
        isinstance(output["scenarios"], list)
        and [s.get("side") for s in output["scenarios"]] == ["long", "short"],
        "scenarios_invalid",
    )
    for scenario in output["scenarios"]:
        need(
            all(
                isinstance(scenario.get(k), str) and len(scenario[k]) <= 3000
                for k in ("status", "label", "next", "invalidationText", "relation")
            ),
            "scenario_text_invalid",
        )
    return asset, product, cutoff, tuple(price_ids), tuple(sorted(all_ids))
