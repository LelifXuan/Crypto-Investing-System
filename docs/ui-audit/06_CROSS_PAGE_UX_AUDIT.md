# 06 — CROSS-PAGE UX AUDIT（跨页体验审计）

- 证据: journeys（metrics.json）、同会话截图（journey/*.png）、各页 chip 分布（metrics chipTones）、源码映射（renderDecisionAudit/adapter/monitoring）。

## 1. 方向语言一致性

| 页面 | 表达 | 语域 |
|---|---|---|
| monitoring 宏观环境 | 59 温和偏暖 / 中性偏暖 / 温和偏多 chip | 宏观语气（偏暖/偏冷） |
| monitoring 全局摘要 | 中性偏暖 + 温和偏多 / 数据不足 + 待确认 / 中性 | 混合（宏观语气 + 交易语气） |
| ai-strategy | 看多/做多、看空/做空、等待确认 | 交易语气 |
| market-analysis 信号卡 | 看多/偏多/偏空/中性（判定短语） | 交易语气 |
| alerts(策略) chip | chip-bullish/chip-bearish（metrics: monitoring 56 chips 中 18 bull/10 bear/25 neutral） | 交易语气 |

**判定**: 宏观语域（偏暖）与交易语域（看多）分层清晰，属 **Healthy 分层而非冲突**——不立 Finding。唯一模糊点: 监控全局摘要格里「中性偏暖 + 温和偏多」并列（宏观语气结论 + 交易语气 chip 同格），首次阅读需理解双层语域；属 Observation。

## 2. Risk/Severity 与新鲜度语言

- risk chip 分层（neutral/bullish/bearish/soft 变体）在监控与策略分布一致（metrics chipTones 结构相同）。
- **新鲜度语言不一致（UI3-COPY-002, P3）**: "使用缓存"（监控数据源卡琥珀点）/ "缓存 · 2 天前"（报价卡）/ "下方为上次快照，暂不作为交易信号"（策略顶条）/ 快照 ISO 时间戳（衍生品底栏）——四种表达无统一 TTL→措辞映射。属跨页一致性问题，非单页 bug。

## 3. Strategy ↔ Monitoring 关系

- 监控全局摘要明示「关键周期的策略判断尚未齐备，等待后台更新后给出全局方向」——诚实声明了与策略页的依赖关系 ✅。
- **缺口（UI3-JOUR-001, P3）**: 该文案是死胡同——没有指向策略页的链接或"15 格当前状态"摘要；用户想知道"等多久/现在到哪步"必须自己想到去策略页。Journey A 取证: 监控 → 点 AI 策略后标题正确切换、无状态丢失（A2_selection_kept="AI 策略"）。
- 不一致解释: 抽屉标题报本格周期方向 + 与 4H 不一致时悬停说明（已上线,本轮 populated 态 NOT OBSERVED,留待复核）。

## 4. 资产/周期上下文跨页保持

- SPA 切换保留选择: monitoring→strategy 标的默认延续（结构上每页独立默认 BTC;URL 持久化为 P2-003 DEFERRED,本轮不升格）。
- timeframe 上下文: 各页独立周期选择器，无跨页误带（结构验证）。

## 5. 页面间信息深度合理性

- 见 05 归属矩阵: Reference 页均为摘要级，无越权深展示。
- alert-center 断链是唯一归属事故（UI3-NAV-001）。

## 结论

跨页体系在 P0-QNT-001/P1-SEM-001 整改后处于健康状态；剩余为新鲜度语言统一（P3）与监控→策略的引导缺口（P3）。
