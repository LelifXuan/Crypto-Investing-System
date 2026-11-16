// Currency identity is part of a contract, not a display conversion.
const contracts = {
  "binance_futures:BTCUSDT": ["binance-btcusdt-perpetual.v1", "USDT", "USDT"],
  "bybit:BTCUSDT": ["bybit-btcusdt-perpetual.v1", "USDT", "USDT"],
  "bitget:BTCUSDT": ["bitget-btcusdt-perpetual.v1", "USDT", "USDT"],
  "okx:BTC-USDT-SWAP": ["okx-btc-swaps.v1", "USDT", "USD"],
  "okx:BTC-USD-SWAP": ["okx-btc-swaps.v1", "USD", "USD"],
  "hyperliquid:BTC-PERP": ["hyperliquid-btc-perpetual.v1", "USDT", "USDT"],
};
const contract = (row) => contracts[`${row.exchange}:${row.instrument}`];
export const knownPerpetual = (row) => Boolean(contract(row));
export const perpetualQuoteVerified = (row) => { const spec = contract(row); return Boolean(spec && !row.expiry && (!row.instrument_type || row.instrument_type === "perpetual") && row.input_contract_version === spec[0] && row.quote_currency === spec[1] && (!row.oi_currency || row.oi_currency === spec[2])); };
export const futuresQuoteCurrency = (row) => contract(row)?.[1] || row.quote_currency || "USD";
export const futuresOiCurrency = (row) => contract(row)?.[2] || row.oi_currency || row.quote_currency || "USD";
export const hasUsdAmount = (row) => futuresOiCurrency(row) === "USD";
export const nativeOiRetained = (row) => Boolean(row.retained_fields?.native_open_interest || row.retained_fields?.open_interest_contracts || (row.retained_fields?.open_interest_usd && !perpetualQuoteVerified(row)));
export const quoteNumber = (value, currency) => `${Number(value).toLocaleString("en-US", { maximumFractionDigits: 2 })} ${String(currency).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")}`;
