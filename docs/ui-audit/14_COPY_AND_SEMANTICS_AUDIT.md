# 14 — COPY AND SEMANTICS AUDIT（文案与金融语义审计）

- 方法: 运行态截图文案 + 源码文案追踪 + P1-SEM-001 后守卫复核。核心问题:「用户是否可能把一个概念理解成另一个概念？」

## 检查矩阵

| 概念 | 现有表达 | 误读风险 | 判定 |
|---|---|---|---|
| 证据质量 | 「证据质量 N/100」+ tooltip「不代表预测胜率或盈利概率」;知识库词条同步;API `confidence_kind` | 概率化误读 | ✅ P1-SEM-001 后一致（守卫 5 项在位） |
| 方向 | 宏观语域「偏暖/偏冷」 vs 交易语域「看多/看空」分层 | 跨语域误比 | ✅ 分层清晰（06 §1）;摘要格双层语域并列 → Observation |
| stale | 「使用缓存」/「缓存 · 2 天前」/「下方为上次快照，暂不作为交易信号」/快照时间戳 | 把旧数据当实时 | ⚠️ **UI3-COPY-002（P3）**: 表达各自正确但无全站统一 TTL→措辞口径 |
| proxy | 「BTC 市场代理上下文」（后端 asset_scope 驱动;非 BTC 详情） | 当成本资产衍生品 | ✅ 契约+守卫在位（本轮运行态未触发非 BTC 详情,NOT OBSERVED） |
| **数据缺失 vs 中性结论** | 衍生品期货分支兜底:「尚未形成同向共振，方向敞口不宜上调」——在 price_oi_state 未知时同样输出;期权分支则有显式「期权方向数据不足/不能将缺失数据解释为方向平衡」 | **把"没有数据"读成"数据分析过,结论是中性"** | ❌ **UI3-STATE-001（P1）**: 同页两模块语义处理不对称（`market_state_engine.py:414-415` 无 DATA_INSUFFICIENT 守卫 vs `:437-443` 有）;截图实证: 总览结论行与其下「暂无可靠数据」框并存。监控 topbar「技术指标 0 项/宏观事件 0 项」同根因（缺失→事实化"0"）,按 §31 合并为系统 Finding |
| recommendation | 「为突破不宜追高」类行为建议 | 无数据支撑的行动建议 | 并入 UI3-STATE-001（同一兜底分支产出） |
| leverage | 现货/Nx/计划 Nx（ranked 卡） | — | ✅ 语义明确 |
| opportunity | 「仅展示已通过交易门禁的机会」「无机会」「数据更新中」三态分立 | 混淆无机会与缺数据 | ✅ 明确 |
| 技术术语 | humanizeModelVersion/PriceSource 已脱敏（U1） | 实现术语外泄 | ✅ 守卫在位 |

## False certainty / vague severity 扫查

- probability-like language: 全站已清（INV-003 守卫）。
- vague severity: chip 分级（bullish-soft 变体等）有度;未发现空泛"高风险"标签。
- terminology drift: alert-center 断链导致知识库 `page_refs` 悬空（UI3-NAV-001 一部分）。

## 结论

P1-SEM-001 后的语义地基扎实;**唯一的 P1 级语义问题就是 UI3-STATE-001**（缺失→中性结论/事实计数）,且属可局部修复的分支守卫问题,不需要架构改动。
