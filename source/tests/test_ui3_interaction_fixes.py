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

# Include both relative paths used by pages and the sibling import in core/precompute.js.
FACADE_PATH = r"""['"`](?:\./api|(?:\.\.?/)+core/api)\.js(?:\?[^'"`]*)?['"`]"""
NAMED_IMPORT = re.compile(r"\bimport\s*\{([^{}]*)\}\s*from\s*" + FACADE_PATH)
DYNAMIC_IMPORT = re.compile(r"\bimport\s*\(\s*" + FACADE_PATH + r"\s*\)")


def facade_calls(module: str) -> set[str]:
    """Find method calls through the project's static and lazy facade imports."""
    bindings = set()
    for imports in NAMED_IMPORT.findall(module):
        for specifier in imports.split(","):
            match = re.fullmatch(r"api(?:\s+as\s+(\w+))?", specifier.strip())
            if match:
                bindings.add(match[1] or "api")
    # The lazy analysis page destructures api from the loaded module in ensureDeps().
    if DYNAMIC_IMPORT.search(module):
        bindings.add("api")
    return {
        method
        for binding in bindings
        for method in re.findall(rf"\b{re.escape(binding)}\s*(?:\?\.|\.)\s*(\w+)\s*\(", module)
    }


def test_facade_calls_recognize_the_project_import() -> None:
    assert not facade_calls("const api = globalThis.Translator; api.create();")
    assert not facade_calls(
        'import { other } from "../core/api.js"; const api = other; api.create();'
    )
    assert facade_calls('import { api as client } from "../core/api.js"; client.request();') == {
        "request"
    }
    assert facade_calls('import { api } from "./api.js"; api?.request();') == {"request"}
    assert facade_calls("const { api } = await import(`../core/api.js`); api.request();") == {
        "request"
    }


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
    api_block = API_JS.split("export const api = {", 1)[1].split("\n};", 1)[0]
    defined = set(
        re.findall(r"^ {2,4}(?:async\s+)?(\w+)\s*\([^\n]*\)\s*\{", api_block, re.MULTILINE)
    )
    assert defined, "api facade method extraction produced an empty set"
    broken: list[str] = []
    for fpath in STATIC_JS:
        text = fpath.read_text(encoding="utf-8")
        for method in sorted(facade_calls(text)):
            if method not in defined:
                broken.append(f"{fpath.relative_to(ROOT)}: api.{method}()")
    assert not broken, f"page modules call API facade methods that do not exist: {broken}"
