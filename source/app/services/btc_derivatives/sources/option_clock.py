"""Attach original input clocks without changing option values or formulas."""

from datetime import timedelta

from app.services.btc_derivatives.funding_contract import epoch_clock, native_rate
from app.services.btc_derivatives.snapshot_clock import OPTION_FIELDS, clock, finite


def bind_option_clocks(provider, quotes, payloads, received_at):
    endpoint = "option_book" if provider == "deribit" else "option_tickers"
    received = clock((received_at or {}).get(endpoint))
    if received is None:
        return  # Unknown original receipt stays unknown; normalization is not a fetch.
    raw = payloads.get("option_summary")
    summaries = (
        {str(row.get("instId")): row for row in raw.get("data", []) if isinstance(row, dict)}
        if isinstance(raw, dict) and isinstance(raw.get("data"), list)
        else {}
    )
    raw = payloads.get("option_tickers")
    tickers = (
        {str(row.get("instId")): row for row in raw.get("data", []) if isinstance(row, dict)}
        if isinstance(raw, dict) and isinstance(raw.get("data"), list)
        else {}
    )

    def observation(native, receipt):
        at = clock(native)
        return (
            (at, "source")
            if at and at <= receipt + timedelta(seconds=30)
            else (receipt, "received")
        )

    for row in quotes:
        row.collected_at = received
        if not any(finite(getattr(row, field)) for field in OPTION_FIELDS):
            continue
        observations = [observation(row.provider_timestamp, received)]
        row.valuation_at = observations[0][0]
        row.native_quote_at = observations[0][0]
        if (
            row.index_price is not None
            and any(getattr(row, field) is not None for field in ("bid", "ask", "mark_price"))
            and clock(row.price_reference_at)
        ):
            observations.append(
                (clock(row.price_reference_at), "received" if provider == "deribit" else "source")
            )
        if row.provider_timestamp is not None and observations[0][1] == "received":
            row.provider_timestamp = None
            if "option_source_clock_unverified" not in row.quality_notes:
                row.quality_notes.append("option_source_clock_unverified")
        if provider == "okx":
            summary, ticker = summaries.get(row.instrument, {}), tickers.get(row.instrument, {})
            contributes = (
                row.iv is not None
                and bool(summary.get("markVol"))
                or any(
                    getattr(row, field) is not None
                    and any(summary.get(key) is not None for key in keys)
                    for field, keys in {
                        "delta": ("deltaBS", "deltaPA"),
                        "gamma": ("gammaBS", "gammaPA"),
                        "theta": ("thetaBS", "thetaPA"),
                        "vega": ("vegaBS", "vegaPA"),
                    }.items()
                )
                or row.underlying_price is not None
                and not native_rate(ticker.get("idxPx"))
                and bool(summary.get("fwdPx"))
            )
            summary_received = clock((received_at or {}).get("option_summary"))
            if contributes and summary_received:
                observations.append(observation(epoch_clock(summary.get("ts")), summary_received))
                if row.underlying_price is not None:
                    row.valuation_at = observations[-1][0]
                row.collected_at = max(received, summary_received)
            quantity = row.quantity
            if quantity and row.open_interest is not None and clock(quantity.open_interest_at):
                observations.append((quantity.open_interest_at, "source"))
                row.collected_at = max(row.collected_at, quantity.open_interest_received_at)
        row.observed_at, row.observation_clock_basis = max(observations, key=lambda item: item[0])
