"""Short-lived evidence of a chart's committed provider read, never a price cache."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException

from app.core.timeframes import bucket_limit
from app.repositories.market_repository import MarketRepository
from app.services.closed_candles import candle_close_at, input_hash, utc, valid_candle
from app.services.data_freshness import bar_close_freshness
from app.services.market import MarketService
from app.services.market_candle_refresh import PreparedCandleRefresh, _identity, _values


@dataclass(frozen=True, slots=True)
class ChartInputReceipt:
    reference: tuple[str, str, str | None]
    source: str
    fetched_after: datetime
    expires: datetime
    count: int
    exhausted: bool
    digest: str

    @classmethod
    def capture(cls, prepared: PreparedCandleRefresh) -> "ChartInputReceipt | None":
        """Only called for unbounded, native-calendar chart fetches after commit."""
        if not isinstance(prepared, PreparedCandleRefresh):
            return None
        tf = prepared.timeframe
        start = prepared.fetched_after
        # Provider rows have no database IDs. Only a contiguous, closed
        # sequence as of the original acquisition is eligible.
        rows = []
        for row in prepared.candles:
            opened = utc(row.ts_open)
            end = candle_close_at(opened, tf)
            if end is None:
                return None
            if end > start:
                continue
            if not valid_candle(row) or (
                rows and opened != candle_close_at(utc(rows[-1].ts_open), tf)
            ):
                return None
            rows.append(row)
        if not rows:
            return None
        last = rows[-1]
        native = last.source == "okx:history-candles"
        if native and tf in {"1d", "1w"} and last.ts_open.hour != 16:
            return None
        if not native and last.source != "gateio:futures.candlesticks":
            return None
        closed = candle_close_at(utc(last.ts_open), tf)
        # No grace on chart reuse. At the next boundary the earlier read
        # cannot possibly confirm the bar which just closed.
        clock = bar_close_freshness(tf, closed, now=start, grace_seconds=0, source=last.source)
        if closed != clock.expected_closed_bar_ts or clock.next_refresh_after is None:
            return None
        return cls(
            prepared.market_reference,
            last.source,
            start,
            min(start + timedelta(seconds=60), clock.next_refresh_after),
            len(rows),
            # OKX stops only on exhaustion (empty page or verified listing
            # bar) or when it has collected its actual provider request.
            native
            and len(prepared.candles) < (prepared.provider_limit or prepared.limit)
            and len(rows) == len(prepared.candles),
            input_hash(prepared.instrument_id, tf, rows),
        )

    def current(self, now: datetime) -> bool:
        return self.fetched_after <= now < self.expires

    async def read(
        self, repository: MarketRepository, instrument_id: str, timeframe: str, required: int
    ) -> PreparedCandleRefresh | None:
        """Reconstruct from verified database rows inside the publication transaction."""
        if not self.current(datetime.now(UTC)) or (self.count < required and not self.exhausted):
            return None
        instrument = await repository.get_instrument(instrument_id)
        if not instrument:
            return None
        try:
            reference = MarketService.resolve_candle_reference(instrument, "last")
        except (HTTPException, ValueError):
            return None
        if reference[:3] != self.reference or reference.source != self.source:
            return None
        # Use the same archive view as the consumer, with room for a forming
        # Gate bar. Any intervening edit, deletion or mixed feed is a miss.
        stored = await repository.list_candles(
            instrument_id, timeframe, self.count + 1, verified_only=True
        )
        rows = stored[-self.count :]
        if (
            len(rows) != self.count
            or (self.exhausted and len(stored) > self.count)
            or any(row.closed_confirmed_at is None for row in rows)
            or input_hash(instrument_id, timeframe, rows) != self.digest
        ):
            return None
        limit = bucket_limit(required + 1)
        rows = rows[-limit:]
        return PreparedCandleRefresh(
            instrument_id,
            timeframe,
            limit,
            tuple(rows),
            {_identity(row): _values(row) for row in rows},
            self.reference,
            self.fetched_after,
        )
