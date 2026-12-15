# 工作区历史触发与当前有效性读取扩展

2026-12-02，`trading-workspace-contract-v1` 的可选字段扩展。新发布身份使用
`trading-workspace-projection-v2`，旧 v1 身份仍按原哈希口径核验，不改写既有快照。

`GET /api/v1/trading-workspace/opportunities` 保留原 `direction`、`state`、
`trigger`、`invalidation`。`state=triggered` 表示历史确认事实，不能单独证明当前有效。

| 字段 | 含义 |
|---|---|
| `opportunities[].triggered_at` | 原确认 K 线真实收盘 UTC；旧快照未知为 null，不用 as_of 或发布时刻代替 |
| `trigger_review.version` | `trigger-review-v1`；发布时的独立价格路径证据 |
| `trigger_review.status` | unverified / verified / terminal |
| `trigger_review.as_of` | 评测可知边界，不是墙钟执行时间 |
| `trigger_review.checked_through` | 已完整核验到的 K 线收盘 UTC |
| `trigger_review.input_bar_count` | 原始有界输入窗口行数，用于保存计划时复核完整指纹 |
| `trigger_review.bars_checked` | 确认根之后实际核验的完整 K 线数 |
| `trigger_review.terminal_kind/terminal_at` | 后续价格条件首次到达的类型/收盘时刻；不代表订单成交、实际止损或盈亏 |
| `current_validity` | GET 时只读适配的当前核验状态，不写回发布体 |
| `current_validity.last_checked_at` | 精确同 snapshot/view 的后台跟踪实际复核时间 |
| `current_validity.review_published_at` | 本份路径核验证据的发布时刻，与 as_of 分开 |
| `current_validity.checked_through` | 已核验路径的收盘边界 |

发布时复用既有 `evaluate_judgment_bar`，从触发确认后的下一完整 K 线逐根核对原冻结
保护位与目标位；不重新选择目标，不把确认前的盘中波动当作触发后的价格路径。同根
保护与目标都可达时仍为路径歧义。缺触发时刻、窗口不连续或超过既有所属级别观察窗口
时保守要求重新核验，不凭空追加过期、成交或跨 episode 继承事实。

只有发布证明 verified、当前完整输入指纹未变、行情仍满足原周期新鲜度、且同一判断没有
确切终态，当前读适配才给 verified。新鲜的新触发可恢复为已核验状态，不会永久禁建计划。
旧发布缺证明会通过既有去重后台任务补核；等待期间先保留旧事实，显示“曾触发／当前有效性待核验”。

`POST /api/v1/trading-workspace/plans` 对历史 triggered 的新计划在同一 writer 事务中再次
检查当前发布头、精确 snapshot、完整输入指纹、时效和证明；不信任客户端的 current_validity。
不满足时返回 HTTP 409，原因码 `plan_current_validity_unverified`。已接受计划的同幂等键
重试仍优先重放原回执。既有目标缺口、用户假设目标的标注与冻结几何规则保持原口径。

页面将历史确认、价格路径核验与研究计划资格分开显示。verified 只代表截至最近完整
K 线的研究条件核验，不授予真实交易执行权限。

## 计划归属、终态与预算

写入新计划时，服务在同一写事务内按 `snapshot_id` 和 `opportunity_id` 查原判断，
只关联其 `judgment_id` 的跟踪记录。同一机会在另一快照上的终态不会传递过来。
`episode_id` 可省略，保存时沿用原判断的值。对已有回执显式改传其他 episode
会产生幂等冲突。下列拒绝均返回 HTTP 409，不新增计划或预算流水。

| 原因码 | 触发条件 |
| --- | --- |
| `plan_scope_mismatch` | 新计划与发布判断的标的、市场、周期或显式提交的 episode 不一致 |
| `plan_opportunity_terminal` | 原判断已过期、失效、关闭，或未触发判断的后台跟踪已终止 |
| `plan_current_validity_unverified` | 曾触发判断缺乏当前有效性证明，或已在后续复核中结束 |
| `plan_idempotency_conflict` | 已有幂等键与提交内容冲突 |

工作区按标的、市场、周期和机会读回计划。主计划取列表中的最新版本。
若首批 20 条无法覆盖全部版本，另查同一机会 `status=reserved` 的记录，
上限 100 条。超出上限时页面提示剩余数量，释放后可重新读取。旧版预留独立列出，
释放前再 GET 明细核对身份、快照与状态。释放后仍以最新计划为主，旧版价位不参与草案。
页面仅对当前快照中仍符合条件的草稿开放预留。原计划已预留时，更新快照或结束判断
不妨碍同一机会释放原预留。预算写入后会再读计划明细，身份或状态无法核实时，
页面提示重新读取并停用旧操作。此处约束的是页面入口，预算接口的记账规则没有改变。
