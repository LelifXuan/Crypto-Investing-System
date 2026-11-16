"""The visible-page scheduler owns retry pacing, cancellation and wakeups."""

import subprocess
from pathlib import Path


def test_reader_lifecycle_backoff_and_no_overlap():
    module = (Path(__file__).parents[1] / "app/static/ui/automaticRead.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      const timers=new Map(); let serial=0;
      globalThis.setTimeout=(fn,ms)=>{{timers.set(++serial,{{fn,ms}});return serial;}};
      globalThis.clearTimeout=id=>timers.delete(id);
      globalThis.document=Object.assign(new EventTarget(),{{hidden:false}});
      globalThis.window=new EventTarget();
      const {{mountAutomaticRead}}=await import({module!r});
      const tick=async()=>{{const [id,t]=[...timers][0];timers.delete(id);t.fn();
        await new Promise(setImmediate);}};
      let calls=0, release, requestSignal;
      const life=new AbortController();
      const auto=mountAutomaticRead(({{signal}})=>{{calls++;requestSignal=signal;
        return new Promise(r=>release=r);}},{{signal:life.signal}});
      assert.equal([...timers.values()][0].ms,60000);
      await tick();assert.equal(calls,1);
      window.dispatchEvent(new Event('online'));await tick();assert.equal(calls,1);
      document.hidden=true;document.dispatchEvent(new Event('visibilitychange'));
      assert(requestSignal.aborted);assert.equal(timers.size,0);
      release();await new Promise(setImmediate);assert.equal(timers.size,0);
      document.hidden=false;document.dispatchEvent(new Event('visibilitychange'));
      assert.equal([...timers.values()][0].ms,0);await tick();assert.equal(calls,2);
      life.abort();release();await new Promise(setImmediate);assert.equal(timers.size,0);
      window.dispatchEvent(new Event('online'));assert.equal(timers.size,0);
      const retry=mountAutomaticRead(()=>false,{{intervalMs:1000,retryMs:10,maxRetryMs:25}});
      await tick();assert.equal([...timers.values()][0].ms,10);
      await tick();assert.equal([...timers.values()][0].ms,20);
      await tick();assert.equal([...timers.values()][0].ms,25);retry.stop();
      const dead=new AbortController();dead.abort();
      mountAutomaticRead(()=>{{throw Error('must not run')}},{{signal:dead.signal}});
      assert.equal(timers.size,0);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)
