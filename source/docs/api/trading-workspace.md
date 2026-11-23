# 交易工作区 API（P05.2；C71 发布读模型）

2026-11-19 环境页的现期展示同时消费既有 `/monitoring/macro-overview` 和
`/marketevents?limit=12&translate=true`（后者返回 `{items: [...]}`），上下文排期仍取
本文件的 `/context?include_full_timeline=true`。现期值、所属日期及媒体报道只作描述性
展示，不反向注入严格回放 `environment`，不放宽发布时钟核验，也不生成方向或许可。
现有 overview 的 `refresh_task_key` 用于跟踪既有 macro 预计算；完成后 bypass 浏览器
缓存重读，失败保留旧内容，离页中止请求和 timer。本轮不新增REST端点或DTO字段。

基础路径：`/api/v1/trading-workspace`。OpenAPI 自动文档：`/openapi.json`、`/docs`、`/redoc`。
三个端点均无 `response_model`——机会/环境返回的是**已发布快照体**（动态投影），
用 `summary/description/responses` 描述契约，字段口径见下。

## GET /opportunities

读取某视图的机会列表（与详情同一 `snapshot_id`）。

Query：`market`（crypto/traditional，默认 crypto）、`horizon`（weekly/daily/h4，
traditional 仅 weekly/daily）、`instrument_id`（默认 btc-usdt-perp）、
`limit`（20–1200，默认 240）。

行为（C71 发布读模型）：

1. `view_key = {instrument_id}|{horizon}|{profile_id}` 查已发布头，命中直接返回发布体
   + `market/horizon/instrument_id/served_from/published_at/snapshot_id`。
2. 冷缺失（或发布损坏）建去重刷新任务，后台装配 + 发布，返回任务回执：
   `availability=refreshing` + `job_id/job_status/job_phase/job_progress/dedupe_key/view_key`，
   `opportunities=[]`、`snapshot_id=null`。前端按回执轮询（AGENTS §九.2），
   GET 内不做同步装配/计算/写库。
3. 装配业务拒绝（缺身份/不可核验 `received_at`/混源/无行情）透出稳定 reason code，
   不冒充内部错误。

错误：400 horizon 非法；409 `instrument_identity_incomplete` /
`traditional_instrument_not_onboarded` / `traditional_calendar_not_integrated`。

## GET /versions

口径版本 + 能力清单。前端先探测能力再请求机会视图，避免用 409 探测污染 console。

返回：`service/setups/features/projection/history_assembly` 版本 +
`capabilities.crypto.{weekly,daily,h4,structure_source,bar_interval_duration_ms}` +
`capabilities.traditional.{weekly,daily}`（首批仅 XQQQ-USDT/XAUT-USDT 为 true，
其余带 `reason`）。

## GET /context

工作区环境上下文：三组环境摘要（每组 ≤3 核心值）+ 相关工作区事件（≤3 条）。

Query：`market/horizon/instrument_id` 同上；`as_of`（ISO8601 带时区，省略用请求墙钟）；
`include_full_timeline`、`include_folded_values`。

诚实性合同：发布时钟不可核验不标 ready（`missing_reason=publication_clock_unverifiable`）；
`as_of` 之后可知的一律排除；按 instrument 过滤；无数据 `availability=missing`。

错误：400 `as_of` 非法；409 同 opportunities 的身份/接入门禁。

## 传统首批（C71）

仅 XQQQ-USDT/XAUT-USDT（OKX 现货代币，7x24 可交易，不依赖 NYSE 日历），
只有周/日两视图（无 4h）。非白名单传统标的 409
`traditional_instrument_not_onboarded`；其他传统市场（交易所日历未接入）409
`traditional_calendar_not_integrated`。前端传统视图能力未就绪时渲染缺口，
禁止回退 fixture 示例（C71）。

## GET /opportunities/refresh/{job_id}

公开任务查询（R2）：读 `tw_refresh_job`，不读内存服务。前端按回执 job_id 轮询；
success 后重读 opportunities（bypass 缓存核新 snapshot）；failed 读 error_code/error，
不覆盖 LKG。404 未知 job。

## GET /opportunities/{opportunity_id}/judgments

J1 演变查询（C67 零手填复盘）。**只读**：不建表、不写游标、不追加事实。

### 留存（发布时自动，无需用户动作）

发布成功时在**同一个写事务**里把每条机会压成一条 `tw_judgment`：

| 列 | 内容 |
|---|---|
| `trigger_json` / `invalidation_json` | 入场区、追价上限、目标、保护止损（Decimal 字符串） |
| `targets_json` | 目标序列（由近到远）；`[]` = 冻结时确知无目标 |
| `expires_at` / `expiry_bars` / `expiry_rule` | 到期：显式时刻，或该级别 `observe_bars` 根 K 线 + 参数版本 |
| `rules_version` / `timeline_version` / `projection_version` | 规则/生命周期/投影口径版本 |
| `cost_assumptions_json` | 费用/滑点假设；缺规则时 `complete=false` + `blocked_reasons` |
| `data_freshness_json` | `as_of` / 可用性 / 结构来源 / 缺口 / `unknown_reasons` |
| `supporting_json` / `opposing_json` | 条件满足与不满足的逐条证据；`path_uncertain` |
| `sizing_json` | 数量/杠杆/风险预算；缺参数时 `complete=false` + 原因 |
| `prior_judgment_id` / `revision_kind` / `content_sha256` | 修订链 + 内容摘要 |

`revision_kind`：`initial`（首版）/ `substantive`（条件真变了）/ `republished`
（条件未变、只是新快照）。**历史行永不改写**；未知字段保持 `NULL`（升级前的
老行）或显式 `unknown_reasons`，不补 0、不猜价位。缺数量/费用**不阻塞**留存与
追踪，但也**不输出任何金额 PnL**。

同一 `(snapshot_id, opportunity_id)` 只有一条（`UNIQUE` + `INSERT OR IGNORE`），
重复轮询/重复发布不双记。

### 响应

- `judgments`：按 `published_at` 倒序的留存行（冻结字段原样读回）
- `chain`：修订链视图（`version` / `revision_kind` / `prior_judgment_id`）
- `tracked`：后台 worker 已落库的结果事实（**权威**）
  - `tracking`：每条判断的游标/阶段/终态（`status=terminal` 表示已出结论）
  - `events`：`kind` ∈ `triggered` / `expired_no_trigger` / `invalidated` /
    `target_hit` / `stop_hit` / `path_ambiguous` / `observation_exhausted`，
    附 `bar_open_at`～`bar_close_at`、该根 high/low/close、`price_source`
  - `availability`：读失败时 `unavailable` + `error`（**不冒充"没有事实"**）
  - `backlog.unchecked_judgments`：尚未到终态的判断数
- `evolution`：基于当前已闭合 K 线的**只读重算**（与 worker 共用同一纯函数，
  结论不会互相矛盾），带 `derived_only=true`
- `schema_upgrade_pending`：旧库尚未升级到 J1 列集合（缺失字段按 unknown 看）

Query：`instrument_id`（必填）、`horizon`、`limit`。
404 `judgment_not_found`：无该机会的留存（含表不存在）。

### 后台追踪（`trading_judgment_tracker` worker）

页面关闭也继续推进：每轮读 `market_candles` 里**已闭合**的所属级别 K 线，逐根
回放并追加 `tw_judgment_event` 事实。幂等是数据库级的：`UNIQUE (judgment_id,
bar_open_ms)`，同一判断同一根 K 线最多一条事实。重启后 `recover_interrupted`
把遗留 `running` 退回可重做状态（重做幂等），`ensure_tracking_rows` 给升级前
留存的判断补游标行。

**歧义口径（禁止挑有利路径）**：一根 K 线的 high/low 同时跨过止损与目标 ⇒
记 `path_ambiguous` 并附该根区间，**绝不**记 `target_hit`（也不为了"保守"记
`stop_hit`）；消歧需要更低周期数据，本版没有。

追踪词表与口径版本：`JUDGMENT_TRACKING_VERSION = "tw-judgment-tracking-v1"`。
结构锚点：`JUDGMENT_SCHEMA_VERSION = "tw-judgment-v1"`（`tw_judgment` 纯增量
加列 + 新增 `tw_judgment_event` / `tw_judgment_tracking` 两表）。

## GET /plans

列出某作用域内的研究计划摘要（U2 发现端点）。**只读**：不保存、不预留/释放、
不建表、不加列、不写任何行——DDL 与推进状态是保存/预留/释放路径的职责。

Query：`instrument_id`（**必填**）、`horizon`（**必填**）、`opportunity_id`（可选，
等值过滤）、`status`（可选，`draft`\|`reserved`\|`released`）、`market`（可选，
`crypto`\|`traditional`；省略则不按市场过滤）、`limit`（1–100，默认 20）。

响应：

```json
{
  "plans": [
    {
      "plan_id": "twplan_0123456789abcdef",
      "opportunity_id": "opp-1",
      "snapshot_id": "snap-1",
      "instrument_id": "btc-usdt-perp",
      "market": "crypto",
      "horizon": "daily",
      "direction": "long",
      "amount": "1000",
      "geometry_frozen": true,
      "status": "draft",
      "budget_version": "trading-workspace-budget-v1",
      "created_at": "2026-11-17T09:12:31.482113+00:00",
      "updated_at": "2026-11-17T09:12:31.482113+00:00",
      "research_only": true,
      "execution_authority": "none"
    }
  ],
  "total": 1,
  "scope": {
    "instrument_id": "btc-usdt-perp",
    "horizon": "daily",
    "market": null,
    "opportunity_id": null,
    "status": null,
    "limit": 20
  }
}
```

- `plans`：摘要对象。字段全部来自单条 `GET /plans/{id}` 的同一投影
  （`plan_row_to_dict`），同名字段**逐字段同值**（金额仍是精确十进制字符串）——
  没有新增字段。只省略了 `targets` / `costs` / `entry_zone_*` / `protective_stop` /
  `episode_id` / `payload_sha256` / `expected_budget_version` / `idempotency_key`
  这些大字段；要看完整冻结条件请按 `plan_id` 取单条。
- `geometry_frozen`：升级前保存的老行（无几何列）为 `false`——这行计划**不能**
  当作完整条件复核，但仍是真实存在的计划，必须列出。
- `total`：**作用域内匹配总数**，不受 `limit` 截断。`total > plans.length`
  表示还有更早的计划未返回。
- `scope`：实际生效的过滤条件回显（规范化后的值），供调用方核对作用域。
- 排序：`created_at DESC, plan_id DESC`。`plan_id` 是主键，所以这是**全序**——
  同一时刻创建的多条顺序也稳定，重复调用结果一致。

空态与降级（都是 200，不是错误）：

| 情况 | 响应 |
|---|---|
| 从未保存过计划 / 表不存在 | `plans=[]`、`total=0`（**不建表**，不是 500） |
| 未知 `instrument_id` | `plans=[]`、`total=0`（没有计划不是错误） |
| 旧库缺 U2 列 | 退化为旧列集合读取，老行 `geometry_frozen=false`、`market="crypto"`（与加列 DDL 的默认值同口径）；**不做 ALTER** |

作用域严格：绝不返回其他 `instrument_id` 或 `horizon` 的计划；显式给出
`market` 时同样不跨市场。前端页面重载后应以此端点重新发现已保存计划，不再依赖
仅存在于会话内的 `plan_id` 缓存。

## POST /plans、GET /plans、GET /plans/{id}、POST /plans/{id}/reserve|release、POST /plans/budget

U2 研究计划闭环（研究假设资金，非实账）。所有响应固定带
`research_only=true` 与 `execution_authority="none"`——计划永不声称真实成交，
也没有 realized/unrealized PnL 字段。金额/价格/数量一律**精确十进制字符串**
（出现 float 即 400），时间一律 UTC。

- `POST /plans/budget`：先声明某 `(horizon, market)` 作用域的研究预算总额。
  预留必须已有声明，**不猜默认总额**；总额/口径变化覆盖声明，已发生的预留/释放
  事实保留。400 `plan_budget_invalid` / `plan_horizon_unknown`；
  409 `plan_budget_version_mismatch`。
- `POST /plans`：资格预检（instrument 身份 + 机会留存存在 + 金额为正 +
  **价格几何合法** + 预算版本显式）→ `draft`。落库字段包含入场区上下沿、
  保护止损、目标列表、费用口径、`payload_sha256`、`geometry_basis`。
  幂等：同 `idempotency_key` 同 payload → 重放原回执（`replayed=true`，不新建行）；
  同 key 不同 payload → 409 `plan_idempotency_conflict`，零副作用。
  摘要覆盖全部冻结条件（只改止损、金额不变也算不同 payload）；`"1000"` 与
  `"1000.0"` 归一到同一摘要。
- `GET /plans/{id}`：冻结条件原样读回（不是重算的近似值）。老行（升级前保存、
  无几何列）返回 `geometry_frozen=false`，不补 0 或猜价位。404 `plan_not_found`。
- `POST /plans/{id}/reserve`：`draft→reserved`，追加一条 append-only 预留事实。
  可选 body `{expected_budget_version, risk_amount, margin_amount}`，缺省取计划金额。
  可用额度判定走 `budget.BudgetBook.reserve`（Decimal），不足即
  409 `plan_budget_exhausted` 且**不部分预留**。重复预留 → 200 `replayed=true`，
  不双扣（`tw_plan_ledger` 上 `UNIQUE (plan_id, kind)` 兜底）。
- `POST /plans/{id}/release`：`reserved→released`，追加一条释放事实；退还金额
  **精确等于**该计划已记的预留事实（不重新计算、不取入参）。重复释放 →
  200 `replayed=true`，不双退。未预留（`draft`）→ 409 `plan_state_conflict`，
  不产生无来源的退还。

### 计划价格几何（非法即 400，绝不静默调整）

| 原因码 | 条件 |
|---|---|
| `plan_geometry_required` | 缺入场区上下沿或保护止损 |
| `plan_geometry_entry_zone_inverted` | `entry_zone_low > entry_zone_high` |
| `plan_geometry_stop_inside_entry_zone` | `entry_zone_low <= stop <= entry_zone_high` |
| `plan_geometry_long_stop_not_below_entry` | 多头 `stop >= entry_zone_low` |
| `plan_geometry_short_stop_not_above_entry` | 空头 `stop <= entry_zone_high` |
| `plan_geometry_target_not_beyond_entry` | 多头目标 `<= entry_zone_high`；空头镜像 |
| `plan_geometry_targets_unordered` | 目标未由近到远（多头升序、空头降序） |
| `plan_direction_required` | `direction` 不是 `long`/`short` |
| `plan_costs_unknown_field` | `costs` 含 `budget.CostModel` 之外的字段 |

预算口径不符（`expected_budget_version` ≠ 当前 `BUDGET_VERSION`）一律 409
`plan_budget_version_mismatch` + `current_budget_version`，**零副作用**：
不建行、不写事实、不动余额。

### 几何来源：`geometry_frozen` 不等于「发布事实」（2026-11-22）

`geometry_frozen=true` 只说明**这些值已落库、可原样读回**，不说明它们来自已发布
判断。两者混为一谈会让客户端自算的目标看起来和发布价位同等权威。

`POST /plans` 与 `GET /plans/{id}` 现在返回逐字段的 `geometry_basis`：

```json
"geometry_basis": {
  "entry_zone_low": "published",
  "entry_zone_high": "published",
  "protective_stop": "published",
  "targets": "user_assumption",
  "direction": "published"
}
```

取值语义：

| 值 | 含义 |
|---|---|
| `published` | 与该快照冻结判断里的值逐字相同（目标按整个有序序列比较） |
| `user_assumption` | 发布体没有这一项，或提交值与发布值不同 ⇒ 用户假设 |
| `unknown` | 发布值无法解析，或老行没有来源列（`geometry_basis=null`） |

老行（`tw-plan-v1` 保存）没有这一列 ⇒ `geometry_basis=null`，读取方必须按
`unknown` 处理，**不得**补成 `published`。

**允许与不允许**：契约 C56/G14 禁止「把目标人为挂到入场价外侧来凑出可核算计划」。
因此用户自定目标**不被拒绝**（那是研究假设），但必须留痕；页面必须把它显示为
假设而不是发布事实。真实判断若因缺少可核验目标而带 `no_verifiable_target`，
页面仍应拒绝打开表单——API 放行不等于系统认可。

### 结构（migration）

`tw_plan` 只用 PRAGMA 守卫的 `ALTER TABLE ... ADD COLUMN` 追加：`market`、
`episode_id`、`entry_zone_low_text`、`entry_zone_high_text`、`protective_stop_text`、
`targets_json`、`costs_json`、`payload_sha256`（锚点 `PLAN_SCHEMA_VERSION =
"tw-plan-v2"`，2026-11-22 起；`tw-plan-v1` 的行没有 `geometry_basis_json`）。
新增 `tw_plan_budget`（预算声明）与 `tw_plan_ledger`
（追加式预留/释放事实流）。金额列类型为 TEXT 存 Decimal 字符串：SQLite 的
NUMERIC 亲和会把金额转成 REAL，违反"禁止 float 存金额"。


### 2026-11-19 行情恢复与图表参考

`GET /opportunities` 继续只读发布；有旧发布且行情过期时仍返回旧内容，同时返回
`refresh_job: {job_id, status, phase, progress, error_code}`。客户端按已有任务查询端点
跟踪，成功后绕过缓存重读；失败保留旧内容并显示失败，离页中止读取。
后台装配在归档缺失/过期时复用 Gate 目录映射和行情准备/发布服务，网络不占 writer，
写入与提交在独立 writer 事务完成。未适配来源明确失败，不跨交易所补数。
新鲜度窗口为各 K 线周期加 120 秒来源发布余量，形成中的 K 线不刷新已收盘时钟。

响应新增 `price_reference`：`levels[{label, price}]`、`source`、`bar_count`、
`last_bar_close`、`basis=closed-range-reference-v1`。价格保持十进制字符串；只使用同源、
连续且 OHLC 有效的已收盘尾段，展示前根高低与最近至多20根区间边界。它们不依赖保存
计划，也不构成确认支撑阻力或入场许可。缺数据返回空 levels 与明确 reason。
前端并行读取既有 `/context`，按标的和级别校验后只展示有效环境读数及近期事件，
不再以写死的“尚未接入”卡片代替读取。资金/衍生品来源仍不据此宣称全部接通。


### 2026-11-19 工作区复用技术与结构发布

本轮没有新增REST端点。浏览器同时读取既有机会、环境、
`GET /api/v1/analysis/bundle?instrument_id=...&timeframe=...` 与
`GET /api/v1/structure/tab/bundle?instrument_id=...&timeframe=...&include_geometry=true`。
`weekly/daily/h4` 分别映射为 `1w/1d/4h`，逐来源核验标的、周期与K线身份。
技术解释调用技术指标页已有计算与文案函数；结构主模型选择与原结构页共享同一函数。
结构图严格使用该结构发布携带的K线、polygon_points与lines，不挪到另一套行情窗口。
已失效/过期模型不输出当前关键位，后台内容与泛化免责声明退出工作区。
`price_reference` 保留API兼容，工作区不再以该区间高低清单充当研判。

辅助来源失败或返回空壳时保留同范围最近完整结果；无旧结果则该来源独立显示失败或等待。
刷新任务使用既有 `/api/v1/precompute/tasks/{key}`，由工作区自动读取节拍跟踪；离页或
切换范围取消请求，四个来源全部失败进入既有失败/LKG路径，不回退演示数据。
完整分析跳转使用 `instrument` 与 `timeframe` 查询参数，目标页核对目录和支持周期。


### 2026-11-19 原生 OKX 日线日历

登记的 OKX 现货 XAUT/XQQQ 由既有后台刷新链读取原生 `1D` / `1W` 行情，
归档来源为 `okx:history-candles`，UTC 时间戳保留实际 16:00 边界。
原生日线不可作为 `ResearchSeries` 的 UTC 日线输入：返回的结构能力原因码为
`series_bar_calendar_not_supported`，交易条件仍为 `unconfirmed`；合法的已闭合
行情继续通过既有机会读模型发布，独立技术/形态快照按各自接口读取。
无新增接口、参数或下单许可；不变更旧发布事实。
