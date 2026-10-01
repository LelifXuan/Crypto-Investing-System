# 00 — AUDIT BASELINE（审查基线）

- 日期: 2026-10-02 ｜ 模式: AUDIT ONLY ｜ 基线 commit: `3e00e2b`（V2.3 + 完整性整改后）
- 本文档记录"已有什么"，后续审计不得重复建设、不得违背已定原则。

## 1. 已有设计原则（docs/design-guidelines.md）

- 定位: **Editorial Research Terminal**——冷白半透明表面 + 青绿强调的研究终端语言；信息密度优先于装饰。
- 核心原则（手册 §1.2）: 状态真实性（冷缓存不是市场结论）、高密度可扫视、来源可追溯、证据与结论分离。
- 明确不做（§1.3）: 玻璃拟态滥用、装饰性动效、emoji/文本箭头、向用户暴露实现术语。
- 三层令牌模型（§2.2）: primitive → semantic → component；样式级联 = `styles.css`（旧基线层）+ `editorial.css`（Editorial 层，后加载）。
- 页面布局家族（§6）与共享组件规范（§7）: 标准卡、按钮、Chip/Badge、下拉、页面指南/紧凑概览均有明文规范。

## 2. 已有共享组件（app/static/ui/，必须复用）

| 组件 | 职责 |
|---|---|
| `dropdown.js` | 全站统一下拉（原生 `<select>` 已被静态守卫禁止） |
| `charts.js` | Chart.js 注册中心：烛轴、自适应轴、参考线、expiryAnchors 插件 |
| `overlayCoordinator.js` | z-layer 优先级（dock/inspector/dialog/palette）+ Escape 统一 |
| `inspector.js` + `inspectorResize.js` | Workbench 检查器（宽度持久化） |
| `disclosure.js` | 折叠区块 |
| `governanceLedger.js` | 数据治理底栏（已合并 5 处旧拷贝） |
| `commandPalette.js` + `commandRegistry.js` | 命令面板（每页 scope） |
| `semanticMotion.js` | 语义动效 token（数值/状态变化反馈） |
| `pageGuideFab.js` | 页面使用指南 FAB（截图前必须展开） |
| `core/api.js` | TTL 缓存 + 去重 + 超时 + dataQualityTracker（Shell 数据 chip 数据源） |
| `core/shellHealth.js` | 服务/数据双健康 chip（可观测状态投影，初始未知） |

## 3. 已偿 UI 技术债（防止重复报告）

- U1 实现术语脱敏（humanizeModelVersion/PriceSource）；U2 黄金成交量浮点尾数；U3 监控宏观分组紧凑化；U4 触屏 44×44 命中区；U5 监控冷启动骨架补占位（CLS）。
- T1 ruff 清零；T3 子进程 UTF-8；墙位 cell 视觉权重分层（`.is-effective/.is-insufficient`）；通道多边形左缘、摆动骨架末端、结构图延伸等图表正确性问题已修并有守卫。
- P1-SEM-001: 证据质量语义（`证据质量 N/100` + `confidence_kind` 字段）——UI 不得再呈现"置信度 %"。
- P1-STATE-001: Shell 双健康 chip（服务/数据分源，初始未知）。
- P0-QNT-001: 非 BTC 详情的 BTC 衍生品必须呈现为「BTC 市场代理上下文」（后端 asset_scope 驱动）。

## 4. 未偿技术债（审计重点输入）

- **U6**: 事件信息流、BTC 衍生品页真实满载态未审计（本轮重点）。
- **U7**: 三级文字/背景对比度矩阵未逐个测（tertiary 主 token 4.85:1 已达标）。
- P2-001 `fresh_until` 语义、P2-003 URL 上下文持久化不全（DEFERRED，不作为本轮 Finding 依据，可作 Observation）。
- 优化清单（桌面版 2026-09-30）15 项中的矩阵扫视、抽屉排布、中间断点等——本轮以证据确认或推翻。

## 5. 已有守卫与测试资产

- 实例检查: `verify_pages.py`（11 路由冷启动 + SPA 切换 + 错误收集 + 截图）。
- 压力: `stress_test.py`（策略/形态/技术指标）。工具: `a11y_scan.py`、`a11y_visual_diff.py`、`css_audit.py`（+baseline）、`perf_gate.py`、`responsive_check.py`、`motion_verify.py`、`audit_page_content.py`、`audit_mojibake.py`。
- 静态守卫 ~164 个文件: 设计手册审计、间距系统、token 视觉回归、下拉 a11y、语义动效契约、响应式断点合并、emoji/箭头禁令、乱码审计等。

## 6. 不应重复建设的能力（过度设计过滤依据）

新前端框架 / 全局状态库 / 全站 CSS 重写 / 新设计系统 / 统一页面组件仓库 / 概率校准模型 / 新观察平台——均已有本地等价物或有明确"不做"决议（手册 §1.3、整改指令 §2/§9）。

## 7. 本轮审计环境

- 隔离实例: `:8003`，精简验证库（11 instruments、169 published snapshots）、`WORKER_PROFILE=none`、无预热。
- 含义: 策略/监控有真实已发布快照；事件流/衍生品/宏观的**真实满载态**可能数据不足 → 按指令 §7/§13 如实标注 `NOT OBSERVED` / `WAITING_FOR_REAL_FULL_STATE`，不伪造。
- 视口: 2560×1440（标准）+ 1920×1080、1440×900（补充）。
