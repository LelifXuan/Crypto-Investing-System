"""Quote notional and USD amounts never gain a mixed total or shared shares."""

import json

from test_btc_futures_table_model import MODULE
from test_btc_futures_visual_model import node_check


def test_currency_groups_have_separate_totals_coverage_zero_and_no_mixed_shares():
    node_check(r"""
      const base={timestamp:'2026-10-30T01:00:00Z',instrument:'BTCUSDT',
        normalization_version:'futures-oi.v2'};
      const usd={...base,exchange:'deribit',open_interest_usd:'100'};
      const usdt={...base,exchange:'binance_futures',
        input_contract_version:'binance-btcusdt-perpetual.v1',
        quote_currency:'USDT',open_interest_usd:'999999',open_interest_quote:'300'};
      const original=JSON.stringify([usd,usdt]);
      const result=model([usd,usdt]);
      if(result.total!==100||result.oiGroups.length!==2||result.oiGroups[1].total!==300)
        throw Error(JSON.stringify(result));
      const markup=render([usd,usdt]);
      if(!markup.includes('300 USDT')||markup.includes('$300')||markup.includes('$400')||
        markup.includes('25%'))throw Error(markup);
      if((markup.match(/<small>100%<\/small>/g)||[]).length!==2)
        throw Error('cross currency shares');
      const legacy=render([usd,{...usdt,input_contract_version:null}]);
      if(!legacy.includes('已覆盖 0/1 家平台')||legacy.includes('300 USDT'))
        throw Error('legacy amount/coverage');
      const zero=render([{...usdt,open_interest_quote:'0'}]);
      if(!zero.includes('0 USDT')||zero.includes('NaN')||zero.includes('100%'))
        throw Error('zero/missing');
      const stale=render([usd,{...usdt,retained_fields:{open_interest_quote:base.timestamp}}]);
      if(stale.includes('300 USDT')||!stale.includes('已覆盖 0/1 家平台'))
        throw Error('retained current total');
      if(JSON.stringify([usd,usdt])!==original)throw Error('source mutated');
      if(model([usdt,{...usdt,open_interest_quote:'301'}]).oiGroups[0].oi.length)
        throw Error('equal-clock conflict');
    """)


def test_contract_table_keeps_quote_units_and_native_quantity_fallback():
    node_check(
        f"const {{renderContractTables:table}}=await import({json.dumps(MODULE.as_uri())});"
        + """
      const options={money:v=>v==null?'—':`$${v}`,percent:v=>v==null?'—':`${v}%`,venueLabel:v=>v};
      const row={exchange:'binance_futures',instrument:'BTCUSDT',
        input_contract_version:'binance-btcusdt-perpetual.v1',quote_currency:'USDT',
        native_open_interest:'2',native_oi_unit:'BTC',mark_price:'80000',
        open_interest_quote:'160000',
        field_timestamps:{native_open_interest:'2026-10-30T01:00:00Z'}};
      const native=table([{...row,open_interest_quote:null}],options);
      if(!native.includes('2 BTC')||!native.includes('80,000 USDT')||
        !native.includes('2026-10-30 01:00 UTC')||native.includes('$80000'))throw Error(native);
      const quote=table([row],options);
      if(!quote.includes('160,000 USDT')||!quote.includes('持仓量 / 金额'))throw Error(quote);
      const legacy=table([{...row,input_contract_version:null,open_interest_usd:'999'}],options);
      if(legacy.includes('160,000 USDT')||legacy.includes('2 BTC')||legacy.includes('$999'))
        throw Error(legacy);
      const unsafe=table([{...row,quote_currency:'<script>'}],options);
      if(unsafe.includes('<script>'))throw Error('unit escaping');
    """
    )
