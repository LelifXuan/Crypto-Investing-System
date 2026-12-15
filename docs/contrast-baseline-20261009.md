# 核心文字 token 对比度基线 · 2026-10-09

从 editorial.css 的根 token 原值计算 sRGB 相对亮度，公式 `(Lmax+0.05)/(Lmin+0.05)`。仅覆盖不透明根表面，不代表页面透明叠层/局部覆盖/disabled 状态已验收。

**2026-11-28 重算**：`--text-tertiary` 已在 U7（tech-debt）中加深至 `#6b6374`，
原 2026-10-09 表中四组 tertiary REVIEW（4.122–4.430:1）对应修前的浅色 token；
按当前 token 全量重算后 18 组全部 PASS，并由
`source/tests/test_editorial_warning_contrast.py::test_root_text_tokens_pass_small_text_threshold`
（18 组参数化）钉住防止回退。

| 文字 | 表面 | 对比度 | 小字 4.5:1 |
|---|---|---:|---|
| `--text-primary` | `--bg` | 14.535:1 | PASS |
| `--text-primary` | `--bg-strong` | 13.523:1 | PASS |
| `--text-primary` | `--surface` | 15.343:1 | PASS |
| `--text-primary` | `--surface-elevated` | 16.041:1 | PASS |
| `--text-primary` | `--surface-muted` | 14.415:1 | PASS |
| `--text-primary` | `--panel-accent` | 13.619:1 | PASS |
| `--text-secondary` | `--bg` | 5.950:1 | PASS |
| `--text-secondary` | `--bg-strong` | 5.535:1 | PASS |
| `--text-secondary` | `--surface` | 6.281:1 | PASS |
| `--text-secondary` | `--surface-elevated` | 6.566:1 | PASS |
| `--text-secondary` | `--surface-muted` | 5.901:1 | PASS |
| `--text-secondary` | `--panel-accent` | 5.575:1 | PASS |
| `--text-tertiary` | `--bg` | 5.062:1 | PASS |
| `--text-tertiary` | `--bg-strong` | 4.709:1 | PASS |
| `--text-tertiary` | `--surface` | 5.343:1 | PASS |
| `--text-tertiary` | `--surface-elevated` | 5.586:1 | PASS |
| `--text-tertiary` | `--surface-muted` | 5.020:1 | PASS |
| `--text-tertiary` | `--panel-accent` | 4.743:1 | PASS |

范围外项目仍在 U7：透明背景实际合成色、局部字号与 opacity、交互状态、浏览器 computed style。
渐变背景（linear-gradient 停靠色合成）见 2026-11-28 渐变探针结果；
`shell-scrim` 为纯装饰遮罩（无文字直接压在 scrim 上，WCAG 1.4.3/1.4.11 不适用），
移动端窄栏按 2026-10-24 用户决定不在专项适配范围。
