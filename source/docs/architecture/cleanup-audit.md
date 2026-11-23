# Cleanup Audit

Policy: audit first, delete only with reference evidence and tests. Current
uncommitted feature work is treated as the working baseline and must not be
reverted by cleanup.

## Classification Legend

- `keep`: still a public route, test fixture, persistence compatibility layer, or
  active source of truth.
- `cleanup`: safe to remove or ignore as generated/runtime artifact.
- `replace later`: valid compatibility path today, but should be collapsed after
  a replacement contract is stable.
- `delete candidate`: likely removable, but requires a dedicated test update or
  migration PR.

## Artifact Cleanup

| Item | Classification | Evidence | Action |
| --- | --- | --- | --- |
| `reports/portable_playwright_screenshots/*.png` | cleanup | Tracked release/export screenshots. Referenced only as an output path by `scripts/sync_portable_local.ps1`; not used as test baselines. | Remove from git and ignore future generated PNGs under that directory. |
| `tests/screenshots/*.png` and `tests/screenshots/verify_pages_report.json` | keep | `tests/verify_pages.py` writes and documents these paths; historical plans reference them as page verification outputs. | Keep tracked unless the verification workflow is redesigned. |
| Root `pytest_err.log` / `pytest_out.log` | cleanup | Empty local pytest output files; logs are already ignored by `*.log`. | Remove local files when present. |
| `__analyze.py` | cleanup | Untracked one-off analysis helper, not imported by app/tests/scripts. | Remove local file when present. |
| `runtime`, `runtime_dev`, `logs`, `.pytest_cache`, `.ruff_cache`, `dist`, `*.egg-info` | cleanup | Runtime/build/cache directories. Most are already ignored and handled by `scripts/clean_workspace.py`. | Keep ignored; do not add generated contents to git. |

### 2026-11-22 清理结果

| Item | Classification | Evidence | Action |
| --- | --- | --- | --- |
| `app/static/pages/me_test1.js` / `me_test2.js` | cleanup → **已删除** | V2.2 时代提交的 market-events 实验副本，全仓库零引用（`grep me_test` over `app/ tests/ scripts/` 无命中），也不在任何 import。 | 已 `git rm`。 |
| 仓库根 `2026-11-18` | cleanup → **已删除** | 0 字节空文件，未跟踪，疑似日期前缀误建。 | 已本地删除。 |
| 各目录 `__pycache__`（`runtime*/` 之外） | cleanup → **已清理** | 纯 Python 字节码缓存，可重建；`.gitignore` 已含 `__pycache__/`。 | 清理 160 个目录，保留 runtime 内的 12 个。 |

---

### 未能清理的部分：自动扫描在本仓库不可靠（重要教训）

本轮尝试用「零引用」脚本批量找死代码，**结论全部作废**，不要据此删文件。
原因是本仓库的模块引用几乎都带缓存串：

```js
} from "./view.js?v=workspace-daily-sma-20261121";
```

`loadPageModule("./pages/trading_workspace/index.js")` 这类写法同样不是纯路径。
简单的 `rel in text` 匹配会把 `view.js`（119 KB，`trading_workspace` 核心渲染模块）、
`analysisMaturity.js`、`structure.js` 等**活跃模块**全部误报为死代码——一次扫描列出
121 个文件，绝大多数是活的。所以这里只做逐个人工确认过的删除。

判定死代码的可靠方法（按成本从低到高）：

1. 名字本身就表明是实验/副本（`me_test1`），且 `grep` 在所有扩展名下无命中；
2. `git log --oneline -- <path>` 看最后一次实质修改是否已是很早的版本；
3. 真跑一次 `verify_pages.py`，看页面是否仍渲染。

**不得**仅凭路径字符串搜索判定前端模块已死。

---

### 已识别但仍保留（需专项 PR，不是本次清理范围）

| Item | 为什么保留 |
| --- | --- |
| 退役页模块 `gold_v5.js`(65 KB)、`ashare_etf.js`(89 KB)、`monitoring.js`(54 KB)、`market_events.js`(39 KB)、`macro_calendar.js`(31 KB)、`monitoringHome.js`(22 KB) | 页面已 307，但模块被 **17–105 个测试文件**引用（`monitoring` 105、`ashare_etf` 34、`market_events` 25、`gold_v5` 17），且 `main.js` 仍注册它们。删除需同步改大量测试，属重构而非清理。 |
| `main.js` 里退役页的 `PAGE_MODULES` / `PAGE_META` 条目 | 同上，与模块删除必须同一 PR。 |
| `app/static/pages/strategy/*`、`pages/research/*` | 分别被 203 / 249 个测试文件触及；`strategy.js`/`structure.js` 是已知的 wrapper（见上「replace later」）。 |
| 根 `reports/`（7.4 GB）、`source/reports/`、`audit-artifacts/`（33 MB / 125 tracked）、根 `tests/screenshots/` | 均为验证证据或已被 gitignore 的运行产物。`audit-artifacts` 有 125 个文件已入库，删除等于删历史审计记录，需单独决策。 |
| `source/runtime`、`runtime_dev`、`runtime_python` | 被 gitignore、零跟踪，但装载真实运行数据（含 2.2 GB 生产库），**不可删**。 |


## Compatibility and Legacy Register

| Item | Classification | Evidence | Next Action |
| --- | --- | --- | --- |
| `app/api/v1/endpoints/etf.py` | keep | Re-exports the `/etf` compatibility router from `ashare_etf`; API router mounts it and ETF tests cover quote behavior through current services. | Keep until `/etf/*` public compatibility is formally dropped. |
| `app/services/etf_quotes.py` | keep | Compatibility service re-export; direct references exist in code/tests and historical ETF contract comments. | Keep; if removed later, update imports and add a compatibility deprecation test. |
| `/dashboard` web route | keep | `tests/test_health_import.py` requests `/dashboard`; route maps to monitoring overview. | Keep as a stable local shortcut. |
| `/alerts-page` web route | keep | `tests/verify_pages.py` and `tests/test_alert_center_removed.py` document that alert center now routes to AI strategy. | Keep until navigation and historical URLs stop relying on it. |
| `/etf-page` web route | keep | Compatibility alias for A-share ETF page. | Keep unless all bookmarks/tests migrate to `/ashare-etf-page`. |
| `app/static/pages/strategy.js` | replace later | `app/static/main.js` lazy-loads this wrapper; several static tests assert the wrapper and cache-busting path. | Later migrate main.js directly to `pages/strategy/index.js` in a focused frontend PR. |
| `app/static/pages/structure.js` + `pages/structure/index.js` wrapper | replace later | `main.js` loads `pages/structure/index.js`, which dynamically imports the large legacy page module. Static tests inspect both files. | Later split the large page into adapter/render modules before deleting the wrapper. |
| `app/services/signal_service.py` | replace later | Documented in `strategy-refactor-readiness.md`; still protects saved strategy records and compatibility tests. | Keep until save/review flows no longer require legacy payloads. |
| `monitoring_dashboard` legacy technical merge | replace later | Legacy DB observations are still merged with analysis-bundle observations. This protects older caches but may duplicate evidence. | Replace after monitoring and strategy share a market-context dependency contract. |
| `terminal_summary_engine` fallback branches | replace later | Many fallbacks protect missing module data and stale snapshots. | Move source hierarchy into typed data-quality dependencies before deletion. |
| `ashare_etf` legacy rebalance payload fields | keep | API code and tests explicitly support old `cash_to_invest` + `positions` payloads. | Keep until portable clients migrate to the HALO/cash-flow contract. |
| BTC derivatives archive migration | keep | `tests/test_derivatives_archive.py` verifies one-time migration from legacy cache files. | Keep until all portable caches are versioned past the migration window. |

## Refactor Hotspots

- `app/services/terminal_summary_engine.py`: large reasoning and rendering
  adapter. Do not bulk rewrite; extract only tested pure helpers.
- `app/services/monitoring_dashboard.py`: central dashboard aggregation and
  cache behavior. Any cleanup needs monitoring, strategy, and page verification.
- `app/services/indicator_monitoring.py`: source sync and persistence hub; keep
  provider contracts explicit.
- `app/services/macro_overview.py` and `app/services/macro/*`: many provider and
  fallback paths. Cleanup should preserve source-quality metadata.
- `app/static/core/knowledge.js`: catalog data plus schema factory. Always run
  `node --check` and catalog import tests after changes.
- `app/static/styles.css`: shared stylesheet hotspot. Prefer page-scoped
  selectors and avoid cosmetic cleanup without screenshots.

## Cleanup Rules

- Do not remove public URLs, schema fields, or compatibility modules without a
  failing-first test that proves the new contract.
- Generated artifacts should be ignored and removable by `scripts/clean_workspace.py`
  or a documented command.
- A deletion PR should list: reference search, affected tests, rollback path, and
  whether the item was `cleanup`, `replace later`, or `delete candidate`.
