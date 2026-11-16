"""Independent published inputs and bounded raw archives; never refresh or write on GET."""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.repositories.research_participation import ParticipationRepository
from app.repositories.research_repository import _utc, fact_identity
from app.schemas.research import EvidenceFact, ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_participation import (
    DURATION,
    ParticipationRequestDocument,
    ParticipationSource,
    QuantityOIInput,
    ResearchParticipationContext,
    TakerInput,
)
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_participation import cvd_trace, obv_trace, quantity_oi_trace, trace_limit
from app.services.research_participation_parser import decode, normalize_response, verify_request

logger = logging.getLogger("uvicorn.error")
HASH = re.compile(r"[0-9a-f]{64}")
FACT = re.compile(r"research:[0-9a-f]{64}")


@dataclass(frozen=True)
class LoadedParticipationInputs:
    as_of: datetime
    four: ResearchPriceSnapshot
    history: ResearchHistory
    day: ResearchPriceSnapshot | None
    day_history: ResearchHistory | None
    daily_status: str
    spot: TakerInput
    swap: TakerInput
    oi: QuantityOIInput


class ResearchParticipationError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def _safe_code(value):
    allowed = {
        "coinglass_api_key_missing",
        "coinglass_endpoint_not_entitled",
        "coinglass_authentication_failed",
        "coinglass_rate_limited",
        "coinglass_provider_error",
        "coinglass_unsupported_market_or_parameter",
        "research_external_reads_disabled",
    }
    return (
        value
        if value in allowed
        else "participation_source_reported_unavailable"
        if value
        else None
    )


def _header(row, *, asset, kind):
    if row is None or row.schema_version != 1 or not isinstance(row.payload, dict):
        raise ValueError("participation_publication_invalid")
    keys = {f"coinglass:{asset}:participation:{kind}", f"coinglass:{asset}:flow"}
    if (
        row.source not in keys
        or row.partition_key != f"research:availability:{row.source}"
        or _utc(row.ts_event) != _utc(row.ts_ingest)
    ):
        raise ValueError("participation_publication_scope_invalid")
    p = row.payload
    checked = ResearchHistory.aware_utc(datetime.fromisoformat(p["checked_at"]))
    if checked > _utc(row.ts_ingest):
        raise ValueError("participation_publication_clock_invalid")
    return checked


def _legacy_witness(row, *, asset, checked, published):
    if (
        row.schema_version != 1
        or row.source != "coinglass"
        or row.partition_key != f"research:{asset}:leverage"
        or _utc(row.ts_ingest) > published
    ):
        raise ValueError("participation_close_witness_invalid")
    fact = EvidenceFact.model_validate(row.payload)
    m = fact.metadata
    stamp = m.get("bar_open_ms")
    if (
        fact_identity(fact) != row.event_id
        or fact.asset != asset
        or fact.family != "leverage"
        or fact.metric != "okx_spot_swap_flow_4h"
        or fact.source != "coinglass"
        or fact.formula_version != "coinglass-okx-flow-window-v1"
        or fact.unit != "USD_and_base_coin"
        or fact.quality != "reported"
        or fact.event_time != _utc(row.ts_event)
        or fact.available_at > checked
        or fact.available_at > _utc(row.ts_ingest)
        or type(stamp) is not int
        or stamp % DURATION
        or m.get("bar_close_ms") != stamp + DURATION
        or _epoch_ms(fact.event_time) != stamp + DURATION
        or fact.event_time > checked
        or m.get("scope") != "OKX_SPOT_USDT_SWAP"
        or m.get("interval") != "4h"
        or m.get("spot_instrument") != f"{asset}-USDT"
        or m.get("swap_instrument") != f"{asset}-USDT-SWAP"
        or m.get("oi_unit") != asset
        or m.get("volume_unit") != "USD"
        or m.get("coverage") != "provider_reported_closed_bucket"
        or m.get("cvd_basis") != "window_taker_buy_minus_sell_not_net_capital_flow"
        or fact.source_event_id != f"{asset}:OKX_SPOT_USDT_SWAP:okx_spot_swap_flow_4h:{stamp}"
    ):
        raise ValueError("participation_close_witness_invalid")
    return fact


class ResearchParticipationService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def _source(self, *, asset, kind, as_of, explicit):
        candidates, latest = [], None
        legacy_witnesses = {}
        try:
            async with self.publications.database.session_factory() as session:
                repository = ParticipationRepository(session)
                candidates, latest = await repository.candidates(
                    asset=asset, kind=kind, as_of=as_of, explicit=explicit
                )
                if explicit:
                    if latest is None:
                        raise ResearchParticipationError(
                            "research_participation_attempt_not_known", 404
                        )
                    _header(latest, asset=asset, kind=kind)
                for row in candidates:
                    if isinstance(row.payload, dict) and row.source == f"coinglass:{asset}:flow":
                        ids = row.payload.get("fact_ids")
                        if (
                            isinstance(ids, list)
                            and 1 <= len(ids) <= 1000
                            and all(isinstance(i, str) and FACT.fullmatch(i) for i in ids)
                            and len(set(ids)) == len(ids)
                        ):
                            legacy_witnesses[row.event_id] = await repository.witnesses(
                                ids, as_of=as_of
                            )
        except ResearchParticipationError:
            raise
        except (ValueError, KeyError, TypeError) as exc:
            if explicit:
                raise ResearchParticipationError(
                    "research_participation_attempt_scope_invalid"
                ) from exc
            return self._missing(asset, kind, latest, "participation_publication_invalid")
        except SQLAlchemyError:
            logger.warning("participation source read unavailable asset=%s kind=%s", asset, kind)
            return self._missing(asset, kind, latest, "participation_publication_unreadable")

        latest_error = (
            _safe_code(latest.payload.get("error_code"))
            if latest is not None and isinstance(latest.payload, dict)
            else None
        )
        last_error = None
        for index, row in enumerate(candidates):
            try:
                checked = _header(row, asset=asset, kind=kind)
                p = row.payload
                if p.get("status") != "ready":
                    continue
                documents = p.get("archive_document_hashes")
                if (
                    not isinstance(documents, list)
                    or len(documents) > 1100
                    or any(not isinstance(i, str) or not HASH.fullmatch(i) for i in documents)
                ):
                    raise ValueError("participation_publication_documents_invalid")
                independent = row.source == f"coinglass:{asset}:participation:{kind}"
                witness = None
                witness_fallback = False
                request_content = None
                if independent:
                    if (
                        p.get("participation_version") != "reported-okx-participation-v1"
                        or p.get("participation_asset") != asset
                        or p.get("participation_kind") != kind
                    ):
                        raise ValueError("participation_publication_version_invalid")
                    body = p.get("participation_body_sha256")
                    request = p.get("participation_request_sha256")
                    if body not in documents or request not in documents:
                        raise ValueError("participation_publication_documents_invalid")
                    request_content = await asyncio.to_thread(
                        self.publications.documents.get, request
                    )
                    envelope = ParticipationRequestDocument.model_validate(
                        decode(request_content, limit=16 * 1024)
                    )
                    received = envelope.received_at
                    closed = _epoch_ms(received) // DURATION * DURATION
                    basis = "archived_request_verified"
                else:
                    if (
                        p.get("scope") != "OKX_SPOT_USDT_SWAP"
                        or type(p.get("fact_count")) is not int
                        or p.get("fact_count") != len(p.get("fact_ids", []))
                    ):
                        raise ValueError("participation_legacy_publication_invalid")
                    maps = p.get("source_response_sha256")
                    if not isinstance(maps, dict):
                        raise ValueError("participation_publication_documents_invalid")
                    body = maps.get(kind)
                    if body not in documents:
                        raise ValueError("participation_publication_documents_invalid")
                    witnesses = legacy_witnesses.get(row.event_id, [])
                    if len(witnesses) > 1 and _utc(witnesses[0].ts_event) == _utc(
                        witnesses[1].ts_event
                    ):
                        raise ValueError("participation_close_witness_ambiguous")
                    for wi, factrow in enumerate(witnesses):
                        try:
                            witness = _legacy_witness(
                                factrow, asset=asset, checked=checked, published=_utc(row.ts_ingest)
                            )
                            witness_id = factrow.event_id
                            witness_fallback = wi > 0
                            break
                        except (ValueError, TypeError, KeyError):
                            continue
                    if witness is None:
                        raise ValueError("participation_legacy_close_witness_missing")
                    closed = _epoch_ms(witness.event_time)
                    request, received, basis = (
                        None,
                        None,
                        "published_source_claim_not_archived_request",
                    )
                fallback = (
                    index > 0
                    or witness_fallback
                    or latest is not None
                    and row.event_id != latest.event_id
                )
                source = ParticipationSource(
                    kind=kind,
                    source_key=row.source,
                    attempt_id=row.event_id,
                    published_at=_utc(row.ts_ingest),
                    checked_at=checked,
                    source_document=body,
                    request_document=request,
                    response_received_at=received,
                    closed_cutoff_ms=closed,
                    close_clock_basis="archived_response_received_at"
                    if independent
                    else "joint_fact_witness",
                    close_witness_fact_id=None if independent else witness_id,
                    scope_basis=basis,
                    availability="stale"
                    if fallback or as_of - checked > timedelta(minutes=15)
                    else "ready",
                    read_fallback=fallback,
                    latest_attempt_id=latest.event_id if latest is not None else None,
                    latest_error_code=latest_error,
                    error_code=last_error or latest_error,
                )
                if request_content is not None:
                    verify_request(source, request_content, asset=asset)
                content = await asyncio.to_thread(self.publications.documents.get, body)
                data = await asyncio.to_thread(normalize_response, source, content, asset=asset)
                if witness is not None:
                    point = next(
                        (b for b in data.buckets if b.open_ms == witness.metadata["bar_open_ms"]),
                        None,
                    )
                    if point is None:
                        raise ValueError("participation_witness_raw_missing")
                    if kind == "oi":
                        matched = point.close == witness.values.get("oi_after_coin")
                    else:
                        matched = point.buy_usd == witness.values.get(
                            f"{kind}_buy_usd"
                        ) and point.sell_usd == witness.values.get(f"{kind}_sell_usd")
                    if not matched:
                        raise ValueError("participation_witness_raw_changed")
                return data
            except (ValueError, TypeError, KeyError, OSError):
                last_error = "participation_source_unreadable"
        return self._missing(
            asset, kind, latest, last_error or latest_error or "participation_source_not_observed"
        )

    @staticmethod
    def _missing(asset, kind, latest, code):
        source = ParticipationSource(
            kind=kind,
            source_key=f"coinglass:{asset}:participation:{kind}",
            # An unreadable publication index cannot prove that nothing was observed.
            availability="not_observed"
            if latest is None and code == "participation_source_not_observed"
            else "source_unavailable",
            latest_attempt_id=latest.event_id if latest is not None else None,
            latest_error_code=_safe_code(latest.payload.get("error_code"))
            if latest is not None and isinstance(latest.payload, dict)
            else None,
            error_code=code,
        )
        return (
            QuantityOIInput(asset=asset, source=source)
            if kind == "oi"
            else TakerInput(
                asset=asset, product="SPOT" if kind == "spot" else "SWAP", source=source
            )
        )

    async def load(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id,
        day_snapshot_id=None,
        spot_attempt_id=None,
        swap_attempt_id=None,
        oi_attempt_id=None,
    ):
        try:
            as_of = ResearchHistory.aware_utc(as_of)
            if as_of > ResearchHistory.aware_utc(self.clock()):
                raise ValueError("future")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchParticipationError(
                "research_participation_cutoff_or_limit_invalid"
            ) from exc

        async def snapshot(identity, timeframe):
            value = await self.publications.snapshot(identity, as_of=as_of)
            if value is not None and (
                value.analysis.series.asset,
                value.analysis.series.product,
                value.analysis.series.timeframe,
            ) != (asset, product, timeframe):
                raise ResearchParticipationError("research_participation_price_scope_mismatch")
            return value

        four = await snapshot(four_hour_snapshot_id, "4h")
        if four is None:
            raise ResearchParticipationError("research_participation_price_not_known", 404)
        try:
            history = await self.publications.history(four)
        except (ValueError, TypeError, OSError) as exc:
            raise ResearchParticipationError(
                "research_participation_price_unreadable", 503
            ) from exc
        day, day_history, status = None, None, "not_requested"
        if day_snapshot_id:
            day = await snapshot(day_snapshot_id, "1d")
            status = "not_known"
            if day is not None:
                status = "after_four_hour_close"
                if day.analysis.event_time_ms <= four.analysis.event_time_ms:
                    try:
                        day_history = await self.publications.history(day)
                        status = "projected"
                    except (ValueError, TypeError, OSError):
                        status = "unreadable"
        inputs = await asyncio.gather(
            *(
                self._source(asset=asset, kind=kind, as_of=as_of, explicit=identity)
                for kind, identity in (
                    ("spot", spot_attempt_id),
                    ("swap", swap_attempt_id),
                    ("oi", oi_attempt_id),
                )
            )
        )
        return LoadedParticipationInputs(as_of, four, history, day, day_history, status, *inputs)

    async def read(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id,
        day_snapshot_id=None,
        limit=120,
        spot_attempt_id=None,
        swap_attempt_id=None,
        oi_attempt_id=None,
    ):
        try:
            trace_limit(limit)
        except ValueError as exc:
            raise ResearchParticipationError(
                "research_participation_cutoff_or_limit_invalid"
            ) from exc
        loaded = await self.load(
            asset=asset,
            product=product,
            as_of=as_of,
            four_hour_snapshot_id=four_hour_snapshot_id,
            day_snapshot_id=day_snapshot_id,
            spot_attempt_id=spot_attempt_id,
            swap_attempt_id=swap_attempt_id,
            oi_attempt_id=oi_attempt_id,
        )
        try:
            four_obv = await asyncio.to_thread(obv_trace, loaded.four, loaded.history, limit=limit)
        except (ValueError, TypeError, OSError) as exc:
            raise ResearchParticipationError(
                "research_participation_price_unreadable", 503
            ) from exc
        daily, status = None, loaded.daily_status
        if loaded.day_history is not None:
            try:
                daily = await asyncio.to_thread(
                    obv_trace, loaded.day, loaded.day_history, limit=limit
                )
            except (ValueError, TypeError, OSError):
                status = "unreadable"
        return ResearchParticipationContext(
            as_of=loaded.as_of,
            asset=asset,
            product=product,
            four_hour=four_obv,
            daily=daily,
            daily_status=status,
            spot_cvd=await asyncio.to_thread(
                cvd_trace, loaded.four, loaded.spot, as_of=loaded.as_of, limit=limit
            ),
            swap_cvd=await asyncio.to_thread(
                cvd_trace, loaded.four, loaded.swap, as_of=loaded.as_of, limit=limit
            ),
            quantity_oi=await asyncio.to_thread(
                quantity_oi_trace, loaded.four, loaded.oi, as_of=loaded.as_of, limit=limit
            ),
        )
