# 待 Codex 裁定：周线（1w）能否成为一等研究周期

日期：2026-11-18。提出方：ZCODE。状态：待裁定（阻塞 E2 的「周线产机会」与 PD1 周线独立判断）。

## 结论先行

**周线目前无法产出任何机会，且不能在允许的文件范围内修复。** 根因不在 `history_assembly`，
而在 `ResearchSeries` 契约与摆动引擎的对齐规则。E2 的 4 个传统视图里，两个周线视图
（XQQQ / XAUT）虽然能显示真实行情与图表，但 `structure_source` 恒为 `unconfirmed`，
`opportunities` 恒为 0。

## 实测基线（隔离实例 + 4.9MB 裁剪库，2026-11-18）

| 视图 | availability | structure_source | structure_reason | opportunities |
|---|---|---|---|---|
| crypto / btc-usdt-perp weekly | ready | `unconfirmed` | `series_timeframe_not_supported` | 0 |
| traditional / xaut-usdt weekly | ready | `unconfirmed` | `series_timeframe_not_supported` | 0 |
| traditional / xqqq-usdt weekly | ready | `unconfirmed` | `series_timeframe_not_supported` | 0 |

数据本身是好的：周线归档连续、相位合法、无缺口。

| 标的 | 周线根数 | 来源 | 缺口 | 相位 | 相位值 |
|---|---:|---|---:|---|---:|
| btc-usdt-perp | 366 | `gateio:futures.candlesticks` | 0 | 周一 00:00 UTC | 345,600,000 |
| xaut-usdt | 200 | `okx:history-candles` | 0 | 周日 16:00 UTC | 316,800,000 |
| xqqq-usdt | 19 | `okx:history-candles` | 0 | 周日 16:00 UTC | 316,800,000 |

`created_at >= close_time` 在 585 行中有 8 行不满足，已被现有窗口裁剪逻辑处理（不是新问题）。

## 三层阻断（按发现顺序）

### 阻断 1：`ResearchSeries.timeframe` 是 Literal，只允许 4h/1d

`app/schemas/research.py:46`：`timeframe: Literal["4h", "1d"]`。
`app/services/trading_workspace/history_assembly.py` 的 `RESEARCH_SERIES_TIMEFRAMES` 与它
**当前是同步的**（`set(...) == {'4h','1d'}`）。

仅放宽 `RESEARCH_SERIES_TIMEFRAMES` 会立刻炸：pydantic `ValidationError` 不是
`HistoryAssemblyError`，逃过两个 handler，变成 **500**。`/versions` 的
`history_capability()` 同路径崩溃。实测：

```
NON-HistoryAssemblyError LEAK -> pydantic_core._pydantic_core.ValidationError
  timeframe | Input should be '4h' or '1d'
```

同时 `ResearchSeries.duration_ms` 是 `14400 if 4h else 86400`，周线会报 86,400,000 ms。

### 阻断 2：`stamp % duration == 0` 假设 epoch 对齐，而 epoch 是周四

三处独立实现同一规则：

| 位置 | 规则 |
|---|---|
| `app/schemas/research.py:115` `ordered_unique` | `stamp % duration` |
| `app/services/research_swing.py:115-122` `append` | `ts_open % duration` → `swing_requires_contiguous_closed_utc_bars` |
| `app/services/research_swing.py` frame `clocks` | 5 处独立 `% duration` |

Unix epoch 是**周四**，所以**任何**周线都无法满足 `% 604_800_000 == 0`：
- Gate 周一 00:00 UTC → 余数 345,600,000
- OKX 周日 16:00 UTC → 余数 316,800,000

工作区里已有的未提交改动 `BAR_INTERVAL_ANCHOR_PHASES_MS` 只修了
`history_assembly.py`，**触及不到摆动引擎**。

### 阻断 3：两个来源的周线相位不同，不能共用同一个全局相位

- Gate 期货周线：周一 00:00 UTC 开盘（相位 345,600,000）
- OKX 现货周线：按东八区周一切分，即周日 16:00 UTC 开盘（相位 316,800,000）

现有引擎的 `% duration` 规则隐含「同一 timeframe 只有一个全局相位」。要让 BTC（Gate）
与 XAUT/XQQQ（OKX）同时成立，**相位必须按 series 声明，而不是按 timeframe**。

另外 `series_publication.aggregate_weekly` 硬编码周一 00:00 为周起点
（`week_start_ms(316_800_000)` 返回 `-259_200_000`），**无法表示 OKX 周线**。
因此「用日线聚合出周线」这条路径（方案 P2）对 E2 恰好需要的两个传统标的是结构性错误的。

## 可选的三个方案

### 方案 A：相位感知的一等周线（推荐）

改动 `app/schemas/research.py`：`timeframe` Literal 加 `"1w"`；`duration_ms` 支持 604,800,000；
新增按 series 声明的 `bar_phase_ms`（或等价的 anchor 字段），并把 `ordered_unique` 的
`% duration` 换成「落在已声明相位上」。
改动 `app/services/research_swing.py` 的 6 处 `% duration` 检查，改为同一相位谓词。
`history_assembly.RESEARCH_SERIES_TIMEFRAMES` 加 `"1w"`，`HISTORY_ASSEMBLY_VERSION` 升版。

- 优点：周线成为真正的独立周期，满足 PD1「周线独立判断」与 E2 的 4 视图要求。
- 代价：触及 3 个模块（含摆动引擎），需要 schema 版本升级与冻结回放兼容处理。
- 风险：摆动引擎是全站共享（研究页/结构/告警都消费），改动必须保证 4h/1d 行为逐字节不变。

### 方案 B：周线由日线聚合，但按 series 相位定义周起点（修正版 P2）

在不改 `ResearchSeries.timeframe` 的前提下，为周线建立独立的研究输入：把
`series_publication.aggregate_weekly` 改为接受 series 声明的周起始相位
（Gate=周一 00:00 UTC，OKX=周日 16:00 UTC），聚合出周 K 后仍以 `"1d"` 身份交给引擎
是不可行的——引擎会因步长不符拒绝（实测 `swing_requires_contiguous_closed_utc_bars`）。
因此方案 B 只有在方案 A 的相位感知改造完成后才有意义，**不能单独成立**。

### 方案 C：周线仅作背景，不产机会（现状 + 明确表达）

保持周线 `unconfirmed`，但把它从「缺陷」重新定义为「产品口径」：周线视图显示真实
周 K 与结构证据，明确标注「周线仅提供背景，机会在日线/4h 生成」。

- 优点：零契约风险，立刻可交付。
- 缺点：**与 TASKS E2 的验收条件冲突**——E2 要求「4 个真实产品/周期视图都可选择、有行情」，
  若周线不产机会，需确认 E2 是否接受「周线只作背景」。
  也与 PD1「BTC 周/日/4h 独立条件」冲突（ROADMAP 明确要求周线独立形成机会）。

## ZCODE 的建议

**推荐方案 A**，但需要确认两件事再动手：

1. **摆动引擎的改动范围**：`research_swing.py` 是共享模块，它的 `% duration` 规则是否
   被其他消费者（结构页、告警、研究页回放）依赖？若改动会影响已冻结的历史发布，
   需要先确认「旧冻结结果按原版本回放」的兼容策略。
2. **相位声明的落点**：放在 `ResearchSeries`（schema 层，影响所有消费者）还是只在
   `history_assembly` 的 `HistorySeriesIdentity`（工作区局部）？后者风险小但会在
   `research_swing` 处再次撞墙——因为引擎从 `ResearchSeries` 读时长。

若 Codex 认为方案 A 的本轮成本过高，**方案 C + 明确口径**是可交付的退路，但需要
Codex 明确改写 E2 与 PD1 中关于「周线独立机会」的验收条件，否则 ZCODE 无法自行宣称
该项完成。

## 在这份裁定前 ZCODE 的处理

- **不做**任何跨模块的 `timeframe` 放宽（会造成 500）。
- 周线视图保持**真实行情 + `structure_source=unconfirmed` + `structure_reason` 透出**，
  前端已能显示具体原因（本轮 E2 已补 `gaps`/`structure_reason`/`freshness` 渲染）。
- E2 的日线两视图（XQQQ / XAUT）**已真实产出机会**，不受本裁定阻塞。
