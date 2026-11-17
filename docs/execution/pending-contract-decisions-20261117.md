# 需用户裁决的合同变更（2026-11-17）

本文件记录实施过程中遇到的**必须由产品/架构决策、实施层不得单方面修改**的合同冲突。
每条都给出事实、影响、可选方案与建议，但不预设已获批准。

## D1. ResearchSeries.provider 是 Literal['okx']，与生产归档来源 gateio 冲突

**事实（已实测）**
- 生产库 `market_candles` 共 96,459 行，**全部** `source = gateio:futures.candlesticks`。
- `app/schemas/research.py::ResearchSeries` 定义 `provider: Literal['okx'] = 'okx'`
  —— 这是**类型层硬约束**，不是默认值。
- 该系列被 20+ 处研究链路构造/消费（`main.py` 预热、`research.py`、`research_structure.py`、
  `research_compression_episode_reader.py`、`research_diagnostic_inputs.py` 等）。
- `services/trading_workspace/history_assembly.py` 的装配会以
  `history_source_provider_mismatch` 如实拒绝 gateio 归档（**这是正确行为**：
  不能让另一个 venue 的 K 线被贴上 okx 标签）。

**影响**
- 交易工作区的**真实机会产出被完全阻断**：`/opportunities` 返回
  `structure_source=unconfirmed` + `series_provider_not_supported` / `provider_mismatch`，
  机会恒为 0（行情本身已可读：`candles_used=240`，`weekly/daily/h4=true`）。
- 已交付的 P03.1 规则、P02.2 结构桥接、P03.3 投影在**构造数据上全部验证通过**
  （300 根 4h + 已确认摆动 → 2 条机会），只差这一段真实输入的身份放行。

**已完成的准备工作（本侧）**
- `ARCHIVE_SOURCE_CONTRACTS` 已登记 `gateio:futures.candlesticks`
  （provider=gateio、`volume_basis(SWAP)=contracts`、`quote_volume_archived=False`、
  notes 明示需 `quanto_multiplier`）。
- `instruments` 目录已补齐 `metadata.trading_workspace`（11 行，含 `calendar_id=crypto-24x7`
  与由最早已归档 K 线推导的 `valid_from`），备份与逐行 before/after 见
  `reports/instrument-identity-backfill/`。
- 端点真实可用性验证：`/versions` 的 crypto 三项能力已 `true`，`/opportunities`
  能读到 240 根真实日线（只差身份放行）。

**可选方案**

| 方案 | 做法 | 代价 |
|---|---|---|
| A（建议） | 把 `ResearchSeries.provider` 从 `Literal['okx']` 放宽为 `Literal['okx','gateio']`，并给 `ResearchSeries` 加显式 `provider` 参数（默认仍 `okx`，保证旧调用方行为不变） | 改 schema + 检查 20+ 处构造点；需确认下游是否有按 `provider == 'okx'` 的隐式假设 |
| B | 保持 schema 不变，为 gateio 建独立 `ResearchSeries` 变体（如 `GateioResearchSeries`）与独立链路 | 代码分叉，长期维护成本高 |
| C | 不改代码，把 K 线来源改成 OKX（补抓 OKX 历史） | 数据迁移量大；且现有 1066 根/标的的 Gate 历史会闲置 |
| D | 维持现状，交易工作区只做研究展示、不产出机会 | 已交付规则链路的真实价值无法体现 |

**建议**：方案 A。理由——`provider` 描述的是**事实来源**，把它锁死为单一枚举与
「来源可登记、可审计」的设计目标矛盾；放宽为枚举并显式传参是最小变更，且保持
旧默认值不变（向后兼容）。但**需你确认**后再改 schema。

**未做（等决策）**：我未修改 `app/schemas/research.py`。此前一度在
`history_assembly.RESEARCH_SERIES_PROVIDERS` 里加入 gateio，已**回退**并留注释说明
「这属于合同变更，需主策统一发布」——避免留下半成品状态。
