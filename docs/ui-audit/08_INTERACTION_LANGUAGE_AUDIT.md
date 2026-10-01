# 08 — INTERACTION LANGUAGE AUDIT（交互语言审计）

- 方法: 源码核对（ui/ 组件清单）+ 运行态交互（Journey 步骤）+ 既有守卫（test_dropdown_a11y、test_no_native_select_remaining、overlayCoordinator）。

## Detail 语言（应有唯一载体 per 深度）

| 深度 | 载体 | 使用情况 | 判定 |
|---|---|---|---|
| Tooltip/短解释 | `bindTooltipEscape` + title 属性 | 信号卡判定、健康 chip、ageLabel 等 | ✅ 一致 |
| 局部展开 | `disclosure.js` | 监控宏观明细、衍生品保护规划/指标状态 | ✅ 一致 |
| 当前对象详情 | 抽屉（策略 DetailPanel）/ Inspector（analysis Workbench） | 策略页=抽屉、技术指标页=Inspector——**两种"详情"载体并存** | ⚠️ Observation: 属页面家族差异（手册 §6 布局家族），非同一任务双载体；不立 Finding |
| 完整工作流 | 页面 | gold/etf 表单流 | ✅ |
| Modal 强中断 | dialog 层（overlayCoordinator LAYER） | 确认类 | ✅ 统一 Escape/层序 |

## Select / Filter

- 全站 `mountDropdown` 统一组件;`test_no_native_select_remaining.py` 钉死原生 `<select>`;衍生品参数栏 5 个下拉、各页标的/周期切换器均走组件。✅ 无 Finding。

## Overlay 统一性

- `overlayCoordinator.js` 管理 z-layer（dock/inspector/dialog/palette）+ Escape 优先级 + focus;`inspectorResize` 持久化宽度。运行态无叠层错乱（0 pageerror/29 截图）。✅

## Loading 语言

- 骨架/shimmer 类 + warming shell（监控冷启动占位 U5 已偿）+ 策略格内「数据更新中」。两种模式并存: 结构占位（skeleton）与文本态（数据更新中）——语义不同（结构未知 vs 数据在途），判定 **一致性可接受**。不立 Finding。

## Empty 语言五分

| 类型 | 现有表达 | 判定 |
|---|---|---|
| truly empty | 宏观日历空态卡 | ✅ |
| no result | 策略 ranked「当前没有通过完整交易门禁的机会」 | ✅（与 unavailable 区分明确） |
| unavailable | 衍生品「暂无可靠数据」、ETF 待态卡 | ✅ |
| filtered empty | 知识库搜索空态 | ✅ |
| stale-only | 策略顶条「下方为上次快照，暂不作为交易信号」 | ✅ 语义明确 |

**唯一 Empty 相关 Finding 是布局而非语言**: ranked 空态 ~1100px 死白（UI3-STATE-003, P2）。

## 结论

交互语言体系是本轮审计中**最成熟的面**: 三类守卫（原生 select 禁令、下拉 a11y、overlay 分层）+ 组件统一使认知成本可控。无需新 Finding。
