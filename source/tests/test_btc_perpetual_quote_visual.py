"""Display amounts by their own currency, not by the mark's denomination."""

import json

from test_btc_futures_table_model import MODULE
from test_btc_futures_visual_model import node_check

from app.services.btc_derivatives.perpetual_contract import CONTRACTS


def test_mixed_price_and_oi_currencies_have_truthful_group_totals_and_missing_coverage():
    node_check(
        f"const {{renderContractTables:table}}=await import({json.dumps(MODULE.as_uri())});"
        + """
      const row=(exchange,instrument,more={})=>({exchange,instrument,
        timestamp:'2026-10-29T01:00:00Z',normalization_version:'futures-oi.v2',...more});
      const rows=[
        row('okx','BTC-USDT-SWAP',{input_contract_version:'okx-btc-swaps.v1',
          quote_currency:'USDT',oi_currency:'USD',mark_price:'80000',open_interest_usd:'200'}),
        row('bybit','BTCUSDT',{input_contract_version:'bybit-btcusdt-perpetual.v1',
          quote_currency:'USDT',oi_currency:'USDT',open_interest_quote:'100'}),
        row('bitget','BTCUSDT',{input_contract_version:'bitget-btcusdt-perpetual.v1',
          quote_currency:'USDT',oi_currency:'USDT',open_interest_quote:'300'}),
        row('binance_futures','BTCUSDT'), row('deribit','BTC-PERPETUAL'),
        row('hyperliquid','BTC-PERP')];
      const result=model(rows);
      const usd=result.oiGroups.find(g=>g.currency==='USD');
      const usdt=result.oiGroups.find(g=>g.currency==='USDT');
      if(usd.total!==200||usd.expectedVenues!==2||usdt.total!==400||
        usdt.expectedVenues!==4||usdt.oi.length!==2)throw Error(JSON.stringify(result));
      const output=render(rows);
      for(const text of ['25%','75%','$200','400 USDT','已覆盖 1/2','已覆盖 2/4'])
        if(!output.includes(text))throw Error(text);
      if(output.includes('$600'))throw Error('currency sum');
      const markup=table(rows,{money:v=>v==null?'—':`$${v}`,
        percent:v=>v==null?'—':`${v}%`,venueLabel:v=>v});
      if(!markup.includes('80,000 USDT')||!markup.includes('$200'))throw Error(markup);
    """
    )


def test_browser_currency_contracts_match_the_normalization_authority():
    rows = [
        {
            "exchange": provider,
            "instrument": instrument,
            "input_contract_version": version,
            "quote_currency": price,
            "oi_currency": oi,
        }
        for (provider, instrument), (version, price, oi) in CONTRACTS.items()
    ]
    module = MODULE.with_name("futuresQuote.js").as_uri()
    node_check(
        f"const q=await import({json.dumps(module)});const cases={json.dumps(rows)};"
        + """
      for(const row of cases) {
        if(!q.perpetualQuoteVerified(row)||q.futuresOiCurrency(row)!==row.oi_currency||
          q.futuresQuoteCurrency(row)!==row.quote_currency)throw Error(JSON.stringify(row));
        for(const override of [{input_contract_version:'wrong'}, {quote_currency:'wrong'},
          {oi_currency:'wrong'},{expiry:'2027-01-01'},{instrument_type:'future'}])
          if(q.perpetualQuoteVerified({...row,...override}))throw Error('identity mismatch');
        const retained={...row,retained_fields:{open_interest_usd:'2026-10-29T01:00:00Z'}};
        if(q.nativeOiRetained(retained))throw Error('old amount blocked fresh quantity');
        if(!q.nativeOiRetained({...retained,input_contract_version:null}))
          throw Error('legacy atomic group promoted');
      }
    """
    )
