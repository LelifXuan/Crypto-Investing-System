# 交易有效性审查记录（2026-11-16 · 页面组 2：研究工作台 / 黄金配置 / A股 ETF）

> 本文件是逐页交易有效性审查记录，**不构成交易建议**。凡标注「构造输入」的场景均为
> 明确标识的构造响应（`page.route` 注入），**不代表真实市场曾出现该组合**；真实数据
> 与构造数据在各节分别标注。按 session-handoff-20261111.md 优先项 3 执行，优先检查
> 报价时间、数据来源、计算口径、执行条件与可解释性。审查只读，未修改任何既有文件。

- 发现计数：**P0 = 0，P1 = 2，P2 = 3**。
- 审查方式：自起隔离实例（127.0.0.1:8012）+ Playwright 2560×1440 实机操作 + 构造
  注入边界场景 + 后端决策函数直接核对；未以全量 pytest 替代实机审查。
- 截图（fullPage）：`source/reports/trading-validity-20261116-financial/`；
  断言明细：同目录 `results.json`（94 PASS / 3 FAIL / 2 NOTE，FAIL 即下表两条 P1 的
  三个检查面）。

---

## 一、P0 / P1 发现（置顶）

### P1-1 研究工作台：主次面板的解释性提示在桌面宽度被 CSS 隐藏（可解释性）

`app/static/research.css:326`（位于 `@media (min-width:1181px)` 内）：

```css
#page-root .research-hypothesis > p { display:none; }
```

「交易级别与主次」区块的 `<section class="research-hypothesis research-horizons">`
恰好命中该规则，其解释性提示 `<p class="research-horizon-notice" role="status">`
被 `display:none` 隐藏。实测（CDP `CSS.getMatchedStylesForNode` 命中上条规则）在
2560×1440 下以下文案**存在于 DOM 但不可见**：

- 来源失效时：「上次行情截至 … UTC。当前价格待核验，暂不生成本轮主次验证与失效。」
- 4H 证据未齐时：「价格证据尚未齐备，主次判断暂不可用；可在证据覆盖中查看缺口。」
- 其他分支：「部分周期历史或方向条件不足，缺失项保留未知…」

而 `research.css:395` 又为同一 `.research-horizon-notice` 提供可见样式，属规则互相
矛盾（395 行样式实际只作用于 `.research-hypotheses` 直属的 exit-gap 提示）。影响本次
复核点「来源失效时旧证据保留 + **过期标注**」与「4H 未齐备不出完整入场计划」的
可解释性呈现：主结论标题/阻断原因仍可见（见逐页记录），但「为什么不再给主次验证」
的说明在目标显示器上不可见。

建议修复：把 326 行改为 `> p:not(.research-horizon-notice)`，或把提示移出被隐藏
层级；修复后按 §六.2 跑研究页实例检查。

### P1-2 黄金配置：来源清单对年龄未知的行仍显示「0 秒前更新」（伪造新鲜度残留）

2026-11-16 时间口径修复把 `gold_spot_quote` / `gold_observed_at` 的 `age_seconds`
改成了诚实年龄，但 `_gold_source_manifest` 对 `gold_policy` / `gold_derivatives`
两行的 `age_seconds` 仍传 `None`，而 `gold_v5.js::formatSourceAge` 的防御是
`Number.isFinite(value)`——`Number(null) === 0` 绕过防御，落入 `value < 60` 分支
输出「0 秒前更新」。实测来源清单（截图 gold-05）：

```
策略配置   已就绪   0 秒前更新     ← 年龄未知，不应称 0 秒
XAUT 行情  已过期   12 天前更新   ← 诚实
衍生品     数据缺失  0 秒前更新     ← 年龄未知 + 与「数据缺失」自相矛盾
快照时间   …       旧快照 · 12 天前更新  ← 诚实
```

这与本次修复要消灭的「把日线伪造成 0 秒」同族，也直接命中复核点⑤
「来源清单 age_seconds 显示诚实年龄（…而非『0 秒/刚刚』）」。

建议修复：`formatSourceAge` 在 `seconds == null` 时返回「更新时间待确认」（该函数
自身契约），或后端对 policy/derivatives 行不下发 `age_seconds` 时前端按「未记录」
渲染；不建议给这两行补假年龄。

---

## 二、发现与处理 | 证据表

| # | 级别 | 页面 | 发现 | 审查处理（只读） | 证据 |
| --- | --- | --- | --- | --- | --- |
| P1-1 | P1 | 研究工作台 | 主次面板解释提示（过期/缺证据原因）在 ≥1181px 被 `research.css:326` 隐藏，仅存 DOM | 定位规则出处与矛盾规则（:395）；给出排除选择器修复建议；记入本表 | CDP matched rule 实测；`research-02` / `research-04` 截图（提示不可见）；`results.json` R2/R4「…可见」FAIL |
| P1-2 | P1 | 黄金配置 | 来源清单对 `age_seconds=null` 行显示「0 秒前更新」（`formatSourceAge` 的 `Number(null)===0`） | 定位函数与调用链；给出 null→「更新时间待确认」修复建议 | `gold-05-source-age-and-canvas-degrade.png`；`results.json` G5 FAIL（ledger 原文） |
| P2-1 | P2 | 研究工作台 | 判断留档（readings.js）当前无生产 UI 入口，仅测试挂载；「留档不被当前行情覆盖」无法在生产界面验证 | 记录现状与依据；接口层留档为 append-only（既有测试覆盖，本轮未重跑） | `tests/retained_research_components.py` 自述「retired from the main UI…without restoring their menus」；`research-03` 截图（页面无留档入口） |
| P2-2 | P2 | 研究工作台 | 重复证据读取仍存在（handoff 后续工作 5）：冷启动 28 请求/21 去重，7 个端点各 2 次；切 ETH 新增 29/去重 20 | 按任务要求只记录现象，不改动 | `results.json` R5 NOTE；重复端点：compression-episodes、coinglass/{asset}、evidence/{asset}、liquidity/{asset}、onchain/{asset}、macro-context、classic-models/BTC、eth-staking/ETH、eth-withdrawals/ETH |
| P2-3 | P2 | 研究工作台 | 结构证据缺失时「下一次核验」正文显示「—」无说明（主次行 验证/失效 列同为「—」） | 对照实验：构造含复测证据时该栏输出具体条件，判定为缺证据时的空态措辞问题 | 常规构造：`research-01`（正文「—」）；含复测构造：「110 USDT 突破后，后续 K 线收盘守住；核对计划与资金边界」 |

---

## 三、黄金配置 2026-11-16 时间口径修复复核（五点逐一）

结论：**五点中 ①②③④ 全部通过，⑤ 通过一半（图表联动与主行情行诚实年龄通过；
年龄未知行仍显示 0 秒 = P1-2）**。后端决策与时间函数另经真实代码路径直接核对。

**① 旧快照 + EXECUTE + `execution_price_basis=daily_bar_preview` → 水印与预览提醒
共存，且不存在裸的「建议执行 500 USD」——通过。**
- 构造输入（不代表真实市场）：`observed_at` 12 天前 / 36 天前，`base_dca=EXECUTE 500`，
  `execution_price_basis=daily_bar_preview`，图表 token count=28。
- 两场景均同屏呈现：水印「旧快照 · 12（36）天前更新；下列图表仅供查阅历史，不代表
  当前判断。」+ 建议卡内「按最近日线预览价评估；执行前请核对实时报价与费用。」；
  建议卡文本为「今日建议金额 | 500 USD | <预览提醒> | 建议执行」，金额与动作被提醒
  同卡限定，无裸奔组合。截图 `gold-01` / `gold-02`。
- 补充：真实后端对 12~36 天旧观测**不会**产出 EXECUTE（见下「执行条件矩阵」，
  产出 `BLOCKED_STALE_QUOTE` + basis=None），该注入组合属渲染契约的防御性核对。
- 自然共存情形一并核对：`observed_at` 30 小时前（昨天 UTC 日线，落在日线决策窗口）
  → `daily_bar_preview` + EXECUTE，水印（>24h 展示 TTL）与预览提醒同样共存
  （截图 `gold-06`）。

**② `observed_at` 现在 + `live_quote` → 无预览提醒——通过。**
- 构造输入：`observed_at`=当前时刻、年龄 25 秒。建议卡无 `.gold-recommend-note`、
  无旧快照水印、`data-availability="ready"`（截图 `gold-03`）。
- 后端直接核对：年龄 25s ≤ policy TTL(300s) → `execution_price_basis="live_quote"`，
  `action_now` 不含预览文案。

**③ 旧快照不得把「报价过期」误标「来源未核验」——通过。**
- 12/36 天构造快照：`data-availability="stale"`（非 `unverified`）；水印走「旧快照」
  措辞；页面文本无「来源未核验」、无「数据源暂不可用，使用缓存」（error 档）字样。
- 代码面：`goldAvailability` 不传 `verifying`，`quote_usable=false` 映射为 stale 而
  非 unverified，与注释一致。

**④ 现金留空（`available_cash=null`）→ `CASH_CHECK_REQUIRED`「待核实余额」，
不显示可执行——通过。**
- 构造输入（`available_cash=null`）：建议卡金额显示「—」，chip「待核实余额」，
  页面无「建议执行/建议加仓」（截图 `gold-04`）。
- 后端直接核对（真实 `build_gold_decisions`）：`base_dca=CASH_CHECK_REQUIRED`、
  `dip_add=CASH_CHECK_REQUIRED`、`total_recommended_amount=None`，动作文案
  「请先核实可用现金，再评估基础定投。」

**⑤ 图表 data-availability 与水印联动、来源清单诚实年龄——一半通过。**
- 通过：stale 网格 `data-availability="stale"` + 水印条；canvas 计算样式
  `filter: saturate(0.5)`、`opacity: 0.88`（`styles.css:13136` 降级规则生效）；
  XAUT 行情行「12 天前更新」、快照行「旧快照 · 12 天前更新」为诚实年龄，
  不再出现「0 秒/刚刚」。
- 不通过（P1-2）：`age_seconds=null` 的「策略配置 / 衍生品」行仍显示「0 秒前更新」。

**执行条件矩阵（后端真实函数直接核对，非页面注入）**——policy TTL=300s：

| 观测 | quote_age_seconds | quote_bar_current | execution_price_basis | base_dca | action 文案 |
| --- | --- | --- | --- | --- | --- |
| 2 小时前 | 7200（诚实） | True | daily_bar_preview | EXECUTE | 含「（按最近日线预览价评估；执行前请核对实时报价与费用）」 |
| 12 小时前 | 43200（诚实） | True | daily_bar_preview | EXECUTE | 同上 |
| 30 小时前（昨日线） | 108000（诚实） | True | daily_bar_preview | EXECUTE | 同上 |
| 25 秒前 | 25 | True | live_quote | EXECUTE | 无预览文案 |
| 12 天前 | 1036800 | False | None | BLOCKED_STALE_QUOTE，金额 0 | 不产生建议 |
| 未来时间戳 | None（不可核验） | None | — | — | 时间无效不评估 |
| 任意 + 现金 null | — | — | live_quote（示例） | CASH_CHECK_REQUIRED | 「请先核实可用现金…」 |

要点：`_gold_quote_age_seconds` 不再把今天/昨天日线映射为 0 秒（2h/12h/30h 分别
返回 7200/43200/108000）；`_gold_quote_bar_current` 只表达日线决策窗口（今天/昨天
UTC 日）；展示层 TTL 用 `snapshot.quote_display_ttl_seconds=86400`（水印判定），
policy 的 `quote_max_age_seconds=300` 只作执行报价契约（basis 判定），二者分工与
修复说明一致。

---

## 四、逐页记录（实际检查 | 尚未证明）

### 研究工作台（/research-page）

| 实际检查 | 尚未证明 |
| --- | --- |
| 真实冷启动（隔离空库）：HTTP 200、无 JS 异常、空库不编造方向（无「同向偏多/顺势条件待完成」类结论）。 | 真实行情齐全时每个证据、结构与目标价的计算正确性。 |
| 证据可知时钟：展开「判断依据」可见「分析截止 2026-11-16 08:14 UTC；4H 收盘 2026-11-16 08:00 UTC；日线收盘 2026-11-16 00:00 UTC」；来源行「OKX · SPOT · UTC · USDT + 最新收盘 … UTC」（报价时间标注）。 | 时钟与真实发布快照一致性在生产数据中的核验。 |
| 来源失效（构造 stale_revalidating）：矩阵「使用上次证据」、来源行「旧快照，待更新」、标题「当前保留上次研究证据」**不残留偏多/偏空**、旧证据行保留。 | 真实来源失效/恢复链路的时序行为（本轮为构造状态）。 |
| 过期标注：上述可见标注通过；主次面板解释提示被 CSS 隐藏（P1-1）。 | —（P1-1 修复后需复验可见性）。 |
| 周线/日线/4H 主次：1w/1d/4h 三行齐、含 验证/失效 列与 VEGAS 过滤；矛盾场景标题「日线多头主线，4H回调；主多辅空」可解释；含复测证据时「下一次核验」输出具体条件（「110 USDT 突破后，后续 K 线收盘守住；核对计划与资金边界」）。 | 真实结构（复测/失效位）全量锚点的正确性。 |
| 4H 未齐备（构造：4H snapshot 缺失）：标题「价格证据尚未齐备」+「系统还不能完成日线背景与 4H 条件的联合核验。」+ 下一步「等待日线与 4H 完整价格证据」+「当前研究证据未提供独立目标位或完整退出方案。」——**不出完整入场计划**，页面无「建议执行」类指令。 | 同上（解释提示可见性受 P1-1 影响）。 |
| 判断留档：生产 UI 无入口（P2-1）；GET/POST `/api/v1/research/readings` 接口存在（append-only 由 `tests/test_research_readings.py` 覆盖，本轮未重跑）。 | 「留档不被当前行情覆盖」的生产 UI 运行时行为（入口不可达）。 |
| 重复证据读取：冷启动 28 请求/21 去重、切 ETH 新增 29/去重 20，7~8 个端点各 2 次（P2-2，只记录）。 | 合并刷新后的请求收敛（后续工作）。 |

### 黄金配置（/gold-allocation-page）

| 实际检查 | 尚未证明 |
| --- | --- |
| 五点修复复核（见第三节）：①②③④ 通过、⑤ 半通过（P1-2）。截图 gold-01~gold-06。 | 修复在真实 XAUT 数据下的端到端表现（本轮页面面为构造注入；真实库未复制）。 |
| 后端时间口径与执行条件矩阵直接核对（诚实年龄、日线窗口、basis 三态、现金留空阻断、12 天旧报价阻断）。 | — |
| 旧 XAUT 日线缓存（最新 2026-10-28）未接线到隔离实例；真实行情下「X 小时前更新」展示未复核（隔离实例无历史）。 | 真实历史行情下的来源清单年龄展示（标注「尚未用真实缓存核验」）。 |

### A股 ETF（/ashare-etf-page）

| 实际检查 | 尚未证明 |
| --- | --- |
| 执行区非实时报价（构造：报价 2 天前 + `intraday_quote_unavailable`）：「非交易时间或报价过期时为历史报价预览，开盘后请核对价格和实际费用再执行」+「盘中报价暂不可用，显示最近收盘价」。 | 真实盘中/收盘时点切换的全组合（本轮单一构造态）。 |
| 费用假设标注：「费用为模拟假设：佣金万 2.5、每笔最低 5 元，单边滑点千 1；已计入预计金额和剩余现金。」+ 回测注「假设佣金万 2.5、每笔最低 5 元、单边滑点千 1。」——万2.5/最低5元/滑点千1 与确认口径一致，明确标「假设」（渲染为 2.5/5/1，系 `formatNumber` 去尾零，非口径差异）。 | 实际券商费率。 |
| 最大回撤按单位净值口径：卡片「净值最大回撤 -16.29%」+「排除定投入金，含假设费用」+「曲线是包含定投的账户权益；净值回撤排除新增投入，按每日价格及可用的盘中估值计算。」（构造数值）。 | 真实历史序列下的净值回撤独立复算（隔离实例无历史）。 |
| 缺价不虚构：drawdown partial →「缺 3 日行情，可能低估」；无共同日期 →「持仓回放尚未生成：持仓在所选区间没有共同可用行情。」；缺持仓 →「已覆盖持仓权益/已覆盖部分最大回撤」+「部分持仓缺少行情，不代表完整账户」，峰谷按时间顺序标注日期（2026-07-01 峰 → 2026-09-01 谷）。 | —（构造输入覆盖三类缺失态）。 |
| 只有季度复核产生卖出建议：执行明细视图实测——`outside_review`：行内仅 买入/不操作、说明「当前不在季度复核日，只生成定投买入计划。」；`review`：军工ETF 行出现 卖出（指令份额 200）+「今天为季度复核日，可按带宽复核卖出。」（截图 etf-01b/etf-02b）。后端实测：当日 `review_status=outside_review`、sells=0、rows=6。 | 其他复核日历边界（跨季/延后交易日）。 |
| 七只基金历史不同步 → 回放截至共同有价日期：「实际回测起始 2025-02-27。」（`meta.replay_start`）；无共同可用行情 →「等待历史数据 / 七只 ETF 在所选区间没有共同可用行情。」；一次性对照标注「…假设期初已有整个区间最终投入的全部资金，属于事后对照；…不代表真实交易。」 | — |
| 真实接口（不注入）：`GET /etf/quotes` 经 eastmoney_direct 取得 7 只真实报价（每条带 `source` + `quote_time`，如 563010 last=1.858、quote_time=2026-11-16T08:11:53Z；再次读取转缓存态 source_status=stale/usable_stale）；`POST /etf/simulation` 空库不虚构零值（`max_drawdown_pct=null`、`months_simulated=0`、`symbols_missing`=7 只、`drawdown_status=unavailable`、费率字段 0.00025/5/0.001 保留）。 | 历史序列/净值回放的真实缓存核验（隔离库无历史，`source_status=unavailable`）——**尚未用真实缓存核验**。 |

---

## 五、审查方法与限制

- **隔离实例**：`APP_RUNTIME_ROOT=E:\Personal\Research\Crypto Investing System QA\
  cis-audit-financial-20261116 WORKER_PROFILE=none LOCAL_BOOTSTRAP_WARMUP_ENABLED=false
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8012`；`/health/live` 200。
  未复制、未读取生产库 `source/runtime/data/trading_system.db`。
- **实机操作**：Playwright 2560×1440，等待 API settle 后断言，展开折叠区后 fullPage
  截图（`source/reports/trading-validity-20261116-financial/`）。
- **构造输入**：黄金五点、研究 stale/4H 缺失/分歧、ETF 各边界均以 `page.route`
  注入明确标识的构造响应；不代表真实市场。后端执行条件/时间口径用真实函数直接核对。
- **外部连通（§六.2）**：direct 路径实测通过（eastmoney push2 `ulist.np.get`，经应用
  `client_for_source("eastmoney_direct")`，7 只报价带来源与报价时间）；proxy 路径未
  测——本机 `.env` 的 `HTTPS_PROXY` 为空，未配置代理。
- **验证边界**：按任务要求以实机审查为主，未跑全量 pytest；`py_compile` 对两份证据
  脚本通过；`ruff` 对 `reports/` 下一次性证据脚本报 51 条（E501 行长为主）——该目录
  不在 CI 静态检查作用域（app/ tests/ scripts/），未清偿，如实记录。既有浏览器测试
  （如 `tests/test_gold_preview_basis_browser.py`）本轮未重跑；本报告是独立复核，
  不引用其结果冒充本轮结论。
- 页面数据受隔离库与 `WORKER_PROFILE=none` 限制：空态与构造态可审查；真实历史数据
  下的结论（ETF 净值回放、黄金来源清单真实年龄）标注为尚未核验。
- 本记录区分「页面能渲染、数据可核验、交易结论可用」三件事；构造场景通过不证明
  真实市场出现过该信号，页面渲染正常也不代表交易逻辑已全部审计。

## 六、实例回收记录

- 审查用后端为本会话自行拉起（任务 `exec_c7700181…`，uvicorn 8012），已停止该进程。
- 回收后核对：`netstat -ano | grep :8012` **无 LISTENING**（仅剩客户端 TIME_WAIT 短暂
  条目，自行过期）；`curl http://127.0.0.1:8012/health/live` 连接失败（000）——端口释放。
- 隔离运行根 `E:\Personal\Research\Crypto Investing System QA\cis-audit-financial-20261116`
  已整体删除，含 `data/trading_system.db` 及其 `-wal`/`-shm`、`refresh_jobs.sqlite3`、
  cache/logs/tmp；同级其他会话的 QA 目录未触碰。
- 新建文件仅：本报告、`source/reports/trading-validity-20261116-financial/`（截图、
  `results.json`、`audit_pages.py`、`probe_details.py`）。未修改/删除任何既有文件，
  未执行任何 git 命令。
