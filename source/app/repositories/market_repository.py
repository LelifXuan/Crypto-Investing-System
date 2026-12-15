from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, asc, delete, desc, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.macro_provenance import (
    LEGACY_EVENT_KEYS,
    safe_event_values,
    verified_field,
    verified_schedule,
)
from app.core.timeframes import utc_month_close
from app.db.models.instrument import Instrument
from app.db.models.market import (
    ComputedDatasetCache,
    IndicatorAlertEvent,
    IndicatorAlertRule,
    IndicatorDefinition,
    IndicatorMonitoringPolicy,
    IndicatorObservation,
    IndicatorRefreshPolicy,
    IndicatorRun,
    IndicatorValue,
    MacroEventCalendar,
    MacroSourceHealth,
    MarketCandle,
    MarketEvent,
    MarketEventInstrument,
    MarketEventTranslationMap,
    MarkPrice,
    PageSnapshotCache,
    SignalOutcome,
    StrategyDecision,
    StrategyDecisionOutcome,
    StrategyIterationProposal,
    SupplyEventCalendarNode,
    TranslationCache,
    TranslationJob,
    TranslationTextCache,
    VolatilityFeatureObservation,
    VolatilityResearchSnapshot,
)

UTC = timezone.utc


def _utc_aware(value: datetime) -> datetime:
    """SQLite 读回的 ``DateTime(timezone=True)`` 列是 naive，统一按 UTC 解释。

    upsert 的身份比较必须用同一口径：归档写库一律 UTC，naive 按 UTC 解释才与
    调用方传入的 aware ``ts_open`` 可比；否则同一根会被判成"新行"而重复插入。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


#: 各周期一根 K 线的时长（毫秒）。只用于"这根收盘了吗"，不参与任何价格计算；
#: 与 ``app.services.trading_workspace.history_assembly.BAR_INTERVAL_DURATION_MS``
#: 同口径，但此处不能反向依赖 service 层。
_BAR_DURATION_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
    "30d": 2_592_000_000,
}


def is_okx_spot(instrument: Instrument | None) -> bool:
    return (
        instrument is not None
        and instrument.venue.lower() == "okx"
        and instrument.asset_class.upper() == "SPOT"
    )


def okx_daily_open(column, hour: int | None = None):
    """SQL predicate for the two OKX spot day boundaries, in archive UTC."""
    phase = func.extract("hour", column)
    return and_(
        phase.in_((0, 16)) if hour is None else phase == hour,
        func.extract("minute", column) == 0,
        func.extract("second", column) == 0,
    )


def _verified_okx_day(row, now: datetime, *, sqlite: bool):
    """Apply the 24h close proof before choosing a calendar and limiting rows."""
    # SQLite stores UTC as text. Compare against the exact next whole hour,
    # without rounding an observation just before close up to the next second.
    close = func.datetime(row.ts_open, "+1 day") if sqlite else row.ts_open + timedelta(days=1)
    return and_(
        row.ts_open <= now - timedelta(days=1),
        or_(row.created_at >= close, row.closed_confirmed_at >= close),
    )


def _archive_close_at(timeframe: str, ts_open: datetime, source: str | None) -> datetime | None:
    opened = _utc_aware(ts_open)
    if timeframe == "30d" and source == "okx:history-candles":
        # OKX 1Mutc spans an actual calendar month (28–31 days).
        return utc_month_close(opened)
    duration = _BAR_DURATION_MS.get(str(timeframe or "").strip())
    return opened + timedelta(milliseconds=duration) if duration is not None else None


class CandleCloseBoundaryCrossed(ValueError):
    """The observation cannot prove a close that occurred before its write."""


def _bar_closed(candle: MarketCandle, *, at: datetime) -> bool:
    closed = _archive_close_at(candle.timeframe, candle.ts_open, candle.source)
    return closed is not None and at >= closed


def _confirmation_due(row: MarketCandle, candle: MarketCandle, *, at: datetime) -> bool:
    """值未变时，本次读取是否构成一次**新的**收盘后确认。

    三个条件同时成立才算：这根已收盘、此前没有确认记录、并且确实是收盘之后
    读到的（``at`` 已越过收盘时刻）。已经记过确认的行不重复写，避免每次轮询都
    把库刷一遍。
    """
    if row.closed_confirmed_at is not None:
        return False
    return _bar_closed(candle, at=at)


def candle_is_verified_close(
    *,
    timeframe: str,
    ts_open: datetime,
    created_at: datetime | None,
    closed_confirmed_at: datetime | None,
    now: datetime,
    source: str | None = None,
) -> bool:
    """这根归档行是否是**可核验的已收盘事实**（仓储层唯一出处）。

    三条同时成立：

    1. 已收盘（``now >= ts_open + 周期``）——形成中的根永远不是事实；
    2. 收盘时刻可知（``created_at`` 或 ``closed_confirmed_at`` 至少一个存在）；
    3. 至少一个时钟**不早于收盘**——盘中入库的半根拿不到这个证据。

    与 ``app.services.trading_workspace.history_assembly.verified_closed_row``
    同一条规则；之所以在这层再实现一份，是因为结构/分析/指标矩阵的行情都从
    仓储读，不能反向依赖 service 层。两处必须同步修改（有静态守卫钉住）。
    """
    close_at = _archive_close_at(timeframe, ts_open, source)
    if close_at is None or _utc_aware(now) < close_at:
        return False
    clocks = [value for value in (created_at, closed_confirmed_at) if value is not None]
    if not clocks:
        return False
    return any(_utc_aware(value) >= close_at for value in clocks)


class MarketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _observation_recency_order():
        """Native observation time first; latest recorded revision wins ties."""
        return (
            desc(IndicatorObservation.observation_ts),
            desc(IndicatorObservation.inserted_at),
            desc(IndicatorObservation.observation_id),
        )

    @staticmethod
    def _observation_provenance_filter():
        """Fence the legacy calendar-derived stubs before latest-row ranking.

        Raw observations remain available in the database for explicit audit.
        Filtering before ROW_NUMBER allows an older genuine LKG to survive.
        """
        row = IndicatorObservation
        provenance = row.value_json["provenance"]
        return or_(
            row.category != "macro",
            row.source_ref.is_(None),
            row.source_ref.not_in(sorted(LEGACY_EVENT_KEYS | {"fomc_calendar"})),
            provenance["actual"]["verified"].as_boolean().is_(True),
            provenance["schedule_verified"].as_boolean().is_(True),
            row.value_json["status"].as_string() == "source_unavailable",
        )

    @staticmethod
    def _market_event_link(event: MarketEvent) -> str:
        payload = getattr(event, "payload_json", {}) or {}
        return str(payload.get("link") or "").strip()

    @classmethod
    def _market_event_dedupe_key(cls, event: MarketEvent) -> tuple[str, str, str]:
        ts = event.ts_event.isoformat() if getattr(event, "ts_event", None) else ""
        return (str(getattr(event, "title", "")).strip(), ts, cls._market_event_link(event))

    async def _find_matching_market_event(self, event: MarketEvent) -> MarketEvent | None:
        result = await self.session.execute(
            select(MarketEvent).where(
                MarketEvent.title == event.title,
                MarketEvent.ts_event == event.ts_event,
            )
        )
        candidates = list(result.scalars().all())
        event_link = self._market_event_link(event)
        if event_link:
            for candidate in candidates:
                if self._market_event_link(candidate) == event_link:
                    return candidate
        return candidates[0] if candidates else None

    async def get_instrument(self, instrument_id: str) -> Instrument | None:
        return await self.session.get(Instrument, instrument_id)

    async def list_instruments(self) -> list[Instrument]:
        result = await self.session.execute(select(Instrument).order_by(Instrument.instrument_id))
        return list(result.scalars().all())

    async def append_volatility_research_snapshot(
        self,
        snapshot: VolatilityResearchSnapshot,
        observations: list[VolatilityFeatureObservation],
    ) -> VolatilityResearchSnapshot:
        """Append one immutable shadow snapshot and its feature observations."""

        existing = await self.session.get(VolatilityResearchSnapshot, snapshot.snapshot_id)
        if existing is not None:
            return existing
        self.session.add(snapshot)
        # Flush the parent first.  The models intentionally expose no mutable
        # ORM relationship, so SQLAlchemy cannot infer object-level insertion
        # order from ``add_all`` alone on every backend/insertmany path.
        await self.session.flush()
        self.session.add_all(observations)
        await self.session.flush()
        return snapshot

    async def latest_volatility_research_snapshot(
        self, instrument_id: str, timeframe: str
    ) -> VolatilityResearchSnapshot | None:
        result = await self.session.execute(
            select(VolatilityResearchSnapshot)
            .where(
                VolatilityResearchSnapshot.instrument_id == instrument_id,
                VolatilityResearchSnapshot.timeframe == timeframe,
            )
            .order_by(desc(VolatilityResearchSnapshot.calculated_at))
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_volatility_feature_observations(
        self, snapshot_id: str
    ) -> list[VolatilityFeatureObservation]:
        result = await self.session.execute(
            select(VolatilityFeatureObservation)
            .where(VolatilityFeatureObservation.snapshot_id == snapshot_id)
            .order_by(VolatilityFeatureObservation.feature_key)
        )
        return list(result.scalars().all())

    async def list_gateio_stream_instruments(self) -> list[Instrument]:
        result = await self.session.execute(
            select(Instrument).where(
                or_(
                    Instrument.venue.ilike("%gate%"),
                    Instrument.metadata_json.contains({"gateio": {}}),
                )
            )
        )
        return list(result.scalars().all())

    async def add_mark_price(self, mark: MarkPrice) -> MarkPrice:
        self.session.add(mark)
        await self.session.flush()
        return mark

    async def latest_mark(self, instrument_id: str) -> MarkPrice | None:
        result = await self.session.execute(
            select(MarkPrice)
            .where(MarkPrice.instrument_id == instrument_id)
            .order_by(desc(MarkPrice.ts_event))
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def add_candle(self, candle: MarketCandle) -> MarketCandle:
        self.session.add(candle)
        await self.session.flush()
        return candle

    async def upsert_candles(
        self, candles: list[MarketCandle], *, fetched_after: datetime | None = None
    ) -> list[MarketCandle]:
        """归档 K 线 upsert，并把「值被改写」记为新的字节版本。

        为什么必须更新 ``created_at``（2026-11-20 修复，C71/D1-3 合同）：
        provider 的响应**包含形成中的那根**，首次入库时它只有半根 OHLC；收盘后同一
        时间戳的根会被正式值覆盖。``created_at`` 的语义是「这份字节版本首次入库的
        时刻」，如果原位改写却不更新它，归档就声称「我在 03:04 就持有这根已收盘
        K 线」——而那一刻它还没收盘。下游 ``assemble_archive_history`` 正是用
        ``created_at >= 收盘时刻`` 判定"可核验的已闭合事实"，因此这类行会被永久
        剔除，结构窗口被截断（实测 BTC 日线只剩 20 根连续后缀），而同一条记录又被
        展示路径当成已收盘值画在图上（前根高点 63280.9，真实收盘 64055）。两边
        口径不一致本身就是缺陷。

        仅当 OHLCV 真的变化时才写：值未变的行不制造新版本，否则等于谎报"刚收到"。
        """
        if not candles:
            return []
        deduped: dict[tuple[str, str, datetime, str], MarketCandle] = {}
        for candle in candles:
            key = (candle.instrument_id, candle.timeframe, candle.ts_open, candle.source)
            deduped[key] = candle
        unique_candles = list(deduped.values())
        existing = {
            (row.instrument_id, row.timeframe, _utc_aware(row.ts_open), row.source): row
            for row in await self._fetch_candles_by_keys(list(deduped))
        }
        revision_at = datetime.now(timezone.utc)
        # Check at the exact revision clock, after the final database await.
        # This includes the same-value confirmation path and first inserts.
        if fetched_after is not None:
            for bar in unique_candles:
                end = _archive_close_at(bar.timeframe, bar.ts_open, bar.source)
                if end is not None and fetched_after < end <= revision_at:
                    raise CandleCloseBoundaryCrossed("request_started_before_close")
        changed: list[MarketCandle] = []
        # 值未变、但本次是收盘后的首次读取：只记确认时刻，不改 OHLCV/created_at。
        confirmed: list[MarketCandle] = []
        for candle in unique_candles:
            key = (
                candle.instrument_id,
                candle.timeframe,
                _utc_aware(candle.ts_open),
                candle.source,
            )
            current = existing.get(key)
            if current is None or (
                current.open,
                current.high,
                current.low,
                current.close,
                current.volume,
            ) != (
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            ):
                changed.append(candle)
            elif _confirmation_due(current, candle, at=revision_at):
                # 值没变，但这是**收盘之后**的再次读取：记下确认时刻。
                # 窄幅震荡日或来源提前给出终值时，收盘后的值与盘中完全一致；
                # 若连带跳过，"收盘后才确认"的证据永远不存在（Codex 复核 T03）。
                confirmed.append(candle)
        if not changed and not confirmed:
            # 全部同值且无需确认：不写、不产生新版本，仍然返回调用方要的回执行。
            ordered = sorted(existing.values(), key=lambda c: _utc_aware(c.ts_open))
            return ordered
        dialect_name = self.session.get_bind().dialect.name
        if dialect_name in {"sqlite", "postgresql"}:
            rows = [
                {
                    "instrument_id": candle.instrument_id,
                    "timeframe": candle.timeframe,
                    "ts_open": candle.ts_open,
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                    "source": candle.source,
                    # 显式写版本时刻：新行是首次入库，改动行是新字节版本入库。
                    "created_at": revision_at,
                    # 新行或改动行都只有在收盘后才算"已确认收盘值"。
                    "closed_confirmed_at": (
                        revision_at if _bar_closed(candle, at=revision_at) else None
                    ),
                }
                for candle in changed
            ]
            insert_stmt = (
                sqlite_insert(MarketCandle)
                if dialect_name == "sqlite"
                else postgresql_insert(MarketCandle)
            )
            if rows:
                # 只有「值真的变了」才走 upsert。changed 为空而 confirmed 非空时
                # 不能执行空 values：SQLAlchemy 会退化成
                # ``INSERT INTO market_candles (volume) VALUES (?)`` 并触发
                # NOT NULL constraint failed（2026-11-21 实测）。
                upsert_stmt = insert_stmt.values(rows).on_conflict_do_update(
                    index_elements=["instrument_id", "timeframe", "ts_open", "source"],
                    set_={
                        "open": insert_stmt.excluded.open,
                        "high": insert_stmt.excluded.high,
                        "low": insert_stmt.excluded.low,
                        "close": insert_stmt.excluded.close,
                        "volume": insert_stmt.excluded.volume,
                        # 与原位改写的值同步推进，不保留旧版本时刻。
                        "created_at": insert_stmt.excluded.created_at,
                        # 2026-11-21（Codex 复核 T03/T04）：值被**更正**时，旧版本的
                        # 收盘确认必须一起作废，并换成这次更正的口径。
                        #
                        # 反例：11/11 收盘价 100 已确认，11/21 来源更正为 101。
                        # 若保留旧的 closed_confirmed_at，API 会把「11/21 才出现的
                        # 101」标成「11/11 已知」，等于用新值冒充历史可知性。
                        # 因此每次都写 excluded 的确认口径（收盘后=本次更正时刻，
                        # 收盘前=NULL），不做 coalesce 保留。
                        "closed_confirmed_at": insert_stmt.excluded.closed_confirmed_at,
                    },
                )
                await self.session.execute(upsert_stmt)
                await self.session.flush()
            # 确认时刻统一在 ORM 层处理（不放进 ON CONFLICT 的 set_）：
            # 在 set_ 里混入 coalesce/列引用会让 SQLAlchemy 把 INSERT 列表算错
            # （实测只带 volume 一列 → NOT NULL constraint failed）。分开写既避免
            # 该问题，也让「首次确认不覆盖」的语义集中在一处。
            if confirmed:
                for candle in confirmed:
                    key = (
                        candle.instrument_id,
                        candle.timeframe,
                        _utc_aware(candle.ts_open),
                        candle.source,
                    )
                    existing_row = existing.get(key)
                    if existing_row is not None and existing_row.closed_confirmed_at is None:
                        existing_row.closed_confirmed_at = revision_at
                await self.session.flush()
            return await self._fetch_candles_by_keys(list(deduped))
        return await self._apply_candle_upserts(changed)

    async def _apply_candle_upserts(self, candles: list[MarketCandle]) -> list[MarketCandle]:
        existing_map = {
            (c.instrument_id, c.timeframe, c.ts_open, c.source): c
            for c in await self._fetch_candles_by_keys(
                [(c.instrument_id, c.timeframe, c.ts_open, c.source) for c in candles]
            )
        }
        persisted: list[MarketCandle] = []
        for candle in candles:
            key = (candle.instrument_id, candle.timeframe, candle.ts_open, candle.source)
            if key in existing_map:
                existing_item = existing_map[key]
                existing_item.open = candle.open
                existing_item.high = candle.high
                existing_item.low = candle.low
                existing_item.close = candle.close
                existing_item.volume = candle.volume
                # 与 ON CONFLICT 分支同口径：值被更正时确认证据必须重新绑定，
                # 不能留着旧版本的 confirmed_at（否则新值会冒充旧可知时刻）。
                existing_item.created_at = candle.created_at or datetime.now(timezone.utc)
                existing_item.closed_confirmed_at = candle.closed_confirmed_at
                persisted.append(existing_item)
                continue
            self.session.add(candle)
            persisted.append(candle)
        await self.session.flush()
        persisted.sort(key=lambda c: c.ts_open)
        return persisted

    async def _fetch_candles_by_keys(
        self, keys: list[tuple[str, str, datetime, str]]
    ) -> list[MarketCandle]:
        if not keys:
            return []
        existing_stmt = (
            select(MarketCandle)
            .where(
                tuple_(
                    MarketCandle.instrument_id,
                    MarketCandle.timeframe,
                    MarketCandle.ts_open,
                    MarketCandle.source,
                ).in_(keys)
            )
            # SQLite's bulk upsert does not synchronize objects already in
            # the session identity map. Refresh them before a caller builds
            # a published dataset from the returned rows.
            .execution_options(populate_existing=True)
        )
        existing_result = await self.session.execute(existing_stmt)
        candles = list(existing_result.scalars().all())
        candles.sort(key=lambda c: c.ts_open)
        return candles

    async def list_candles(
        self,
        instrument_id: str,
        timeframe: str,
        limit: int = 200,
        *,
        verified_only: bool = False,
    ) -> list[MarketCandle]:
        """读取归档 K 线。

        ``verified_only=True`` 时只返回**可核验的已收盘事实**：该根已收盘，且
        ``created_at`` 或 ``closed_confirmed_at`` 至少一个不早于收盘时刻。

        为什么需要这个开关（2026-11-21 Codex 复核 T03/T02）：结构、分析、指标矩阵
        与它们的回退窗口都从 ``MarketDataBundleService`` 读行情，而那条链路只看
        ``ts_open``，于是**盘中入库的半根**（2026-11-19 BTC 日线只有 62638.7 的
        半根，真实收盘 61958.4）会被画成「最新收盘」。工作区主图此前已在
        ``closed_rows_for_workspace`` 里过滤，但同一根在结构/分析图里仍然是错的
        ——两条路径必须共用同一个判定。
        """
        if verified_only and timeframe == "1d":
            return await self.list_candles_filtered(
                instrument_id, timeframe, limit, verified_only=True
            )
        rows = list(
            reversed(
                (
                    await self.session.execute(
                        select(MarketCandle)
                        .where(
                            MarketCandle.instrument_id == instrument_id,
                            MarketCandle.timeframe == timeframe,
                        )
                        .order_by(desc(MarketCandle.ts_open))
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        )
        if not verified_only:
            return rows
        now = datetime.now(timezone.utc)
        return [
            row
            for row in rows
            if candle_is_verified_close(
                timeframe=row.timeframe,
                ts_open=row.ts_open,
                source=row.source,
                created_at=row.created_at,
                closed_confirmed_at=row.closed_confirmed_at,
                now=now,
            )
        ]

    async def list_candles_for_instruments(
        self,
        instrument_ids: list[str],
        timeframe: str,
        per_instrument_limit: int = 2,
    ) -> dict[str, list[MarketCandle]]:
        """Fetch the latest ``per_instrument_limit`` candles for each
        instrument in a single query. Returns a dict keyed by
        instrument_id. Used by the cross-asset snapshot path so the
        monitoring overview pays 1 round-trip instead of N.
        """
        if not instrument_ids:
            return {}
        ts = MarketCandle.ts_open
        inst = MarketCandle.instrument_id
        rn = (
            func.row_number()
            .over(
                partition_by=inst,
                order_by=desc(ts),
            )
            .label("rn")
        )
        stmt = select(MarketCandle, rn).where(
            MarketCandle.instrument_id.in_(instrument_ids),
            MarketCandle.timeframe == timeframe,
        )
        sub = stmt.subquery()
        outer = select(sub).where(sub.c.rn <= per_instrument_limit)
        result = await self.session.execute(outer)
        out: dict[str, list[MarketCandle]] = {key: [] for key in instrument_ids}
        for row in result.all():
            candle = row[0]
            out.setdefault(candle.instrument_id, []).append(candle)
        for key in out:
            out[key].sort(key=lambda c: c.ts_open)
        return out

    async def list_candles_filtered(
        self,
        instrument_id: str,
        timeframe: str,
        limit: int = 200,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        ascending: bool = False,
        source: str | None = None,
        verified_only: bool = False,
        open_hour_utc: int | None = None,
    ) -> list[MarketCandle]:
        stmt = select(MarketCandle).where(
            MarketCandle.instrument_id == instrument_id,
            MarketCandle.timeframe == timeframe,
        )
        if from_ts is not None:
            stmt = stmt.where(MarketCandle.ts_open >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(MarketCandle.ts_open <= to_ts)
        if source is not None:
            stmt = stmt.where(MarketCandle.source == source)
        if open_hour_utc is not None:
            if timeframe == "1d" and source == "okx:history-candles":
                stmt = stmt.where(okx_daily_open(MarketCandle.ts_open, open_hour_utc))
            else:
                stmt = stmt.where(func.extract("hour", MarketCandle.ts_open) == open_hour_utc)
        elif verified_only and timeframe == "1d" and source in (None, "okx:history-candles"):
            # Reference charts use native days where available. A legacy UTC-only
            # archive is still readable; combining both produces overlapping candles.
            # A forming or unconfirmed native bar cannot hide a verified UTC
            # archive. Choose once per instrument, independent of zoom / LIMIT.
            as_of = datetime.now(timezone.utc)
            sqlite = self.session.get_bind().dialect.name == "sqlite"
            native = aliased(MarketCandle)
            native_exists = (
                select(native.candle_id)
                .where(
                    native.instrument_id == instrument_id,
                    native.timeframe == timeframe,
                    native.source == "okx:history-candles",
                    okx_daily_open(native.ts_open, 16),
                    _verified_okx_day(native, as_of, sqlite=sqlite),
                )
                .exists()
            )
            # Select the source before LIMIT so an unrelated observation at
            # the same timestamp cannot displace a valid chart candle.
            okx_instrument = (
                select(Instrument.instrument_id)
                .where(
                    Instrument.instrument_id == instrument_id,
                    func.lower(Instrument.venue) == "okx",
                    func.upper(Instrument.asset_class) == "SPOT",
                )
                .exists()
            )
            stmt = stmt.where(
                or_(
                    and_(~okx_instrument, MarketCandle.source != "okx:history-candles"),
                    and_(
                        MarketCandle.source == "okx:history-candles",
                        okx_daily_open(MarketCandle.ts_open),
                        _verified_okx_day(MarketCandle, as_of, sqlite=sqlite),
                        or_(func.extract("hour", MarketCandle.ts_open) == 16, ~native_exists),
                    ),
                )
            )
        order_by = asc(MarketCandle.ts_open) if ascending else desc(MarketCandle.ts_open)
        stmt = stmt.order_by(order_by).limit(limit)
        result = await self.session.execute(stmt)
        candles = list(result.scalars().all())
        ordered = candles if ascending else list(reversed(candles))
        if not verified_only:
            return ordered
        # 与 list_candles 同一判定：只保留可核验的已收盘事实。
        now = datetime.now(timezone.utc)
        return [
            row
            for row in ordered
            if candle_is_verified_close(
                timeframe=row.timeframe,
                ts_open=row.ts_open,
                source=row.source,
                created_at=row.created_at,
                closed_confirmed_at=row.closed_confirmed_at,
                now=now,
            )
        ]

    async def get_page_snapshot_cache(self, cache_key: str) -> PageSnapshotCache | None:
        result = await self.session.execute(
            select(PageSnapshotCache).where(PageSnapshotCache.cache_key == cache_key)
        )
        return result.scalar_one_or_none()

    async def upsert_page_snapshot_cache(
        self,
        *,
        cache_key: str,
        page_type: str,
        payload_json: dict,
        status: str,
        cache_state: str | None = None,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        snapshot_at: datetime | None = None,
        data_ts: datetime | None = None,
        expires_at: datetime | None = None,
        source_updated_at: datetime | None = None,
        source_version: str = "v1",
        cost_ms: int | None = None,
        last_error: str | None = None,
        meta_json: dict | None = None,
    ) -> PageSnapshotCache:
        normalized_state = cache_state or status
        values = {
            "cache_key": cache_key,
            "page_type": page_type,
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "payload_json": jsonable_encoder(payload_json),
            "status": status,
            "cache_state": normalized_state,
            "snapshot_at": snapshot_at,
            "data_ts": data_ts,
            "expires_at": expires_at,
            "source_updated_at": source_updated_at,
            "source_version": source_version,
            "cost_ms": cost_ms,
            "last_error": last_error,
            "meta_json": jsonable_encoder(meta_json or {}),
        }
        dialect_name = self.session.bind.dialect.name if self.session.bind else "sqlite"
        insert_stmt = (
            postgresql_insert(PageSnapshotCache)
            if dialect_name == "postgresql"
            else sqlite_insert(PageSnapshotCache)
        ).values(**values)
        update_cols = {
            column: getattr(insert_stmt.excluded, column)
            for column in values
            if column != "cache_key"
        }
        # A SELECT followed by INSERT is unsafe during cold-start fan-out:
        # multiple sessions can observe a miss before the writer gate commits.
        # Let the database resolve that race atomically on the stable cache key.
        update_cols["updated_at"] = func.now()
        await self.session.execute(
            insert_stmt.on_conflict_do_update(
                index_elements=["cache_key"],
                set_=update_cols,
            )
        )
        await self.session.flush()
        # The dialect upsert bypasses ORM state. A caller can still hold the
        # previous publication in this session. Refresh just the affected row
        # so the returned identity, window and payload match this transaction.
        model = await self.session.scalar(
            select(PageSnapshotCache)
            .where(PageSnapshotCache.cache_key == cache_key)
            .execution_options(populate_existing=True)
        )
        if model is None:  # pragma: no cover - defensive database contract
            raise RuntimeError(f"page snapshot upsert missing after flush: {cache_key}")
        return model

    async def delete_expired_page_snapshot_cache(
        self, now: datetime | None = None, limit: int = 500
    ) -> int:
        now = now or datetime.now(timezone.utc)
        rows = await self.session.execute(
            select(PageSnapshotCache.cache_id)
            .where(
                PageSnapshotCache.expires_at.is_not(None),
                PageSnapshotCache.expires_at < now,
                # A bounded canonical head keeps LKG and incremental provenance.
                # Expiry changes availability, not its retention policy.
                PageSnapshotCache.page_type != "research_price",
            )
            .order_by(PageSnapshotCache.expires_at.asc())
            .limit(limit)
        )
        cache_ids = list(rows.scalars().all())
        if not cache_ids:
            return 0
        await self.session.execute(
            delete(PageSnapshotCache).where(PageSnapshotCache.cache_id.in_(cache_ids))
        )
        await self.session.flush()
        return len(cache_ids)

    async def get_computed_dataset_cache(self, cache_key: str) -> ComputedDatasetCache | None:
        result = await self.session.execute(
            select(ComputedDatasetCache).where(ComputedDatasetCache.cache_key == cache_key)
        )
        return result.scalar_one_or_none()

    async def upsert_computed_dataset_cache(
        self,
        *,
        cache_key: str,
        dataset_type: str,
        payload_json: dict,
        cache_state: str,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        source_data_ts: datetime | None = None,
        source_hash: str | None = None,
        source_version: str = "v1",
        calculated_at: datetime | None = None,
        expires_at: datetime | None = None,
        cost_ms: int | None = None,
        error_message: str | None = None,
        meta_json: dict | None = None,
    ) -> ComputedDatasetCache:
        # V1.5.4 C12: single-roundtrip upsert via dialect-native
        # INSERT ... ON CONFLICT DO UPDATE. The previous code did a
        # SELECT first, then an INSERT or UPDATE; this collapses both
        # into one statement and saves one round-trip per upsert.
        # We pin dialect via the engine's dialect name so SQLite tests
        # and Postgres production both go through the same path.
        encoded_payload = jsonable_encoder(payload_json)
        encoded_meta = jsonable_encoder(meta_json or {})
        values = {
            "cache_key": cache_key,
            "dataset_type": dataset_type,
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "source_data_ts": source_data_ts,
            "source_hash": source_hash,
            "payload_json": encoded_payload,
            "cache_state": cache_state,
            "source_version": source_version,
            "calculated_at": calculated_at,
            "expires_at": expires_at,
            "cost_ms": cost_ms,
            "error_message": error_message,
            "meta_json": encoded_meta,
        }
        dialect_name = self.session.bind.dialect.name if self.session.bind else "sqlite"
        insert_stmt = (
            postgresql_insert(ComputedDatasetCache)
            if dialect_name == "postgresql"
            else sqlite_insert(ComputedDatasetCache)
        ).values(**values)
        # Do not touch the unique cache_key on update; the conflict
        # target is the only thing that should remain stable.
        update_cols = {
            col: getattr(insert_stmt.excluded, col)
            for col in (
                "dataset_type",
                "instrument_id",
                "timeframe",
                "source_data_ts",
                "source_hash",
                "payload_json",
                "cache_state",
                "source_version",
                "calculated_at",
                "expires_at",
                "cost_ms",
                "error_message",
                "meta_json",
            )
        }
        upsert = insert_stmt.on_conflict_do_update(
            index_elements=["cache_key"],
            set_=update_cols,
        )
        await self.session.execute(upsert)
        await self.session.flush()
        return await self.get_computed_dataset_cache(cache_key)

    async def delete_expired_computed_dataset_cache(
        self, now: datetime | None = None, limit: int = 500
    ) -> int:
        now = now or datetime.now(timezone.utc)
        rows = await self.session.execute(
            select(ComputedDatasetCache.dataset_cache_id)
            .where(
                ComputedDatasetCache.expires_at.is_not(None),
                ComputedDatasetCache.expires_at < now,
            )
            .order_by(ComputedDatasetCache.expires_at.asc())
            .limit(limit)
        )
        cache_ids = list(rows.scalars().all())
        if not cache_ids:
            return 0
        await self.session.execute(
            delete(ComputedDatasetCache).where(ComputedDatasetCache.dataset_cache_id.in_(cache_ids))
        )
        await self.session.flush()
        return len(cache_ids)

    async def add_indicator_value(self, value: IndicatorValue) -> IndicatorValue:
        result = await self.session.execute(
            select(IndicatorValue).where(
                IndicatorValue.instrument_id == value.instrument_id,
                IndicatorValue.timeframe == value.timeframe,
                IndicatorValue.indicator_name == value.indicator_name,
                IndicatorValue.params_hash == value.params_hash,
                IndicatorValue.ts_value == value.ts_value,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            existing.value_json = value.value_json
            await self.session.flush()
            return existing
        self.session.add(value)
        await self.session.flush()
        return value

    async def list_indicator_values(
        self,
        instrument_id: str,
        timeframe: str,
        indicator_name: str | None = None,
        limit: int = 50,
    ) -> list[IndicatorValue]:
        stmt = select(IndicatorValue).where(
            IndicatorValue.instrument_id == instrument_id,
            IndicatorValue.timeframe == timeframe,
        )
        if indicator_name:
            stmt = stmt.where(IndicatorValue.indicator_name == indicator_name)
        stmt = stmt.order_by(desc(IndicatorValue.ts_value)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_indicator_refresh_policy(
        self, policy: IndicatorRefreshPolicy
    ) -> IndicatorRefreshPolicy:
        result = await self.session.execute(
            select(IndicatorRefreshPolicy).where(
                IndicatorRefreshPolicy.instrument_id == policy.instrument_id,
                IndicatorRefreshPolicy.timeframe == policy.timeframe,
                IndicatorRefreshPolicy.price_kind == policy.price_kind,
                IndicatorRefreshPolicy.source_preference == policy.source_preference,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(policy)
            await self.session.flush()
            return policy
        existing.is_enabled = policy.is_enabled
        existing.persist_candles = policy.persist_candles
        existing.fetch_limit = policy.fetch_limit
        existing.parameters_json = policy.parameters_json
        await self.session.flush()
        return existing

    async def list_indicator_refresh_policies(
        self,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        enabled_only: bool = False,
    ) -> list[IndicatorRefreshPolicy]:
        stmt = select(IndicatorRefreshPolicy)
        if instrument_id:
            stmt = stmt.where(IndicatorRefreshPolicy.instrument_id == instrument_id)
        if timeframe:
            stmt = stmt.where(IndicatorRefreshPolicy.timeframe == timeframe)
        if enabled_only:
            stmt = stmt.where(IndicatorRefreshPolicy.is_enabled.is_(True))
        stmt = stmt.order_by(IndicatorRefreshPolicy.instrument_id, IndicatorRefreshPolicy.timeframe)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def delete_indicator_refresh_policy(self, policy_id: int) -> bool:
        policy = await self.session.get(IndicatorRefreshPolicy, policy_id)
        if policy is None:
            return False
        await self.session.delete(policy)
        await self.session.flush()
        return True

    async def add_market_event(self, event: MarketEvent) -> MarketEvent:
        matched = await self._find_matching_market_event(event)
        if matched is not None and matched.event_id != event.event_id:
            event.event_id = matched.event_id
        # 2026-08-11: 冻结事件不会被管道覆盖
        existing = await self.session.get(MarketEvent, event.event_id)
        if existing is not None and existing.is_frozen:
            return existing
        if existing is not None:
            from app.services.translation.payload import merge_translation_payload

            event.payload_json = merge_translation_payload(
                existing.payload_json,
                event.payload_json,
                old_title=existing.title,
                old_summary=existing.summary,
                title=event.title,
                summary=event.summary,
            )
        dialect_name = self.session.get_bind().dialect.name
        if dialect_name in {"sqlite", "postgresql"}:
            row = {
                "event_id": event.event_id,
                "category": event.category,
                "title": event.title,
                "summary": event.summary,
                "source": event.source,
                "reliability": event.reliability,
                "ts_event": event.ts_event,
                "payload_json": event.payload_json,
            }
            insert_stmt = (
                sqlite_insert(MarketEvent)
                if dialect_name == "sqlite"
                else postgresql_insert(MarketEvent)
            )
            upsert_stmt = insert_stmt.values(row).on_conflict_do_update(
                index_elements=["event_id"],
                set_={
                    "category": insert_stmt.excluded.category,
                    "title": insert_stmt.excluded.title,
                    "summary": insert_stmt.excluded.summary,
                    "source": insert_stmt.excluded.source,
                    "reliability": insert_stmt.excluded.reliability,
                    "ts_event": insert_stmt.excluded.ts_event,
                    "payload_json": insert_stmt.excluded.payload_json,
                },
            )
            await self.session.execute(upsert_stmt)
            await self.session.flush()
            return await self.session.get(MarketEvent, event.event_id, populate_existing=True)
        if existing is not None:
            existing.category = event.category
            existing.title = event.title
            existing.summary = event.summary
            existing.source = event.source
            existing.reliability = event.reliability
            existing.ts_event = event.ts_event
            existing.payload_json = event.payload_json
            await self.session.flush()
            return existing
        self.session.add(event)
        await self.session.flush()
        return event

    async def get_translation_cache(
        self,
        *,
        provider: str,
        target_language: str,
        source_text_hash: str,
    ) -> TranslationCache | None:
        result = await self.session.execute(
            select(TranslationCache).where(
                TranslationCache.provider == provider,
                TranslationCache.target_language == target_language,
                TranslationCache.source_text_hash == source_text_hash,
            )
        )
        return result.scalar_one_or_none()

    async def upsert_translation_cache(self, cache: TranslationCache) -> TranslationCache:
        existing = await self.get_translation_cache(
            provider=cache.provider,
            target_language=cache.target_language,
            source_text_hash=cache.source_text_hash,
        )
        if existing is None:
            self.session.add(cache)
            await self.session.flush()
            return cache
        existing.source_text = cache.source_text
        existing.translated_text = cache.translated_text
        existing.status = cache.status
        existing.error_message = cache.error_message
        existing.retry_after = cache.retry_after
        existing.hit_count = cache.hit_count
        await self.session.flush()
        return existing

    async def get_translation_text_cache(
        self,
        *,
        provider: str,
        source_language: str,
        target_language: str,
        normalized_text_hash: str,
    ) -> TranslationTextCache | None:
        result = await self.session.execute(
            select(TranslationTextCache).where(
                TranslationTextCache.provider == provider,
                TranslationTextCache.source_language == source_language,
                TranslationTextCache.target_language == target_language,
                TranslationTextCache.normalized_text_hash == normalized_text_hash,
            )
        )
        return result.scalar_one_or_none()

    async def upsert_translation_text_cache(
        self, cache: TranslationTextCache
    ) -> TranslationTextCache:
        existing = await self.get_translation_text_cache(
            provider=cache.provider,
            source_language=cache.source_language,
            target_language=cache.target_language,
            normalized_text_hash=cache.normalized_text_hash,
        )
        if existing is None:
            self.session.add(cache)
            await self.session.flush()
            return cache
        existing.normalized_text = cache.normalized_text
        existing.translated_text = cache.translated_text
        existing.status = cache.status
        existing.error_message = cache.error_message
        existing.retry_after = cache.retry_after
        existing.hit_count = cache.hit_count
        await self.session.flush()
        return existing

    async def get_translation_job(self, dedupe_key: str) -> TranslationJob | None:
        result = await self.session.execute(
            select(TranslationJob).where(TranslationJob.dedupe_key == dedupe_key)
        )
        return result.scalar_one_or_none()

    async def upsert_translation_job(self, job: TranslationJob) -> TranslationJob:
        existing = await self.get_translation_job(job.dedupe_key)
        if existing is None:
            self.session.add(job)
            await self.session.flush()
            return job
        existing.provider = job.provider
        existing.source_language = job.source_language
        existing.target_language = job.target_language
        existing.segment_count = job.segment_count
        existing.status = job.status
        existing.error_message = job.error_message
        existing.scheduled_at = job.scheduled_at
        existing.started_at = job.started_at
        existing.finished_at = job.finished_at
        await self.session.flush()
        return existing

    async def list_translation_jobs(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[TranslationJob]:
        stmt = select(TranslationJob)
        if status is not None:
            stmt = stmt.where(TranslationJob.status == status)
        stmt = stmt.order_by(desc(TranslationJob.scheduled_at)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_market_event_translation_map(
        self, mapping: MarketEventTranslationMap
    ) -> MarketEventTranslationMap:
        result = await self.session.execute(
            select(MarketEventTranslationMap).where(
                MarketEventTranslationMap.event_id == mapping.event_id,
                MarketEventTranslationMap.field_name == mapping.field_name,
                MarketEventTranslationMap.provider == mapping.provider,
                MarketEventTranslationMap.target_language == mapping.target_language,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(mapping)
            await self.session.flush()
            return mapping
        existing.source_language = mapping.source_language
        existing.normalized_text_hash = mapping.normalized_text_hash
        existing.status = mapping.status
        existing.translated_text = mapping.translated_text
        existing.error_message = mapping.error_message
        await self.session.flush()
        return existing

    async def list_market_event_translation_maps(
        self,
        event_id: str,
        *,
        provider: str | None = None,
        target_language: str | None = None,
    ) -> list[MarketEventTranslationMap]:
        stmt = select(MarketEventTranslationMap).where(
            MarketEventTranslationMap.event_id == event_id
        )
        if provider is not None:
            stmt = stmt.where(MarketEventTranslationMap.provider == provider)
        if target_language is not None:
            stmt = stmt.where(MarketEventTranslationMap.target_language == target_language)
        result = await self.session.execute(stmt.order_by(MarketEventTranslationMap.field_name))
        return list(result.scalars().all())

    async def count_market_event_translation_maps_by_status(
        self,
        *,
        target_language: str | None = None,
        provider: str | None = None,
    ) -> dict[str, int]:
        """Aggregate MarketEventTranslationMap rows grouped by `status`.

        Returns a mapping like ``{"translated": 12, "pending": 4, "error": 1}``.
        Always includes a "total" key for the row count under the same filters.
        Used by the translation status endpoint so the public stats reflect the
        normalized translation table rather than denormalized payload fields.
        """
        stmt = select(
            MarketEventTranslationMap.status,
            func.count(MarketEventTranslationMap.id),
        ).group_by(MarketEventTranslationMap.status)
        if target_language is not None:
            stmt = stmt.where(MarketEventTranslationMap.target_language == target_language)
        if provider is not None:
            stmt = stmt.where(MarketEventTranslationMap.provider == provider)
        result = await self.session.execute(stmt)
        counts: dict[str, int] = {}
        total = 0
        for status_value, count_value in result.all():
            key = str(status_value or "unknown")
            count_int = int(count_value or 0)
            counts[key] = count_int
            total += count_int
        counts["total"] = total
        return counts

    async def add_market_event_links(self, links: list[MarketEventInstrument]) -> None:
        if not links:
            return
        event_id = links[0].event_id
        existing_result = await self.session.execute(
            select(MarketEventInstrument.instrument_id).where(
                MarketEventInstrument.event_id == event_id
            )
        )
        existing_ids = {row[0] for row in existing_result.all()}
        pending = [link for link in links if link.instrument_id not in existing_ids]
        if not pending:
            return
        self.session.add_all(pending)
        await self.session.flush()

    async def get_market_event(self, event_id: str) -> MarketEvent | None:
        return await self.session.get(MarketEvent, event_id)

    async def list_market_events(
        self,
        limit: int = 50,
        category: str | None = None,
        instrument_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
    ) -> list[MarketEvent]:
        stmt = select(MarketEvent)
        if instrument_id is not None:
            stmt = stmt.join(
                MarketEventInstrument, MarketEventInstrument.event_id == MarketEvent.event_id
            ).where(MarketEventInstrument.instrument_id == instrument_id)
        if category is not None:
            stmt = stmt.where(MarketEvent.category == category)
        if from_ts is not None:
            stmt = stmt.where(MarketEvent.ts_event >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(MarketEvent.ts_event <= to_ts)
        fetch_limit = max(limit * 4, limit)
        result = await self.session.execute(
            stmt.order_by(desc(MarketEvent.ts_event)).limit(fetch_limit)
        )
        items = list(result.scalars().all())
        deduped: list[MarketEvent] = []
        seen: set[tuple[str, str, str]] = set()
        for item in items:
            key = self._market_event_dedupe_key(item)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            if len(deduped) >= limit:
                break
        return deduped

    async def list_recent_market_events(self, limit: int = 100) -> list[MarketEvent]:
        result = await self.session.execute(
            select(MarketEvent).order_by(desc(MarketEvent.ts_event)).limit(limit)
        )
        return list(result.scalars().all())

    async def list_translation_candidates(
        self, limit: int = 100, *, before: tuple[datetime, str] | None = None
    ) -> list[MarketEvent]:
        # Stable keyset pagination lets the background worker reach older
        # unfinished events even when the newest page is completely translated.
        stmt = select(MarketEvent)
        if before is not None:
            stmt = stmt.where(tuple_(MarketEvent.ts_event, MarketEvent.event_id) < before)
        result = await self.session.execute(
            stmt.order_by(desc(MarketEvent.ts_event), desc(MarketEvent.event_id)).limit(limit)
        )
        return list(result.scalars().all())

    async def list_market_event_instrument_ids(self, event_ids: list[str]) -> dict[str, list[str]]:
        if not event_ids:
            return {}
        result = await self.session.execute(
            select(MarketEventInstrument).where(MarketEventInstrument.event_id.in_(event_ids))
        )
        mapping: dict[str, list[str]] = {}
        for link in result.scalars().all():
            mapping.setdefault(link.event_id, []).append(link.instrument_id)
        return mapping

    async def upsert_indicator_definition(
        self, definition: IndicatorDefinition
    ) -> IndicatorDefinition:
        existing = await self.session.get(IndicatorDefinition, definition.indicator_key)
        if existing is None:
            self.session.add(definition)
            await self.session.flush()
            return definition
        existing.display_name = definition.display_name
        existing.category = definition.category
        existing.family = definition.family
        existing.source_provider = definition.source_provider
        existing.source_kind = definition.source_kind
        existing.calc_engine = definition.calc_engine
        existing.calc_params_json = definition.calc_params_json
        existing.supported_assets_json = definition.supported_assets_json
        existing.supported_timeframes_json = definition.supported_timeframes_json
        existing.output_fields_json = definition.output_fields_json
        existing.signal_states_json = definition.signal_states_json
        existing.default_thresholds_json = definition.default_thresholds_json
        existing.use_cases_json = definition.use_cases_json
        existing.is_enabled = definition.is_enabled
        await self.session.flush()
        return existing

    async def list_indicator_definitions(
        self,
        category: str | None = None,
        family: str | None = None,
        source_provider: str | None = None,
        enabled_only: bool = False,
    ) -> list[IndicatorDefinition]:
        stmt = select(IndicatorDefinition)
        if category:
            stmt = stmt.where(IndicatorDefinition.category == category)
        if family:
            stmt = stmt.where(IndicatorDefinition.family == family)
        if source_provider:
            stmt = stmt.where(IndicatorDefinition.source_provider == source_provider)
        if enabled_only:
            stmt = stmt.where(IndicatorDefinition.is_enabled.is_(True))
        stmt = stmt.order_by(
            IndicatorDefinition.category,
            IndicatorDefinition.family,
            IndicatorDefinition.indicator_key,
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_indicator_definition(self, indicator_key: str) -> IndicatorDefinition | None:
        return await self.session.get(IndicatorDefinition, indicator_key)

    async def upsert_monitoring_policy(
        self, policy: IndicatorMonitoringPolicy
    ) -> IndicatorMonitoringPolicy:
        result = await self.session.execute(
            select(IndicatorMonitoringPolicy).where(
                IndicatorMonitoringPolicy.indicator_key == policy.indicator_key,
                IndicatorMonitoringPolicy.scope_type == policy.scope_type,
                IndicatorMonitoringPolicy.instrument_id == policy.instrument_id,
                IndicatorMonitoringPolicy.asset_code == policy.asset_code,
                IndicatorMonitoringPolicy.timeframe == policy.timeframe,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(policy)
            await self.session.flush()
            return policy
        existing.mode = policy.mode
        existing.interval_seconds = policy.interval_seconds
        existing.cron_expr = policy.cron_expr
        existing.timezone = policy.timezone
        existing.event_key = policy.event_key
        existing.calendar_source = policy.calendar_source
        existing.release_key = policy.release_key
        existing.fallback_interval_seconds = policy.fallback_interval_seconds
        existing.priority = policy.priority
        existing.is_enabled = policy.is_enabled
        if policy.next_run_at is not None:
            existing.next_run_at = policy.next_run_at
        await self.session.flush()
        return existing

    async def list_monitoring_policies(
        self,
        enabled_only: bool = False,
        due_only: bool = False,
        instrument_id: str | None = None,
        category: str | None = None,
        event_key: str | None = None,
        as_of: datetime | None = None,
    ) -> list[IndicatorMonitoringPolicy]:
        stmt = select(IndicatorMonitoringPolicy)
        if enabled_only:
            stmt = stmt.where(IndicatorMonitoringPolicy.is_enabled.is_(True))
        if due_only and as_of is not None:
            stmt = stmt.where(
                or_(
                    IndicatorMonitoringPolicy.next_run_at.is_(None),
                    IndicatorMonitoringPolicy.next_run_at <= as_of,
                )
            )
        if instrument_id:
            stmt = stmt.where(
                or_(
                    IndicatorMonitoringPolicy.instrument_id == instrument_id,
                    IndicatorMonitoringPolicy.instrument_id.is_(None),
                )
            )
        if event_key:
            stmt = stmt.where(IndicatorMonitoringPolicy.event_key == event_key)
        stmt = stmt.order_by(
            IndicatorMonitoringPolicy.priority, IndicatorMonitoringPolicy.indicator_key
        )
        result = await self.session.execute(stmt)
        items = list(result.scalars().all())
        if category is None:
            return items
        definitions = {
            item.indicator_key: item
            for item in await self.list_indicator_definitions(category=category)
        }
        return [item for item in items if item.indicator_key in definitions]

    async def update_monitoring_policy_schedule(
        self,
        policy_id: str,
        *,
        last_run_at: datetime | None = None,
        next_run_at: datetime | None = None,
    ) -> None:
        policy = await self.session.get(IndicatorMonitoringPolicy, policy_id)
        if policy is None:
            return
        policy.last_run_at = last_run_at
        policy.next_run_at = next_run_at
        await self.session.flush()

    async def add_or_update_observation(
        self, observation: IndicatorObservation
    ) -> IndicatorObservation:
        result = await self.session.execute(
            select(IndicatorObservation).where(
                IndicatorObservation.dedupe_key == observation.dedupe_key
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(observation)
            await self.session.flush()
            return observation
        contract = (existing.value_json or {}).get("observation_contract")
        if contract in {"dmi-immutable-v1", "bbands-immutable-v1", "rsi-immutable-v1"}:
            if (
                existing.value_num != observation.value_num
                or existing.value_json != observation.value_json
            ):
                name = {
                    "dmi-immutable-v1": "dmi",
                    "bbands-immutable-v1": "bbands",
                    "rsi-immutable-v1": "rsi",
                }[contract]
                raise ValueError(f"immutable_{name}_observation_conflict")
            return existing
        existing.value_num = observation.value_num
        existing.value_text = observation.value_text
        existing.value_json = observation.value_json
        existing.baseline_num = observation.baseline_num
        existing.delta_num = observation.delta_num
        existing.zscore_num = observation.zscore_num
        existing.percentile_num = observation.percentile_num
        existing.signal_state = observation.signal_state
        existing.signal_score = observation.signal_score
        existing.source_provider = observation.source_provider
        existing.source_ref = observation.source_ref
        existing.source_granularity = observation.source_granularity
        existing.is_preliminary = observation.is_preliminary
        existing.quality_score = observation.quality_score
        existing.run_id = observation.run_id
        existing.effective_start_ts = observation.effective_start_ts
        existing.effective_end_ts = observation.effective_end_ts
        await self.session.flush()
        return existing

    async def append_cpi_observation(
        self, observation: IndicatorObservation
    ) -> IndicatorObservation:
        """Append a content-addressed CPI input revision; never mutate a prior fact.

        The policy's existing writer transaction covers this read, flush and
        eventual commit/rollback. Identical inputs retain their first recording.
        """
        if (observation.value_json or {}).get("observation_contract") != "macro-cpi-yearly-v1":
            raise ValueError("cpi_observation_contract_required")
        existing = await self.session.scalar(
            select(IndicatorObservation).where(
                IndicatorObservation.dedupe_key == observation.dedupe_key
            )
        )
        if existing is not None:
            if (
                existing.value_num != observation.value_num
                or existing.value_json != observation.value_json
            ):
                raise ValueError("immutable_cpi_observation_conflict")
            return existing
        self.session.add(observation)
        await self.session.flush()
        return observation

    async def append_market_quote(self, observation: IndicatorObservation) -> IndicatorObservation:
        """Content-addressed reference quote; its source facts are immutable."""
        if (observation.value_json or {}).get("observation_contract") != "macro-market-quote-v1":
            raise ValueError("market_quote_contract_required")
        existing = await self.session.scalar(
            select(IndicatorObservation).where(
                IndicatorObservation.dedupe_key == observation.dedupe_key
            )
        )
        if existing is not None:
            if (
                existing.value_num != observation.value_num
                or existing.value_json != observation.value_json
                or existing.observation_ts
                != observation.observation_ts.replace(tzinfo=existing.observation_ts.tzinfo)
                or existing.source_ref != observation.source_ref
            ):
                raise ValueError("immutable_market_quote_conflict")
            return existing
        self.session.add(observation)
        await self.session.flush()
        return observation

    async def list_indicator_observations(
        self,
        indicator_key: str | None = None,
        instrument_id: str | None = None,
        asset_code: str | None = None,
        timeframe: str | None = None,
        category: str | None = None,
        start_ts: datetime | None = None,
        end_ts: datetime | None = None,
        limit: int = 100,
        source_ref: str | None = None,
    ) -> list[IndicatorObservation]:
        stmt = select(IndicatorObservation)
        if indicator_key:
            stmt = stmt.where(IndicatorObservation.indicator_key == indicator_key)
        if source_ref is not None:
            stmt = stmt.where(IndicatorObservation.source_ref == source_ref)
        if instrument_id:
            stmt = stmt.where(IndicatorObservation.instrument_id == instrument_id)
        if asset_code:
            stmt = stmt.where(IndicatorObservation.asset_code == asset_code)
        if timeframe:
            stmt = stmt.where(IndicatorObservation.timeframe == timeframe)
        if category:
            stmt = stmt.where(IndicatorObservation.category == category)
        if start_ts:
            stmt = stmt.where(IndicatorObservation.observation_ts >= start_ts)
        if end_ts:
            stmt = stmt.where(IndicatorObservation.observation_ts <= end_ts)
        stmt = stmt.where(self._observation_provenance_filter())
        stmt = stmt.order_by(*self._observation_recency_order()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_latest_observations_by_key(
        self,
        *,
        category: str | None = None,
        timeframe: str | None = None,
        instrument_id: str | None = None,
        limit_per_key: int = 1,
    ) -> list[IndicatorObservation]:
        """Return the latest ``limit_per_key`` observations per
        ``indicator_key`` (optionally filtered by category / timeframe /
        instrument_id). Uses a window function so the database returns
        at most ``N * K`` rows where N = limit_per_key and K = number
        of distinct indicator_key values.

        Replaces the previous pattern of ``list_indicator_observations(
        category=X, limit=5000)`` followed by a Python-side
        ``latest_by_key`` dedupe that walked every row.
        """
        from sqlalchemy import func

        key = IndicatorObservation.indicator_key
        rn_col = (
            func.row_number()
            .over(
                partition_by=key,
                order_by=self._observation_recency_order(),
            )
            .label("rn")
        )
        stmt = select(IndicatorObservation, rn_col)
        if category:
            stmt = stmt.where(IndicatorObservation.category == category)
        if timeframe:
            stmt = stmt.where(IndicatorObservation.timeframe == timeframe)
        if instrument_id:
            stmt = stmt.where(IndicatorObservation.instrument_id == instrument_id)
        stmt = stmt.where(self._observation_provenance_filter())
        stmt = stmt.order_by(key, *self._observation_recency_order())
        sub = stmt.subquery()
        observation_alias = aliased(IndicatorObservation, sub)
        outer = select(observation_alias).where(sub.c.rn <= limit_per_key)
        result = await self.session.execute(outer)
        return list(result.scalars().all())

    async def latest_observation(
        self,
        indicator_key: str,
        instrument_id: str | None = None,
        asset_code: str | None = None,
        timeframe: str | None = None,
    ) -> IndicatorObservation | None:
        stmt = select(IndicatorObservation).where(
            IndicatorObservation.indicator_key == indicator_key
        )
        if instrument_id is not None:
            stmt = stmt.where(IndicatorObservation.instrument_id == instrument_id)
        if asset_code is not None:
            stmt = stmt.where(IndicatorObservation.asset_code == asset_code)
        if timeframe is not None:
            stmt = stmt.where(IndicatorObservation.timeframe == timeframe)
        stmt = stmt.where(self._observation_provenance_filter())
        stmt = stmt.order_by(*self._observation_recency_order()).limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def upsert_alert_rule(self, rule: IndicatorAlertRule) -> IndicatorAlertRule:
        existing = await self.session.get(IndicatorAlertRule, rule.rule_key)
        if existing is None:
            self.session.add(rule)
            await self.session.flush()
            return rule
        existing.indicator_key = rule.indicator_key
        existing.enabled = rule.enabled
        existing.severity = rule.severity
        existing.category = rule.category
        existing.scope_type = rule.scope_type
        existing.condition_type = rule.condition_type
        existing.comparator = rule.comparator
        existing.threshold_num = rule.threshold_num
        existing.lower_threshold_num = rule.lower_threshold_num
        existing.upper_threshold_num = rule.upper_threshold_num
        existing.state_value = rule.state_value
        existing.percentile_ref_window_points = rule.percentile_ref_window_points
        existing.consecutive_points = rule.consecutive_points
        existing.dedupe_window_seconds = rule.dedupe_window_seconds
        existing.cooldown_seconds = rule.cooldown_seconds
        existing.action_channels_json = rule.action_channels_json
        existing.message_template = rule.message_template
        existing.extra_config_json = rule.extra_config_json
        await self.session.flush()
        return existing

    async def list_alert_rules(
        self,
        enabled_only: bool = False,
        category: str | None = None,
        indicator_key: str | None = None,
    ) -> list[IndicatorAlertRule]:
        stmt = select(IndicatorAlertRule)
        if enabled_only:
            stmt = stmt.where(IndicatorAlertRule.enabled.is_(True))
        if category:
            stmt = stmt.where(IndicatorAlertRule.category == category)
        if indicator_key:
            stmt = stmt.where(IndicatorAlertRule.indicator_key == indicator_key)
        stmt = stmt.order_by(IndicatorAlertRule.category, IndicatorAlertRule.rule_key)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def add_alert_event(self, event: IndicatorAlertEvent) -> IndicatorAlertEvent:
        result = await self.session.execute(
            select(IndicatorAlertEvent).where(IndicatorAlertEvent.dedupe_key == event.dedupe_key)
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            return existing
        self.session.add(event)
        await self.session.flush()
        return event

    async def latest_alert_event(
        self,
        rule_key: str,
        scope: str = "",
        timeframe: str = "",
    ) -> IndicatorAlertEvent | None:
        stmt = (
            select(IndicatorAlertEvent)
            .where(IndicatorAlertEvent.rule_key == rule_key)
            .order_by(desc(IndicatorAlertEvent.triggered_at))
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_alert_events(
        self,
        status: str | None = None,
        severity: str | None = None,
        category: str | None = None,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        limit: int = 100,
    ) -> list[IndicatorAlertEvent]:
        stmt = select(IndicatorAlertEvent)
        if status:
            stmt = stmt.where(IndicatorAlertEvent.status == status)
        if severity:
            stmt = stmt.where(IndicatorAlertEvent.severity == severity)
        if instrument_id:
            stmt = stmt.where(IndicatorAlertEvent.instrument_id == instrument_id)
        if timeframe:
            stmt = stmt.where(IndicatorAlertEvent.timeframe == timeframe)
        if category:
            rules = [rule.rule_key for rule in await self.list_alert_rules(category=category)]
            if not rules:
                return []
            stmt = stmt.where(IndicatorAlertEvent.rule_key.in_(rules))
        stmt = stmt.order_by(desc(IndicatorAlertEvent.triggered_at)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_alert_event_status(
        self, alert_event_id: str, status: str
    ) -> IndicatorAlertEvent | None:
        event = await self.session.get(IndicatorAlertEvent, alert_event_id)
        if event is None:
            return None
        event.status = status
        event.resolved_at = (
            datetime.now(timezone.utc) if status in {"resolved", "suppressed"} else None
        )
        await self.session.flush()
        return event

    async def upsert_macro_event(self, event: MacroEventCalendar) -> MacroEventCalendar:
        result = await self.session.execute(
            select(MacroEventCalendar).where(
                MacroEventCalendar.provider_key == event.provider_key,
                MacroEventCalendar.event_key == event.event_key,
                MacroEventCalendar.scheduled_at == event.scheduled_at,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(event)
            await self.session.flush()
            return event
        existing_payload = dict(existing.payload_json or {})
        incoming_payload = dict(event.payload_json or {})
        if verified_schedule(incoming_payload):
            merged_provenance = {
                **(existing_payload.get("provenance") or {}),
                **(incoming_payload.get("provenance") or {}),
            }
            quarantined = {}
            for field, attribute in (
                ("actual", "actual_value_num"),
                ("consensus", "consensus_value_num"),
                ("previous", "previous_value_num"),
            ):
                old_value = getattr(existing, attribute)
                if verified_field(existing_payload, field):
                    if not verified_field(incoming_payload, field):
                        setattr(event, attribute, old_value)
                elif old_value is not None:
                    quarantined[attribute] = str(old_value)
            incoming_payload = {**existing_payload, **incoming_payload}
            incoming_payload["provenance"] = merged_provenance
            if quarantined:
                incoming_payload.setdefault(
                    "legacy_quarantine",
                    {
                        "reason": "unverified_calendar_values",
                        "original_values": quarantined,
                        "original_source_ref": existing.source_ref,
                    },
                )
            event.payload_json = incoming_payload
            for name, value in safe_event_values(event).items():
                setattr(event, name, value)
        existing.title = event.title
        existing.country_code = event.country_code
        existing.actual_value_num = event.actual_value_num
        existing.consensus_value_num = event.consensus_value_num
        existing.previous_value_num = event.previous_value_num
        existing.surprise_num = event.surprise_num
        existing.importance = event.importance
        existing.status = event.status
        existing.source_ref = event.source_ref
        existing.payload_json = event.payload_json
        await self.session.flush()
        return existing

    @staticmethod
    def _macro_event_projection(event: MacroEventCalendar) -> MacroEventCalendar:
        # Return a transient projection: sanitizing a GET never dirties the
        # attached ORM record or overwrites evidence needed for audit.
        names = (
            "event_id",
            "provider_key",
            "event_key",
            "country_code",
            "title",
            "scheduled_at",
            "importance",
            "source_ref",
            "payload_json",
        )
        values = {name: getattr(event, name) for name in names}
        return MacroEventCalendar(**values, **safe_event_values(event))

    async def list_macro_events(
        self,
        event_key: str | None = None,
        status: str | None = None,
        limit: int = 100,
        *,
        include_unverified: bool = False,
    ) -> list[MacroEventCalendar]:
        stmt = select(MacroEventCalendar)
        if event_key:
            stmt = stmt.where(MacroEventCalendar.event_key == event_key)
        if not include_unverified:
            stmt = stmt.where(
                MacroEventCalendar.payload_json["provenance"]["schedule_verified"]
                .as_boolean()
                .is_(True)
            )
        stmt = stmt.order_by(desc(MacroEventCalendar.scheduled_at))
        result = await self.session.execute(stmt)
        events = []
        for row in result.scalars():
            if include_unverified:
                projected = row
            elif verified_schedule(row.payload_json):
                projected = self._macro_event_projection(row)
            else:
                continue
            if status and projected.status != status:
                continue
            events.append(projected)
            if len(events) >= limit:
                break
        return events

    async def latest_macro_event(
        self, event_key: str, released_only: bool = False
    ) -> MacroEventCalendar | None:
        events = await self.list_macro_events(
            event_key, status="released" if released_only else None, limit=1
        )
        return events[0] if events else None

    async def upsert_macro_source_health(self, health: MacroSourceHealth) -> MacroSourceHealth:
        result = await self.session.execute(
            select(MacroSourceHealth).where(
                MacroSourceHealth.provider_key == health.provider_key,
                MacroSourceHealth.source_key == health.source_key,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            self.session.add(health)
            await self.session.flush()
            return health
        existing.status = health.status
        existing.message = health.message
        existing.last_success_at = health.last_success_at
        existing.last_failure_at = health.last_failure_at
        existing.latency_ms = health.latency_ms
        existing.payload_json = health.payload_json
        await self.session.flush()
        return existing

    async def list_macro_source_health(
        self, *, provider_key: str | None = None
    ) -> list[MacroSourceHealth]:
        stmt = select(MacroSourceHealth)
        if provider_key is not None:
            stmt = stmt.where(MacroSourceHealth.provider_key == provider_key)
        result = await self.session.execute(
            stmt.order_by(MacroSourceHealth.provider_key, MacroSourceHealth.source_key)
        )
        return list(result.scalars().all())

    async def add_indicator_run(self, run: IndicatorRun) -> IndicatorRun:
        self.session.add(run)
        await self.session.flush()
        return run

    async def finish_indicator_run(
        self,
        run_id: str,
        *,
        status: str,
        rows_written: int,
        error_code: str | None = None,
        error_message: str | None = None,
        finished_at: datetime | None = None,
        stats_json: dict | None = None,
    ) -> None:
        run = await self.session.get(IndicatorRun, run_id)
        if run is None:
            return
        run.status = status
        run.rows_written = rows_written
        run.error_code = error_code
        run.error_message = error_message
        run.finished_at = finished_at or datetime.now(timezone.utc)
        if stats_json is not None:
            run.stats_json = stats_json
        await self.session.flush()

    async def add_strategy_decision(self, decision: StrategyDecision) -> StrategyDecision:
        values = {
            column.name: getattr(decision, column.name)
            for column in StrategyDecision.__table__.columns
            if column.name not in {"id", "created_at"}
        }
        for json_column in (
            "evidence_json",
            "conflict_json",
            "action_plan_json",
            "payload_json",
        ):
            values[json_column] = jsonable_encoder(values[json_column])
        dialect_name = self.session.bind.dialect.name if self.session.bind else "sqlite"
        insert_stmt = (
            postgresql_insert(StrategyDecision)
            if dialect_name == "postgresql"
            else sqlite_insert(StrategyDecision)
        ).values(**values)
        # Decision facts are append-only and their deterministic decision_id is
        # the idempotency key. Concurrent snapshot builders may publish the same
        # fact, so duplicates must be ignored atomically rather than poisoning
        # the session with a uniqueness failure.
        await self.session.execute(
            insert_stmt.on_conflict_do_nothing(index_elements=["decision_id"])
        )
        await self.session.flush()
        persisted = await self.get_strategy_decision(decision.decision_id)
        if persisted is None:  # pragma: no cover - defensive database contract
            raise RuntimeError(
                f"strategy decision missing after idempotent insert: {decision.decision_id}"
            )
        return persisted

    async def get_strategy_decision(self, decision_id: str) -> StrategyDecision | None:
        result = await self.session.execute(
            select(StrategyDecision).where(StrategyDecision.decision_id == decision_id)
        )
        return result.scalar_one_or_none()

    async def list_strategy_decisions(
        self,
        *,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        limit: int = 100,
    ) -> list[StrategyDecision]:
        stmt = select(StrategyDecision)
        if instrument_id is not None:
            stmt = stmt.where(StrategyDecision.instrument_id == instrument_id)
        if timeframe is not None:
            stmt = stmt.where(StrategyDecision.timeframe == timeframe)
        stmt = stmt.order_by(desc(StrategyDecision.decision_ts)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def add_strategy_decision_outcome(
        self, outcome: StrategyDecisionOutcome
    ) -> StrategyDecisionOutcome:
        self.session.add(outcome)
        await self.session.flush()
        return outcome

    async def existing_strategy_decision_outcome_ids(
        self, decision_ids: list[str], *, outcome_version: str | None = None
    ) -> set[str]:
        """Check all requested identities without a result limit or oversized SQL IN list."""
        found: set[str] = set()
        for offset in range(0, len(decision_ids), 500):
            batch = decision_ids[offset : offset + 500]
            result = await self.session.execute(
                select(
                    StrategyDecisionOutcome.decision_id, StrategyDecisionOutcome.attribution_json
                ).where(StrategyDecisionOutcome.decision_id.in_(batch))
            )
            for decision_id, attribution in result:
                if outcome_version is None or (
                    isinstance(attribution, dict)
                    and attribution.get("outcome_version") == outcome_version
                ):
                    found.add(decision_id)
        return found

    async def list_strategy_decision_outcomes(
        self,
        *,
        decision_ids: list[str] | None = None,
        outcome_version: str | None = None,
        limit: int = 200,
    ) -> list[StrategyDecisionOutcome]:
        if decision_ids is not None and outcome_version is not None:
            # Old versions must not crowd out current outcomes. Count first so
            # even duplicates beyond a result limit cannot look unambiguous.
            outcomes: list[StrategyDecisionOutcome] = []
            version = StrategyDecisionOutcome.attribution_json["outcome_version"].as_string()
            for offset in range(0, len(decision_ids), 500):
                batch = decision_ids[offset : offset + 500]
                counts = await self.session.execute(
                    select(
                        StrategyDecisionOutcome.decision_id,
                        func.count(StrategyDecisionOutcome.id),
                    )
                    .where(
                        StrategyDecisionOutcome.decision_id.in_(batch), version == outcome_version
                    )
                    .group_by(StrategyDecisionOutcome.decision_id)
                )
                unique_ids = [decision_id for decision_id, count in counts if count == 1]
                if unique_ids:
                    rows = await self.session.execute(
                        select(StrategyDecisionOutcome).where(
                            StrategyDecisionOutcome.decision_id.in_(unique_ids),
                            version == outcome_version,
                        )
                    )
                    outcomes.extend(rows.scalars().all())
            return outcomes[:limit]
        stmt = select(StrategyDecisionOutcome)
        if decision_ids:
            stmt = stmt.where(StrategyDecisionOutcome.decision_id.in_(decision_ids))
        if outcome_version is not None:
            stmt = stmt.where(
                StrategyDecisionOutcome.attribution_json["outcome_version"].as_string()
                == outcome_version
            )
        stmt = stmt.order_by(desc(StrategyDecisionOutcome.created_at)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_strategy_iteration_proposal(
        self, proposal: StrategyIterationProposal
    ) -> StrategyIterationProposal:
        result = await self.session.execute(
            select(StrategyIterationProposal).where(
                StrategyIterationProposal.proposal_id == proposal.proposal_id
            )
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            existing.instrument_id = proposal.instrument_id
            existing.timeframe = proposal.timeframe
            existing.proposal_type = proposal.proposal_type
            existing.target_module = proposal.target_module
            existing.priority = proposal.priority
            existing.evidence_count = proposal.evidence_count
            existing.reason = proposal.reason
            existing.suggested_change_json = proposal.suggested_change_json
            existing.status = proposal.status
            existing.updated_at = proposal.updated_at
            await self.session.flush()
            return existing
        self.session.add(proposal)
        await self.session.flush()
        return proposal

    async def add_signal_outcome(self, outcome: SignalOutcome) -> SignalOutcome:
        """Upsert a signal outcome on (signal_type, signal_ref, timeframe, signal_ts).

        Re-signaling the same signal (same ref + ts) overwrites the recorded
        outcome instead of inserting a duplicate row — the model enforces the
        unique constraint ``uq_signal_outcome_signal``, so this matches both
        the round-trip and the upsert test expectations.
        """
        result = await self.session.execute(
            select(SignalOutcome).where(
                SignalOutcome.signal_type == outcome.signal_type,
                SignalOutcome.signal_ref == outcome.signal_ref,
                SignalOutcome.timeframe == outcome.timeframe,
                SignalOutcome.signal_ts == outcome.signal_ts,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            existing.instrument_id = outcome.instrument_id
            existing.entry_ref_price = outcome.entry_ref_price
            existing.bars_1 = outcome.bars_1
            existing.bars_3 = outcome.bars_3
            existing.bars_6 = outcome.bars_6
            existing.bars_12 = outcome.bars_12
            existing.bars_24 = outcome.bars_24
            existing.return_1 = outcome.return_1
            existing.return_3 = outcome.return_3
            existing.return_6 = outcome.return_6
            existing.return_12 = outcome.return_12
            existing.return_24 = outcome.return_24
            existing.mfe = outcome.mfe
            existing.mae = outcome.mae
            existing.stop_hit_first = outcome.stop_hit_first
            existing.take_profit_hit_first = outcome.take_profit_hit_first
            existing.payload_json = outcome.payload_json
            await self.session.flush()
            return existing
        self.session.add(outcome)
        await self.session.flush()
        return outcome

    async def list_signal_outcomes(
        self,
        *,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        signal_type: str | None = None,
        limit: int = 200,
    ) -> list[SignalOutcome]:
        stmt = select(SignalOutcome)
        if instrument_id is not None:
            stmt = stmt.where(SignalOutcome.instrument_id == instrument_id)
        if timeframe is not None:
            stmt = stmt.where(SignalOutcome.timeframe == timeframe)
        if signal_type is not None:
            stmt = stmt.where(SignalOutcome.signal_type == signal_type)
        stmt = stmt.order_by(desc(SignalOutcome.signal_ts)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_strategy_iteration_proposals(
        self,
        *,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        status: str | None = "open",
        limit: int = 50,
    ) -> list[StrategyIterationProposal]:
        stmt = select(StrategyIterationProposal)
        if instrument_id is not None:
            stmt = stmt.where(
                or_(
                    StrategyIterationProposal.instrument_id == instrument_id,
                    StrategyIterationProposal.instrument_id.is_(None),
                )
            )
        if timeframe is not None:
            stmt = stmt.where(
                or_(
                    StrategyIterationProposal.timeframe == timeframe,
                    StrategyIterationProposal.timeframe.is_(None),
                )
            )
        if status is not None:
            stmt = stmt.where(StrategyIterationProposal.status == status)
        stmt = stmt.order_by(desc(StrategyIterationProposal.created_at)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_supply_calendar_nodes(
        self,
        limit: int = 100,
        *,
        include_unverified: bool = False,
        as_of: datetime | None = None,
    ) -> list[SupplyEventCalendarNode]:
        """Upcoming supply-event nodes ordered by event time (ascending).

        Read-only for the calendar view; the table is populated by the
        supply-event pipeline.
        """
        from app.core.supply_provenance import verified_supply_schedule

        if not 1 <= limit <= 500:
            raise ValueError("supply calendar limit outside 1..500")
        stmt = select(SupplyEventCalendarNode).order_by(
            SupplyEventCalendarNode.event_at.asc(), SupplyEventCalendarNode.node_id
        )
        if as_of is not None:
            if as_of.tzinfo is None:
                raise ValueError("supply calendar cutoff must be timezone-aware")
            as_of = as_of.astimezone(timezone.utc)
            day_start = as_of.replace(hour=0, minute=0, second=0, microsecond=0)
            # Date-only events remain eligible for their whole UTC day.
            stmt = stmt.where(SupplyEventCalendarNode.event_at >= day_start)
        if include_unverified and as_of is None:
            return list((await self.session.execute(stmt.limit(limit))).scalars().all())
        if not include_unverified:
            stmt = stmt.where(
                SupplyEventCalendarNode.payload_json["provenance"]["schedule_verified"]
                .as_boolean()
                .is_(True),
                ~SupplyEventCalendarNode.node_id.like("node:hype-whitepaper-%"),
            )
        items = []
        offset = 0
        while len(items) < limit:
            batch = list(
                (await self.session.execute(stmt.offset(offset).limit(100))).scalars().all()
            )
            for node in batch:
                if not include_unverified and not verified_supply_schedule(node):
                    continue
                if as_of is not None:
                    event_at = node.event_at
                    event_at = (
                        event_at.replace(tzinfo=timezone.utc)
                        if event_at.tzinfo is None
                        else event_at.astimezone(timezone.utc)
                    )
                    precision = (node.payload_json or {}).get("event_time_precision")
                    if precision == "day":
                        if event_at.date() < as_of.date():
                            continue
                    elif event_at < as_of:
                        continue
                items.append(node)
            if len(batch) < 100:
                break
            offset += 100
        return items[:limit]

    async def upsert_supply_calendar_node(
        self, node: SupplyEventCalendarNode
    ) -> SupplyEventCalendarNode:
        """Idempotent upsert keyed by ``node_id`` (SQLite + PostgreSQL).

        Used by the bootstrap seeder and the (future) supply-event pipeline
        so the same node can be re-ingested without creating duplicates.
        """
        row = {
            "node_id": node.node_id,
            "event_id": node.event_id,
            "instrument_id": node.instrument_id,
            "asset": node.asset,
            "node_type": node.node_type,
            "event_at": node.event_at,
            "source": node.source,
            "source_event_id": node.source_event_id,
            "snapshot_id": node.snapshot_id,
            "payload_json": node.payload_json,
        }
        dialect_name = self.session.get_bind().dialect.name
        if dialect_name == "sqlite":
            insert_stmt = sqlite_insert(SupplyEventCalendarNode).values(row)
        elif dialect_name == "postgresql":
            insert_stmt = postgresql_insert(SupplyEventCalendarNode).values(row)
        else:
            # Fallback: manual get-then-merge for unknown dialects.
            existing = await self.session.get(SupplyEventCalendarNode, node.node_id)
            if existing is not None:
                for k, v in row.items():
                    setattr(existing, k, v)
                await self.session.flush()
                return existing
            self.session.add(node)
            await self.session.flush()
            return node
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=["node_id"],
            set_={
                "event_id": insert_stmt.excluded.event_id,
                "instrument_id": insert_stmt.excluded.instrument_id,
                "asset": insert_stmt.excluded.asset,
                "node_type": insert_stmt.excluded.node_type,
                "event_at": insert_stmt.excluded.event_at,
                "source": insert_stmt.excluded.source,
                "source_event_id": insert_stmt.excluded.source_event_id,
                "snapshot_id": insert_stmt.excluded.snapshot_id,
                "payload_json": insert_stmt.excluded.payload_json,
            },
        )
        await self.session.execute(upsert_stmt)
        await self.session.flush()
        existing = await self.session.get(SupplyEventCalendarNode, node.node_id)
        return existing if existing is not None else node

    # 2026-08-11: 冻结/解冻市场事件（防止管道覆盖手动修正）
    async def freeze_market_event(self, event_id: str) -> bool:
        """冻结事件：is_frozen=True，管道抓取不会覆盖。返回是否成功。"""
        stmt = select(MarketEvent).where(MarketEvent.event_id == event_id)
        result = await self.session.execute(stmt)
        event = result.scalar_one_or_none()
        if event is None:
            return False
        event.is_frozen = True
        await self.session.flush()
        return True

    async def unfreeze_market_event(self, event_id: str) -> bool:
        """解冻事件：is_frozen=False，恢复管道正常更新。返回是否成功。"""
        stmt = select(MarketEvent).where(MarketEvent.event_id == event_id)
        result = await self.session.execute(stmt)
        event = result.scalar_one_or_none()
        if event is None:
            return False
        event.is_frozen = False
        await self.session.flush()
        return True
