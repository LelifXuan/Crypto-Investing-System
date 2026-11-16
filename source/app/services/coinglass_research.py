"""Independent paid-source publication and LKG reads, with no trading authority."""

import logging
from datetime import datetime, timedelta, timezone
from functools import cache

from app.core.db import DatabaseManager
from app.integrations.coinglass_research import ETF_NAMES, CoinGlassResearchClient
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_observations import captured_records, published_capture
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import CoinGlassEvidenceView, CoinGlassSourceView, ResearchHistory
from app.services.refresh_jobs import RefreshJobService
from app.services.research_participation_publisher import publish_participation

logger = logging.getLogger("uvicorn.error")
METRICS = {
    "oi": "aggregate_oi_usd_4h",
    "funding": "okx_funding_rate_4h",
    "liquidation": "selected_venues_liquidation_usd_4h",
    "etf": "etf_net_flow_daily",
    "flow": "okx_spot_swap_flow_4h",
}


def metrics_for(asset):
    if asset not in {"BTC", "ETH", "HYPE", "OKB"}:
        raise ValueError("unsupported_research_asset")
    # HYPE's fixed unlock calendar is supplied locally, not by a paid endpoint.
    return ("oi", "funding", "liquidation") + (("etf",) if asset in ETF_NAMES else ()) + ("flow",)


def source_due(kind, prior, now):
    """A single scheduling rule for browser and collector; missing is never zero."""
    if not isinstance(prior, dict) or prior.get("status") not in {"ready", "source_unavailable"}:
        return True
    try:
        checked = datetime.fromisoformat(prior["checked_at"])
        if checked.tzinfo is None or checked.utcoffset() is None or checked > now:
            return True
    except (ValueError, TypeError, KeyError):
        return True
    if prior.get("status") == "source_unavailable":
        code = prior.get("error_code")
        if code == "coinglass_endpoint_not_entitled":
            return False  # Only an explicit force retry may reconsider permissions.
        minutes = (
            60
            if code == "coinglass_authentication_failed"
            else 30
            if code == "coinglass_rate_limited"
            else 5
        )
        return now - checked >= timedelta(minutes=minutes)
    ttl = timedelta(hours=6) if kind == "etf" else timedelta(minutes=15)
    if now - checked >= ttl:
        return True
    if kind != "etf":
        # A just-closed 4H bucket is due after the provider's 90s allowance,
        # even if the preceding successful check has not exhausted its TTL.
        boundary = now.replace(hour=now.hour // 4 * 4, minute=0, second=0, microsecond=0)
        publish_after = boundary + timedelta(seconds=90)
        return checked < publish_after <= now
    return False


@cache
def shared_coinglass_research():
    """REST and unattended collection must share the same rate-limited client."""
    from app.core.db import db_manager
    from app.core.paths import app_paths
    from app.repositories.research_documents import ResearchDocumentStore

    return CoinGlassResearchService(
        db_manager,
        CoinGlassResearchClient(
            documents=ResearchDocumentStore(app_paths.data_dir / "research" / "documents")
        ),
    )


class CoinGlassResearchService:
    def __init__(
        self,
        database: DatabaseManager,
        client: CoinGlassResearchClient | None = None,
        *,
        clock=None,
    ):
        self.database, self.client = database, client
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @property
    def independent_participation(self):
        return (
            getattr(self.client, "participation_version", None) == "reported-okx-participation-v1"
        )

    async def participation_priors(self, asset, repository, *, now):
        return {
            kind: await repository.source_attempt_as_of(
                f"coinglass:{asset}:participation:{kind}", as_of=now
            )
            for kind in ("spot", "swap", "oi")
        }

    async def due_metrics(self, asset):
        kinds = metrics_for(asset)
        if self.client is None or not self.client.configured:
            return ()
        now, due = self.clock(), []
        async with self.database.session_factory() as session:
            repository = ResearchRepository(session)
            for kind in kinds:
                prior = await repository.source_attempt_as_of(
                    f"coinglass:{asset}:{kind}", as_of=now
                )
                if kind == "flow" and self.independent_participation:
                    individual = await self.participation_priors(asset, repository, now=now)
                    is_due = any(source_due(k, v, now) for k, v in individual.items())
                else:
                    is_due = source_due(kind, prior, now)
                if is_due:
                    due.append(kind)
        return tuple(due)

    async def sync(self, asset: str, *, force: bool = False, only_due: bool = False) -> dict:
        if self.client is None:
            raise ResearchSourceError("coinglass_client_not_configured")
        results = {}
        for metric in metrics_for(asset):
            source = f"coinglass:{asset}:{metric}"
            participation_prior = None
            if metric == "flow" and self.independent_participation:
                async with self.database.session_factory() as session:
                    repository = ResearchRepository(session)
                    now = self.clock()
                    prior = await repository.source_attempt_as_of(source, as_of=now)
                    participation_prior = await self.participation_priors(
                        asset, repository, now=now
                    )
                if (
                    not force
                    and only_due
                    and prior is not None
                    and not any(source_due(k, v, now) for k, v in participation_prior.items())
                ):
                    results[metric] = prior
                    continue
            elif not force:
                async with self.database.session_factory() as session:
                    prior = await ResearchRepository(session).source_attempt_as_of(
                        source, as_of=self.clock()
                    )
                if (
                    prior
                    and prior.get("status") == "source_unavailable"
                    and prior.get("error_code") == "coinglass_endpoint_not_entitled"
                ):
                    results[metric] = prior
                    continue
                if only_due and not source_due(metric, prior, self.clock()):
                    results[metric] = prior
                    continue
            participation = None
            try:
                options = (
                    {"participation_prior": participation_prior, "force": force}
                    if participation_prior is not None
                    else {}
                )
                facts, provenance = await self.client.fetch(asset, metric, **options)
                participation = provenance.get("participation_publications")
                provenance = {
                    k: v for k, v in provenance.items() if k != "participation_publications"
                }
                at = self.clock()
                async with self.database.writer_session() as session:
                    repository = ResearchRepository(session)
                    ids = [
                        (await repository.append_fact(fact, recorded_at=at)).fact_id
                        for fact in facts
                    ]
                    result = {
                        "status": "ready",
                        "checked_at": at.isoformat(),
                        "error_code": None,
                        "fact_count": len(facts),
                        "fact_ids": ids,
                        **provenance,
                    }
                    await repository.append_source_attempt(source, result, at=at)
                logger.info(
                    "coinglass published asset=%s metric=%s facts=%d", asset, metric, len(facts)
                )
            except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
                participation = getattr(exc, "participation_publications", participation)
                at = self.clock()
                code = (
                    str(exc)
                    if isinstance(exc, (ResearchSourceError, ResearchArchiveError))
                    else "research_archive_unavailable"
                    if isinstance(exc, OSError)
                    else "coinglass_response_schema_invalid"
                )
                result = {
                    "status": "source_unavailable",
                    "checked_at": at.isoformat(),
                    "error_code": code,
                    "fact_count": None,
                    "archive_document_hashes": getattr(exc, "archive_document_hashes", []),
                }
                async with self.database.writer_session() as session:
                    await ResearchRepository(session).append_source_attempt(source, result, at=at)
                logger.warning(
                    "coinglass unavailable asset=%s metric=%s code=%s", asset, metric, code
                )
            finally:
                # Legacy fact writes are a separate transaction. Their rollback
                # must not discard the already captured independent markets.
                if participation is not None:
                    await publish_participation(
                        self.database, asset, participation, clock=self.clock
                    )
            results[metric] = result
        return {"cache_key": f"research-coinglass:{asset}", "sources": results}

    def refresh(
        self, asset: str, jobs: RefreshJobService, *, force: bool = False, only_due: bool = False
    ):
        metrics_for(asset)
        return jobs.enqueue(
            scope="research_coinglass",
            dedupe_key=f"research:coinglass:{asset}",
            operation=lambda: self.sync(asset, force=force, only_due=only_due),
        )

    async def view(
        self, asset: str, jobs: RefreshJobService, *, as_of=None, allow_refresh=True
    ) -> CoinGlassEvidenceView:
        actual_now = ResearchHistory.aware_utc(self.clock())
        now = ResearchHistory.aware_utc(as_of) if as_of is not None else actual_now
        if now > actual_now:
            raise ValueError("coinglass_cutoff_not_known")
        configured = self.client is not None and self.client.configured
        views = []
        needs_refresh = False
        repair_reference = False
        for kind in metrics_for(asset):
            name = METRICS[kind]
            async with self.database.session_factory() as session:
                repository = ResearchRepository(session)
                reference_error = None
                try:
                    capture = await published_capture(
                        session, asset=asset, slot=kind, metric=name, as_of=now
                    )
                    if capture:
                        if capture["degraded"]:
                            reference_error = "research_capture_reference_invalid"
                        records = await captured_records(
                            session, capture=capture, asset=asset, metric=name, as_of=now
                        )
                    else:
                        records = await repository.latest_metrics(
                            asset=asset, source="coinglass", metrics=(name,), as_of=now
                        )
                        reference_error = "research_capture_reference_missing"
                except (ValueError, TypeError, KeyError):
                    records = []
                    reference_error = "research_capture_reference_invalid"
                attempt = await repository.source_attempt_as_of(
                    f"coinglass:{asset}:{kind}", as_of=now
                )
            record = records[0] if records else None
            error = attempt.get("error_code") if attempt else None
            try:
                checked = (
                    ResearchHistory.aware_utc(datetime.fromisoformat(attempt["checked_at"]))
                    if attempt
                    else None
                )
                if checked is not None and checked > now:
                    raise ValueError("future_attempt_clock")
            except (ValueError, TypeError, KeyError):
                checked = None
                error = "coinglass_attempt_clock_invalid"
                reference_error = reference_error or error
            failed = bool(attempt and attempt.get("status") == "source_unavailable")
            ttl = timedelta(hours=6) if kind == "etf" else timedelta(minutes=15)
            stale = not checked or now - checked >= ttl or failed or bool(reference_error)
            if record and kind not in {"etf", "vesting"}:
                expected = ((int(now.timestamp()) - 90) // 14400) * 14400
                stale = stale or record.fact.event_time.timestamp() < expected
            # Permission failures need explicit retry after the subscription
            # changes; repeatedly probing them would only consume paid quota.
            backoff = not source_due(kind, attempt, now)
            if (
                kind == "flow"
                and self.independent_participation
                and as_of is None
                and allow_refresh
            ):
                async with self.database.session_factory() as session:
                    individual = await self.participation_priors(
                        asset, ResearchRepository(session), now=now
                    )
                backoff = not any(source_due(k, v, now) for k, v in individual.items())
            if reference_error and not failed:
                # A fresh receipt must not suppress recovery of a corrupt/missing
                # publication. Subsequent failed recovery uses the normal backoff.
                backoff = False
                repair_reference = True
            if (
                configured
                and as_of is None
                and allow_refresh
                and (not record or stale)
                and not backoff
            ):
                needs_refresh = True
            views.append(
                CoinGlassSourceView(
                    metric=kind,
                    status=("stale" if record else "source_unavailable")
                    if stale or not record
                    else "ready",
                    record=record,
                    checked_at=checked,
                    error_code=error
                    or reference_error
                    or ("coinglass_api_key_missing" if not configured and as_of is None else None),
                )
            )
        job = self.refresh(asset, jobs, only_due=not repair_reference) if needs_refresh else None
        if job:
            views = [
                view.model_copy(
                    update={"status": "stale_revalidating" if view.record else "building"}
                )
                if view.status != "ready" and view.error_code != "coinglass_endpoint_not_entitled"
                else view
                for view in views
            ]
        return CoinGlassEvidenceView(
            asset=asset,
            # Capability of this reader, never a historical market fact. The
            # historical builder has no client and therefore reports False.
            configured=configured,
            sources=views,
            refresh_job_id=job.job_id if job else None,
        )
