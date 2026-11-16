"""Frontend contract tests for the E9 tracked rebuild job (2026-10-11).

/strategy/unified 的冷读 / stale / 强制刷新现在返回 refresh_job 回执；
详情抽屉必须轮询 /refresh-jobs/{job_id} 而不是盲目重读 payload，且面板
关闭时必须中断轮询（AGENTS §九.2 —— 不留后台 timer）。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = (ROOT / "app/static/pages/strategy/renderDetailPanel.js").read_text(encoding="utf-8")
ADAPTER = (ROOT / "app/static/pages/strategy/adapter.js").read_text(encoding="utf-8")
API = (ROOT / "app/static/core/api.js").read_text(encoding="utf-8")


def test_detail_panel_polls_refresh_job_endpoint():
    assert "getRefreshJob(" in PANEL, "the drawer must poll /refresh-jobs/{job_id}"
    assert "refresh_job" in PANEL, "the drawer must consume the served refresh_job receipt"
    # The poll passes the abort signal so a closed panel kills in-flight status reads.
    assert re.search(r"getRefreshJob\([^)]*signal:", PANEL, re.S), (
        "the job poll must be abortable via AbortController"
    )


def test_detail_panel_aborts_job_poll_on_close():
    close_block = PANEL[PANEL.index("const close = () => {") :]
    assert "jobController?.abort()" in close_block, (
        "closing the panel must abort the tracked-job poll (no orphan timers, §九.2)"
    )


def test_detail_panel_tracks_the_job_before_reading_the_new_publication():
    """An ordinary read discovers the job; the drawer tracks it automatically."""
    schedule = PANEL.split("function scheduleRefreshPoll()", 1)[1].split(
        "async function pollRefreshJob", 1
    )[0]
    assert '["queued", "running"]' in schedule
    assert "pollRefreshJob(receipt)" in schedule
    poll = PANEL.split("async function pollRefreshJob(receipt)", 1)[1].split(
        "async function refreshDetail", 1
    )[0]
    success = poll.split('if (String(state.status) === "success")', 1)[1].split(
        'if (state.status === "failed"', 1
    )[0]
    assert "awaitingPublication = true" in success
    assert "await refreshDetail()" in success
    assert "bypassCache: true" in PANEL
    assert "triggerRebuild" not in PANEL
    assert "timeoutMs: 60000" not in PANEL


def test_adapter_forwards_refresh_job_receipt():
    assert "refresh_job: safe.refresh_job || null" in ADAPTER


def test_core_api_keeps_refresh_job_probe():
    assert "/refresh-jobs/${jobId}" in API
