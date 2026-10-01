# 10 — SEMANTIC MOTION AUDIT（语义动效审计）

- 方法: `motion_verify.py` 语义 + `test_semantic_motion_contract.py` 守卫 + 运行态观察（29 截图会话中的状态转换）。
- 原则: 动效只从语义审;「动画少」不立 Finding。

## 观察

| 语义场景 | 现状 | 判定 |
|---|---|---|
| state change（数据更新） | `semanticMotion.js` 提供 value/state 变化 class;ranked 卡 60s live 刷新"变化才重绘"（b2a5617） | ✅ 有语义反馈通道 |
| selection（矩阵格/标的切换） | 选中态底色/边框即时切换,无冗余动画 | ✅ 适度 |
| drawer 开合 | 抽屉滑入 + 遮罩（本轮未运行态触发,结构确认） | ⚠️ 运行态 NOT OBSERVED |
| loading → ready | skeleton/shimmer → 内容替换 | ✅ |
| risk escalation | chip 色变（bullish/bearish/soft 分级）无闪烁动画 | ✅ 不靠动效传达风险,正确 |
| stale → fresh | 卡片级更新+时间戳刷新,无全局闪动 | ✅ |

## 结论

**无正式 Finding。** 动效量少但语义清楚，未发现阻碍理解、过多、不一致或缺反馈的情况。`motion_verify.py` 与语义动效契约守卫持续生效。按 §20 纪律,不为"可以更炫"创建问题。
