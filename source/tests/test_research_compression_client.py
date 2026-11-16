"""Binding, cancellation, same-root LKG and real post-write clock barriers."""

import json
import subprocess

from test_research_compression_reading import episode_request
from test_research_publication import publisher as publisher

from app.services.research_reading_rules import RULE_ROOT


async def test_compression_coverage_stays_with_price_and_keeps_failure_separate(publisher):
    request, _ = await episode_request(publisher, None)
    script = r"""
import{readFileSync}from'node:fs';import assert from'node:assert/strict';
const{coverageRows}=await import(process.argv[1]);
const s=JSON.parse(readFileSync(0,'utf8'));
let rows=coverageRows(s),price=rows.find(r=>r.id==='price_4h');
assert.equal(rows.filter(r=>r.id.startsWith('compression_')).length,0);
assert.equal(price.state,'published');
assert(price.compressionNote.includes('已有核验'));
assert(price.compressionNote.includes('已绑定'));
s.compressionError=true;
price=coverageRows(s).find(r=>r.id==='price_4h');
assert.equal(price.state,'published');
assert(price.compressionNote.includes('上次核验'));
s.compression=null;
price=coverageRows(s).find(r=>r.id==='price_4h');
assert.equal(price.state,'published');
assert(price.compressionNote.includes('读取失败'));
assert(price.compressionNote.includes('已绑定'));
s.compressionEpisodes.fourHour=null;s.compressionEpisodeErrors.fourHour=true;
price=coverageRows(s).find(r=>r.id==='price_4h');
assert(price.compressionNote.includes('读取未确认'));
process.stdout.write('passed');
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, (RULE_ROOT / "context.js").as_uri()],
        input=json.dumps(request.inputs),
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


async def test_compression_reads_are_bound_independent_cancelled_and_pruned(publisher):
    request, _ = await episode_request(publisher, None)
    script = r"""
import {readFileSync}from'node:fs';import assert from'node:assert/strict';
const {readCompression:read,
applyCompressionRead:apply,
pruneCompression:prune,
resetCompression:reset}=await import(process.argv[1]);
const s=JSON.parse(readFileSync(0,
'utf8')),
original=structuredClone(s),
ep=s.compressionEpisodes.fourHour;
let live=true,c=new AbortController(),calls=[],failA=false,failE=false,cancelList=false;
const api=async(path,o)=>{calls.push([path,o]);assert.equal(o.signal,c.signal);assert(!o.method);
 if(path.endsWith('/compression/BTC')){if(failA)throw Error('offline');return original.compression;}
 if(path==='/research/compression-episodes'){
  if(cancelList){live=false;return {as_of:s.data.generated_at,episodes:[ep.episode]};}
  if(failE)throw Error('offline');
  return {as_of:s.data.generated_at,episodes:o.params.timeframe==='4h'?[ep.episode]:[]};}
 return ep;};
const args=()=>({api,
asset:s.asset,
product:s.product,
prices:s.data.prices,
cutoff:s.data.generated_at,
signal:c.signal,
current:()=>live});
let r=await read(args());
assert.deepEqual(r,
{value:s.compression,
error:false,
episodes:s.compressionEpisodes,
episodeErrors:s.compressionEpisodeErrors});
assert.equal(calls.length,4);assert(calls.every(([,o])=>o.params.as_of===s.data.generated_at));
failA=true;
calls=[];
r=await read(args());
assert(r.error);
assert(r.episodes.fourHour);
apply(s,r);
assert(s.compressionError);
assert(s.compression);
assert(!s.compressionEpisodeErrors.fourHour);
// A later bound read acknowledges a saved receipt after a refresh-job read
// superseded the initial detail request; no POST or forged cutoff is needed.
s.compressionReceipt={episode:ep.episode};
apply(s,{value:original.compression,error:false,episodes:{fourHour:ep,daily:null},
episodeErrors:{fourHour:false,daily:false}});
assert(s.compressionRecordMessage.includes('纳入刷新后的判断'));
failA=false;
failE=true;
r=await read(args());
assert(r.value);
assert(r.episodeErrors.fourHour);
apply(s,r);
assert(!s.compressionError);
assert(s.compressionEpisodes.fourHour);
assert(s.compressionEpisodeErrors.fourHour);
// New roots cannot retain old input. Scope changes cannot start a second read.
s.data.prices.find(p=>p.series.timeframe==='4h').snapshot.snapshot_id='research-price:'+'f'.repeat(64);
prune(s);
assert.equal(s.compression,null);
assert.equal(s.compressionEpisodes.fourHour,null);
reset(s);assert.deepEqual(s.compressionEpisodeErrors,{fourHour:false,daily:false});
calls=[];
failE=false;
cancelList=true;
live=true;
await read(args());
assert.equal(calls.filter(([p])=>p.includes('/evolution')).length,0);
c.abort();calls=[];await read(args());assert.equal(calls.length,0);
process.stdout.write('passed');
"""
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            script,
            (RULE_ROOT / "compression_reads.js").as_uri(),
        ],
        input=json.dumps(request.inputs),
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


async def test_explicit_record_refreshes_real_cutoff_before_details_and_keeps_receipt_on_failure(
    publisher,
):
    request, _ = await episode_request(publisher, None)
    script = r"""
import {readFileSync}from'node:fs';import assert from'node:assert/strict';
const {createCompressionRecorder:create,
compressionCandidate:candidate}=await import(process.argv[1]);
const template=JSON.parse(readFileSync(0,
'utf8')),
receipt={episode:template.compressionEpisodes.fourHour.episode,
created:true};
let s,order,controller,fail,resolvePost;
function setup(){s=structuredClone(template);
s.active=true;
s.compressionRecording=false;
s.compressionReceipt=null;
s.compressionEpisodes.fourHour=null;
 order=[];
fail='';
controller=create({getState:()=>s,render:()=>{},api:async(p,o)=>{order.push('post');
assert.equal(o.method,'POST');
assert.equal(o.retry,0);
assert.equal(o.body.snapshot_id,receipt.episode.request.snapshot_id);
  if(fail==='post')throw Error('offline');
if(fail==='pending')return new Promise(resolve=>resolvePost=resolve);
return receipt;
},
 refreshWorkbench:async()=>{order.push('refresh');
if(fail==='refresh')return false;
if(fail!=='old_clock')s.data.generated_at=receipt.episode.recorded_at;
return true;
},
 reloadDetails:async()=>{order.push('details');
assert(Date.parse(s.data.generated_at)>=Date.parse(receipt.episode.recorded_at));
s.compressionEpisodes.fourHour=template.compressionEpisodes.fourHour;
}});
}
setup();
assert(candidate(s));
await controller.record();
assert.deepEqual(order,['post','refresh','details']);
assert.equal(s.compressionReceipt,receipt);
assert(!s.compressionRecording);
assert(s.compressionRecordMessage.includes('纳入'));
setup();
fail='refresh';
const old=s.data.generated_at;
await controller.record();
assert.deepEqual(order,['post','refresh']);
assert.equal(s.data.generated_at,old);
assert.equal(s.compressionEpisodes.fourHour,null);
assert.equal(s.compressionReceipt,receipt);
assert(s.compressionRecordMessage.includes('未写入旧判断'));
setup();
fail='pending';
const pending=controller.record();
await Promise.resolve();
controller.cancel();
s.asset='ETH';
resolvePost(receipt);
await pending;
assert.deepEqual(order,['post']);
assert.equal(s.compressionReceipt,null);
assert(!s.compressionRecording);
setup();
fail='post';
s.compressionReceipt=receipt;
await controller.record();
assert(s.compressionRecordMessage.includes('回执未确认'));
assert(!s.compressionRecordMessage.includes('箱体已记录'));
// A cutoff older than the receipt must never be patched locally to make it fit.
setup();s.data.generated_at=receipt.episode.request.as_of;s.compression.as_of=s.data.generated_at;
for(const key of ['four_hour',
'daily',
'aligned_four_hour'])if(s.compression[key])s.compression[key].as_of=s.data.generated_at;
fail='old_clock';
const before=s.data.generated_at;
await controller.record();
assert(!order.includes('details'));
assert.equal(s.data.generated_at,before);
process.stdout.write('passed');
"""
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            script,
            (RULE_ROOT / "compression_actions.js").as_uri(),
        ],
        input=json.dumps(request.inputs),
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
