"""Snapshot visual encodings preserve product/amount boundaries and missing facts."""

import json
import subprocess
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "app/static/ui/futuresEvidence.js"


def node_check(body):
    script = (
        "import {buildFuturesVisualModel as model, renderFuturesEvidence as render} "
        f"from {json.dumps(MODULE.as_uri())};\n" + body
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr


def test_perpetual_distribution_excludes_dated_and_unversioned_amounts():
    node_check("""
      const row=(exchange,oi,other={})=>({exchange,instrument:'BTCUSDT',
        timestamp:'2026-10-24T12:00:00Z',normalization_version:'futures-oi.v2',
        open_interest_usd:oi,...other});
      const rows=[row('okx','6000000000'),
        row('deribit','4000000000',{instrument:'BTC-PERPETUAL'}),row('missing',null),
        row('legacy','900000000000',{normalization_version:null}),
        row('deribit','3000000000000',{
          instrument:'BTC-25DEC26',expiry:'2026-12-25',basis_pct:0.02})];
      const copy=JSON.stringify(rows), value=model(rows,'2026-10-24T12:00:00Z');
      if(value.total!==1e10 || value.oi.length!==2 || value.perpetualVenueCount!==4)
        throw Error(JSON.stringify(value));
      if(value.terms.length!==1 || JSON.stringify(rows)!==copy)throw Error('product/mutation');
      const shares=[row('hyperliquid','51650'),row('okx','37244'),row('deribit','11106')];
      const original=JSON.stringify(shares), markup=render(shares,'2026-10-24T12:00:00Z');
      for(const label of ['51.65%','37.24%','11.11%']) {
        if(!markup.includes(`<small>${label}</small>`))throw Error(markup);
      }
      if(JSON.stringify(shares)!==original)throw Error('display rounding mutated amounts');
    """)


def test_latest_identity_and_conflicting_equal_clock_are_not_double_counted():
    node_check("""
      const row=(oi,time='2026-10-24T12:00:00Z')=>({exchange:'okx',instrument:'BTCUSDT',
        timestamp:time,normalization_version:'futures-oi.v2',open_interest_usd:oi});
      if(model([row('10','2026-10-23T12:00:00Z'),row('20')]).total!==20)throw Error('latest');
      if(model([row('20'),row('20')]).total!==20)throw Error('duplicate');
      if(model([row('20'),row('21')]).oi.length)throw Error('conflict selected arbitrarily');
      const retained={...row('20'),retained_fields:{open_interest_usd:'2026-10-24T12:00:00Z'}};
      const healthy={...row('30'),exchange:'deribit'};
      const availability=model([row('20'),retained,healthy]);
      if(availability.oi.length!==1 || availability.perpetualVenueCount!==2)
        throw Error('availability conflict hidden from coverage');
    """)


def test_zero_missing_invalid_dates_and_snapshot_expiries_stay_distinct():
    node_check("""
      const row=(id,other)=>({exchange:'okx',instrument:id,timestamp:'2026-10-24T12:00:00Z',
        normalization_version:'futures-oi.v2',...other});
      const rows=[row('zero',{open_interest_usd:'0'}),row('missing',{open_interest_usd:null}),
        row('boolean',{open_interest_usd:false}),row('negative',{open_interest_usd:'-1'}),
        row('past',{expiry:'2026-09-25',basis_pct:0.02}),
        row('bad',{expiry:'2026-02-31',basis_pct:0.02}),
        row('zero-basis',{expiry:'2026-12-25',basis_pct:0}),
        row('missing-basis',{expiry:'2026-12-25',basis_pct:null})];
      const a=model(rows,'2026-10-24T12:00:00Z');
      if(a.oi.length!==1||a.total!==0||a.terms.length!==1||a.terms[0].basis!==0)
        throw Error(JSON.stringify(a));
      if(model(rows,'2026-09-01T12:00:00Z').terms.length!==2)throw Error('used wall clock');
      const markup=render(rows,'2026-10-24T12:00:00Z');
      if(markup.includes('NaN')||markup.includes('Infinity')||!markup.includes('$0'))
        throw Error(markup);
      if(render([]).includes('<svg'))throw Error('large fabricated empty plot');
    """)


def test_mixed_same_expiry_products_do_not_gain_a_fabricated_line_and_html_is_escaped():
    node_check("""
      const rows=['A','B'].map(instrument=>({exchange:'<unsafe>',instrument,
        timestamp:'2026-10-24T12:00:00Z',expiry:'2026-12-25',basis_pct:0.01}));
      const markup=render(rows,'2026-10-24T12:00:00Z');
      if(markup.includes('<polyline')||markup.includes('<unsafe>')||!markup.includes('&lt;unsafe&gt;'))
        throw Error(markup);
    """)


def test_tiny_funding_percent_preserves_sign_and_distinguishes_zero_from_missing():
    source = (MODULE.parents[1] / "pages/btc_derivatives.js").read_text(encoding="utf-8")
    function = source[source.index("function percent(") : source.index("function displayState(")]
    code = (
        function
        + """
      if(percent(0.000000025,8)!=='0.0000025%')throw Error('positive rounded away');
      if(percent(-0.000000025,8)!=='-0.0000025%')throw Error('negative rounded away');
      if(percent(0,8)!=='0%'||percent(null,8)!=='—')throw Error('zero/missing confused');
    """
    )
    result = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
