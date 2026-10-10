# 核心文字 token 对比度基线 · 2026-10-09

从 editorial.css 的根 token 原值计算 sRGB 相对亮度，公式 `(Lmax+0.05)/(Lmin+0.05)`。仅覆盖不透明根表面，不代表页面透明叠层/局部覆盖/disabled 状态已验收。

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
| `--text-tertiary` | `--bg` | 4.430:1 | REVIEW |
| `--text-tertiary` | `--bg-strong` | 4.122:1 | REVIEW |
| `--text-tertiary` | `--surface` | 4.677:1 | PASS |
| `--text-tertiary` | `--surface-elevated` | 4.890:1 | PASS |
| `--text-tertiary` | `--surface-muted` | 4.394:1 | REVIEW |
| `--text-tertiary` | `--panel-accent` | 4.152:1 | REVIEW |

范围外项目仍在 U7：透明背景实际合成色、局部字号与 opacity、交互状态、浏览器 computed style。
