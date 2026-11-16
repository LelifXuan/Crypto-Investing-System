"""Product applicability and old-value semantics without application globals."""

import json
import subprocess
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "app/static/ui/futuresTable.js"


def test_product_tables_keep_applicable_data_and_distinguish_cached_values():
    script = (
        f"import {{renderContractTables as render}} from {json.dumps(MODULE.as_uri())};"
        + """
      const money=v=>v==null?'—':`$${v}`;
      const percent=v=>v==null?'—':`${v}%`;
      const options={money,percent,venueLabel:v=>v};
      const old='2026-10-29T07:00:00Z';
      const rows=[{exchange:'okx',instrument:'BTC-USDT-SWAP',mark_price:'100',
        open_interest_usd:'2',funding_rate:0,retained_fields:{open_interest_usd:old},
        field_timestamps:{open_interest_usd:old}},
        {exchange:'deribit',instrument:'BTC-DEC',expiry:'2026-12-25',mark_price:'110',
          open_interest_usd:'3',funding_rate:null}];
      const original=JSON.stringify(rows), text=render(rows,options);
      const split=text.indexOf('data-futures-product="future"');
      const perps=text.slice(text.indexOf('data-futures-product="perpetual"'),split);
      const futures=text.slice(text.indexOf('data-futures-product="future"'));
      if(!perps.includes('资金费率') ||
        !perps.includes('data-funding-value>0%</span>'))throw Error('zero funding lost');
      if(futures.includes('资金费率') ||
        futures.includes('data-futures-field="funding_rate"'))throw Error('inapplicable funding');
      if(text.includes('<th>持仓量变化</th>'))throw Error('empty comparison advertised');
      if(!text.includes('含旧值') || !text.includes('旧值 · 2026-10-29 07:00 UTC') ||
        !text.includes('data-field-state="stale"'))throw Error('old value unlabeled');
      if(JSON.stringify(rows)!==original)throw Error('source facts mutated');
      rows.push({exchange:'test',instrument:'BTC-X',mark_price:false,open_interest_usd:null,oi_change_pct:0});
      if(render(rows,options).includes('<th>持仓量变化</th>'))throw Error('legacy window guessed');
      rows.at(-1).oi_comparison={provider:'test',instrument:'BTC-X',change_pct:'0',
        formula_version:'native-oi-sampled-24h.v1',decision_use:'descriptive_contract_only',
        start_at:'2026-10-28T08:00:00Z',end_at:'2026-10-29T08:00:00Z',unit:'BTC',clock_basis:'source'};
      const paired=render(rows,options);
      if(!paired.includes('<th>持仓量变化</th>') ||
        !paired.includes('data-oi-change-value>0</span>') &&
        !paired.includes('data-oi-change-value>0%</span>'))throw Error('zero comparison lost');
      const unsafe=render([{exchange:'<unsafe>',instrument:'<script>',mark_price:null}],options);
      if(unsafe.includes('<unsafe>') || unsafe.includes('<script>') ||
        !unsafe.includes('暂不可用'))throw Error('escaping/availability');
      if(render([],options)!=='')throw Error('empty extra container');
    """
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
