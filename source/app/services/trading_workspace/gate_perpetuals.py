"""Gate USDT perpetual identities for the four Crypto workspace markets."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class GatePerpetual:
    symbol: str
    listed_at: str
    tick_size: Decimal
    lot_size: Decimal
    contract_multiplier: Decimal

    def workspace_metadata(self) -> dict[str, str]:
        return {
            "market": "crypto",
            "product": "perp",
            "calendar_id": "crypto-24x7",
            "valid_from": self.listed_at,
        }


# Current catalog, checked 2026-12-12 UTC with GET /futures/usdt/contracts/{contract}
# and X-Gate-Size-Decimal: 1. lot is measured in contracts, multiplier in base
# units per contract. ETH precision changed to 0.1 contract on 2026-03-24 (Gate
# announcement 50325). launch_time dates the listing, not past execution specs.
GATE_PERPETUALS = {
    "btc-usdt-perp": GatePerpetual(
        "BTC_USDT", "2019-11-18T00:00:00Z", Decimal("0.1"), Decimal("1"), Decimal("0.0001")
    ),
    "eth-usdt-perp": GatePerpetual(
        "ETH_USDT", "2019-11-20T00:00:00Z", Decimal("0.01"), Decimal("0.1"), Decimal("0.01")
    ),
    "hype-usdt-perp": GatePerpetual(
        "HYPE_USDT", "2024-12-19T11:47:20Z", Decimal("0.001"), Decimal("1"), Decimal("0.1")
    ),
    "okb-usdt-perp": GatePerpetual(
        "OKB_USDT", "2020-02-24T00:00:00Z", Decimal("0.01"), Decimal("1"), Decimal("0.1")
    ),
}


def legacy_gate_seed(row) -> GatePerpetual | None:
    """Only recover the original unconfigured demo template, never an edited row."""
    listing = GATE_PERPETUALS.get(row.instrument_id)
    if not listing:
        return None
    expected = {
        "seeded": True,
        "gateio": {"product_type": "futures", "contract": listing.symbol, "settle": "usdt"},
    }
    if (
        row.venue != "GATEIO"
        or row.asset_class != "PERP"
        or row.symbol != listing.symbol
        or row.base_ccy != listing.symbol.split("_")[0]
        or row.quote_ccy != "USDT"
        or row.settle_ccy != "USDT"
        or row.margin_model != "ISOLATED"
        or row.metadata_json != expected
        or row.metadata_json["seeded"] is not True
        or row.tick_size != Decimal("0.1")
        or row.lot_size != Decimal("0.001")
        or row.contract_multiplier != Decimal("1")
    ):
        return None
    return listing
