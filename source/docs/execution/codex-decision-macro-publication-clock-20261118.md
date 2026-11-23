# 待 Codex 裁定：宏观发布的「首次可知时刻」口径

日期：2026-11-18。提出方：ZCODE。状态：待裁定（不阻塞其他工作，E3 该项按现状如实降级）。

## 背景

TASKS E3 要求「追查 `publication_clock_unverifiable` 的真实归档/发布链，补正确时间来源，
不伪造时钟」。现状盘点（只读生产库，未修改）：

| 表 | 可用字段 | 真实非空行数 |
|---|---|---|
| `indicator_observations` | `observation_ts`（事实时刻）、`inserted_at`（本机落库） | 全表 582,734 行；macro 类别 745 行 |
| 同上 | **无** `published_at` / `available_at` / `released_at` 列 | — |
| `macro_event_calendar` | `released_at` / `available_at` / `revised_at` / `vintage` 列**存在** | **0 / 108 全部为空** |

当前 `context_adapter.publication_clock()` 只认白名单字段
（`published_at` / `available_at` / `released_at` / `release_ts` / `publication_ts`，
顶层或 `provenance.<block>` 一层）。生产库宏观观测的 `value_json` 实际键为
`{state, release_key, actual, consensus, previous, surprise, ten, two, transform, raw_value,
transform_applied, transform_source, transformed_at, url, ...}` —— **没有任何一个是白名单字段**。

因此当前所有 9 个环境核心值都判为 `publication_clock_unverifiable` → 组级 `missing` →
页面显示「—」。**这是契约严格执行的结果，不是缺陷**。ACCEPTANCE §1 要求
「必需宏观观测真实有值且单位/参考期/时间可核」，C54 又明确「未知发布时间不能用本次
抓取时间倒填」。两者组合后只剩「补充真实发布时钟」一条路，但源侧确实没有该字段。

## 可选的三个口径

### 方案 A：以 `inserted_at` 作为 `available_at` 的下界代理（保守上界）

- `available_at := inserted_at`（本机落库时刻）。
- 语义：**「我们最早可能知道这个值的时间不晚于落库时刻」**，不是源方发布时刻。
- 字段命名改为 `available_at_basis = "local_ingest_upper_bound"`，与源方声明严格区分。
- 影响：环境页可显示真实数值（DFF 3.88、VIX 19.03、HY OAS 3.4 等），同时明确标注
  「时点为本机落库时刻，非来源发布时间」。
- 风险：若源方在发布后很久才被抓到，落库时刻会**高估**新鲜度（值看起来比实际新）。
  缓解：叠加现有 `max_age_seconds`（7—60 天）判断 stale，并在 UI 显示观测事实时刻
  `observation_ts` 与落库时刻两个时间。
- 合规性：不伪造源方发布时间（C54 合规），但引入了新的时间语义，需登记定义版本。

### 方案 B：维持 `missing`，但在前台给出可执行的原因与恢复动作

- 不改数据口径，仅把当前「—」升级为：「该指标已采集到观测（事实时刻 X），但来源
  未提供发布时刻，按当前合同不参与环境判断」。
- 优点：完全合规，零口径风险。
- 缺点：用户仍看不到 3.88 / 19.03 这些**真实值**，ACCEPTANCE §1「全卡空值不合格」
  仍可能被判失败。E3 的「真实有值」条件无法满足。

### 方案 C：为宏观观测引入独立的「研究参考值」通道，与门禁通道分离

- 环境判断（影响仓位/权限）继续要求源方发布时钟；缺少即 `missing`。
- 同时提供一个标注为「参考读数（非门禁）」的区块，显示真实值 + `observation_ts` +
  `inserted_at`，明确写「不参与任何门禁判定」。
- 优点：既满足「用户看到真实值」，又不让未核验时钟进入门禁比较（C51 §5「`unverified`
  一律不得进入门禁」）。
- 缺点：新增一个 DTO 区块与 UI 分区，工作量最大；需确认是否与设计手册的「证据
  分组不超过 3 个」冲突（可作为组内折叠项，不新增一级分组）。

## ZCODE 的建议

**推荐方案 C**，理由：

1. 它同时满足两条看似冲突的约束——用户能看到真实宏观值（ACCEPTANCE §2 环境页
   「已公布观测值、单位、参考期、数据时点」），而门禁仍只用可核验时钟（C51 §5）。
2. 不引入「落库时刻冒充发布时刻」的语义漂移（方案 A 的隐患）。
3. 纯展示层扩展，不动 `publication_clock()` 白名单，不重写历史事实。

若 Codex 认为工作量应更小，**方案 B + 明确原因文案**是可接受的最小合规交付，但
E3 的「真实有值」验收项需要相应降级为「已采集但不可用于判断」。

## 需要裁定的具体问题

1. 选 A / B / C 哪一个？
2. 若选 C：「参考读数」是否允许出现在环境页同一 `<section class="mc-group">` 内，
   只加 `data-mc-gate="false"` 标记，而不新增一级分组？
3. `macro_event_calendar` 的 `released_at/available_at` 三列**恒为空**：是否应视为
   「该源不提供发布时钟」并在适配层显式登记为能力缺口（而非每次运行都判 missing）？
4. 是否允许为「FRED 系列」登记一个来源级的**已知发布滞后**（例如 FRED 日频序列
   通常在 T+1 可得）作为保守 `available_at` 推导？若要，需要来源契约文件与版本号。

在上述裁定前，E3 的该项保持现状（`missing` + 诚实原因），**不伪造时钟**。

## 补充（2026-11-19 侦察）：参考期也没有落库

ACCEPTANCE §2 要求环境页展示「已公布观测值、**单位、参考期、数据时点**」。实测：

```
indicator_observations 列：observation_id, dedupe_key, indicator_key, category,
  instrument_id, asset_code, country_code, timeframe, observation_ts,
  effective_start_ts, effective_end_ts, value_num, value_text, value_json,
  baseline_num, delta_num, zscore_num, percentile_num, signal_state, signal_score,
  source_provider, source_ref, source_granularity, is_preliminary, quality_score,
  run_id, inserted_at
```

**没有 reference_period / observation_period 列**，`value_json` 里也没有。
`MacroReading` 数据类同样没有该字段（`market_context.py:376-393`）。

因此即使发布日期时钟问题按方案 C 解决，环境页仍缺「参考期」这一验收要素。
需要裁定：

- 是否新增 `reference_period` 列（对历史行只能留空，新采集时由来源适配器写入）？
- 还是在 `value_json` 里登记（不改表结构，但检索/校验较弱）？
- FRED 日频序列的「参考期」是否就是 `observation_ts` 的日期（可推导，但需明确这是
  推导而非来源声明）？

在裁定前，环境页对参考期保持不显示，不用 `observation_ts` 冒充「参考期」。
