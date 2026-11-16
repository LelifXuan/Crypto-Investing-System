"""UI3 API facade guard and retirement of event management controls.

The 2026-10-02 audit fixed undefined api.request calls in freeze controls.
The 2026-10-26 reading flow retires those controls while keeping stored facts;
the general guard against non-existent facade methods remains in force.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENTS_JS = (ROOT / "app/static/pages/market_events.js").read_text(encoding="utf-8")
API_JS = (ROOT / "app/static/core/api.js").read_text(encoding="utf-8")
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
STATIC_JS = sorted((ROOT / "app/static").rglob("*.js"))


def test_events_page_has_no_freeze_write_flow_or_undefined_facade() -> None:
    """News reading has no per-event management operations."""
    assert "event-freeze-btn" not in EVENTS_JS
    assert "/unfreeze" not in EVENTS_JS and "/freeze" not in EVENTS_JS
    assert "api.request(" not in EVENTS_JS


def test_stored_freeze_facts_remain_without_management_error_ui() -> None:
    """Retiring controls does not overwrite the existing event fact."""
    assert "is_frozen" in EVENTS_JS
    assert "events-freeze-error-note" not in EVENTS_JS
    assert "冻结失败，请稍后重试。" not in EVENTS_JS
    assert "解冻失败，请稍后重试。" not in EVENTS_JS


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
    assert not broken, f"page modules call API facade methods that do not exist: {broken}"
