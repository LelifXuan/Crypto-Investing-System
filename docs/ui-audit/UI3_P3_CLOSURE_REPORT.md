# UI3 P3 Finding 收口报告（UI3-COPY-002 / UI3-JOUR-001 / UI3-DEN-002）

- 日期: 2026-10-02 ｜ 范围: `CIS_UI3_REMEDIATION_REPORT.md` §6 挂起的 3 项 P3 Finding
  + 随行的知识库「告警中心」4 处散文指称
- 基线: commit `3a63fe6`（interaction 审查之后）；证据: `audit-artifacts/p3-fixes/`
- 本报告只关闭上述 3 项；「NEEDS RUNTIME VERIFICATION」与 DEFERRED 项状态不变（见 §5）

---

## 1. Summary

| Finding | 处置 | 结论 |
|---|---|---|
| UI3-COPY-002 新鲜度口径统一 | TTL→措辞映射入手册 §7.12 + `core/freshness.js` 唯一 helper，6 个页面面收敛 | ✅ 关闭 |
| UI3-JOUR-001 监控→策略引导缺口 | 摘要卡周期徽标 + 等待态「查看策略页扫描状态」SPA 链接（结构化字段下发） | ✅ 关闭 |
| UI3-DEN-002 快照点图占位 | ≤3 点降格紧凑指标表，>3 点自动升格回时序图 | ✅ 关闭 |
| 知识库「告警中心」散文指称（4 处） | 改写为「AI 策略页」现行指称 | ✅ 关闭 |

## 2. UI3-COPY-002 — 新鲜度措辞唯一口径

- **Root Cause**: 「数据旧」这一事实由各页自造措辞（「使用缓存」/「缓存 · 2 天前」/「下方为上次快照…」/
  快照 ISO 时间戳），无 TTL→措辞映射，用户要学四套语言。
- **方案**: `app/static/core/freshness.js` 作为唯一来源，TTL→措辞映射表（fresh/cached/expired/error/missing
  五档）写入手册 `docs/design-guidelines.md` §7.12；措辞只跟档位走，TTL 阈值由数据源契约决定，
  超 24h 一律进 expired 档。
- **Changed Files**:
  - 新增 `source/app/static/core/freshness.js`（`freshnessLabel` / `formatAge` / `freshnessState` /
    `snapshotFreshnessDetail` / `FRESHNESS_STATUS_TEXT`）
  - `core/dom.js` `dataFreshnessHint` 走 helper；
  - `pages/monitoring.js` 数据源卡缓存档 → `FRESHNESS_STATUS_TEXT.cached`（「缓存数据」）；
  - `pages/strategy/index.js` 顶条 stale 通知 → 「旧快照」术语（helper 注入）；
  - `pages/btc_derivatives.js` / `gold_v5.js` / `ashare_etf.js` 治理栏「快照时间」detail →
    `snapshotFreshnessDetail`（时间戳留 value，新旧程度统一口径）；ashare 报价卡「缓存行情」→「缓存数据」、
    相对时间统一 `formatAge`；
  - `pages/structure.js` 缓存兜底句术语对齐。
- **Regression Guard**: `tests/test_ui3_p3_findings_fixes.py` 4 项（helper 口径、手册映射表、
  六面接线、**全 static JS 旧措辞零回潮**——「使用缓存/上次快照/缓存行情/当前研究快照/告警中心」
  除 freshness.js 自身对照注释外禁止出现）。
- **Evidence**: `audit-artifacts/p3-fixes/ai-strategy.png`（「下方为旧快照，暂不作为交易信号。」）
  + 实机取证 `evidence_report.json`。

## 3. UI3-JOUR-001 — 监控摘要周期徽标 + 等待态引导

- **Root Cause**: 摘要结论不标注「来自哪个周期投影」（周期信息只在 hover/文档层）；「等待后台更新后
  给出全局方向」是死胡同文案，无到策略页的引导。
- **方案**: 后端 `apply_check_to_monitoring_summary` 结构化下发 `canonical_timeframe(_label)` 与
  `pending_strategy`（pending/aligned 两分支同口径，旧 LKG 快照缺字段时前端回退识别 regime/headline）；
  前端摘要卡渲染「日线投影」周期徽标 + 等待态行「下一步：查看策略页扫描状态」（`data-page-link="ai-strategy"`
  SPA 内跳）。
- **Changed Files**: `source/app/services/cross_page_consistency.py`；`pages/monitoring.js`；
  `styles.css`（`.terminal-summary-timeframe` / `.terminal-summary-guidance`）。
- **Regression Guard**: 静态 2 项 + 单测 `test_apply_check_publishes_timeframe_fields_in_both_branches`
  （pending→「日线」+ `pending_strategy=True`；aligned→「4H」且无 pending 标记）。
- **Evidence**: 实机双向取证 `evidence_report*.json`：真实数据下徽标「日线投影」渲染；
  响应改写强制 pending 态后引导链接出现且**点击确实 SPA 跳转到策略页**（`monitoring-pending-guidance.png`）。

## 4. UI3-DEN-002 — 快照点图降格/升格

- **Root Cause**: 期权情绪/保护成本为单快照 2–3 个数据点，却按 ~400px 时序图渲染（大图小信息）。
- **方案**: `chartCard` 在风险视图点数 ≤3（`RISK_SNAPSHOT_POINT_LIMIT`）时改渲紧凑指标表
  （labels × datasets 同源数据，行内保留 workbench 检查入口），并注明「积累历史后自动升格为时序图」；
  点数 >3 时同一张卡自动回到画布，无需前端再改。
- **Changed Files**: `pages/btc_derivatives.js`（`renderRiskSnapshotStrip` + 降格分支）；`styles.css`
  （`.btc-risk-snapshot*`，不再占固定图高）。
- **Regression Guard**: 静态 5 项（阈值常量、降格分支条件、升格说明、CSS、检查入口保留）。
- **Evidence**: 响应改写裁到 2 点后实机取证（`btc-risk-snapshot-strip.png`）：2 张指标表 / 6 行 /
  0 canvas / 页高 4574px（对照满载图表态 4918px）；真实数据点数 >3 时实机为 2 canvas（升格路径
  同时得到验证）。

## 5. 不在本轮范围（如实保留）

- 「NEEDS RUNTIME VERIFICATION」4 项（populated 抽屉全链路、U7 对比度矩阵、键盘走查、图表 aria-label）
  与 `alerts.js` 清理流程项——状态不变，仍待真实数据实例/批量工具。
- UI3-OBS-001~004 Observation 不动代码。

## 6. 验证门禁

| 门禁 | 结果 |
|---|---|
| node --check（8 个改动 JS） | **全部通过** |
| py_compile（cross_page_consistency.py） | **通过** |
| ruff check app/ tests/ scripts/（全量=改动范围） | **All checks passed** |
| 定向 pytest（52 项：新守卫 + cross_page + 监控源卡 + 衍生品静态/配对） | **52 passed** |
| 全量 pytest（同版代码，两次全量） | **2301 passed / 4 skipped**（含新增 8 项守卫）；两次全量均只有同一组 3 个浏览器 flaky 见下 |
| verify_pages 全量 | **11/11 冷启动 + 10/10 SPA，0 pageerror，0 慢切** |
| stress_test（ai-strategy + monitoring-overview + btc-derivatives） | **PASS**（首跑 SPA-exit 3024ms 边界值，复跑 3/3 稳定 133–329ms） |
| 实机取证（真实态 + 强制分支） | **0 pageerror**，4 张截图 + 2 份 JSON 入库 |

**flaky 说明（不隐瞒）**: 两次全量套件中 `test_degraded_payload_shows_yellow_banner_not_red`、
`test_guide_fab_content_preference_focus_and_unmount`（两次分别为不同参数变体）、
`test_market_events_feed_uses_full_width_and_uniform_hover` 偶发超时/过渡采样失败。已做甄别：
三者隔离复跑均通过；`test_degraded_payload...` 在 stash 回基线后 3 跑 1 失（相同超时签名），证明为
**既有浏览器时序 flaky，非本轮回归**；hover 色断言失败形态为 transition 中途采样（rgba 插值中间值，
两次失败的中间值不同）；本轮 diff 未触碰 market-events 与 guide-fab 相关代码。

## 7. 已知风险与下一步建议

1. **旧 LKG 快照缺新字段**: `canonical_timeframe_label` / `pending_strategy` 为增量字段，历史快照
   没有——前端已回退识别，但周期徽标在旧快照上不显示，属预期降级；待快照重发布后自然补齐。
2. **降格阈值 3 是产品约定**（`RISK_SNAPSHOT_POINT_LIMIT`）：若后端把横截面扩展到 4+ 点，
   卡片会以时序图呈现同一横截面；届时可在 layout 元数据显式声明 `view: snapshot` 而非靠点数推断。
3. **flaky 浏览器测试**建议单独立项：统一 hover 断言的 transition 等待（`wait_for_function` 到稳态色），
   与详情面板打开的等待条件（避免固定 20s 采样窗口）。
