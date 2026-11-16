"""Explicit append-only observation and tenant-scoped read-only price replay."""

import asyncio
import re
from datetime import datetime, timezone

from app.repositories.research_compression_episodes import CompressionEpisodeRepository
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_compression_episode import (
    EPISODE_PATTERN,
    CompressionEpisodePage,
    CompressionEpisodeReceipt,
    episode_identity,
)
from app.services.research_compression import compression_frame
from app.services.research_compression_episode import evolve_episode, freeze_episode


class CompressionEpisodeError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class CompressionEpisodeService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.database = publications.database
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._compute_limit = asyncio.Semaphore(2)

    def cutoff(self, value):
        try:
            value = ResearchHistory.aware_utc(value)
            if value > self.clock():
                raise ValueError("future cutoff")
        except (ValueError, TypeError, AttributeError) as exc:
            raise CompressionEpisodeError("research_compression_episode_cutoff_not_known") from exc
        return value

    async def write(self, request, *, tenant_id, actor_id):
        self.cutoff(request.as_of)
        identity = episode_identity(tenant_id, request)
        async with self.database.session_factory() as session:
            existing = await CompressionEpisodeRepository(session, tenant_id).get(identity)
        if existing:
            if self.clock() < existing.recorded_at:
                raise CompressionEpisodeError("research_compression_episode_clock_regression", 409)
            return CompressionEpisodeReceipt(episode=existing, created=False)
        snapshot = await self.publications.snapshot(request.snapshot_id, as_of=request.as_of)
        if snapshot is None:
            raise CompressionEpisodeError("research_compression_episode_price_not_known", 404)
        series = snapshot.analysis.series
        if (series.asset, series.product, series.timeframe) != (
            request.asset,
            request.product,
            request.timeframe,
        ):
            raise CompressionEpisodeError("research_compression_episode_scope_mismatch")
        try:
            history = await self.publications.history(snapshot)
            async with self._compute_limit:
                frame = await asyncio.to_thread(
                    compression_frame,
                    snapshot,
                    history,
                    as_of=request.as_of,
                    window_days=request.terms.window_days,
                )
        except (ValueError, OSError, TypeError) as exc:
            raise CompressionEpisodeError(
                "research_compression_episode_price_unreadable", 503
            ) from exc
        # Expensive reads/calculation precede the lock; append, flush and final
        # commit/rollback remain inside ONE writer_session. A racing retry sees
        # the first immutable receipt and cannot extend its observation window.
        async with self.database.writer_session() as session:
            repo = CompressionEpisodeRepository(session, tenant_id)
            existing = await repo.get(identity)
            at = ResearchHistory.aware_utc(self.clock())
            if existing:
                if at < existing.recorded_at:
                    raise CompressionEpisodeError(
                        "research_compression_episode_clock_regression", 409
                    )
                return CompressionEpisodeReceipt(episode=existing, created=False)
            if at < request.as_of:
                raise CompressionEpisodeError("research_compression_episode_clock_regression", 409)
            try:
                episode = freeze_episode(
                    frame, request, tenant_id=tenant_id, actor_id=actor_id, recorded_at=at
                )
            except ValueError as exc:
                raise CompressionEpisodeError(str(exc)) from exc
            await repo.append(episode)
            return CompressionEpisodeReceipt(episode=episode, created=True)

    async def get(self, identity, *, tenant_id, as_of):
        as_of = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await CompressionEpisodeRepository(session, tenant_id).get(
                identity, as_of=as_of
            )
        if value is None:
            raise CompressionEpisodeError("research_compression_episode_not_found", 404)
        return value

    async def list(self, *, tenant_id, asset, product, timeframe, as_of, limit=20, cursor=None):
        as_of = self.cutoff(as_of)
        if type(limit) is not int or not 1 <= limit <= 20:
            raise CompressionEpisodeError("research_compression_episode_limit_invalid")
        position = None
        if cursor:
            try:
                raw, identity = cursor.rsplit("|", 1)
                at = ResearchHistory.aware_utc(datetime.fromisoformat(raw))
                if not re.fullmatch(EPISODE_PATTERN, identity) or at > as_of:
                    raise ValueError("cursor")
                position = (at, identity)
            except (ValueError, TypeError, AttributeError) as exc:
                raise CompressionEpisodeError(
                    "research_compression_episode_cursor_invalid"
                ) from exc
        series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
        async with self.database.session_factory() as session:
            rows = await CompressionEpisodeRepository(session, tenant_id).page(
                series, as_of=as_of, limit=limit + 1, cursor=position
            )
        visible = rows[:limit]
        next_cursor = (
            visible[-1].recorded_at.isoformat() + "|" + visible[-1].episode_id
            if len(rows) > limit
            else None
        )
        return CompressionEpisodePage(episodes=visible, as_of=as_of, next_cursor=next_cursor)

    async def evolve(self, identity, *, tenant_id, as_of, current_snapshot_id):
        as_of = self.cutoff(as_of)
        episode = await self.get(identity, tenant_id=tenant_id, as_of=as_of)
        old, current = await asyncio.gather(
            self.publications.snapshot(episode.request.snapshot_id, as_of=episode.request.as_of),
            self.publications.snapshot(current_snapshot_id, as_of=as_of),
        )
        if old is None or current is None:
            raise CompressionEpisodeError("research_compression_episode_price_not_known", 404)
        if current.analysis.series != episode.formation.series:
            raise CompressionEpisodeError("research_compression_episode_scope_mismatch")
        try:
            histories = await asyncio.gather(
                self.publications.history(old), self.publications.history(current)
            )
            async with self._compute_limit:
                return await asyncio.to_thread(
                    evolve_episode, episode, old, histories[0], current, histories[1], as_of=as_of
                )
        except (ValueError, OSError, TypeError) as exc:
            raise CompressionEpisodeError(
                "research_compression_episode_projection_unavailable", 503
            ) from exc
