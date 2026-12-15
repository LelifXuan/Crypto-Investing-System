"""Verified OKX listings used only by the index and gold workspace."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class SpotListing:
    symbol: str
    listed_at: str
    tick: Decimal
    lot: Decimal


# OKX GET /api/v5/public/instruments?instType=SPOT (2026-12-12 UTC).
# listTime is the venue listing instant, not the first candle or local seed time.
TRADITIONAL_SPOT = {
    "xqqq-usdt": SpotListing(
        "XQQQ-USDT", "2026-07-16T05:00:00Z", Decimal("0.01"), Decimal("0.000001")
    ),
    "xaut-usdt": SpotListing(
        "XAUT-USDT", "2022-07-19T03:19:30Z", Decimal("0.1"), Decimal("0.000001")
    ),
}


def verified_spot_listing(row) -> SpotListing | None:
    """Bind a listing to the exact catalog identity used for OKX requests."""
    listing = TRADITIONAL_SPOT.get(row.instrument_id)
    if not listing:
        return None
    meta = row.metadata_json or {}
    okx = meta.get("okx") if isinstance(meta, dict) else None
    if (
        row.venue != "OKX"
        or row.asset_class != "SPOT"
        or row.symbol != listing.symbol
        or row.base_ccy != listing.symbol.split("-")[0]
        or row.quote_ccy != "USDT"
        or row.settle_ccy != "USDT"
        or not isinstance(okx, dict)
        or okx.get("instId") != listing.symbol
        or okx.get("product_type") != "spot"
    ):
        return None
    return listing
