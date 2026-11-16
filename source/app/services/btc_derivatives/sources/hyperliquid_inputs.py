"""Default-dex BTC context, with original receipt and native quote denomination.

The info response is positional, has no provider timestamp and quotes BTC in
USDT despite USDC collateral. Neither collateral nor collection wall time can
replace those facts. No USD conversion or cross-provider basis is performed.
"""

from datetime import datetime, timezone
from decimal import localcontext

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.funding_contract import verified_funding
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, product
from app.services.btc_derivatives.perpetual_contract import stamp_contract
from app.services.btc_derivatives.sources.history_inputs import number


def hyperliquid_perpetual(payload, *, received_at=None, collected_at=None):
    receipt = received_at.get("meta_and_contexts") if received_at is not None else collected_at
    valid_receipt = isinstance(receipt, datetime) and receipt.tzinfo is not None
    row = stamp_contract(
        NormalizedPerpSnapshot(
            provider="hyperliquid",
            instrument="BTC-PERP",
            collected_at=receipt if valid_receipt else datetime.now(timezone.utc),
            normalization_version=FUTURES_OI_VERSION,
        )
    )
    if not valid_receipt:
        row.quality_notes.append("original_receipt_unavailable")
        return row
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not isinstance(payload[0], dict)
        or not isinstance(payload[0].get("universe"), list)
        or not isinstance(payload[1], list)
        or len(payload[0]["universe"]) != len(payload[1])
        or len(payload[1]) > 10000
        or "collateralToken" in payload[0]
        and (type(payload[0]["collateralToken"]) is not int or payload[0]["collateralToken"] != 0)
    ):
        row.quality_notes.append("context_identity_unverified")
        return row
    pairs = [
        (meta, ctx)
        for meta, ctx in zip(payload[0]["universe"], payload[1], strict=True)
        if isinstance(meta, dict) and meta.get("name") == "BTC"
    ]
    if not pairs or any(pair != pairs[0] for pair in pairs):
        row.quality_notes.append("btc_context_missing_or_conflicting")
        return row
    meta, context = pairs[0]
    if (
        not isinstance(context, dict)
        or "isDelisted" in meta
        and (type(meta["isDelisted"]) is not bool or meta["isDelisted"])
    ):
        row.quality_notes.append("btc_context_unavailable")
        return row
    row.mark_price = number(context.get("markPx"), positive=True)
    row.native_open_interest = number(context.get("openInterest"))
    row.native_oi_unit = "BTC"
    row.open_interest_quote = product(row.native_open_interest, row.mark_price)
    row.volume_24h_quote = number(context.get("dayNtlVlm"))
    rate = number(context.get("funding"), signed=True)
    row.funding_rate = float(rate) if rate is not None else None
    for key, value in verified_funding(60, "current_period").items():
        setattr(row, key, value)
    prefix = "meta_and_contexts.assetCtxs."
    sources = {
        "mark_price": prefix + "markPx",
        "native_open_interest": prefix + "openInterest",
        "open_interest_quote": prefix + "openInterest*markPx",
        "volume_24h_quote": prefix + "dayNtlVlm",
        "funding_rate": prefix + "funding",
    }
    # The oracle belongs to this same context and quote unit. It is not a
    # provider spot ticker, so expose its identity in the basis provenance.
    oracle = number(context.get("oraclePx"), positive=True)
    if row.mark_price is not None and oracle is not None:
        with localcontext() as ctx:
            ctx.prec = 100
            row.basis_pct = float((row.mark_price - oracle) / oracle)
        sources["basis_pct"] = prefix + "(markPx-oraclePx)/oraclePx"
    for field, source in sources.items():
        if getattr(row, field) is not None:
            row.field_sources[field] = source
            row.field_timestamps[field] = receipt
            row.field_clock_basis[field] = "received"
    row.field_sources["funding_period_minutes"] = "Hyperliquid funding specification (hourly)"
    row.raw_units = {
        "mark_price": "USDT",
        "native_open_interest": "BTC",
        "open_interest_quote": "USDT",
        "volume_24h_quote": "USDT",
    }
    row.conversion = "native BTC OI × same-context USDT mark; no FX conversion"
    row.missing_fields = [
        field
        for field in ("mark_price", "native_open_interest", "open_interest_quote", "funding_rate")
        if getattr(row, field) is None
    ]
    return row
