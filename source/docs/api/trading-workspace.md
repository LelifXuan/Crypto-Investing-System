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

归档收盘价按 UTC 原始精度（至微秒）核验。`observations[].received_at` 是首次入库时刻，
`available_at` 取入库和确认中最早一条不早于收盘的证据。重复确认不会推迟首个可知时刻。
连续窗口中最后一条必需证据决定最早可分析时刻，恰好等于截止时间的证据有效。
读取旧版时，晚于该版 `as_of` 才可核验的收盘价不计入工作区行情、参考价或新鲜度。技术与结构图表可独立显示不同来源的行情窗口。
`gaps` 提示 `candle_after_analysis`。时点覆盖不足时即使输入摘要一致也会请求刷新，
原发布记录保留，触发条件须重新核验才能用于新计划或预留。

同一标的、级别的快照有多条可区分的机会时，在「交易条件与计划」切换。切换复用已发布行情，按选择的 `opportunity_id` 重读计划和预留，信号记录需点开读取。旧机会的复盘结果不会沿用到新机会。已结束机会可核对历史判断、已有计划和预留，不能据此新建计划。

选择仅在当前页面内保留。同一标的和级别重新读取时，机会与阶段标识仍相同才沿用选择。离页、浏览器重载或机会消失后恢复默认选择。列表和复盘继续使用现有接口，URL 中不添加机会参数。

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

没有可用外部补取路径时，`capabilities.<market>.local_periods` 分周期给出本地读取依据。
其中 `path` 取 `archive`（有时效内可核验的收盘）、`published`（仅可读取已有发布）或
`unavailable`（当前缺少两种依据）。接口允许前两种读取机会视图。实时页面只展示已通过新鲜度、范围和快照检查的行情。
仅有旧发布时保留服务端记录，页面不请求其正文，按退避节奏重新检查可用性。
周期按钮仅展示周期名称。切换范围时立即撤下旧数据。新旧发布交接期间按任务 ID 跟踪，
完成后绕过缓存重读，核对任务返回的快照 ID 与视图，并拒绝继续使用原快照。
只有任务在途才显示动效，读取失败后保留导航并自动恢复。
顶层 `structure_source` 保留日线口径，分周期的同名字段表示该来源的结构接入能力，
具体分析结果仍以正式发布为准。可在线补取时按原路径请求刷新，空库也可进入。

工作区在外部读取关闭且缺少新鲜本地行情时保留已有发布，不重复排队请求外部行情。
无可用收盘时返回 `freshness.state=unknown` 和空参考价，已有判断不代表价格已更新。
同周期本地归档已经补齐或更正时仍可按输入版本重新计算。

## GET /context

工作区环境上下文：三组环境摘要（每组 ≤3 核心值）+ 相关工作区事件（≤3 条）。

Query：`market/horizon/instrument_id` 同上；`as_of`（ISO8601 带时区，省略用请求墙钟）；
`include_full_timeline`、`include_folded_values`。

诚实性合同：发布时钟不可核验不标 ready（`missing_reason=publication_clock_unverifiable`）；
`as_of` 之后可知的一律排除；按 instrument 过滤；无数据 `availability=missing`。

错误：400 `as_of` 非法；409 同 opportunities 的身份/接入门禁。

## XQQQ 的现期 VIX 背景

周、日视图从 `GET /api/v1/indicators/vix/quote` 读取 Yahoo Finance 的 ^VIX 指数和源端 UTC 报价时刻。响应包含 `state/value/observed_at/valid_until`；超过 12 个自然小时为 expired，无法核验为 unavailable。请求缓存 120 秒，缓存命中也检查过期。现期参考独立于历史决策。日收盘回退从 `GET /api/v1/indicators/observations?indicator_key=vix&source_ref=fred%3AVIXCLS&limit=1` 读取本地归档。可选参数 `source_ref` 在排序及截取前精确匹配来源序列。读数按观测日期展示，独立于机会快照和按历史时点回放的环境输入。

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

`input_version` 是不透明的输入身份，调用方只比较是否相等，不解析其格式。
当前工作区使用 `workspace-candles-v2` 全窗口指纹，包含逐根来源、UTC 开盘时刻、
OHLCV 及入库/收盘确认时钟；同根修订也会排队更新。`input_sequence` 仍为末根
开盘时刻，不用于比较同根不同修订的先后。发布事务内重新核对行情与标的合同，
计算期间输入变化时任务以 `late_response` 失败并保留旧发布，后续读取可重新排队。
成功回执的输入身份对应实际计算并发布的输入；`dedupe_key` 保留最初请求的身份。
旧发布通过正常刷新升级，不改写历史计划、判断或发布体。该机制检测已入库修订，
不承诺主动发现来源尚未重新采集的历史修订。

## GET /judgments

交易工作区的「历史判断与追踪」在展开后按当前标的和级别读取。无需保存过计划，也无需机会仍在当前列表中。只读，不回填判断、不写追踪游标、不计算仓位。角色同判断详情。响应模型为 `JudgmentPage`。

- 必填 `instrument_id` 和 `horizon`（weekly、daily、h4）。标的使用工作区唯一 ID。可传 `through=YYYY-MM-DD`，包含截至该 UTC 日期发布的版本。日期只筛选发布时间，追踪阶段仍反映目前已留存的事实，不能据此构造当时可知的回测。
- `phase` 可选 watching、triggered、terminal、frozen_only、unknown。列表与详情使用同一阶段定义。先筛选再分页。未触发、触发后跟踪、终态、只有原判断、追踪不可读分开处理。追踪中途推进可能改变筛选结果，重新读取从首页开始。
- `limit` 为 1 至 50，默认 10。按 published_at 倒序，同一时刻按写入次序倒序。继续取下一页时保持筛选并原样传回 `cursor=next_cursor`，最后一页返回 null。游标必须匹配本标的、级别和日期范围，否则返回 422。
- `availability` 为 ready、tracking_unavailable 或 unavailable。没有留存表时明示不可用，追踪表缺失时仍可看原判断。rows 只返回发布身份、时间、方向、形态、冻结状态和当前阶段摘要。同一机会的多次发布分别列出。
- 选择记录后按 opportunity_id、instrument_id、horizon 和 snapshot_id 请求下方详情。页面核对 judgment_id 和 episode_id，以及所有追踪事件归属。未通过校验时不会以最新版本替代。收起、离开或切换标的和级别时取消请求。

### 结构去重和版本统计

默认不做跨页扫描。选择「按结构去重」时传 `grouped=true`，先按标的、级别和 UTC 发布日期取全部版本，
每个可核实结构只返回最新一版，按此版当前阶段筛选，再分页。选择「查看该结构的各版本」时改传
`structure_id`（64 位小写十六进制），每一版可以独立查看。两个参数互斥。分页时使用上一页最后一条
判断的编号，如果游标已不属于当前结果，接口返回 422，可刷新回首页。

- 两种模式的 `counts` 均指该标的、级别和发布日期内的所有阶段，不受阶段筛选、结构选择和页码影响。
  versions 是发布版本数。initial、substantive、republished、unclassified 按原始留存标签统计。
  verified_structures 只计可核实的结构，without_anchor 记录缺证据的版本数。缺证据的记录仍在默认列表可查。
- `structure` 返回结构编号、类型、十进制价格、结构所在 K 线与确认 K 线的 UTC 收盘时间、该结构的版本数。
  分组列表另附每版分析时点 as_of。structure_version 按组内发布时间从 1 起算，同刻按写入次序，阶段筛选和分页不重排版次。计算身份时同标的、级别、形态、方向、类型、数值相同的价格和两个绝对收盘时刻归入一组。
  结构位或确认时间变化即另分一组。窗口内下标、扫描时间、规则版本不参与。保留原机会、计划与预算编号。
- `first_judgment_id` 指同组最早可核实的发布，同一发布时间按写入次序。first_observation 给出这版的
  首次观察结果。修订或重发即使有更好的结果，也不能替换该版。各结构的结果在 first_observations 分项计数。
  仅当该版冻结状态为 watching 或 armed 时才纳入新触发统计。新触发比例以 triggered 为分子，
  resolved 为分母，后者是发布后触发、到期未触发和触发前失效三项之和。
  已触发的原形态归入 previously_triggered，已结束或状态不明的原形态归入 not_waiting，两者均不参与比例。
  first_tracking 保留该版独立追踪结果。counts.prior_tracking 仅统计 previously_triggered 组，
  其中 triggered 表示发布后触及入场区。它不代表一个新的原形态，也不会恢复计划或预算资格。
  旧服务缺少 prior_tracking 时，页面不显示混合口径的触发比例。
  先后不明、仍在等待、首事件在发布前或跨发布时间、无法核对的记录均单列。分母为零不显示比例。
  这是追踪事件的描述统计，不是成交率、胜率或回测收益。
- 新发布投影 v3 在快照身份与判断 supporting_json.anchor 中冻结结构事实，结构锚点纳入条件摘要。
  仅使用真实收盘时钟，缺时钟不以开盘或扫描时间替代。v1 和 v2 按原算法重算，不回填旧判断。
  传统版缺锚点时仍能对照原条件，两个已核实结构不同时不做同组修订比较。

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

`revision_kind` 为 `initial`（首版）、`substantive`（与前版摘要不同，含前版缺摘要）
或 `republished`（摘要一致）。修订和重发都会记录前版编号。摘要覆盖方向、形态、发布状态、
机会阶段、价位和期限，小数位数不同也可能改变摘要。**历史行永不改写**；未知字段保持 `NULL`（升级前的
老行）或显式 `unknown_reasons`，不补 0、不猜价位。缺数量/费用**不阻塞**留存与
追踪，但也**不输出任何金额 PnL**。

同一 `(snapshot_id, opportunity_id)` 只有一条（`UNIQUE` + `INSERT OR IGNORE`），
重复轮询/重复发布不双记。

### 按计划读取原判断

可选参数 `snapshot_id` 来自计划详情。传入后先以快照、机会、标的、级别精确筛选，再应用 `limit`。只返回对应判断的追踪游标和事件，生命周期及只读重算也只针对此判断。未匹配时返回 404，不回退到较新发布。省略参数继续读取该机会的修订历史。追踪事件、游标和未结束数只统计 limit 范围内实际返回的版本。单条查询中的版本序号仅代表结果内顺序，不能用来推断该判断是第一版。

### 响应

- `judgments`：按 `published_at` 倒序的留存行（冻结字段原样读回）
- `comparison` 对照第一条返回判断及其前版的冻结条件，详见下方。
- `chain`：修订链视图（`version` / `revision_kind` / `prior_judgment_id`）
- `tracked`：后台 worker 已落库的结果事实（**权威**）
  - `tracking`：每条判断的游标/阶段/终态（`status=terminal` 表示已出结论）
  - `events`：`kind` ∈ `triggered` / `expired_no_trigger` / `invalidated` /
    `target_hit` / `stop_hit` / `path_ambiguous` / `observation_exhausted`，
    附 `bar_open_at`～`bar_close_at`、该根 high/low/close、`price_source`
  - `availability`：读失败时 `unavailable` + `error`（**不冒充"没有事实"**）
  - `backlog.unchecked_judgments`：尚未到终态的判断数
- `evolution`：基于当前已闭合 K 线的**只读重算**（与 worker 共用同一纯函数，
  重算按可核验窗口截断），带 `derived_only=true`
- `schema_upgrade_pending`：旧库尚未升级到 J1 列集合（缺失字段按 unknown 看）

Query：`instrument_id`（必填）、`horizon`、`limit`。

### 发布与价格事件的时间关系

列表 `first_event_timing` 与详情 `observation.timing` 核对本版首次事件 K 线的开收盘时刻及实际 `published_at`。
收盘不晚于发布为 `before_publication`，开盘早于发布且收盘晚于发布为 `overlaps_publication`，
开盘不早于发布为 `after_publication`。缺事件、时刻或时区为 `unknown`。不以行情截止或后台写入时间代替发布。
路径歧义和观察窗口用尽计入已结束，暂停归入未知。历史回放保留原事件，不能当作当时可交易的判断。

详情 `origins` 按 judgment_id 返回本次查询各版已触发原形态的证据。按 view_key 与 snapshot_id 取对应发布，
校验正文摘要、时点和机会后才返回。旧版缺少触发收盘时不填，不能由追踪事件、当前行情或发布时间补齐。

- `triggered_at` 是原形态确认收盘。具备完整收盘时刻的新发布在 trigger_review 内另存
  `reference_close_at`、`reference_close` 和 `elapsed_bars`。最后一根是分析实际采用的末根，
  不计触发根。同期刚触发时为 0，跨缺口时根数为空。历史复核 `bars_checked` 到终态或缺口为止，
  可小于经过根数。按本版条件回看不能证明触发时已知这些条件，也不能证明发布后已经触及目标。
- `position` 为 above、inside 或 below。以原入场区的邻近边界 `boundary` 为基准，
  `distance` 为非负价差，`distance_pct` 为价差除以边界价再乘 100，四舍六入五成双至两位小数。
  两端点算区内，差值为零，不指定边界。价格或边界缺失时不计算。该距离不涉及开仓或盈亏。
- 原形态复核为发布时的研究记录，不据此改变本版追踪、过期规则、预算或执行权限。

详情 `observation` 仅关联首条 judgment_id，按实际事件给出 trigger_close_at 和 terminal_close_at。
只有首个触发事件的整根 K 线位于发布后，才按完整分钟给出发布至触发收盘和触发至终态收盘的时差。
未结束不提供终态时差。metrics_status 说明缺事件、歧义、未触发、窗口用尽、时间不适用或缺执行模型等限制。
这些时间不代表持仓时长。当前没有冻结完整的模拟成交和成本规则，不能用触价替代成交推算 R、MFE、MAE。

只读 evolution 以 as_of 为历史起点，最近 500 根内只核对连续且已确认的前缀。
时间不明、行情缺口、缺收盘确认、来源缺失或变化、价格无效分别标记 unknown_clock、coverage_gap、
unconfirmed_bar、source_mismatch、invalid_bar。即使时间断点可能是正常休市，也不跨过断点推断结果。
已确认终态后的缺口不影响该终态。只读重算与已落库事件分别展示。

### 前后两版的条件对照

`JudgmentReview.comparison` 只读首条判断明确关联的 `prior_judgment_id`，独立于列表页码、
`limit` 和 `snapshot_id`。需要同一标的、级别、视图、机会及阶段，且前版快照不同、
发布时间更早或同刻先写入。未找到前版不按返回顺序猜测。前版不参与本版的追踪、事件和重算。

- `status` 取 `initial`（首版）、`unlinked`（没有前版编号）、`unavailable`（关联不可核实）、
  `different_episode`（机会阶段不同）或 `ready`。仅 ready 有字段对照，标明两份判断编号与前版发布时刻。
- `fields` 逐项包含 `field`、`before`、`after` 和 `status`（changed、same、unknown）。
  触发和失效价位以十进制数比较。单个可比价位发生变化时，`price_delta` 为本版减前版，
  使用十进制字符串，极端指数超出安全范围时省略差值。目标序列按原顺序比较，空数组表示未设置，
  任一侧未留存或损坏时标为 unknown，不推断新增或取消。
  当单个目标与目标序列在两版中均重复时只计一次，有差异时保留两项。各自的发布状态与后续追踪阶段独立。
- 当前机会、历史判断、历史计划共用对照。发布切换会清除当前机会的旧读数，
  历史入口仍按选中快照读取。列表中的当前阶段由已留存追踪提供，价格变化不生成新交易信号。

404 `judgment_not_found`：无该机会的留存（含表不存在）。

### 后台追踪（`trading_judgment_tracker` worker）

页面关闭也继续推进：每轮读 `market_candles` 里**已闭合**的所属级别 K 线，逐根
回放并追加 `tw_judgment_event` 事实。幂等是数据库级的：`UNIQUE (judgment_id,
bar_open_ms)`，同一判断同一根 K 线最多一条事实。重启后 `recover_interrupted`
把遗留 `running` 退回可重做状态（重做幂等），`ensure_tracking_rows` 给升级前
留存的判断补游标行。启动恢复任一步失败时，下一轮重试。每轮默认最多取 200 条待查判断，
按不可变的 `judgment_id` 翻页，扫描到底后重新从头开始。没有新收盘数据或核对失败的
判断仍会被复查。扫描位置仅在进程内保留，重启从头扫描。每条判断已核对的 K 线位置
单独持久化。页面显示的最后核对时间可能落后于最新收盘。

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
`crypto`\|`traditional`；省略则不按市场过滤）、`limit`（1–100，默认 20）、`offset`（从 0 开始，默认 0，上限 2147483647）。

「历史计划与预留」在展开时按当前标的、级别和市场读取，不指定机会。每页 10 条，支持仅查 `reserved`。每页依据读取时的排序，新增或释放计划后可重读第一页。选择计划后按 ID 核对详细身份。释放需再次确认，提交前核实原快照和预留状态，提交后读回已释放状态。即使机会已经退出当前发布，仍能查看保存条件和复盘原判断。此处不能新增计划或预留。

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
    "offset": 0,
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
- `total`：**作用域内匹配总数**，不受 `limit` 截断。`total > offset + plans.length`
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

## GET /plans/{plan_id}

历史详情使用可选参数 `include_budget_entries=true` 读取同一计划的研究预算事实。默认不增加字段。只读查询，不在空库建表。返回的 `budget_entries` 按账本修订顺序列出 `entry_id`、`kind`、`risk_amount`、`margin_amount` 和 `occurred_at`。金额沿用账本十进制原文。空列表表示没有记录，旧库缺表或缺列时为 null。计划金额不能替代风险额或保证金。历史页在释放前重新核对对应预留的编号、两项金额与计划身份。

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
  金额格式错误返回 400，并指出字段。首次预留与保存时都在写事务中核对原快照、
  机会和作用域。原判断已结束返回 409 `plan_opportunity_terminal`。曾触发的条件还要
  核对当前发布版本、有效性及已收盘输入，无法核实或已终止返回 409
  `plan_current_validity_unverified`。拒绝预留时保留草稿，不追加流水。
  写入前还要核对发布正文摘要、唯一机会、同周期及分析时点。已核验标志必须和原形态确认时刻、
  核对终点、连续根数、期限与终态字段一致。有末根证据时须对应同一根收盘及相同经过根数。
  复核证据自相矛盾时当前有效性降为 unverified，reason 为 trigger_review_inconsistent。
  后续触区不会覆盖原形态的终态或复核期限。此前已完成的幂等操作和释放已有预留仍按原规则处理。
  按未释放的预留事实重建 `budget.BudgetBook`，核对风险额、保证金与带符号的流水余额。
  任一额度不足返回 409 `plan_budget_exhausted`，列出两项可用额与请求额，不部分预留。
  下调总额时允许可用额为负，此时 `blocked_reasons` 含
  `existing_reservations_exceed_budget`。原预留仍可按原额释放。
  重复预留返回 200 `replayed=true`，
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
结构 bundle 的 `target_progress` 对应主形态的 `pattern_id`。从突破确认根开始，按该次确认的固定价位
与同源连续 K 线的收盘价比较。首次达到一、二级目标的 UTC 收盘时刻分别记录为
`first_target_closed_at`、`second_target_closed_at`；第二目标完成前收盘触及失效位则记录
`invalidated_closed_at` 并停止跟踪。缺少可核验的确认锚点或价位时返回 null。
`confirmation_closed_at` 为突破确认的 UTC 收盘时刻，`confirmed_levels` 保存当时的确认位、
失效位和止盈位（十进制字符串）。到达第二目标或收盘触及失效位后，形态退出当前判断；
`retired_pattern` 保留原形态名称、确认价位和终止时刻供回看。当前周期从终止后的走势中
重新识别形态，首个目标已达的形态仍可继续跟踪第二目标。

选中周期与同标的上一级周期独立读取已发布数据。1 小时查 4 小时，4 小时查日线，
日线查周线，周线查自然月。`higher_timeframe` 标明标的、周期、最后闭合时间与刷新状态；
过期的上一级发布保留原窗口，后台刷新期间 `is_stale` 为 true。

`snapshot.classic_patterns.reversals` 单列当前 M 顶/W 底。可与同周期通道、区间及
上一级形态共存。锚点最小间距只限制选点，间隔内每根 K 线的高低点仍参与校验。
两端峰谷必须覆盖中间的外侧极值。颈线后过早出现的第二峰或第二谷，需要在满足间距后
再次触及或超过该极值且仍在容差内，才能选作第二锚点。
候选的颈线与第一目标为条件价位。确认采用闭合 K 线突破颈线。
M 顶第一目标为颈线减去峰值到颈线的高度，W 底镜像计算。已结束的反转形态在
`recent_reversals` 中单列。上一级相应字段为 `higher_timeframe.reversal_patterns`
和 `higher_timeframe.recent_reversals`；其价格、锚点和时间都属于上一级发布。

`snapshot.classic_patterns.reversal_observations` 供形态结构页单独观察，保留原有
`reversals` 和策略触发条件。M 顶两峰价差至多为左峰到中间低点深度的 35%。
同时不超过左峰的 3.5% 时归为近等高，其余按左峰较高、右峰较高区分。W 底镜像。
`neckline_band` 锁定两端之间的影线极值和收盘极值，排除两端本身。
M 顶收盘跌破外带下沿确认，此后收回带内标为回测，收在上沿之上标为收复。
首次确认时间独立保留。W 底反向。

发布时用已验证的同源 K 线计算 `refinement`。每个图表周期向下查一级，
周线查日线，日线查 4 小时，4 小时查 1 小时，1 小时保留外带。
`higher_timeframe.reversal_observations` 单独携带上一级发布的观察，即使不返回上级主图也可以核对。

在两锚点之间的唯一极值前后，分别寻找最靠近中心、严格位于外带内的局部低点（支撑）
和局部高点（压力）。每个点左右各两根确认，`left.role` 和 `right.role` 记录
`support` 或 `resistance`。沿用 M 顶双支撑和 W 底双压力的候选范围。另查跨越中心
的支撑与压力组合，要求支撑低于压力，已有同类范围时只允许在范围内继续收窄。
两个方向都可用时按时间距离选更近的一对，等距冲突保留原判。改用一根或三根
会改变选点时标记 `sensitive`。数据不全、越界或选点不成立时保留外带。
内带不改变外带的原确认时点和失效规则。

形态页先展示主图。下级同源历史为空或不连续时，按标的、周期和锚点窗口补查一次。
通过既有预计算队列先获取下级行情，再重新发布上级结构。活动任务仍合并。
仅在下级已成功更新且晚于上次上级任务时，可提前重新发布上级。缺口仍在则等待后续刷新，
不会递归拉取更低周期。订单流面板使用[独立永续合约数据](order-flow.md)，不混用主图价位。

形态结构页的对称三角形（`symmetrical_triangle`）可附带 `contraction`。
识别器在同一来源、同一周期的闭合 K 线中取已经确认的交替高低点。上沿下压、下沿抬升，
各段振幅递减且两轨间距缩小时，发布三角收敛候选。候选可以成为主图形，横向通道仍可作为次级解释。
`leg_ranges_pct` 是相邻转折点的高低价差除以二者较高价的百分比，包含反弹段和回落段；
`width_ratio` 是末端轨道间距与初始间距之比。`volume_state` 独立报告各段平均每根成交量
是否收缩（`contracting`、`not_contracting` 或 `unavailable`）。`anchors` 保留参与测算的每个已确认转折的 UTC 时间、价格、类型和本窗口下标。
候选在收盘留在轨内时显示，上下边界随所选 K 线的时间而变。此形态本身没有确认方向或止盈目标。

已失效/过期模型不输出当前关键位，后台内容与泛化免责声明退出工作区。
`price_reference` 保留API兼容，工作区不再以该区间高低清单充当研判。

辅助来源失败或返回空壳时保留同范围最近完整结果；无旧结果则该来源独立显示失败或等待。
刷新任务使用既有 `/api/v1/precompute/tasks/{key}`，由工作区自动读取节拍跟踪；离页或
切换范围取消请求，四个来源全部失败时隐藏该组读数并后台重读，不回退演示数据。
完整分析跳转使用 `instrument` 与 `timeframe` 查询参数，目标页核对目录和支持周期。


### OKX 现货日线的两个收盘时刻

XAUT 和 XQQQ 的两套日线都记在 `okx:history-candles` 下，按开盘时刻分开。两者都持续
24 小时。按北京日期对齐，同一天先后有两次收盘，相隔 8 小时。两根日线覆盖的时段重叠
16 小时，不能按日期去重或相加成交量。数据库保留交易所返回的 UTC 开盘时刻。

| OKX 周期 | UTC 日界 | 北京时间日界 | 使用位置 |
| --- | --- | --- | --- |
| `1Dutc` | 00:00 | 08:00 | 指数与黄金工作区日线、判断追踪 |
| `1D` | 16:00 | 00:00 | 技术指标、形态结构与本地日线指标计算 |

后台在启动和收盘窗口内分别检查归档中已有的日线。某一套尚未收盘确认时，按它自身的
开盘时刻继续重试。跨日后重算该套最新应收盘的目标。仅相同来源的目标根有收盘后接收
或确认记录，才视为完成。上游若将另一套日线作为响应，拒绝该批写入，保留已有归档。
启动补齐不会给没有日线记录的标的创建新序列，工作区首次获取仍通过原刷新任务。

技术和形态图先核验收盘，再选取日线和限制根数。归档中一旦有可核验的原生日线，
图表只选原生序列。只有 UTC 日线可核验时，旧归档仍可单独读取 UTC 序列。
图表缓存按整个窗口核对日界。混用日界或与当前归档日界不符时，舍弃对应缓存的展示结果，
从本地读取已核验的日线，等待同一口径的指标和形态重新发布。历史归档保持不变。
禁止在同一窗口拼接两套日线。原生日线不能当作 `ResearchSeries` 的 UTC 日线，日历不兼容时
结构能力原因码为 `series_bar_calendar_not_supported`。归档收盘确认不等于形态确认或交易授权。
