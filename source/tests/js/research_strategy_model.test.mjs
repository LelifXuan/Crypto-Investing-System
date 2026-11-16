import assert from 'node:assert/strict';
import test from 'node:test';
import {explicitWriteRejection, scopeFromTerms, verifyReceipt, shiftDecimal} from '../../app/static/pages/research/strategy_contracts/model.js';
import {scopeFromState, defaults, EXAMPLE, buildTerms, catalogLookup, canRegister, FormIssue, plainDecimal, valuesFromTerms}
  from '../../app/static/pages/research/strategy_contracts/model.js';

const asOf = '2026-10-23T00:00:00Z';
const identity = 'research-attempt:' + 'a'.repeat(32);
function state() {
  return {asset:'BTC', product:'SPOT', timeframe:'4h',
    data:{generated_at:asOf, prices:['4h', '1d'].map((timeframe, index) => {
      const series = {provider:'okx', asset:'BTC', product:'SPOT', quote:'USDT', timeframe, bar_timezone:'UTC'};
      return {series, snapshot:{snapshot_id:'research-price:' + String(index + 1).repeat(64), analysis:{series}}};
    })}, liquidity:{asset:'BTC', product:'SPOT', as_of:asOf, sources:[{attempt_id:identity}]}};
}
function inputs() {
  const scope = scopeFromState(state());
  const values = {...defaults(), ...EXAMPLE, thesis:'Explicit hypothetical baseline'};
  const projection = {status:'available', request:{series:{...scope.series}, as_of:asOf,
    source_attempt_id:identity, catalog_document_sha256:'c'.repeat(64),
    maximum_age_seconds:3600, research_validity_seconds:2592000}};
  return {scope, values, projection};
}

test('baseline uses one percent costs and a twenty percent allocation cap without account inputs', () => {
  const {scope, values, projection} = inputs();
  const terms = buildTerms(values, scope, projection);
  assert.equal(terms.parameters.stop_atr, '1');
  assert.equal(terms.parameters.confirmation_closes, 1);
  assert.equal(terms.parameters.wait_bars, 3);
  assert.equal(terms.risk_budget, undefined);
  assert.equal(terms.allocation_policy.cap_percent, '20');
  assert.equal(terms.parameters.version, 'liquid-strategy-parameters-v1');
  assert.equal(terms.costs.basis, 'round_trip_entry_notional');
  assert.equal(terms.costs.round_trip_rate, '0.01');
  assert.equal(terms.costs.entry_fee_rate, undefined);
  assert.equal(terms.filters.range_midrank_max, '0');
  assert.equal(catalogLookup(values, scope).source_attempt_ids[0], identity);
});

test('precise percentages serialize no account data', () => {
  const {scope, values, projection} = inputs();
  Object.assign(values, {use_risk:true, observed_at:'2026-10-23T00:00:00', equity:'10000.12345678901234567890123456789',
    available_capital:'5000', risk_fraction:'0.01', loss_limit:'10', remaining_portfolio_risk:'20',
    remaining_asset_risk:'10', remaining_notional:'1000', use_costs:true,
    aggregate_cost_percent:'1.2345678901234567890123456789'});
  const terms = buildTerms(values, scope, projection);
  assert.equal(terms.risk_budget, undefined);
  assert.equal(terms.costs.round_trip_rate, '0.012345678901234567890123456789');
  values.allocation_cap_percent='19.12345678901234567890123456789';
  assert.equal(buildTerms(values,scope,projection).allocation_policy.cap_percent, values.allocation_cap_percent);
});

test('bundled percent conversion is exact and zero cost remains an explicit scenario',()=>{
  assert.equal(shiftDecimal('1E-20',-2),'0.0000000000000000000001');
  assert.equal(shiftDecimal('0.01',2),'1');
  const {scope,values,projection}=inputs();values.use_costs=false;
  assert.equal(buildTerms(values,scope,projection).costs.round_trip_rate,'0');
  const terms=buildTerms({...values,use_costs:true},scope,projection);
  assert.equal(valuesFromTerms(terms).aggregate_cost_percent,'1');
});

test('price roots from a previous product cannot be reused', () => {
  const current = state();
  current.product = 'SWAP';
  const scope = scopeFromState(current);
  assert.equal(scope.ready, false);
  assert.deepEqual(scope.attemptIds, []);
});

test('catalog property order is irrelevant but scope/cutoff mismatches fail', () => {
  const {scope, values, projection} = inputs();
  projection.request.series = Object.fromEntries(Object.entries(scope.series).reverse());
  assert.equal(buildTerms(values, scope, projection).sources.series.asset, 'BTC');
  projection.request.series.product = 'SWAP';
  assert.throws(() => buildTerms(values, scope, projection), FormIssue);
});

test('compression and trial choices have explicit separate geometry parameters', () => {
  const {scope, values, projection} = inputs();
  values.family = 'compression_breakout';
  const compression = buildTerms(values, scope, projection);
  assert.equal(compression.parameters.confirmation_closes, 2);
  assert.equal(compression.filters.range_midrank_max, '0.2');
  values.family = 'left_trial';
  const trial = buildTerms(values, scope, projection);
  assert.equal(trial.parameters.confirmation_closes, 1);
  assert.equal(trial.parameters.zone_fraction, '0.2');
  assert.equal(trial.parameters.buffer_atr, '0');
});

test('invalid decimal representation cannot become an implicit zero or percentage', () => {
  const {scope, values, projection} = inputs();
  for (const invalid of ['', 'NaN', 'Infinity', '1%', '1,000', 0.1, true]) {
    values.stop_atr = invalid;
    assert.throws(() => buildTerms(values, scope, projection), FormIssue);
  }
});

test('saved canonical scientific decimals can be revised without binary conversion', () => {
  assert.equal(plainDecimal('1E+4'), '10000');
  assert.equal(plainDecimal('123E-5'), '0.00123');
  const {scope, values, projection} = inputs();
  const terms = buildTerms(values, scope, projection);
  terms.parameters.stop_atr = '1E+0';
  const revised = valuesFromTerms(terms);
  assert.equal(revised.stop_atr, '1');
  assert.equal(buildTerms(revised, scope, projection).parameters.stop_atr, '1');
  terms.parameters.stop_atr = 0.1;
  assert.throws(() => valuesFromTerms(terms), FormIssue);
});

test('unverifiable roots are not registrable, while verified blocked hypotheses are', () => {
  assert.equal(canRegister({price_qualification:{checks:{published_roots:'unavailable'}}}), false);
  assert.equal(canRegister({price_qualification:{checks:{published_roots:'pass', archive_reconstruction:'pass'},
    formation:{lower:'90', upper:'100'}}, instrument_projection:{status:'available'}, status:'blocked'}), true);
});

test('revision seeding preserves original roots and clock, never the current Workbench clock',()=>{
  const {scope,values,projection}=inputs(),terms=buildTerms(values,scope,projection);
  assert.equal(scopeFromTerms(terms).snapshotId,scope.snapshotId);
  assert.equal(scopeFromTerms(terms).asOf,asOf);
  assert.equal(scopeFromTerms(terms).key,'BTC:SPOT:4h');
  terms.sources.as_of='2026-10-23T00:00:00.000000+00:00';
  assert.equal(scopeFromTerms(terms).binding,scope.binding);
  terms.sources.as_of='2026-10-23T00:00:00.000001Z';
  assert.notEqual(scopeFromTerms(terms).binding,scope.binding);
});

test('receipt must bind UUID, target, original terms and parent with exact decimal comparison',()=>{
  const {scope,values,projection}=inputs(),terms=buildTerms(values,scope,projection);
  const body={operation:'write',request_id:'a-uuid',expected_revision_id:null,reason:'Explicit',terms};
  const pending={strategyId:null,body};
  const receipt={revision_id:'research-strategy-revision:'+'d'.repeat(64),strategy_id:'research-strategy:'+'d'.repeat(64),
    previous_revision_id:null,request:structuredClone(body),proposal:{terms:structuredClone(terms)}};
  receipt.request.terms.parameters.stop_atr='1.00';receipt.proposal.terms.parameters.stop_atr='1.00';
  assert.equal(verifyReceipt(receipt,pending),receipt);
  for(const mutate of [(r)=>r.request.request_id='wrong', (r)=>r.previous_revision_id='other',
    (r)=>r.request.terms.parameters.stop_atr='1.00000000000000000000000000001',
    (r)=>r.request.terms.thesis='Different body']) {
    const bad=structuredClone(receipt);mutate(bad);assert.throws(()=>verifyReceipt(bad,pending));
  }
  assert.throws(()=>verifyReceipt(receipt,{...pending,strategyId:'research-strategy:'+'e'.repeat(64)}));
});

test('only explicit contract/auth/validation rejections resolve a first-attempt failure',()=>{
  for(const detail of ['strategy_revision_conflict','insufficient role',[{loc:['body','terms']}]] )
    assert.equal(explicitWriteRejection(new Error(JSON.stringify({detail}))),true);
  for(const message of ['Failed to fetch',JSON.stringify({detail:'strategy_archive_or_contract_unavailable'}),'timeout'])
    assert.equal(explicitWriteRejection(new Error(message)),false);
});
