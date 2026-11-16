"""Execute the published-evidence summary without a browser or synthetic market seed."""

import json
import subprocess
from pathlib import Path


def test_context_direction_availability_identity_and_zero_values():
    module = (Path(__file__).parents[1] / "app/static/pages/research/context.js").as_uri()
    script = """
      import assert from 'node:assert/strict';
      import {marketContext, coverageRows} from MODULE;
      const trends = ['bullish_alignment','bearish_alignment','mixed'];
      function view(tf,trend) {
        const series = {asset:'BTC',product:'SPOT',timeframe:tf};
        const analysis = {series,trend,key_levels:[],ema:{},formula_version:"crypto-price-v2",
          quality:"closed_candles",gaps:[],event_time_ms:1792483200000,
          available_at:"2026-10-20T08:00:00Z"};
        const trend_systems = {formula_version:'ema-vegas-arrangement-v3',
          confirmation_basis:'period_complete_arrangement',history_contiguous:true,
          price_vs_ema30:'unavailable',
          confirmed:trend!=='mixed',combined_direction:trend,
          ema_direction:trend,vegas_direction:trend,ema_maturity:'ready',vegas_maturity:'ready'};
        return {series,status:'ready',trend_systems,snapshot:{snapshot_id:tf,analysis}};
      }
      function state(day,four) {
        return {asset:'BTC',product:'SPOT',data:{generated_at:'2026-10-20T08:00:00Z',
          prices:[view('1d',day),view('4h',four)]}};
      }
      for (const day of trends) for (const four of trends) {
        const c = marketContext(state(day,four));
        assert.equal(c.availability,'published');
        const tone = day==='bullish_alignment'?'bullish':'bearish';
        assert.equal(c.tone,day===four && day!=='mixed' ? tone:'neutral');
        if (day===four && day!=='mixed') assert.equal(c.title,day==='bullish_alignment'
          ? '日线多头主线；4H 顺主线时机 · 偏多' : '日线空头主线；4H 顺主线时机 · 偏空');
        else if (day!=='mixed' && four!=='mixed') assert.equal(c.regime,'countertrend');
        else {
          assert.match(c.regime,/^primary_/);
          assert.equal(c.horizonContext.rows[1].direction,
            day===trends[0]?'up':day===trends[1]?'down':'mixed');
        }
      }
      let s = state(trends[0],trends[0]);
      s.data.prices[1].snapshot.analysis.key_levels=[{role:'support',price:'100',state:'closed_breach',anchor_open_ms:1792400000000,confirmed_at_ms:1792470000000}];
      assert.equal(marketContext(s).regime,'structure_challenge');
      assert.equal(marketContext(s).tone,'neutral');
      s.data.prices[0].status='stale_revalidating';
      assert.equal(marketContext(s).availability,'last_known');
      assert.equal(marketContext(s).tone,'neutral');
      s.data.prices[0].status='ready'; s.priceReadError=true;
      assert.equal(marketContext(s).availability,'last_known');
      assert.equal(coverageRows(s)[0].state,'last_known');
      s.priceReadError=false; s.data.prices[1].series.product='SWAP';
      assert.equal(marketContext(s).availability,'missing');
      s=state(trends[0],trends[0]);
      s.data.prices[1].snapshot.analysis.series={asset:'ETH',product:'SPOT',timeframe:'4h'};
      assert.equal(marketContext(s).availability,'missing');
      s=state(trends[0],trends[0]);
      s.coinglass={asset:'BTC',sources:[
        {metric:'oi',status:'ready',record:{fact:{values:{close:'0'}}}},
        {metric:'funding',status:'source_unavailable',record:{fact:{values:{close:'0'}}}},
        {metric:'etf',status:'source_unavailable',error_code:'coinglass_endpoint_not_entitled'}
      ]};
      let rows=coverageRows(s);
      assert.equal(rows.find(r=>r.id==='oi').state,'published');
      assert.equal(rows.find(r=>r.id==='oi').displayable,true);
      assert.equal(rows.find(r=>r.id==='funding').state,'last_known');
      assert.equal(rows.find(r=>r.id==='etf').state,'permission');
      assert.equal(rows.find(r=>r.id==='liquidity_book').state,'missing');
      assert.equal(rows.find(r=>r.id==='liquidity_trades').state,'missing');
      assert.equal(marketContext(s).tone,'bullish'); // Auxiliary access is not a market vote.
      s.data.prices[0].trend_systems.confirmed=false;
      assert.equal(marketContext(s).tone,'neutral');
      s.coinglass.asset='ETH';
      assert.equal(coverageRows(s).find(r=>r.id==='oi').displayable,false);
      s=state(trends[0],trends[0]);
      s.data.prices[0].source_error_code='research_archive_quota_exceeded';
      assert.match(coverageRows(s)[0].note,/归档容量已达上限/);
      assert.equal(marketContext(s).tone,'bullish');
    """.replace("MODULE", json.dumps(module))
    subprocess.run(["node", "--input-type=module", "-e", script], check=True, capture_output=True)
