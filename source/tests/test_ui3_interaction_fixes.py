"""Regression guards for the UI3 interaction audit round (2026-10-02).

Finding: the market-events freeze/unfreeze buttons called a non-existent
``api.request`` method — the action silently failed every time (TypeError
swallowed into console.error) with no visible feedback. Fixed by routing the
calls through ``requestJson`` and surfacing failures as a transient status
note. The guard also pins the general contract: page modules must not call
non-existent API facade members.

Usage of the new audit tooling:
    python tests/ui3_interaction_audit.py --pages market-events
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENTS_JS = (ROOT / "app/static/pages/market_events.js").read_text(encoding="utf-8")
API_JS = (ROOT / "app/static/core/api.js").read_text(encoding="utf-8")
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
STATIC_JS = sorted((ROOT / "app/static").rglob("*.js"))


def test_freeze_unfreeze_uses_request_json_facade() -> None:
    """冻结/解冻必须走真实存在的 requestJson，不得调用 api.request。"""
    assert "requestJson(`/market-events/${eventId}/unfreeze`" in EVENTS_JS
    assert "requestJson(`/market-events/${eventId}/freeze`" in EVENTS_JS
    assert "api.request(" not in EVENTS_JS, (
        "market_events.js must not call api.request — the API facade exposes "
        "requestJson(), and api.request is undefined (regression 2026-10-02)."
    )


def test_freeze_failure_is_user_visible() -> None:
    """冻结/解冻失败必须可感知：瞬态错误提示 + role=status + 按钮恢复。"""
    assert "events-freeze-error-note" in EVENTS_JS
    assert 'note.setAttribute("role", "status")' in EVENTS_JS
    assert "冻结失败，请稍后重试。" in EVENTS_JS
    assert "解冻失败，请稍后重试。" in EVENTS_JS
    # finally must re-enable the button so a failed click doesn't stick
    assert "btn.disabled = false;" in EVENTS_JS
    assert ".events-freeze-error-note" in STYLES


def test_no_page_module_calls_undefined_api_member() -> None:
    """静态守卫：页面模块只能调用 api 对象上真实存在的方法。

    api facade 的方法定义形如 ``  name(`（两空格缩进），逐文件收集
    ``api.<name>(`` 调用点并与 api.js 的导出面比对。``api.request`` 曾经是
    未定义成员（2026-10-02 冻结按钮回归），此守卫禁止任何此类误用回潮。
    """
    api_block = API_JS.split("export const api = {", 1)[1]
    defined = set(re.findall(r"^\s{2,4}(?:async\s+)?(\w+)\s*\(", api_block, re.MULTILINE))
    defined.discard("return")  # body lines like "return requestJson(" are not members
    assert defined, "api facade method extraction produced an empty set"
    broken: list[str] = []
    for fpath in STATIC_JS:
        text = fpath.read_text(encoding="utf-8")
        for method in re.findall(r"\bapi\.(\w+)\s*\(", text):
            if method not in defined:
                broken.append(f"{fpath.name}: api.{method}()")
    assert not broken, (
        "page modules call API facade methods that do not exist: "
        f"{broken}"
    )
