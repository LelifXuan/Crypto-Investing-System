# 13 — PERCEIVED PERFORMANCE AUDIT（感知性能审计）

- 证据: metrics.json 首载耗时（隔离实例、无预热、无外部网络）、冷启动截图、二次载入对比。**区分 Backend slow vs UI feels slow**: 隔离库无外部 API,以下耗时基本反映"渲染 + 本地快照读取"。

## 观察

| 场景 | 数据 | 判定 |
|---|---|---|
| 常规页首载（domcontentloaded→settle） | monitoring 4.7s / analysis 4.8s / structure 4.7s / derivatives 4.6s / gold 4.6s / events 3.1s / strategy 5.9s | 首载统一等待 ~3–6s（含脚本 settle 窗口）;监控在同一会话二次访问为 SPA 级(verify_pages 历史数据 <1000ms) |
| **衍生品页冷缓存首载** | 2560 首载 4.6s 后仍**仅 1 卡/1440px**;同会话 1920 复载 11 卡/4161px | **UI3-PERF-001（P2）**: 冷缓存下 warming shell 停留期长且无进度语言（对比监控页同条件 4.7s 已 68 卡）;用户无法区分"后台在算"与"页面坏了" |
| 策略页首载 | 5.9s（15 格全「数据更新中」+ 60s live 轮询） | 后台发布器节奏问题（backend slow）,UI 已诚实标注;不立 UI Finding |
| 知识页 DOM 重量 | 587 card-class 元素 / 400 chip 在首屏已存在（大部分隐藏） | **UI3-PERF-002（P3,Observation 级）**: 首载 3.1s 尚可,但 DOM 规模与首屏无关,词条量增长后有劣化风险 |
| skeleton→内容 CLS | 监控 700ms 截图已出壳（骨架窗口极短,精确 CLS NOT OBSERVED）;U5 占位补偿已上线 | ✅ 结构占位在位 |
| SPA 切换 | journey A 实测 ~400ms;历史门禁 <1000ms | ✅ |
| 刷新/refresh | 策略 60s live 轮询"变化才重绘"+ 切后台暂停（b2a5617） | ✅ 设计正确 |

## 结论

- 唯一 P2: **UI3-PERF-001** 衍生品冷缓存 warming 体验（无进度/阶段提示,首载与复载状态落差大）。
- 其余指标健康;外部数据源慢（真实环境）不归咎 UI,现有缓存/降级语言已覆盖。
