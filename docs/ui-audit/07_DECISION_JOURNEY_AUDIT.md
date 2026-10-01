# 07 — DECISION JOURNEY AUDIT（决策路径审计）

- 方法: Journey A/B 以 Playwright 真实走查（journey/*.png + journeys 指标）；Journey C 以监控/策略截图与文案比对。隔离库限制: 策略页无合格格 → Journey B 的"查看执行价位"段 **NOT OBSERVED**（如实标注）。

## Journey A: 发现异常 → Monitoring → Strategy → Detail → Evidence → Risk → 返回

| 步骤 | 结果 | 评估 |
|---|---|---|
| A1 Monitoring 载入 | URL/标题正确,68 卡渲染 | ✅ |
| A2 点侧栏「AI 策略」 | SPA 切换 ~400ms,标题更新,无整页刷新 | ✅ context/selection retained |
| A3 打开 Detail（抽屉） | **NOT OBSERVED**（隔离库 15 格均未晋级,无可点格） | ⏳ |
| A4 Evidence/Risk | **NOT OBSERVED**（同上） | ⏳ |
| A5 返回 Monitoring | 侧栏入口存在,SPA 返回正常（结构验证） | ✅ |

**发现**: A2→A3 之间存在**引导缺口而非断链**——监控全局摘要写"等待后台更新后给出全局方向",但用户在监控页无从得知"策略页 15 格现在什么状态/还要等多久"（UI3-JOUR-001, P3）。无 dead end、无强制回溯。

## Journey B: 发现 Opportunity → Direction → Entry/Stop/Target → Evidence Quality → 决定

| 步骤 | 结果 | 评估 |
|---|---|---|
| B1 矩阵识别机会格 | **populated 态 NOT OBSERVED**（隔离库全格「数据更新中」） | ⏳ |
| B2 点格开抽屉 | 脚注承诺「无机会」格可点开判定依据;数据更新中格无入口（结构验证） | ⚠️ Observation |
| B3 抽屉内四要素（入场/止损/目标/杠杆） | **NOT OBSERVED** | ⏳ |
| B4 证据质量 N/100 | 静态代码确认 ranked 卡/抽屉/时间聚焦三处均为「证据质量 N/100」+ 非概率 tooltip（P1-SEM-001 守卫通过） | ✅(代码级) |
| B5 Escape 关闭 | Escape 路径存在（overlayCoordinator 统一）;本轮无抽屉可开,运行态验证缺 | ⏳ |

**注**: Journey B 的核心链路（矩阵→抽屉→四要素→证据）是本产品最高价值路径，**本轮运行态证据不足**，列入「CODEX HANDOFF 前需补验」清单——不给臆断 Finding。

## Journey C: 两页方向不同 → 找差异解释 → 确认 timeframe/scope

| 步骤 | 结果 | 评估 |
|---|---|---|
| C1 监控全局方向 vs 策略周期方向 | 监控=「中性偏暖/温和偏多」宏观语域;策略格=交易语域看多/看空 | ✅ 语域分层清晰（06 §1） |
| C2 差异解释 | 抽屉有"与 4H 决策不一致时悬停说明"（代码确认）;监控端无对应说明 | ⚠️ 单侧解释 |
| C3 timeframe/scope 确认 | 策略页脚注明示周线/日线/4H 执行链;监控摘要格无周期标注（该格来源为同周期已发布投影,周期信息在 hover/文档层面） | ⚠️ UI3-JOUR-001 一部分 |

**发现**: 差异解释能力目前集中在策略抽屉单侧；监控全局摘要格不标注"这是哪个周期的投影"，用户在 Journey C 第一步就可能把宏观语域结论与交易方向比较（Apples-to-oranges 风险）。并入 UI3-JOUR-001（P3）。

## 汇总

- 无 dead end、无强制回退、SPA 上下文保持良好。
- 两个 P3: UI3-JOUR-001（监控→策略引导缺口 + 摘要格周期标注缺失）。
- 一个关键待验区: populated 矩阵→抽屉全链路（建议 Codex 实施前在有真实数据的实例上先走一遍 Journey B 并截图基线）。
