"""Explicit background publication of independently versioned swing evidence.

Reads consume compact immutable records. Source verification, reconstruction and
checkpoint I/O happen outside the SQLite writer; source and head CAS, immutable
publication, transition and availability attempt commit as one writer transaction.
No network client, execution outbox, rule promotion or request-triggered refresh.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.repositories.research_structure_archive import StructureArchiveStore
from app.repositories.research_swing_publications import SwingPublicationRepository
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_structure_publication import PublishedStructureEvidence
from app.schemas.research_swing_checkpoint import SwingRestartState
from app.schemas.research_swing_publication import (
    PublishedSwingLayer,
    SwingPublication,
    swing_publication_id,
    validate_swing_checkpoint,
)
from app.services.research_envelope import advance_envelope_frame, build_envelope_frame
from app.services.research_publication import price_cache_key
from app.services.research_snapshot_reader import read_head
from app.services.research_structure_archive import (
    compact_structure,
    load_structure_archive,
    save_structure_archive,
    validate_structure_archive,
)
from app.services.research_swing import CausalSwingEngine, _digest
from app.services.research_swing_archive import verified_swing_history
from app.services.research_swing_continuation import (
    SwingContinuationError,
    advance_swing_checkpoint,
    load_swing_checkpoint,
    save_swing_checkpoint,
)
from app.services.research_swing_lifecycle import advance_swing_lifecycles, analyze_swing_lifecycles

logger = logging.getLogger("uvicorn.error")


def _now():
    return datetime.now(timezone.utc)


def _source_version(snapshot, metadata):
    if (
        snapshot is None
        or metadata.get("cache_error_code")
        or not metadata.get("change_attempt_id")
    ):
        raise SwingPublicationError(
            "swing_price_head_unavailable", price_id=snapshot.snapshot_id if snapshot else None
        )
    return snapshot.snapshot_id, metadata.get("change_attempt_id")


class SwingPublicationError(ValueError):
    def __init__(
        self,
        code,
        *,
        price_id=None,
        expected_head_id=None,
        expected_sequence=0,
        expected_known=False,
    ):
        self.code = code
        self.price_id = price_id
        self.expected_head_id = expected_head_id
        self.expected_sequence = expected_sequence
        self.expected_known = expected_known
        super().__init__(code)


def _error_code(error):
    if isinstance(error, (SwingPublicationError, SwingContinuationError)):
        return error.code
    return (
        "swing_storage_unavailable"
        if isinstance(error, SQLAlchemyError)
        else "swing_input_or_archive_invalid"
    )


@dataclass(frozen=True)
class _Prepared:
    source: ResearchPriceSnapshot
    source_version: tuple[str, str | None]
    expected_head_id: str | None
    previous: SwingPublication | None
    checkpoint: SwingRestartState
    checkpoint_document: str
    lineage_id: str
    mode: str
    reuse: SwingPublication | None = None
    expected_sequence: int = 0
    structure: PublishedStructureEvidence | None = None
    progress: Callable[[str, int], None] | None = None


def _initial_checkpoint(history, *, as_of, reconstructed_at):
    engine = CausalSwingEngine(history.series)
    for bar in history.candles:
        engine.append(bar)
    return engine.checkpoint(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=as_of,
        reconstructed_at=reconstructed_at,
    )


class SwingPublicationService:
    def __init__(self, database, prices, checkpoints, *, include_structure=False):
        if prices.database is not database or (
            checkpoints.documents.root.resolve() != prices.documents.root.resolve()
        ):
            raise ValueError("swing_publication_storage_scope_mismatch")
        self.database = database
        self.prices = prices
        self.checkpoints = checkpoints
        self.include_structure = include_structure
        self.structures = StructureArchiveStore(checkpoints.documents)
        self._locks = {}
        self._semaphore = asyncio.Semaphore(3)

    async def read(self, series: ResearchSeries, *, as_of=None):
        cutoff = _now() if as_of is None else ResearchHistory.aware_utc(as_of)
        if cutoff > _now():
            raise ValueError("swing_read_future_cutoff")
        async with self.database.session_factory() as session:
            return await SwingPublicationRepository(session).read(series, as_of=cutoff)

    async def _prepare(self, series):
        old = await self.read(series)
        source = None
        try:
            source, metadata = await self.prices.read(series)
            version = _source_version(source, metadata)
            result = await self._prepare_source(series, old, source, version)
            return replace(result, expected_sequence=old.attempt.sequence if old.attempt else 0)
        except (ValueError, OSError, SQLAlchemyError) as error:
            raise SwingPublicationError(
                _error_code(error),
                price_id=source.snapshot_id if source else getattr(error, "price_id", None),
                expected_head_id=old.head.head_id if old.head else None,
                expected_sequence=old.attempt.sequence if old.attempt else 0,
                expected_known=True,
            ) from error

    async def _prepare_source(self, series, old, source, version):
        history = await self.prices.history(source)
        as_of = _now()
        source, history = await asyncio.to_thread(
            verified_swing_history, source, history, as_of=as_of
        )
        previous = old.publication
        include_structure = self.include_structure or bool(previous and previous.structure)
        upgrade = bool(include_structure and previous and previous.structure is None)
        prior = (
            await asyncio.to_thread(
                load_swing_checkpoint, self.checkpoints, previous.checkpoint_document
            )
            if previous and not upgrade
            else None
        )
        if prior:
            validate_swing_checkpoint(previous, prior)
        previous_structure = None
        if previous and previous.structure is not None:
            previous_structure = await asyncio.to_thread(
                load_structure_archive,
                self.structures,
                previous.structure.archive_document,
                checkpoint_document=previous.checkpoint_document,
            )
            if previous_structure[0].source_checkpoint != prior:
                raise ValueError("structure_publication_checkpoint_state_mismatch")
            await asyncio.to_thread(validate_structure_archive, previous, *previous_structure)
        # A recheck or source ABA to the same immutable input reuses its first
        # publication; only the current source/head transition may be new.
        if previous and not upgrade and previous.price_snapshot_id == source.snapshot_id:
            return _Prepared(
                source,
                version,
                old.head.head_id,
                previous,
                prior,
                previous.checkpoint_document,
                previous.lineage_id,
                previous.mode,
                previous,
                structure=previous.structure,
            )
        mode = "protocol_upgrade" if upgrade else "initial"
        state = None
        if prior:
            mode = "continuation"
            if (
                history.received_at < prior.context.source_available_at
                or source.published_at < previous.price_published_at
            ):
                mode = "source_reversion"
            elif history.candles[0].ts_open < prior.context.origin_open_ms:
                mode = "extended_history"
            else:
                try:
                    result = await asyncio.to_thread(
                        advance_swing_checkpoint,
                        prior,
                        history,
                        as_of=as_of,
                        reconstructed_at=_now(),
                    )
                    state = result.checkpoint
                except SwingContinuationError as error:
                    if error.code != "swing_continuation_history_revised":
                        raise
                    mode = "source_revision"
        if state is None:
            state = await asyncio.to_thread(
                _initial_checkpoint, history, as_of=as_of, reconstructed_at=_now()
            )
        document = await asyncio.to_thread(save_swing_checkpoint, self.checkpoints, state)
        if include_structure:
            async with self.database.session_factory() as session:
                known = await SwingPublicationRepository(session).structure_for_input(
                    series,
                    source.snapshot_id,
                    state.context.frame_id,
                    as_of=as_of,
                )
            if known is not None:
                lifecycle, envelope = await asyncio.to_thread(
                    load_structure_archive,
                    self.structures,
                    known.structure.archive_document,
                    checkpoint_document=known.checkpoint_document,
                )
                await asyncio.to_thread(validate_structure_archive, known, lifecycle, envelope)
                return _Prepared(
                    source,
                    version,
                    old.head.head_id if old.head else None,
                    previous,
                    lifecycle.source_checkpoint,
                    known.checkpoint_document,
                    known.lineage_id,
                    known.mode,
                    reuse=known,
                    structure=known.structure,
                )
        lineage_body = {
            "series": series.key,
            "initial_frame": state.context.frame_id,
            "initial_price_snapshot": source.snapshot_id,
        }
        if include_structure:
            lineage_body["structure_protocol"] = "published-structure-evidence-v1"
        lineage = previous.lineage_id if mode == "continuation" else _digest(lineage_body)
        structure = None
        if include_structure:

            def build_structure():
                clocks = dict(
                    as_of=state.context.as_of, reconstructed_at=state.context.reconstructed_at
                )
                if mode == "continuation" and previous_structure is not None:
                    old_lifecycle, old_envelope = previous_structure
                    lifecycle = advance_swing_lifecycles(old_lifecycle, history, **clocks)
                    envelope = advance_envelope_frame(old_envelope, old_lifecycle, lifecycle)
                else:
                    lifecycle = analyze_swing_lifecycles(history, lineage_id=lineage, **clocks)
                    envelope = build_envelope_frame(lifecycle)
                if lifecycle.source_checkpoint != state:
                    raise ValueError("structure_publication_source_checkpoint_mismatch")
                archive = save_structure_archive(self.structures, lifecycle, envelope)
                return compact_structure(lifecycle, envelope, archive)

            structure = await asyncio.to_thread(build_structure)
        return _Prepared(
            source,
            version,
            old.head.head_id if old.head else None,
            previous,
            state,
            document,
            lineage,
            mode,
            structure=structure,
        )

    async def _publish(self, prepared):
        series = prepared.source.analysis.series
        state = prepared.checkpoint
        context = state.context
        identity = swing_publication_id(
            series, context.frame_id, prepared.source.snapshot_id, prepared.structure
        )
        async with self.database.writer_session() as session:
            if prepared.progress:
                prepared.progress("publishing_structure", 95)
            current_source, metadata = await read_head(session, series, price_cache_key(series))
            if _source_version(current_source, metadata) != prepared.source_version:
                raise SwingPublicationError("swing_source_head_changed")
            repository = SwingPublicationRepository(session)
            current = await repository.latest_head(series)
            same = (
                current
                and current.snapshot_id == identity
                and (current.price_snapshot_id, current.source_attempt_id)
                == prepared.source_version
            )
            if (current.head_id if current else None) != prepared.expected_head_id and not same:
                raise SwingPublicationError("swing_head_changed")
            at = _now()  # Actual writer clock, never supplied by a replay/client.
            await repository.validate_source_transition(
                series, prepared.source.snapshot_id, prepared.source_version[1], as_of=at
            )
            if same:
                await repository.append_attempt(
                    series,
                    at=at,
                    status="unchanged",
                    price_id=prepared.source.snapshot_id,
                    snapshot_id=identity,
                )
                return await repository.read(series, as_of=at)
            item = prepared.reuse or SwingPublication(
                snapshot_id=identity,
                series=series,
                rules=context.rules,
                frame_id=context.frame_id,
                input_chain_hash=context.input_chain_hash,
                lineage_id=prepared.lineage_id,
                previous_snapshot_id=prepared.previous.snapshot_id if prepared.previous else None,
                price_snapshot_id=prepared.source.snapshot_id,
                source_input_hash=prepared.source.analysis.input_hash,
                history_document=prepared.source.history_document,
                checkpoint_document=prepared.checkpoint_document,
                source_url=context.source_url,
                source_available_at=context.source_available_at,
                price_published_at=prepared.source.published_at,
                as_of=context.as_of,
                reconstructed_at=context.reconstructed_at,
                published_at=at,
                origin_open_ms=context.origin_open_ms,
                last_open_ms=context.last_open_ms,
                event_time_ms=context.event_time_ms,
                closed_bars=context.closed_bars,
                mode=prepared.mode,
                layers=tuple(
                    PublishedSwingLayer(
                        degree=layer.degree,
                        state=layer.state,
                        confirmed_anchors=len(layer.anchors),
                        latest_anchors=layer.anchors[-6:],
                        candidate=layer.candidate,
                    )
                    for layer in state.layers
                ),
                structure=prepared.structure,
                interpretation="structural_observations_not_trade_permission"
                if prepared.structure
                else "swing_evidence_not_patterns_or_trade_permission",
            )
            item = await repository.append_publication(item)
            await repository.append_head(
                item, previous=current, source_attempt_id=prepared.source_version[1], at=at
            )
            await repository.append_attempt(
                series,
                at=at,
                status="ready",
                price_id=item.price_snapshot_id,
                snapshot_id=item.snapshot_id,
            )
            return await repository.read(series, as_of=at)

    async def refresh(self, series: ResearchSeries, *, progress=None):
        lock = self._locks.setdefault(series.key, asyncio.Lock())
        async with lock, self._semaphore:
            prepared = None
            try:
                if progress:
                    progress("verifying_structure_source", 10)
                prepared = await self._prepare(series)
                prepared = replace(prepared, progress=progress)
                if progress:
                    progress("waiting_writer", 90)
                result = await self._publish(prepared)
                if progress:
                    progress("published", 100)
                logger.info(
                    "research swing published %s snapshot=%s",
                    series.key,
                    result.publication.snapshot_id,
                )
                return result
            except asyncio.CancelledError:
                raise
            except (ValueError, OSError, SQLAlchemyError) as error:
                code = _error_code(error)
                superseded = code in {"swing_source_head_changed", "swing_head_changed"}
                price_id = (
                    prepared.source.snapshot_id if prepared else getattr(error, "price_id", None)
                )
                try:
                    async with self.database.writer_session() as session:
                        repository = SwingPublicationRepository(session)
                        at = _now()
                        expected_known = prepared is not None or getattr(
                            error, "expected_known", False
                        )
                        expected_head = (
                            prepared.expected_head_id
                            if prepared
                            else getattr(error, "expected_head_id", None)
                        )
                        expected_sequence = (
                            prepared.expected_sequence
                            if prepared
                            else getattr(error, "expected_sequence", 0)
                        )
                        if expected_known:
                            current = await repository.read(series, as_of=at)
                            success = await repository.latest_success(series, as_of=at)
                            if current.head and (
                                current.head.head_id != expected_head
                                or success
                                and success.sequence > expected_sequence
                                and success.snapshot_id == current.head.snapshot_id
                                and success.price_snapshot_id == current.head.price_snapshot_id
                            ):
                                superseded = True
                        await repository.append_attempt(
                            series,
                            at=at,
                            status="superseded" if superseded else "unavailable",
                            error_code=code,
                            price_id=price_id,
                        )
                except (ValueError, SQLAlchemyError):
                    logger.warning("research swing failure not recorded %s", series.key)
                if superseded:
                    logger.info("research swing superseded %s code=%s", series.key, code)
                else:
                    logger.warning("research swing unavailable %s code=%s", series.key, code)
                raise SwingPublicationError(code) from error
