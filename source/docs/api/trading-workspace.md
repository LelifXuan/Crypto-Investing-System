# 交易工作区 API（P05.2；C71 发布读模型）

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

J1 演变查询（C67 零手填复盘）：发布时自动留存的冻结判断（原条件/触发/失效/
目标/时钟），按机会查修订链；`evolution` 基于当前已闭合 K 线派生
（触发/失效/目标状态，读操作，不写 ledger、不推进状态）。
Query：`instrument_id`（必填）、`horizon`、`limit`。
404 无该机会的留存。

## POST /plans、GET /plans/{id}、POST /plans/{id}/reserve|release

U2 研究计划闭环（研究假设资金，非实账）：

- POST /plans：资格预检（instrument 身份 + 机会留存存在 + 金额为正 +
  预算版本显式）→ draft。CE4：同 key 同 payload 重放原回执；
  CE5：同 key 不同 payload 冲突拒绝（409，无副作用）。
- GET /plans/{id}：读回（原条件与规则版本不变）。
- POST /plans/{id}/reserve：预算版本并发校验（CE4）+ draft→reserved。
- POST /plans/{id}/release：reserved→released 幂等；不虚构成交盈亏。
