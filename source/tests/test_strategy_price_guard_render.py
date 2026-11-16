"""FIX-1 扫描价位守卫（2026-11-16 交易有效性审查 P1-1 + P2 A4/A6）。

审查记录：docs/trading-validity-audit-20261116-strategy-derivatives.md。

钉住的缺陷：
- P1-1：详情抽屉（renderPeriodOpportunity.js）只检查 entry_zone?.length，
  null/零价/几何无效的 READY 计划仍渲染「可按计划执行 + 建议 N×」。
  三种构造输入（entry_zone=[null]、零价/负价、LONG 方向几何违反）都曾
  漏检——它是执行读取路径上最后一道显示防线。
- P2 A4：杠杆数字全链路未标注「未计入账户资金/组合风险」，单仓保证金
  数学有被读作账户级仓位建议的空间。
- P2 A6：price_valid_until 过期暂停后，automatic.readNow() 重读仍声称
  READY 的 payload 会先恢复「可按计划执行」再被定时器暂停（恢复窗口）。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PERIOD_JS = "app/static/pages/strategy/renderPeriodOpportunity.js"
PANEL_JS = "app/static/pages/strategy/renderDetailPanel.js"
RANKED_JS = "app/static/pages/strategy/renderScanRanked.js"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _period_module() -> str:
    """renderPeriodOpportunity.js 的可执行切片 + 共享价位校验器。

    与生产实现同源：几何守卫直接复用 executionLevels.hasValidExecutionLevels，
    切片里去掉 import 后由拼接的真实模块提供，避免测试实现与生产口径漂移。
    """
    source = _read(PERIOD_JS)
    start = source.index("const PERIOD")
    body = source[start:].replace(
        "export function renderPeriodOpportunity", "function renderPeriodOpportunity"
    )
    levels = _read("app/static/pages/strategy/executionLevels.js").replace(
        "export function hasValidExecutionLevels", "function hasValidExecutionLevels"
    )
    shim = r"""
function cleanUserText(v) { return String(v ?? ""); }
function formatPlanPrice(value) {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 8 })
    : "—";
}
function escapeHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
"""
    return shim + levels + body


def _render_period(decision: dict, model: dict) -> str:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        _period_module()
        + "\nconsole.log(JSON.stringify(renderPeriodOpportunity("
        + json.dumps(decision)
        + ", "
        + json.dumps(model)
        + ", {escapeHtml})));"
    )
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    return json.loads(result.stdout.strip())


def _ready_plan(**overrides) -> dict:
    plan = {
        "opportunity_id": "opp-fix1",
        "trade_timeframe": "4h",
        "execution_timeframe": "1h",
        "side": "LONG",
        "status": "READY",
        "permission": "allow",
        "position_cap": "standard",
        "levels_active": True,
        "entry_zone": ["100", "101"],
        "invalidation_price": "95",
        "take_profit_1": "110",
        "horizon_target": "130",
        "risk_reward": {"value": 2.4, "passed": True},
        "first_risk_reward": 1.6,
        "expected_move_pct": 30,
        "stop_distance_pct": 6,
        "target_source": "trade_plan",
        "recommended_leverage": 3,
        "planned_leverage": 3,
        "max_leverage": 3,
        "leverage_reason": "止损冲击与强平缓冲充足。",
        "setup_evidence": ["日线结构多头排列"],
        "execution_evidence": ["4H 突破确认"],
        "primary_reason": {"code": "READY", "message": "多周期共振，可按计划执行。"},
    }
    plan.update(overrides)
    return plan


def _model(**overrides) -> dict:
    model = {
        "cache_state": "fresh",
        "scan_item": {"qualified": True, "qualification_reasons": []},
    }
    model.update(overrides)
    return model


# ---------------------------------------------------------------------------
# P1-1：null/零价/几何无效的 READY 计划不得渲染「可按计划执行」+ 杠杆卡片
# ---------------------------------------------------------------------------


def test_null_entry_ready_plan_never_renders_executable_or_leverage():
    """entry_zone=[null]（其余价位有效）曾渲染「做多机会 · 可按计划执行 +
    建议 3×」——现在必须撤下计划数字与杠杆卡片。"""
    html = _render_period(_ready_plan(entry_zone=[None]), _model())
    assert "可按计划执行" not in html
    assert "建议 3×" not in html
    assert 'data-plan-metric="leverage"' not in html
    assert "strategy-plan-prices" not in html
    assert "进出场价位关系失效" in html
    assert 'data-trade-eligible="false"' in html


def test_zero_and_negative_price_ready_plan_never_renders_executable_or_leverage():
    """entry_zone=["0","0"]、止损 -5、目标 0 曾渲染「0.00 – 0.00 / -5.00 /
    建议 3×」——零价与负价必须视为价位失效。"""
    decision = _ready_plan(
        entry_zone=["0", "0"],
        invalidation_price="-5",
        take_profit_1="0",
        horizon_target="0",
    )
    html = _render_period(decision, _model())
    assert "可按计划执行" not in html
    assert "建议 3×" not in html
    assert 'data-plan-metric="leverage"' not in html
    assert "0.00" not in html, "零价位不得以计划数字形态渲染"
    assert "进出场价位关系失效" in html
    assert 'data-trade-eligible="false"' in html


def test_geometry_violation_ready_plan_never_renders_executable_or_leverage():
    """LONG 但止损高于入场、目标低于入场（方向关系违反）曾照常渲染四个
    价位 + 建议 3×——几何违反与价位缺失分开表述，同样不得可执行。"""
    decision = _ready_plan(
        invalidation_price="120",
        take_profit_1="90",
        horizon_target="80",
    )
    html = _render_period(decision, _model())
    assert "可按计划执行" not in html
    assert "建议 3×" not in html
    assert 'data-plan-metric="leverage"' not in html
    assert "strategy-plan-prices" not in html
    assert "执行价位几何关系无效" in html
    assert 'data-trade-eligible="false"' in html
    # 判断依据行不得再引用 primary_reason 的可执行话术
    assert "多周期共振" not in html


def test_valid_ready_plan_still_renders_executable_with_full_chain():
    """守卫不得误伤合法计划：可执行 + 杠杆 + 免责标注照常渲染。"""
    html = _render_period(_ready_plan(), _model())
    assert "可按计划执行" in html
    assert "建议 3×" in html
    assert 'data-plan-metric="leverage"' in html
    assert "strategy-plan-prices" in html
    assert "100.00" in html and "101.00" in html
    assert 'data-trade-eligible="true"' in html
    assert "未计入账户资金/组合风险" in html


def test_stale_historical_plan_keeps_readonly_levels_without_leverage():
    """stale 历史计划是只读历史：价位保留、杠杆「暂不使用」，守卫不吞历史。"""
    decision = _ready_plan()
    decision["primary_reason"] = {"code": "STALE", "message": "历史计划，等待更新。"}
    decision["historical_plan"] = {
        "levels_active": True,
        "entry_zone": ["100", "101"],
        "invalidation_price": "95",
        "take_profit_1": "110",
        "horizon_target": "130",
    }
    html = _render_period(decision, _model(cache_state="stale"))
    assert "上次交易计划" in html
    assert "100.00" in html
    assert "暂不使用" in html
    assert "可按计划执行" not in html
    assert "建议 3×" not in html


def test_price_guard_reuses_shared_execution_level_validator():
    """几何守卫必须复用 executionLevels.hasValidExecutionLevels 单一口径。"""
    period = _read(PERIOD_JS)
    assert 'from "./executionLevels.js"' in period
    assert "hasValidExecutionLevels" in period
    assert "invalidPlanLevels" in period


# ---------------------------------------------------------------------------
# P2 A4：杠杆免责标注（未计入账户资金/组合风险）
# ---------------------------------------------------------------------------


def test_leverage_caveat_annotates_scan_card_and_drawer():
    """扫描卡与抽屉的杠杆数字都必须同屏标注单仓口径，杜绝账户级误读。"""
    period = _read(PERIOD_JS)
    ranked = _read(RANKED_JS)
    assert "未计入账户资金/组合风险" in period
    assert "未计入账户资金/组合风险" in ranked
    # 抽屉：独立免责行 + leverage_reason 不再是唯一说明
    assert "strategy-leverage-caveat" in period
    assert "杠杆为单仓保证金参考口径" in period
    # 扫描卡：title 与可见文案双标注（title 只写「模型杠杆参考」是原缺陷）
    assert ranked.count("leverageCaveat") >= 3
    assert 'title="模型杠杆参考' in ranked


# ---------------------------------------------------------------------------
# P2 A6：报价过期暂停防抖（过期时钟不得恢复「可按计划执行」）
# ---------------------------------------------------------------------------

_NOW = 1700000000000  # 2023-11-14T22:13:20Z，固定基准避免时间抖动
_EXPIRED = "2023-11-14T22:13:20.000Z"
_FUTURE = "2023-11-14T22:13:21.000Z"


def _quote_guard_module() -> str:
    panel = _read(PANEL_JS)
    start = panel.index("function applyQuoteClockGuard")
    end = panel.index("\n}", start)
    return panel[start : end + 2]


def _guard(payload: dict, price_suspended: bool) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        _quote_guard_module()
        + "\nconsole.log(JSON.stringify(applyQuoteClockGuard("
        + json.dumps(payload)
        + ", '4h', "
        + ("true" if price_suspended else "false")
        + f", {_NOW})));"
    )
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    return json.loads(result.stdout.strip())


def _payload(price_valid_until: str | None, *, executable: bool = True) -> dict:
    period = {
        "status": "READY" if executable else "WAIT_TRIGGER",
        "permission": "allow" if executable else "conditional",
        "levels_active": executable,
        "entry_zone": ["100", "101"],
    }
    payload = {
        "price_valid_until": price_valid_until,
        "opportunity_decisions": {"4h": period},
    }
    return payload


def test_expired_quote_ready_payload_is_suspended_before_render():
    """时钟已过期却仍声称 READY 的 payload 不得渲染「可按计划执行」——
    S9 构造场景的恢复窗口在渲染前就被关掉。"""
    out = _guard(_payload(_EXPIRED), price_suspended=False)
    assert out["priceSuspended"] is True
    period = out["model"]["opportunity_decisions"]["4h"]
    assert period["status"] == "PRICE_STALE"
    assert period["permission"] == "observe"
    assert period["levels_active"] is False
    assert out["model"]["price_valid_until"] is None
    assert "暂停执行" in period["primary_reason"]["message"]


def test_future_quote_clock_restores_and_clears_the_latch():
    out = _guard(_payload(_FUTURE), price_suspended=True)
    assert out["priceSuspended"] is False
    assert out["model"]["opportunity_decisions"]["4h"]["status"] == "READY"


def test_clockless_payload_keeps_legacy_behavior_without_latch():
    """无报价时钟且从未暂停：维持既有渲染行为（历史/构造 payload 不变）。"""
    out = _guard(_payload(None), price_suspended=False)
    assert out["priceSuspended"] is False
    assert out["model"]["opportunity_decisions"]["4h"]["status"] == "READY"


def test_latched_suspension_holds_until_a_future_clock_arrives():
    """防抖闩锁：暂停后缺时钟/过期时钟的 READY 重读不得恢复执行视图。"""
    for clock in (None, _EXPIRED):
        out = _guard(_payload(clock), price_suspended=True)
        assert out["priceSuspended"] is True
        period = out["model"]["opportunity_decisions"]["4h"]
        assert period["status"] == "PRICE_STALE"
        assert period["levels_active"] is False


def test_non_executable_period_is_untouched_by_the_quote_guard():
    out = _guard(_payload(_EXPIRED, executable=False), price_suspended=False)
    assert out["priceSuspended"] is False
    assert out["model"]["opportunity_decisions"]["4h"]["status"] == "WAIT_TRIGGER"


def test_quote_guard_is_wired_before_every_render():
    """applyModel 渲染前必须过守卫；suspendPrice 必须上闩。"""
    panel = _read(PANEL_JS)
    guard_call = panel.index("const guarded = applyQuoteClockGuard")
    assert guard_call < panel.index("renderBody(model)"), (
        "applyQuoteClockGuard must run before renderBody"
    )
    assert "priceSuspended = guarded.priceSuspended" in panel
    suspend = panel.index("function suspendPrice")
    assert "priceSuspended = true" in panel[suspend : panel.index("\n  }", suspend)]
