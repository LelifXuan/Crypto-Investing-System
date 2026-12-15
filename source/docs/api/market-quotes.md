# Display quote API

`GET /api/v1/market-prices/quotes/latest?instrument_id=xqqq-usdt&prefer_live=true`

The OpenAPI model `MarketQuoteRead` publishes the following fields.

| Field | Meaning |
| --- | --- |
| instrument_id | Registered instrument |
| price_kind | Spot last trade (`last`) or derivatives mark (`mark`) |
| state | `fresh`, `stale`, `updating`, `unavailable` or `unsupported` |
| price | Decimal string or null |
| source | Quote source, including `okx:spot.ticker` |
| ts_event | Original UTC exchange timestamp |
| error_code | Safe diagnostic code for an unsuccessful refresh |
| refresh_pending | An OKX spot refresh is running, even if a previous quote is available |

## Read and follow a refresh

Start with `prefer_live=true` (the default). OKX spot reads return the last known
price immediately and schedule at most one ticker request for the registered
`instId`. Only observations with age in [0, 15 seconds) are fresh. A fresh
observation suppresses new requests until expiry. Successful reads have a
five-second minimum interval between starts to limit bursts if a trade is
already close to expiry. A failed attempt or an already stale response keeps
the 30-second interval from the previous start. Concurrent readers share one
request per instrument.

When `refresh_pending` is true, follow the existing request with
`GET /api/v1/market-prices/quotes/latest?instrument_id=xqqq-usdt&prefer_live=false&wait_ms=3000`.
The optional integer `wait_ms` defaults to 0 and accepts 0 through 3000. It waits
only for an existing OKX spot task before reading the instrument. A timed-out or
cancelled reader leaves the shared task running. A read with `prefer_live=false`
never starts another acquisition. Stop following once the pending flag clears,
including when the returned quote is stale. The technical page allows up to 30
seconds of spot readback per refresh and keeps the five-minute periodic check.

## Source validation

OKX spot uses `/api/v5/market/ticker`. The transport budget is 24 seconds including
retries. A source timestamp up to five seconds ahead of receipt is held in memory
until the event time and checked again. A timestamp still in the future at that
check, or originally more than five seconds ahead, yields `spot_quote_clock_ahead`.
The application preserves source timestamps and records clock differences in
UTC when rejecting future observations. A source timestamp older than the last
accepted observation yields `spot_quote_time_regression`.

Other failures include `spot_quote_identity_mismatch`, `spot_quote_invalid_fields`,
`spot_quote_invalid_value`, and `spot_quote_source_unavailable`. Failures preserve
the valid previous price and its original timestamp. With no prior quote, an
active request returns `updating` and a failed request returns `unavailable`.
An invalid mapping returns `unsupported`. Missing prices are null.

## Isolation

The legacy `marks/latest` route returns null for OKX spot and schedules no Gate
mark refresh. The technical page ignores spot bundle marks. Other instruments
retain their mark behavior. Spot display prices stay in process memory and never
enter financial marks, trading facts, or PnL. No migration is required.
Each application instance owns its spot refresh tasks and one idle HTTP client.
OKX chart history uses a separate client. A proxy change or a failed request
retires the affected client. Shutdown cancels pending spot refreshes, clears
the cache and closes idle connections.

The route and model generate the schema at `/openapi.json`.
