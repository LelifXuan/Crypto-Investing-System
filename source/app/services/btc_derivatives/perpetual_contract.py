"""Price quotation and reported OI amount have independent currencies."""

CONTRACTS = {
    ("binance_futures", "BTCUSDT"): ("binance-btcusdt-perpetual.v1", "USDT", "USDT"),
    ("bybit", "BTCUSDT"): ("bybit-btcusdt-perpetual.v1", "USDT", "USDT"),
    ("bitget", "BTCUSDT"): ("bitget-btcusdt-perpetual.v1", "USDT", "USDT"),
    ("okx", "BTC-USDT-SWAP"): ("okx-btc-swaps.v1", "USDT", "USD"),
    ("okx", "BTC-USD-SWAP"): ("okx-btc-swaps.v1", "USD", "USD"),
    ("hyperliquid", "BTC-PERP"): ("hyperliquid-btc-perpetual.v1", "USDT", "USDT"),
}
PERPETUAL_QUOTE_VERSION = "btc-perpetual-quotes.v2"
EXPECTED_PERPETUALS = {
    "binance_futures": ("BTCUSDT",),
    "bybit": ("BTCUSDT",),
    "bitget": ("BTCUSDT",),
    "okx": ("BTC-USDT-SWAP", "BTC-USD-SWAP"),
    "deribit": ("BTC-PERPETUAL",),
    "hyperliquid": ("BTC-PERP",),
}


def get(row, name, default=None):
    return row.get(name, default) if isinstance(row, dict) else getattr(row, name, default)


def contract(row):
    return CONTRACTS.get(
        ((get(row, "provider") or get(row, "exchange") or "").casefold(), get(row, "instrument"))
    )


def verified_perpetual(row):
    spec = contract(row)
    return bool(
        spec
        and not get(row, "expiry")
        and get(row, "instrument_type", "perpetual") == "perpetual"
        and get(row, "input_contract_version") == spec[0]
        and get(row, "quote_currency") == spec[1]
        and get(row, "oi_currency", spec[2]) in {None, spec[2]}
    )


def reported_oi_currency(row):
    spec = contract(row)
    return spec[2] if spec else get(row, "oi_currency") or get(row, "quote_currency") or "USD"


def stamp_contract(row):
    spec = contract(row)
    if spec:
        row.input_contract_version, row.quote_currency, row.oi_currency = spec
    return row


def native_oi_retained(row):
    fields = get(row, "retained_fields", {})
    # Legacy inputs restored USD and quantity atomically. Audited inputs retain
    # them separately; an old notional cannot invalidate a fresh native quantity.
    return bool(
        {"native_open_interest", "open_interest_contracts"}.intersection(fields)
        or "open_interest_usd" in fields
        and not verified_perpetual(row)
    )
