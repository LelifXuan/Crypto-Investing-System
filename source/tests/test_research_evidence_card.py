"""Render actual API metric names, not abbreviated UI slot names."""

import json
import subprocess
from pathlib import Path


def test_evidence_card_uses_slot_for_units_and_side_specific_liquidation_values():
    module = (Path(__file__).parents[1] / "app/static/pages/research/view.js").as_uri()
    script = """
      import assert from 'node:assert/strict';
      import { evidenceHTML } from MODULE;
      const fact = (metric,values,unit='USD') =>
        ({metric,values,unit,event_time:'2026-10-19T12:00:00Z'});
      const state={asset:'BTC',coinglass:{asset:'BTC',sources:[
        {metric:'funding',status:'ready',record:{fact:fact('okx_funding_rate_4h',{close:'0.0125'},'percentage_points')}},
        {metric:'liquidation',status:'ready',record:{fact:fact('selected_venues_liquidation_usd_4h',{aggregated_long_liquidation_usd:'123.45',aggregated_short_liquidation_usd:'67.89'})}}
      ]}};
      const summary=evidenceHTML(state);
      assert.ok(summary.includes('data-research-jump="coverage"'));
      assert.ok(!summary.includes('id="research-fundingDetails-body"'));
      let html=evidenceHTML(state,{detailsOnly:true});
      assert.ok(html.includes('0.0125%'));
      assert.ok(html.includes('多 123.45 / 空 67.89 USD'));
      assert.ok(!html.includes('percentage_points') && !html.includes('待核验'));
      state.coinglass.sources[1].record.fact.values={aggregated_long_liquidation_usd:'0',aggregated_short_liquidation_usd:'0'};
      html=evidenceHTML(state,{detailsOnly:true});assert.ok(html.includes('多 0 / 空 0 USD'));
      state.coinglass.sources[1].record.fact.values.aggregated_long_liquidation_usd=null;
      state.coinglass.sources[1].status='stale';
      html=evidenceHTML(state,{detailsOnly:true});
      assert.ok(html.includes('多 待核验 / 空 0 USD') && html.includes('上次证据'));
      state.coinglass.asset='ETH';html=evidenceHTML(state,{detailsOnly:true});
      assert.ok(!html.includes('0.0125%') && !html.includes('多 待核验 / 空 0 USD'));
    """.replace("MODULE", json.dumps(module))
    subprocess.run(["node", "--input-type=module", "-e", script], check=True, capture_output=True)
