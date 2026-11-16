"""Exercise the actual shared polling module with a controlled status transport."""

import json
import subprocess
from pathlib import Path


def test_polling_requires_explicit_completion_and_handles_unknown_and_abort():
    root = Path(__file__).resolve().parents[1]
    api = (root / "app/static/core/api.js").as_uri()
    polling = (root / "app/static/core/precompute.js").as_uri()
    script = f"""
import assert from 'node:assert/strict';
globalThis.window = globalThis;
const {{ api }} = await import({json.dumps(api)});
const {{ waitForPrecomputeTask }} = await import({json.dumps(polling)});
let events = ['queued', 'running', 'completed'];
api.getTaskStatus = async () => ({{ status: events.shift() }});
let progress = [];
const result = await waitForPrecomputeTask('known', {{
    intervalMs: 0, maxAttempts: 3, onProgress: state => progress.push(state.status)
}});
assert.equal(result.status, 'completed');
assert.deepEqual(progress, ['queued', 'running']);
api.getTaskStatus = async () => ({{ status: 'missing' }});
await assert.rejects(waitForPrecomputeTask('unknown', {{ intervalMs: 0 }}), /任务状态不可用/);
api.getTaskStatus = async () => ({{ status: 'error', last_error: 'provider unavailable' }});
await assert.rejects(waitForPrecomputeTask('failed', {{ intervalMs: 0 }}), /provider unavailable/);
const controller = new AbortController();
controller.abort();
await assert.rejects(waitForPrecomputeTask('known', {{ signal: controller.signal }}),
                     error => error.name === 'AbortError');
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script], cwd=root, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
