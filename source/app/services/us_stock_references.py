"""Reference charts for OKX spot tokens, separate from the strategy universe."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.db.models.instrument import Instrument
from app.repositories.bootstrap_repository import BootstrapRepository

# OKX public/instruments, SPOT, verified 2026-12-12 UTC. Lot sizes are token
# increments. These identities do not represent US shares or a NYSE session.
_LOT_SIZES = {
    "XMU": "0.000001",
    "XWDC": "0.00001",
    "XAMD": "0.000001",
    "XNVDA": "0.00001",
    "XANT": "0.00001",
}
US_STOCK_IDS = frozenset(f"{asset.lower()}-usdt" for asset in _LOT_SIZES)


# OKX /api/v5/public/instruments?instType=SPOT, verified 2026-12-14 UTC.
# These instants belong to spot tokens. The swaps have separate launch dates.
_SPOT_LISTED_MS = {
    "XMU-USDT": 1784163600000,
    "XWDC-USDT": 1787218200000,
    "XAMD-USDT": 1784187000000,
    "XNVDA-USDT": 1784178000000,
    "XANT-USDT": 1795113000000,
}


def stock_listing_bar_ms(instrument_id: str, symbol: str, bar: str) -> int | None:
    """Earliest possible native OKX chart bar. Never assume it actually traded."""
    listed = _SPOT_LISTED_MS.get(symbol)
    if listed is None or instrument_id != symbol.lower():
        return None
    if bar in {"1H", "4H"}:
        step = 3_600_000 if bar == "1H" else 14_400_000
        return listed - listed % step
    instant = datetime.fromtimestamp(listed // 1000, UTC)
    midnight = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    if bar == "1Mutc":
        opened = midnight.replace(day=1)
    elif bar in {"1D", "1W"}:
        # Native days roll at 16:00 UTC and native weeks at Sunday 16:00 UTC.
        local_day = (instant + timedelta(hours=8)).date()
        if bar == "1W":
            local_day -= timedelta(days=local_day.weekday())
        opened = datetime.combine(local_day, midnight.time(), UTC) - timedelta(hours=8)
    else:
        return None
    return int(opened.timestamp()) * 1000


async def seed_us_stock_references(repository: BootstrapRepository) -> None:
    """Insert only missing references. Never rewrite an existing catalog row."""
    for asset, lot_size in _LOT_SIZES.items():
        symbol = f"{asset}-USDT"
        await repository.add_instrument(
            Instrument(
                instrument_id=symbol.lower(),
                venue="OKX",
                symbol=symbol,
                asset_class="SPOT",
                base_ccy=asset,
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.01"),
                lot_size=Decimal(lot_size),
                contract_multiplier=Decimal("1"),
                margin_model="NONE",
                metadata_json={
                    "seeded": True,
                    "reference_only": True,
                    "okx": {"product_type": "spot", "instId": symbol},
                },
            )
        )


async def ensure_us_stock_references(database) -> None:
    """Upgrade an existing local catalog without reseeding users or policies."""
    async with database.writer_session() as session:
        await seed_us_stock_references(BootstrapRepository(session))
