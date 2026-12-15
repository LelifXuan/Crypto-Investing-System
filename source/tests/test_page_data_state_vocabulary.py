"""页脚数据状态词汇对齐（2026-11-20 实测缺陷的回归守卫）。

缺陷现象：``/crypto`` 冷启动完成后顶栏显示「日线 · 已就绪」、主图与六图研判
全部有真实数据，左下页脚却显示「数据状态未知」。

根因是两层状态词汇没有对齐：

1. 工作区 API 的 ``freshness.state`` 用 ``fresh / stale / unknown / due / missing``
   （``app/api/v1/endpoints/trading_workspace.py`` 的 ``FRESHNESS_*`` 常量）；
2. ``core/shellHealth.js`` 的页脚只有 ``ok / degraded / stale`` 三态，且
   ``declarePageDataState`` 把三态之外的任意输入当成「清除声明」。

于是 ``"fresh"`` 落进清除分支 → ceiling 清空 → 页脚回落到
``deriveDataState`` 的 ``unknown``。页面明明就绪却报「数据状态未知」，属于
ACCEPTANCE §1 禁止的状态自相矛盾（方向相反的那一种）。

这些断言钉住修复后的三件事：词汇归一化、严重度只升不降、真实失败必须降级。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL_HEALTH = (ROOT / "app/static/core/shellHealth.js").read_text(encoding="utf-8")
WORKSPACE_INDEX = (ROOT / "app/static/pages/trading_workspace/index.js").read_text(encoding="utf-8")
WORKSPACE_ENDPOINT = (ROOT / "app/api/v1/endpoints/trading_workspace.py").read_text(
    encoding="utf-8"
)


def test_footer_normalizes_upstream_freshness_vocabulary():
    """fresh 必须映射成 ok，不能被当成「清除声明」。"""
    assert "export function normalizePageDataState(" in SHELL_HEALTH
    assert 'if (state === "ok" || state === "fresh") return "ok";' in SHELL_HEALTH
    assert 'if (state === "stale") return "stale";' in SHELL_HEALTH


def test_footer_missing_and_due_degrade_instead_of_vanishing():
    """missing（无已闭合 K 线）与 due（新收盘未入账）是真实缺数，不是正常。"""
    assert 'state === "missing"' in SHELL_HEALTH
    assert 'state === "due"' in SHELL_HEALTH
    assert 'if (state === "degraded" || state === "missing" || state === "due")' in SHELL_HEALTH


def test_footer_unknown_never_asserts_ok():
    """unknown 既不冒充正常也不清空既有声明，交给请求结果判定。"""
    body = SHELL_HEALTH.split("export function normalizePageDataState(", 1)[1].split("\n}", 1)[0]
    assert "return null;" in body
    # 未知词汇是最后一条返回，不能有任何分支把未知映射成 ok/degraded/stale。
    assert body.rstrip().endswith("return null;")


def test_footer_severity_only_escalates():
    """ok 不能压住后来的 degraded/stale；这正是旧实现的第二个缺陷。"""
    assert "const DATA_STATE_SEVERITY = { ok: 0, degraded: 1, stale: 2 };" in SHELL_HEALTH
    assert "DATA_STATE_SEVERITY[next] > DATA_STATE_SEVERITY[dataStateCeiling]" in SHELL_HEALTH
    # 旧的条件只允许 stale 覆盖，ok 一旦写入就永久压住 degraded。
    assert 'next === "stale" && dataStateCeiling !== "stale"' not in SHELL_HEALTH


def test_workspace_declares_degraded_on_real_failure():
    """工作区取数走原生 fetch，绕过 dataQualityTracker；失败必须自己声明降级。"""
    tail = WORKSPACE_INDEX.split("if (gate.cancel(ticket)) render();", 1)[1]
    before_fail = tail.split("gate.fail(ticket,", 1)
    assert len(before_fail) == 2
    assert 'declarePageDataState("degraded")' in before_fail[0]
    assert before_fail[0].index("if (!gate.isCurrent(ticket))") < before_fail[0].index(
        'declarePageDataState("degraded")'
    )


def test_workspace_declares_fresh_only_after_publication_is_accepted():
    """先验证发布条件和请求身份，再重置上一次失败并声明新鲜。"""
    accepted = WORKSPACE_INDEX.split("if (!publicationReady(loaded.payload)) throw", 1)[1]
    success = accepted.split("const resolved = resolveWorkspaceSelection", 1)[0]
    assert (
        success.index("if (!gate.succeed(ticket, loaded.payload))")
        < success.index("declarePageDataState(null)")
        < success.index('declarePageDataState("fresh")')
    )
    assert WORKSPACE_INDEX.count('declarePageDataState("fresh")') == 1
    assert "declarePageDataState(loaded." not in WORKSPACE_INDEX


def test_endpoint_vocabulary_is_the_one_footer_normalizes():
    """守卫两侧词汇：端点确实产出 fresh/stale/unknown，不是 ok/degraded。"""
    assert 'FRESHNESS_FRESH = "fresh"' in WORKSPACE_ENDPOINT
    assert 'FRESHNESS_STALE = "stale"' in WORKSPACE_ENDPOINT
    assert 'FRESHNESS_UNKNOWN = "unknown"' in WORKSPACE_ENDPOINT
    # 页脚三态不应出现在 API 的 freshness.state 产出里
    assert 'FRESHNESS_OK = "ok"' not in WORKSPACE_ENDPOINT
