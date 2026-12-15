"""U7 对比度守卫（2026-11-25）。

--warning/--warm 曾为 #9b6a25，在 warning-soft 复合背景上 12px 小字
仅 ~4.1:1（实测 market-structure“快照更新中”），现加深至 #7f5718。
本测试解析 editorial.css 最终值并按 WCAG 重算，防止 token 回退。

2026-11-28：tertiary REVIEW 对已按当前 token 重算收口（--text-tertiary
#6b6374 在六个根表面上最低 4.709:1，见 docs/contrast-baseline-20261009.md），
本文件追加根 token 断言防止未来回退。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


def _luminance(rgb: tuple[float, float, float]) -> float:
    def f(c: float) -> float:
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _hex(value: str) -> tuple[float, float, float]:
    value = value.strip().lstrip("#")
    return tuple(float(int(value[i : i + 2], 16)) for i in (0, 2, 4))  # type: ignore[return-value]


def _ratio(fg: tuple[float, float, float], bg: tuple[float, float, float]) -> float:
    l1, l2 = _luminance(fg), _luminance(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _var(css: str, name: str) -> str:
    match = re.search(rf"{re.escape(name)}\s*:\s*([^;]+);", css)
    assert match, f"editorial.css 缺少 {name}"
    return match.group(1)


def test_warning_text_passes_on_warning_soft() -> None:
    css = (Path(__file__).resolve().parent.parent / "app" / "static" / "editorial.css").read_text(
        encoding="utf-8"
    )
    fg = _hex(_var(css, "--warning"))
    # warning-soft rgba(155,106,37,.12) 压在 --surface #f5f7fa 上的最暗复合；
    # 实际卡面更浅只会更高，此处取最严口径。
    sr, sg, sb = _hex("f5f7fa")
    fr, fg_, fb, a = 155.0, 106.0, 37.0, 0.12
    bg = (fr * a + sr * (1 - a), fg_ * a + sg * (1 - a), fb * a + sb * (1 - a))
    assert _ratio(fg, bg) >= 4.5, "--warning 在 soft 背景上不足 4.5:1（12px 小字用）"


def test_warm_matches_warning() -> None:
    css = (Path(__file__).resolve().parent.parent / "app" / "static" / "editorial.css").read_text(
        encoding="utf-8"
    )
    assert _var(css, "--warm").strip() == _var(css, "--warning").strip(), (
        "--warm 与 --warning 同属警告文案色，必须同步加深"
    )


# 2026-10-09 基线文档的六组“文字 × 根表面”对；U7 曾对 tertiary 四组标 REVIEW。
_TEXT_TOKENS = ("--text-primary", "--text-secondary", "--text-tertiary")
_ROOT_SURFACES = (
    "--bg",
    "--bg-strong",
    "--surface",
    "--surface-elevated",
    "--surface-muted",
    "--panel-accent",
)


@pytest.mark.parametrize("text", _TEXT_TOKENS)
@pytest.mark.parametrize("surface", _ROOT_SURFACES)
def test_root_text_tokens_pass_small_text_threshold(text: str, surface: str) -> None:
    css = (Path(__file__).resolve().parent.parent / "app" / "static" / "editorial.css").read_text(
        encoding="utf-8"
    )
    ratio = _ratio(_hex(_var(css, text)), _hex(_var(css, surface)))
    assert ratio >= 4.5, f"{text} 在 {surface} 上 {ratio:.3f}:1，低于小字 4.5:1 门限"
