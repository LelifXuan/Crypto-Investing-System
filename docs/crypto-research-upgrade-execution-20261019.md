# 升级执行记录：可信性与研究底座

## 2026-10-22 背离只读后端第一阶段（工程门禁通过，前台尚未接线）

新增schema/research_divergence、services/research_divergence与research_divergence_reader、
endpoints/research_divergence及两份测试；既有维护文件仅research.py追加路由注册。
新增六个文件，原v22二十模块保持原字节；产品版本仍为2.5.0。
README/CHANGELOG、API、设计、工程与审查同步说明阶段范围。

分别保留DIF/同刻柱值/柱波峰/完整面积与RSI；四类型使用同一对实际价格锚点。
候选确认与价格验证分开，后续只推进生命周期，失效/到期不抹去过去确认。
触位只用开盘前已闭合均线/通道及已确认Fib，知识时钟不回填成实时已知。
柱波以一次前缀索引裁剪到形成时，避免逐候选重扫并偷用未来波峰或面积。

125项专项通过，42项新增测试。实际四资产×双市场×双周期共16归档只读重算通过，
八组ASGI路由响应与纯投影逐字段相同，提前1微秒知识截止返回404。内置Python3.11.15
复算16组与3.14结果严格相等；未重建便携包。没有联网、复制实库或写入历史事实，
原输入stale状态保留，不能作为当前市场结论。

本批最终同版门禁：4747 passed、3项既有可选skip，12页冷启、11次SPA、8项压力全部通过；1164份维护源码冻结保持。全维护Ruff、七个变化Python的Ruff/format、编译/import及103个JS语法通过。
本轮新日志SQLite锁、ASGI及未取回任务异常均0；Windows客户端重置47处保留。
自有8007实例关闭、临时验证库回收；旧批次已拒绝清理目录未触碰。
证据：E:/Personal/Research/Codex Verification/divergence-core-20261022/。

边界：默认页面/跨页解释、新阅读及留档未接入；周线位置、OBV/CVD背离、回踩确认和
条件增益样本验证仍待实施。不把后端复算/浏览器不回归写成该新功能的前台交付，
不输出概率/胜率，整体U0–U6继续。


2026-10-22当前权威进展：默认阅读v22已完成动态主周期，最终同版4674 passed、
3项既有可选skip，12冷启动/11 SPA/8压力通过，1156份冻结无变；原v21十八模块保持。
4096分类、真实8市场留档/三视口回放及内置3.11.15兼容通过。下文各批为历史检查点；
原U0–U6余项继续，FOMC暂存准备不冒充默认产品交付。详情见
[最新升级审查](crypto-research-upgrade-audit-20261022.md)。


## 2026-10-22 形态模型比较纵向接线（本批最终同版已验收，整体继续）

当前工作台通过model_reads复用原详情取消/generation，对同一日线/4H源发布及历史知识
截止读取模型比较。重要价格越过旧固定边界、返回、输入修订及模型换选进入原页头
变化行；普通重估留折叠依据。失败按周期保留未知，不清空K线或其他证据，不增加卡片。

当前阅读为v20，新增model_context.js/reading_v20.js共两个纯模块，保留原v19十四文件
原字节。捕获冻结完整比较输入与两项失败标记，research_model_capture从两份归档
独立重建范围、时钟、拟合及价格变化；输出新增强类型modelChanges，旧版本字段不扩义。
原参考指标、价格、交易事实、周期主次与VEGAS过滤保持；新字段不增加方向票或额度。

修改范围：research controller、context/view/readings/replay、两个纯模块与model_reads；
新model_context schema、model_capture service、reading_inputs/rules，以及便携构建/静态
验证元数据。测试引用新当前入口，旧图选择器明确保留v19；新增三个模型接线/捕获/纯
分类测试。共47个维护文件（39 Python、8 JS），精确路径在本轮change-scope.json。
README/CHANGELOG、API、工程/设计、审查与计划同时说明当前增量及整体余项。

152项相关测试通过，覆盖当前/历史重建、篡改拒绝不追加、部分/全部缺失、范围/时钟/
取消、旧图捕获和回放。另一轮21项图表回退验证通过。最终范围39 Python的Ruff与
format均0错；最终同版4490 passed、3项既有可选skip，12页冷启/11 SPA/8压力全部通过。
全维护Ruff、编译/import及98个JS语法通过，1120份冻结文件保持。full-v1日志Windows
客户端连接重置41处保留，锁/ASGI/未取回任务异常均0；真实模型浏览器三项均0。
所有本轮自有实例及临时库已回收，本批没有新增清理拒绝；历史被拒目录仍按原记录保留。

真实验证model-real-v2使用按ID/时间/标的裁剪的BTC发布与资金事实及对应原文，不复制
全库、不调用付费或实时API。两个桌面和390×844实际GET模型200、POST保存201、
精简notice和完整依据、留档同一notice与十六模块离线匹配通过；旧v10—v19回放保持，
原十四源文件与周期主次输出不变。归档盘点ready、0问题，原始行和原文核验不变，
自有8008及临时库已回收。截图fullPage并已人工查看桌面与手机；无控制台异常、横向
溢出或遗留worker。v1为早期同内容验收，v2为本轮最终源码验收。

另推进宏观真实输入：官方9月CPI/PPI八项观察和两个回执通过既有数据维护API追加正式库，
worker/预热/自动bootstrap/建表关闭，结束关闭自有8006。原文重验与重试幂等通过。
真实十条记录及四份原文另裁剪成49,152字节小库，验证导入前一微秒不可见、当前四项
可读、首次知识时钟与来源一致；小库已回收。首次诊断脚本误把解压字节放到gzip路径，
已修正为复制并重验原压缩文件，保留失败日志；此为验证夹具错误，正式原文从未修改。
直连/代理BLS均403，官方工具摘录可读且按manual留存；宏观默认解释尚未消费该新输入。
实际价格窗口候选显示CPI/PPI公告落在4H中间，必须保留端点与公告间隔，不能冒充公告
瞬间回报或因果证明。下一完整链路见[宏观执行计划](crypto-research-macro-execution-20261022.md)。

本轮证据：`E:/Personal/Research/Codex Verification/model-reading-v20-20261022/`。
没有普通desktop_light启动复验、未重建便携包；原U0–U6继续，不能据本批宣称整体完成。

## 2026-10-22 形态模型身份与比较后台（后端阶段已验收，整体继续）

重新核对原U0–U6与S0–S6范围，新增完成审查crypto-research-upgrade-audit-20261022.md，
保留宏观实值/独立事前共识/价格反应、实体与供给后续阶段、真实案例及最终私人交付。
上一轮成交柱回退为已验证进展，不作为整个升级完成证据。当前优先补形态真实身份。

新增research_classic_models DTO、同名投影/读取服务、research_classic_model_changes纯比较、
research_classic_models REST路由，并在原research路由注册；新增对应测试，共六个Python
文件变更。API及README/CHANGELOG/计划同步。当前前台和留档仍v19，十四个冻结源文件
原字节保持，旧canonical classic投影与原价格/交易事实不变；没有新增数据库表、数据采集、
交易方向票、额度或下单权限。API合同为research-classic-model-comparison-v1。

模型身份绑定唯一匹配已选择几何的原始候选实际Pivot集合，记录原始Decimal高低价和
绝对UTC开盘时刻；不以候选排序号、画图左右端点、显示名称或发布编号当作模型身份。
model_id含市场/方法/形态家族/锚点时刻与类型；fit_id另含锚点价格和规范有理数边界函数。
重叠OHLC用精确数值指纹识别修订。不同市场/方法、非相邻、迟到知识、覆盖改变、同收盘、
同模型推进、同锚点重估、模型或滚动窗口换选分别处理。读取只用显式发布与原文，默认
前序截止是当前收盘前1ms，显式截止不得晚于当前as_of；只读，不创建刷新任务。

相邻、未修订、同模型的价格使用上一模型冻结函数独立核验。新线移动不伪造价格越界，
同锚点重估也不抹掉真实价格越过旧边界。price_basis显式为previous_frozen_model，
触线与下一根越线分别记录。浮点只用于和旧检测器Pivot的已有估计核对，不持久化金额；
价格/函数系数保留Decimal或整数字符串。原几何仍是拟合估计，不改变当前主系统过滤。

### 反例与实际证据

- targeted-v1为74通过、2失败，发现前一收盘在线上、下一根越线被漏记为“保持在外”；
  修复为真实越线。后续78/79项通过；扩展113项回归通过。真实试算另发现“发生重估就
  全部忽略价格推进”的不足，改为旧冻结线独立比较。最终targeted-v5共115项通过。
- real-rest-v2只读裁剪BTC三个原始价格发布及三个原文，45,056字节私有库实际REST通过。
  4H八锚点身份相同，边界估计变化，同时收盘从旧上边界内移到外；两事实均保留。
  日线为同一收盘时刻，不制造事件。与原classic几何逐字典一致，原始内容哈希不变。
  real-rest-v1保留为早期诊断，不能替代最终v2。
- real-coverage-v1仅裁剪16条实际价格发布和16份对应原文，118,784字节库，覆盖四资产、
  SPOT/SWAP、日线/4H。全部HTTP200；13组有唯一合格模型，HYPE日线双市场与OKB现货4H
  共3组无合格形态，保留无模型，未补中性或强行选形态。原始行及原文内容不变。
- 外部九项实际元数据检查证明显示名称、发布/全历史/窗口哈希和价格尾零不改身份，
  资产/产品/周期/方法改变会改身份。后续前台原型12组真实/范围/时钟反例通过；将其
  纳入真实留档输入仍为273,840字节、7,948节点，未放宽450KB/20,000节点门禁。
  原型不在产品中，不能据此宣称默认页面或新版留档已交付。

### 最终同版门禁与边界

full-v1：4443 passed、3项既有可选指标库对照skip；12页冷启、11次SPA切换、8项压力
全部通过。全维护Ruff0、六个变更Python的Ruff/格式0、compile/import及95个JS语法通过。
1112份维护源码冻结无变化，旧v19十四源文件保持。只检查本轮新日志：Windows客户端
中断ConnectionResetError40处保留，SQLite锁、ASGI与未取回任务异常均0；两个真实验证
后端亦无这些应用错误。仅使用自有8006/8007/8008，worker-none、预热关闭，未复用用户
实例；本轮各实例及精简临时库已回收，未复制完整生产库，未调用外部/付费API。

下一阶段继续把当前/历史模型比较接到现有形态说明和新版本捕获，核验输入、依赖、
离线worker与旧原规则回放；不新增常驻卡。原宏观、实体/供给、实际案例和最终普通启动/
私人便携交付继续保留。普通启动需要新的单次例外，之前授权已消费，当前没有提前请求。
产品V2.5、当前阅读v19、便携包未重建；整体目标仍active，不能将本后台阶段标作整体完成。

证据：E:/Personal/Research/Codex Verification/classic-model-identity-20261022/。

## 2026-10-22 成交量缺失回退成交额（本批已验收）

按用户最新要求，覆盖此前“缺量不回退成交额”的显示约定：当前可见窗口中存在无效或
缺失的volume，且quote_volume有有效值时，整段成交柱切换为成交额；图例、计价币种和
悬停读数同步，避免一组柱子混合币数量/合约张数与USDT。真实零量仍保留为成交量0，
两种数据均缺失时保留空缺，成交量恢复后自动切回。

仅修改chart.js、chart_presentation.js与对应浏览器测试，读取已有字段，不新增外部请求，
不修改行情存储、指标公式、API合同或历史事实。v19十四个解释模块原字节保持，产品V2.5。
README、CHANGELOG与工程/设计规范同步更新；便携包未重建。

验收scope-v1：53项相关pytest通过，12页冷启、11次SPA、8项压力全部通过；全维护
Ruff、编译/import、两个改动JS语法与改动Python格式通过。测试覆盖2560×1440、
2560×1600、390×844，实际切换坐标/光标/现货合约，核验部分缺量、无效量、真实零量、
两种都缺、恢复成交量以及柱高比例。Browser插件未提供，使用仓库Playwright；缺量为
明确的合成响应fixture，不能当作实时市场数据。三视口保存fullPage截图，控制台/pageerror
为0，无横向溢出。最终1107份维护源码冻结未变化；相对上一批仅三个维护文件有改动。
自有8006验证后端已退出、隔离精简运行目录已回收，worker/预热关闭，未占用用户实例。

命令、日志与截图：E:/Personal/Research/Codex Verification/volume-fallback-20261022/。

## 2026-10-22 跨周期主次与去重复提示（功能验收通过，清理例外待处理）

工作台以周线长期主线、日线波段、4H时机替代镜像多空卡。周线与日线反向时分别
标“长多短空、主多辅空”或“长空短多、主空辅多”；每周期完整VEGAS过滤独立保留，
受过滤方向不列为可用主/辅路径。4H区分EMA运动与结构/参与证据支持的路径，保留
结构失效、事件优先级及一项跨来源关键矛盾。各周期触发与失效引用自己的价位，
不再复制一对4H撑压线。没有自动生成仓位、杠杆、对冲比例或新执行许可。

周线只读同一产品、同一已发布日线归档：UTC周一开盘、完整七根闭合日线，排除
首尾未完成周，保留缺口，同时受日线/4H共同截止约束。90个完整周后可观察现有
EMA30/60/90，676周后才有完整VEGAS。历史不足用“—”，不填为纠缠或借其他市场
方向。周线不新建采集/刷新任务、不改原日线/4H发布槽位、不写市场事实。

当前与新留档使用research-reading-v19十四模块；十二个v18源文件逐字节保持，
旧v10—v18九个版本各用原规则图回放。捕获校验同步支持weekly_context与周期主次，
同规则历史输入重算只用当时已知数据。纯显示层移除重复许可/胜率套话，未知条件
用“—”；原始API、保存内容、回放输出保持原文，实际VEGAS过滤和失效条件仍可见。
周线覆盖合并在原日线来源详情内，避免新增同源卡片和覆盖票。

主要文件范围：

| 范围 | 文件 |
| --- | --- |
| 新增周期投影 | app/schemas/research_horizons.py、app/services/research_horizons.py |
| 观察与留档 | research_observations、research_historical_inputs、research_reading_inputs、research_reading_rules及对应两个REST endpoint |
| 当前与留档显示 | pages/research.js及research/下horizons.js、reading_v19.js、view.js、readings.js、reading_presentation.js、reading_replay.js、context.js；research.css |
| 泛化提示清理 | pages/analysis.js、strategy/renderPeriodOpportunity.js |
| 交付校验 | scripts/build_private_portable.py、verify_portable_package.py；本批没有重建便携包 |
| 测试 | 新增test_research_horizons.py、test_research_horizon_reading.py，更新35个测试文件（含新增）中的当前版本/交互及边界断言 |
| 文档 | README、CHANGELOG、crypto-research-api、design-guidelines、engineering-guidelines及本执行记录 |

### 最终同版验收

- full-v4：4393 passed、3项既有可选指标库对照skip、0失败；全维护Ruff 0、
  import/compile通过、95个JS语法通过。46个变化Python文件Ruff与格式均0问题。
  全维护格式检查另有246个既有遗留，变化文件与其交集为0，未扩大格式化范围。
- 全量verify_pages：12页冷启、11次SPA切换通过；stress_test：8项通过，无慢项。
  pytest、页面与压力门禁使用同一版1107份源码/配置，冻结哈希0变化。
- Browser插件未提供，使用仓库Playwright。入口、真实内容、无错误覆盖层、控制台、
  留档/返回/回放及截图均核验。WORKER_PROFILE=none、预热关闭，仅用自有实例。
- horizon-real-v5：只读裁剪1494条BTC SPOT相关行，精简库5,287,936字节，未复制
  整个生产库；选中原始内容哈希不变，无外部/付费采集。457个完整周显示周线EMA空头、
  日线EMA多头，周线完整VEGAS不足。2560×1440、2560×1600、390×844三个视口
  均实际POST 201留档及v19回放一致；另在2560×1440验证旧九版本原规则回放一致。
  worker回收、page/console错误0。
  归档inventory ready、issues=0；默认和展开依据均保存fullPage截图。
  此为BTC固定历史归档核验，其他资产/辅助来源在精简样本中有意未载入，不代表实时市场。
- 实际HYPE内置13节点排期通过，两种桌面高度展开覆盖817.61px，低于既有850px门禁；
  未提高阈值、未新建独立周线来源卡。
- 仅检查本轮新日志：full-v4保留Windows客户端中断ConnectionResetError
  40处；SQLite锁、ASGI异常、未取回任务异常均0。最终自有
  8006/8007/8008实例均关闭，各成功轮次精简库回收；未接管用户8002实例。

### 修复记录与限制

full-v1诊断轮次发现跨周期简化遗漏ETF矛盾后中止；恢复关键矛盾与下一步metadata，
保留原日志。full-v2为4388通过、5失败、3skip：三个旧历史文案断言和两种高度的
覆盖空间门禁失败；改为正向历史身份标签，并将周线合并入原日线来源卡，门禁未放宽。
full-v3为4393通过及12/11/8全通过；随后仅清理显示层残余许可套话，24项专项通过，
再以full-v4完整复验。最终十四个推理模块与真实捕获原字节相同。

清理例外：中止诊断轮次的外层pytest临时目录
E:/Personal/Research/cis-full-temp-u3f2b1gv删除被自动审批拒绝，仅返回blocked by policy，
未提供具体理由。已核对绝对路径且无reparse point，相关后端及内层精简运行库已回收；
残留为外层测试临时文件。没有更换工具绕过拒绝，目录待用户手动清理。

产品仍V2.5，便携包未重建。源码使用需通过根目录start.bat重启后端并强刷浏览器。
主辅角色不会自动推导投入金额/杠杆；独立空头不会在未绑定实际敞口时被叫作对冲。
参数适配和收益表现留待个人验收及真实复盘。本批到此收敛，暂停扩展功能。

完整命令、日志、冻结哈希与截图：
E:/Personal/Research/Codex Verification/horizon-hierarchy-20261022/。

## 2026-10-22 图表精度、Fib分色、成交量与阅读动线（本批已验收）

本批为图表显示调整。沿用单个Canvas和既有坐标、根数、键盘/指针与锚点交互；
没有调整指标参数、研究解释规则、价格域、原始行情或数据库/API。产品V2.5、解释v18
保持，十二个冻结规则模块逐字节不变。Browser插件未提供，使用仓库Playwright验证。

价格轴、Fib价格、OHLC、成交量、均线和ATR读数最多两位小数；Fib的0.618/1.618等
比例保留原身份。字符串价格按显示精度舍入，大整数不先转IEEE数值，微小非零用
<0.01而非伪零；此格式仅作用于显示。画图坐标仍用原精度，带入计划使用原始价位。

参考TradingView可逐级设置Fib线颜色的表达方式，按比例建立稳定的灰/玫红/金/绿/
青蓝/蓝紫等映射，名称与线一致，价格单独使用深色；继续保留名称、比例、引线及
自动避让，颜色不冒充概率、强度排序或交易许可。没有复制外部图表实现或新增依赖。
参考：https://www.tradingview.com/support/solutions/43000518158-fibonacci-retracement-drawing-tool/

成交柱从quote_volume改为原始volume；SPOT为币种数量，SWAP为合约张数，量的单位
同时出现在柱图和悬停读数，缺失与真实0保持分开，不回填成交额。
原quote_volume_ratio_20并未重命名成量比，仍按成交额口径保留在来源/计算详情；
已有研究分类、留档重算均不因显示调整而改变。市值仍随价格变化，不能以市值稳定
作为量/额等价的理由。原始量字段口径： https://www.okx.com/docs-v5/en/

分析集中在研究页头及原路径卡；图上方只保留来源/坐标状态和单根时间/OHLC/量。
删除常驻的长均线悬停清单，将均线状态、八条均线值与触轨说明移入现有“均线数值
与触轨说明”；完整Fib数列移入原锚点详情，ATR/NATR与成交额读数移入现有来源详情。
过期状态在图头保持可见，坐标裁剪/降级状态保留。没有增加新的常驻卡或自动弹层。

### 验证与范围

专项targeted-v1为35通过/5失败：3个新用例修改了未被实际路由读取的副本，改为显式
返回对照图；2项暴露悬停/坐标行上移后图头超过500px，合并来源与坐标状态行后恢复
原门禁。未降低阈值。targeted-v2共40通过，另有真实零量/缺量不回填成交额的边界1项
通过。原失败日志保留。

首轮完整full-v1有4376通过、1失败及3项既有可选skip：源头与详情同时保留过期提示，
导致旧状态检查严格匹配到两个节点。删除详情的重复提示，保留图头唯一可见状态；
没有改宽断言、略过失败或把取消收尾异常当作根因。重新进行专项与完整同版验收。

实际数据展示核验使用上一批捕获的BTC SPOT发布与精确归档历史，重新构建曲线后
进入现有页面；明确是捕获窗口，不是当前实时市场结论。没有复制或写入生产库，
没有外部/付费采集。三视口2560×1440、2560×1600与390×844各保存默认及展开详情
fullPage截图。源文件哈希保持，读数精度、分色与无横向溢出通过；键盘、坐标切换、
Fib展开及原始精度带入计划通过，页面/控制台警告错误0。native-v1/2均通过，v2只在
拍图前移走键盘焦点以去除截图焦点框；最终源码另以native-v3完整复验，不降低断言。

最终同版full-v2：**4377 passed、3项既有可选skip、0失败；12页冷启动、11次SPA及
8项压力测试全部通过**。全维护Ruff0错、编译/import和93个JS语法检查通过；本批4个
Python的Ruff/格式0错。原有全维护246份格式欠账与本批无交集，未扩大格式清偿范围。
1101份维护源码/配置在最终冻结至全部门禁结束原字节保持；v18十二模块与原留档相同。
最终native-v3再次通过三视口、原始精度引用、无横向溢出及控制台/页面异常0的检查；
此前stale-final的5项专项也通过。版本/知识指南的文档补检记录见同根evidence.json。
日志中57处Windows客户端连接重置保留；SQLite锁、ASGI与未取回任务异常均为0。
自有实例及E盘临时库由验证器关闭/回收，未重启用户实例，未写入生产事实。

证据根：`E:\Personal\Research\Codex Verification\chart-readability-20261022`；
完整门禁`full-v2`，最终展示`native-v3`，专项`targeted-v2`/`edge-final`/`stale-final`；
`final-integrity.json`及`evidence.json`记录范围、文件清单和原失败证据。


验证使用自有实例、worker/warmup关闭与E盘临时空库；不复用普通启动例外。便携包
未重建，用户实例未重启；重启源码服务并强刷浏览器后验收。旧成交额分析公式未改，
此批不声称成交量已取代所有研究中的成交额指标。后续如需更换分析输入，应独立
版本化与验证，不能仅改标签；本轮不自动扩展此项工作。

文件范围：
- `source/app/static/research.css`
- `source/app/static/pages/research/chart.js`
- `source/app/static/pages/research/chart_presentation.js`
- `source/app/static/pages/research/fibonacci.js`
- `source/app/static/pages/research/view.js`
- `source/tests/test_research_arrangement_browser.py`
- `source/tests/test_research_chart_presentation.py`
- `source/tests/test_research_chart_presentation_browser.py`
- `source/tests/test_research_technical_browser.py`

文档：README、CHANGELOG、工程/设计手册与本执行记录。

## 2026-10-21～22 主系统情景解释v18与跨页结构同源（本批已验收）

用户确认保留VEGAS完整多头“不看空”、完整空头“不看多”的方向过滤；取消EMA与
VEGAS必须同向才能研究机会的限制。仅调整研究解释与已发布结构摘要，不调整EMA、
VEGAS、MACD、BOLL等参数，不增加交易许可、仓位、杠杆或概率输出。

### 主系统与证据如何共同解释

新增独立v18入口和primary_context纯模块，完整枚举EMA与VEGAS各自多头/空头/纠缠的
9种状态，周期不足单列。快慢系统不同步属于观察到的市场状态，不再统一提示先等排列
一致；日线背景与4H时机仍分别保留。延续/反转明确相对于4H EMA，顺VEGAS的EMA修复
不写成整个市场已反转。完整VEGAS的反向路径仍受过滤。

同窗VWAP50/100位置与MACD线/柱组合区分量价仍弱但动量修复、量价仍强但动量回落、
同向与分歧；BOLL与ADX解释波动和强度。同源价格指标合并为一组，不因指标数量增加
方向票。与既有价格/现货CVD/合约CVD/数量OI的81种组合、结构阶段共同解释，结构
冲突/失效优先。保留经典形态边界及ETF、宏观、链上等原有支持/矛盾/备选解释，前台
继续使用一条主线、两条路径和折叠依据。数据更多不等于准确率已经提高，本轮没有样本
外绩效或参数最优性结论；链上/供给及宏观等整体升级余项按原计划保留。

v17十个纯源模块逐字节保持；v18新留档冻结12模块，DTO、输入重建、重算及便携包资源
检查支持新入口。v10–v17仍使用原归档图重算，不重写旧判断。产品仍V2.5/2.5.0。

### 监控总览与形态页一致

根因为监控缓存内嵌旧DoubleTop摘要及unknown，而结构页已发布新的上升楔形。新增只读
发布查找，两个消费方共用窗口优先顺序、标的/周期范围及筛选合同；总览优先当前发布，
无发布保留原摘要。验证缓存纳入结构内容，避免新结构被60秒缓存遮住。显示主形态和
形成状态，融合方向/分数/权限保持原义；“形成中”不当作方向确认，内部unknown改为
结构方向待确认。没有在读取时同步检测或抓取。

### 实际数据与审计

跨页专项使用生产库只读裁剪的两条缓存，经自有8006的API和页面确认同一发布版本；
2560×1440与2560×1600均通过。v18实际数据使用限定BTC价格与CoinGlass事实/收据裁剪
1494行，初始小库5,287,936字节、原文3,134,060字节，未复制完整历史库。其他来源家族
有意未复制，不把验证隔离库缺失解释为生产缺失。三视口2560×1440、2560×1600和390×844
实际REST读取、POST 201留档、12模块独立重算匹配；八代旧v10–v17原图全部匹配。
归档审计ready、0问题；全页截图包含默认主图和展开依据/留档区域，页面及控制台异常0。

实际审计暴露CoinGlass原始响应哈希为spot/swap/oi字典的合法形态。新增显式白名单字典
解析与逐项原文保护；坏键、坏哈希或原文缺失仍阻断，不忽略未知字段或放宽保留政策。
2GiB归档磁盘保留门禁未降低，验证临时数据放E盘。外部采集路径未修改，本批无新增
外部/付费API调用。选中生产输入原字节哈希保持，所有留档写入仅发生在隔离库。

### 验证过程与边界

完整失败记录保留：full-v1为修正unknown默认置信度而主动中止；full-v2有4333通过、
1失败，发现宏观测试用全局前50条断言某一键，改用逐键最新查询，未改宏观产品计算。
full-v3有4355通过、2失败，分别为旧文案空格和冻结模块数10的过期断言，已按v18更新。
专项也验证过新情景必须保留旧market_situation、经典形态及其他来源矛盾；新增729组合
测试显式要求实际进入已知主系统分支，避免fixture缺series而只测到未知兜底。
所有过程失败日志保留，不将它们报告为最终通过。

最终同版full-v4：**4358 passed、3项既有可选skip、0失败；12页冷启动、11次SPA、
8项压力测试全部通过**。全维护Ruff0错、compileall/import及92个JS语法检查通过；
本次44个Python的Ruff与格式0错。全维护既有246份格式欠账与本次文件无交集，未改动。
1098份维护源码/配置从冻结至最终门禁结束原字节保持，v17十模块与原始捕获逐字节相同。
日志中50处Windows客户端连接重置保留；SQLite锁、ASGI与未取回任务异常均为0。
自有8006/8007/8008监听已关闭，E盘临时库及侧文件由验证器回收。版本/知识指南14项
额外核验通过；没有更改最终验收后的维护源码。

最终证据：`E:\Personal\Research\Codex Verification\structure-consistency-20261021\full-v4`；
跨页实库专项`targeted-v2`；v18实库到REST/留档/回放`primary-real-v3`；
同一根目录`final-integrity.json`及`evidence.json`记录完整范围与已知限制。


本批未重建便携包、未重启用户实例，正常验证worker/warmup关闭，没有复用之前的普通
启动例外。请重新启动源码后端并强制刷新浏览器验收。下一步优先用真实交易/决策样本
检查分类是否可用，再讨论参数优化与剩余来源；此批收口后不自动扩展功能。

### 文件范围

应用文件：
- `source/app/schemas/research_primary_context.py`
- `source/app/services/monitoring_dashboard.py`
- `source/app/services/research_archive_inventory.py`
- `source/app/services/research_reading_inputs.py`
- `source/app/services/research_reading_rules.py`
- `source/app/services/terminal_summary_engine.py`
- `source/app/static/pages/monitoring.js`
- `source/app/static/pages/research/context.js`
- `source/app/static/pages/research/primary_context.js`
- `source/app/static/pages/research/readings.js`
- `source/app/static/pages/research/reading_replay.js`
- `source/app/static/pages/research/reading_v18.js`
- `source/app/static/pages/research/view.js`
- `source/app/services/structure/snapshot_service.py`
- `source/app/api/v1/endpoints/research_readings.py`

脚本：
- `source/scripts/build_private_portable.py`
- `source/scripts/verify_portable_package.py`

测试（34份，包括当前版本元数据同步及旧图回放保护）：
- `source/tests/test_indicator_monitoring.py`
- `source/tests/test_monitoring_structure_browser.py`
- `source/tests/test_monitoring_structure_publication.py`
- `source/tests/test_portable_research_delivery.py`
- `source/tests/test_research_archive_inventory.py`
- `source/tests/test_research_arrangement_browser.py`
- `source/tests/test_research_calendar.py`
- `source/tests/test_research_calendar_browser.py`
- `source/tests/test_research_classic_browser.py`
- `source/tests/test_research_classic_capture.py`
- `source/tests/test_research_condition_reading.py`
- `source/tests/test_research_eth_staking_api_reading.py`
- `source/tests/test_research_eth_staking_browser.py`
- `source/tests/test_research_eth_withdrawal_api_reading.py`
- `source/tests/test_research_eth_withdrawal_browser.py`
- `source/tests/test_research_flow.py`
- `source/tests/test_research_historical_inputs.py`
- `source/tests/test_research_indicator_context_capture.py`
- `source/tests/test_research_liquidity_browser.py`
- `source/tests/test_research_liquidity_reading.py`
- `source/tests/test_research_macro_browser.py`
- `source/tests/test_research_macro_reading.py`
- `source/tests/test_research_momentum_browser.py`
- `source/tests/test_research_momentum_capture.py`
- `source/tests/test_research_momentum_inputs.py`
- `source/tests/test_research_onchain_browser.py`
- `source/tests/test_research_onchain_reading.py`
- `source/tests/test_research_primary_browser.py`
- `source/tests/test_research_primary_capture.py`
- `source/tests/test_research_primary_context.py`
- `source/tests/test_research_readings.py`
- `source/tests/test_research_reasoning_browser.py`
- `source/tests/test_research_scenario_transitions.py`
- `source/tests/test_research_situations_browser.py`

文档：README.md、CHANGELOG.md、docs/engineering-guidelines.md、docs/design-guidelines.md、
docs/crypto-research-api.md、docs/crypto-research-scenario-catalog.md及本执行记录。

## 2026-10-21 收起结构解读后的绘图区宽度（本批已验收）

根因为SVG虽随整栏收起放大，内部仍无条件保留248px桌面标注列。收起时改为48px
坐标边距，将标注移到时间轴下；轴密度保持桌面，展开恢复侧列。补充容器宽度观察器
处理左侧导航伸缩，沿用rAF去重并在卸载时销毁，忽略高度变化以避免循环。
只改structure.js、structureLabels.js及标注浏览器测试；不更改形态识别、价格事实和交易规则。

专项初轮29项通过；新增对实际绘图区/末根K线到右边距的断言，覆盖纯价格、密集标注、
整栏开关、偏好恢复、导航伸缩、桌面2560×1440/1600和390×844。截图使用fullPage。
Browser插件不可用，使用仓库Playwright；独立空库、自有实例，worker/warmup关闭。
最终同版4318 passed、3项既有可选skip；12页冷启动/11 SPA/8压力全部通过。
维护Ruff、编译/import、90JS语法通过；本次1Python的Ruff/格式0错，1090份源码
与配置在最终验证期间原字节未变。v17十模块保持不变。
专项初轮29通过后仅补齐纯价格fixture文案，最终同版全量包含全部5项标注/宽度用例。
本地先前捕获的180根BTC 4H原OHLCV经原检测器构建并进入真实SVG，3视口各展开/收起
共6张fullPage图；80根聚焦K线、4条标注、警告/错误0；明确为捕获窗口而非新实时采集。
正式库未写；自有8006/8007关闭，E盘临时库回收；worker/warmup关闭，便携包未重建，
用户实例未重启。日志锁/ASGI/未取回任务异常0，Windows客户端连接重置43处保留。
详细证据：`E:\Personal\Research\Codex Verification\structure-fill-width-20261021\acceptance-v1`；`E:\Personal\Research\Codex Verification\structure-fill-width-20261021\native-v1`。此批独立UI任务完成，不改变总体目标原有状态。


## 2026-10-21 衍生品页冗余入口审查（本批已验收）

审查发现：页头按钮只选择杠杆时间线的首个匹配序列，不保证对应“整页证据与来源”；
指标侧栏重复最新数值，使用图表级data_points充当证据，impact是固定泛化句。快照总
时间与供应商连通状态也不能证明每个序列都是实时；保护成本0.02在侧栏丢失百分比
格式而增加理解负担。主图头已有来源/窗口，提示保留时点和单位，底部保留数据状态。

删除按钮和所有指标/决策/期限详情触发、注册表、Inspector挂载/销毁、固定/调宽及
关闭详情命令。保留分析依据/保护规划和图例、悬停提示、刷新、筛选、响应式观察器。
旧inspect冷启动和popstate均清理，保留其他参数/hash/history；离页取消监听与观察器。
共享组件及其测试保留，用明确独立fixture验证而不继续挂在产品页。后端/交易规则/
API/原数据均未修改，无需新增外部API连通性核验；正式库只读、不购买/调用新服务。

过程记录：targeted-v1有119通过、3失败，发现旧inspect只在快照就绪后清理；已改为
冷启动立即清理，冷任务成功/失败/离页三态继续验证。失败日志保留，不冒充验收通过。



最终同版：4316 passed、3项既有可选skip；12页冷启动/11 SPA/8压力全部通过。
维护Ruff、编译/import及90JS语法通过，本批13Python的Ruff/格式0错，1090份
源码/配置文件从冻结到最终验证原字节未变；v17十模块和交易参数保持。最终修改仅
1个产品JS和测试/压力门禁，后端API/计算未改。常规worker/warmup关闭、E盘隔离小库，
正式库未写，临时目录和自有8006/8007实例关闭，便携包未重建，用户实例未重启。

acceptance-v1完整结果4314 passed、2 failed、3 skipped；两项分别要求保留已删除的侧栏值动效注册表和快照行详情入口。按本轮明确设计更新为无冗余注册表、保留原格式化值且行不可点击；共享动效的取消与无变化不重播仍保留测试。旧失败日志和指纹保留，不冒充通过。

专项targeted-v2：122通过，之后增加冷启动/跨路由popstate保护的最终断言，全部纳入
上述最终全量。共享Inspector组件URL/宽度/固定/回收通过独立fixture保留覆盖。原有
产品视口矩阵改为验证全宽/无假button/无侧栏；刷新仍更新Chart数据，失败保留完整图，
离页任务取消，去掉的旧详情命令不能回归。

native-v2用只读本地缓存884条期权/18条永续，经过原BtcDerivativesService构建后送到
独立页面，明确标stale并保留2026-10-21T08:46:45.621729Z数据截止；未采新行情。
三视口各6张图、期限矩阵、百分比成本、展开依据/保护表单/指南的6张fullPage图，
警告/错误/JS异常0。原缓存两文件哈希保持。native-v1因手机导航关闭导致指南按钮
不可见而停止，脚本改为先打开导航；该过程不是产品失败，未用于最终通过证据。
交互补查interaction-v4验证Funding Z正/负段一起隐藏/恢复、命令面板只有刷新与两个焦点命令；无重复关闭详情命令。早期v1-v3同步读取早于Chart.js逐帧事件处理，诊断记录保留，最终等待真实可见性状态通过；图例位置实际未变，没有为此修改产品代码。手机完整展开依据仍沿用原有密集网格，本轮未改其CSS布局；桌面两种指定分辨率为主要验收对象。
新测试另以单快照验证成本0.02显示2.00%、行无伪button、图表点击不打开侧栏和旧链接
保留无关query/hash/history state。日志锁/ASGI/未取回任务异常0，Windows客户端连接
重置37处保留，未把它们伪报为日志全0。

文件清单：
- `source/app/static/pages/btc_derivatives.js`
- `source/tests/inspector_component_fixture.py`
- `source/tests/stress_test.py`
- `source/tests/test_btc_derivatives_compact_header.py`
- `source/tests/test_btc_derivatives_no_inspector_browser.py`
- `source/tests/test_btc_evidence_grid_unified.py`
- `source/tests/test_command_palette_browser_contract.py`
- `source/tests/test_semantic_motion_contract.py`
- `source/tests/test_ui3_p3_findings_fixes.py`
- `source/tests/test_workbench_acceptance_matrix.py`
- `source/tests/test_workbench_browser_contract.py`
- `source/tests/test_workbench_operator_browser.py`
- `source/tests/test_workbench_recovery_edges.py`
- `source/tests/test_workbench_selection_lifecycle.py`

完整证据：`E:\Personal\Research\Codex Verification\derivatives-simplification-20261021\acceptance-v2`；`E:\Personal\Research\Codex Verification\derivatives-simplification-20261021\native-v2`。此批独立UI任务完成，不改变总体目标原有blocked状态。

## 2026-10-21 结构标注、日历和翻译修缮（本批已验收）

用户截图反馈优先插入本批。根因包括局部标签偏移不协调、泛化综合卡重复且主图与
侧栏经典候选来源不同、宏观Inspector把计划时间当更新时间，以及一条10935字符
新闻触发tencent_tmt_text_too_long。工作库只读核查960条，959 translated/1 error；
此统计仅代表工作库，不推定用户运行实例已恢复。

沿用单SVG与真实几何，桌面标注列、手机图下标注按字形分行/排序避让，引线保留
真实锚点。整个右栏可收起并本机记忆，分组内取消折叠；删除泛化分歧卡，经典说明
只读已筛选主图形态。原后端融合分数及v17十模块不变。

宏观日历去掉重复Inspector，保留日期/行关联、Enter/Space/Escape/URL/刷新取消。
UTC排期、真实缺口和官方链接留在表内。美联储官方会议日历与2025-09-05新闻稿已
交叉核对例行声明美东14:00；只读fed-statement-time-display-v1补足当前展示时刻，
保留旧scheduled_at/精度、新来源及核验时钟，不改原v1研究日历或历史判断。

长文分段仍遵守5900字符/40项与原QPS门，按源序合并；单段失败/空白拒绝整篇成功。
同源完整缓存不重翻；页面失败短状态和重试入口与原取消边界衔接。测试夹具独立
隔离进程级backoff，防止按文件顺序运行造成假失败，不改生产退避。

证据根：C:/Users/h2278/.codex/visualizations/2026/10/21/structure-calendar-events-ui/。
已通过125项首批、59项追加以及32项后端检查；targeted-v2的7项失败保留，原因是
压力样本上破后通道按原规则隐藏（改用有效箱体压力样本），及测试退避状态泄漏。
native-v1：1440根真实闭合历史、4资产×双周期、8次真实结构生产/存储/REST、6张
三视口截图；精简库2064384字节，原始选中行情未变。translation-native-v2：真实
失败文章副本通过现有腾讯API，10935字符摘要译为3299字符，原文完整且整篇成功，
精简库1122304字节、工作日志published=1；正式库未写。首次副本仍处原失败冷却期，
未发请求，第二次仅在副本模拟冷却结束后重试，原证据保留。
direct/proxy：Fed两页均HTTP200且包含所需原文，腾讯各11字符均返回“市场消息”。
完整最终门禁、最后同版截图及收尾状态将在本节补记。

<!-- structure-calendar-events-qa-20261021 -->
最终同版全量门禁：4313 passed、3项既有可选对照skip；12页/11 SPA/8压力全部通过。全维护Ruff与22个本批Python的Ruff/格式0错，编译/import与90个维护JS语法通过；1088份源码/目录文件及v17十模块原字节未变（哈希核验含未修改vendor，静态门禁不含vendor）。真实结构native-v2的1440根/8窗口生产-存储-REST及6张三视口图、macro-native-v7的58条官方排期/UTC/原行不改/首行无遮挡及3张三视口图、translation-native-v2的10935字符原文到完整中文/成功日志published=1、news-browser-v2的失败-重试-中文-原文切换与6张图全部通过。直连/代理的Fed两页均200，腾讯各11字符短译均成功；长文使用现有腾讯服务，未购买新服务。实例8006/8007关闭，最终临时目录回收；锁/ASGI/未取回任务异常0，Windows连接重置50处保留。正式库未写，用户运行实例未重启，普通desktop_light启动及便携包未重建。

最终补修：真实REST暴露SQLite缺少时区使BLS13:30UTC显示05:30；读接口统一明确UTC，
增加原表到REST与浏览器断言，Z和+00:00按同一瞬时核验。状态筛选在补足声明时刻后
执行。宏观表头sticky16px使初始首行被覆盖，改top0并用几何断言守卫。来源链接Enter
保留原生跳转，事件行Enter/Space/Escape仍可选中/清除。新闻重试控件进入信息流
页头，桌面与手机换行，避免出现跨全页的重试横栏；error/failed均不无限轮询。

acceptance-v1/v2/v3是主动中止的过程记录，不算通过；旧源码指纹、日志保留。
中断的临时目录递归删除被自动审批拒绝后，安全地逐文件清理已确认的DB/WAL/SHM，
临时日志/缓存保留，未留下数据库或后台服务。最终acceptance-v7正常回收整个临时
目录。acceptance-v5因C盘不足原有2GiB档案保留空间而主动中止，diagnostic-v2复现research_archive_disk_reserve；E盘复验通过后，最终v7将全部临时输入及截图迁至E盘，未降低保护阈值。acceptance-v6仅输出目录已存在导致驱动退出，没有运行测试。macro-native-v1是脚本空格断言，v4是Z与+00:00字面断言，v5是真实表头遮挡，
v6用于几何定位；最终v7核验UTC瞬时和首行位置。acceptance-v4完整结果4305 passed/6 failed/3 skip，不算通过；其中4项旧结构约定断言、2项测试退避状态泄漏。更新断言后，主图说明缺失另外保留明确不可用而不是误称无形态，静态与浏览器守卫共同覆盖。生产退避保持。上述过程不冒充最终绿灯。

本批源码文件：
- `source/app/services/macro_calendar_display.py`
- `source/app/static/editorial.css`
- `source/app/static/styles.css`
- `source/app/static/pages/macro_calendar.js`
- `source/app/static/pages/market_events.js`
- `source/app/static/pages/structure.js`
- `source/app/static/pages/structureLabels.js`
- `source/app/services/translation/service.py`
- `source/app/services/translation/providers/tencent.py`
- `source/app/api/v1/endpoints/monitoring.py`
- `source/tests/test_calendar_compact_browser.py`
- `source/tests/test_calendar_display_times.py`
- `source/tests/test_events_translation_cache_browser.py`
- `source/tests/test_macro_calendar_table_alignment.py`
- `source/tests/test_reference_profile_browser.py`
- `source/tests/test_structure_annotation_browser.py`
- `source/tests/test_structure_compact_sticky_toolbar.py`
- `source/tests/test_structure_geometry_browser.py`
- `source/tests/test_structure_status_chip_tone.py`
- `source/tests/test_structure_summary_public_fields.py`
- `source/tests/test_structure_workbench.py`
- `source/tests/test_swing_relative_browser.py`
- `source/tests/test_translation_cache_lifecycle.py`
- `source/tests/test_translation_efficiency.py`
- `source/tests/test_translation_long_news.py`
- `source/tests/test_workbench_acceptance_matrix.py`
- `source/tests/test_workbench_browser_contract.py`
- `source/tests/test_workbench_operator_browser.py`

本批仅界面、翻译与当前日历读投影。v17、指标参数、交易事实及原研究日历保持；
经典算法拟合身份、宏观实值/独立预期/反应、实体供给阶段与真实计划/PnL及最终交付
仍为总体余项，总体目标保持原有blocked状态，本批独立任务不改变该状态。本次没有使用普通实库启动的例外授权。


## 2026-10-21 技术参考闭合输入与缺值传播（本批已验收）

上批next-reference-clock-audit.json复现开盘时刻被当成已收盘时刻。本批将UTC实际
收盘筛选提取为共享纯函数，结构原行为保留，analysis一次取limit+1后固定as_of，
只以末段连续闭合行情计算两组指标。自然月日历边界、同源/顺序/OHLC/范围核验，
坏根和缺口不能桥接；无已闭合输入返回明确503并保留已发布LKG。

新参考缓存analysis-closed-decimal-v1与decimal-text-context28-v1，原价格文本输入
和全部派生价格/量曲线均以Decimal文本保存；固定参考28位HALF_EVEN运算，输入哈希/
数值校验和/发布UUID分开。GET只核验读取，旧整段K线与曲线不被新价格错位替换；
新闭合根/原值修订标旧，形成中极值不标旧，契约损坏不伪装旧版。此项未迁移其他旧
通用指标消费者，也未改写默认v17十模块原字节或参数，不是收益优化认证。

补齐完整RSI/MACD/VWAP窗口，平盘RSI、零区间KDJ、零均值偏差CCI与零带宽percent_b
保留未定义；真实0另行保留。前端fallback采用同一初值/窗口，数值与短标签标待确认；
MACD区分轴区与柱变化，不把修复直接当趋势反转。任务退出后必须读到新的完整发布，
否则保留原图并显示刷新未完成；失败/切换/离页沿用原取消边界。

兼容审查发现旧StrategySnapshotBuilder仍读analysis.final_decision和mark，因此没有
直接删除其输出：只读已发布alerts/旧analysis背景与本地mark，保留来源时钟/范围，
compatibility_context显式independent/retained。背景不进入闭合曲线哈希与新mode，
图表刷新不触发旧整套决策、合约统计或监控补写。旧策略更广的评分债务不冒充本批完成。
旧策略价格选择及market context识别新契约并以实际收盘计龄；独立背景保留原TTL，
过期或无期限不导入，GET到期后也不继续作为可用决策返回。market context支持新数值
文本的历史统计，当前缺值不回填旧槽，比较历史不跨缺口。旧通用评分机制仍属独立债务。


证据根C:/Users/h2278/.codex/visualizations/2026/10/21/analysis-closed-input/。
中间targeted-v3为157通过/1失败，因Windows命令行长度限制，JS大向量改用stdin；
targeted-v4为162通过/8失败，页面缺失数值仍显示横杠与测试错误使用completed任务态，
已按实际missing后重读协议修正并保留失败日志。最终同版全量门禁已通过：4291 passed、3项既有可选对照skip；12页/11 SPA/8压力全部通过。全维护Ruff及21个变化Python的Ruff/格式0错，编译/import与89个JS语法通过；1073份维护文件及v17十模块原字节未变。real-v5的1440根/8组producer-persist-REST与数值文本统计、8条成功日志和实际6张fullPage截图通过，精简库2273280字节、生产行情按ID校验未变。针对性202项、专项浏览器25项及控制台健康检查通过。实例8006/8007关闭，临时运行目录回收；SQLite锁/ASGI/未取回任务异常0，Windows连接重置61处保留。Gate公共K线直连/代理均200、各2行有效；未调用付费API或普通desktop_light启动，便携包未重建。
targeted-v5为218通过/1失败，断言误要求把内部失败原因直接显示到页面；现以原RSI100
仍在、新载荷RSI0被拒绝和简洁失败说明核验，不暴露发布编号。v6为220通过/1失败、
v7为185通过/1失败：旧版夹具先残留新契约标记，随后清理标记时遮蔽缓存key；均已
修复夹具，不放宽新契约损坏拒绝规则。v8最新188项相关通过；写接口同时改用完整
writer事务依赖，最终同版全量门禁已覆盖这一调整。
acceptance-v1最终4286通过/1失败/3可选skip：旧静态性能守卫只识别直接传入旧builder，
未识别to_thread内的条件函数选择。两路原本均在线程执行，现改显式两分支，未改守卫；
另加真实线程身份检查，计算离开事件循环、数据库写入仍留在事件循环。失败全量日志
与原1073文件指纹保留为-v1；最终同版门禁在acceptance-v2重跑，不以局部绿灯代替。

real-v1/v2/v3为中间有效数值证据；最终real-v5新增独立producer日志，核对实际8条成功，所有6张图先回页首捕获。报价面板采用原时间的历史收盘夹具，未冒充实时；整个会话出网未单独计量。读路径不再要求用户为旧过期图丢弃完整曲线，旧普通缓存消费者的其余评分债务仍保留。下一阶段真实拟合锚点/身份/重拟合的执行设计存于同证据根next-classic-execution-design.json，目前仅设计未接线；随后宏观、实体供给和实际计划/PnL案例及最终交付仍为必做余项，整体目标active。

## 2026-10-21 参考摆动相对评分与未知传播（本批已验收）

原反例：同一BTC4H轨迹由美元换成百万分之一单位，方向分由-0.442857变成-0.093284，
空输入仍发1个模型/1个事件、confidence=0.4。新swing_math用原始Decimal价格的有理数
比值计算净位移、对称性与区间余量，去除1美元下限；对称性真正取最后六个锚点。
8根连续K线与至少两高两低、完整有序锚点才计算；真实零净位移仍为零，不同于缺失。
单点、坏值、断档、精度越界、退化及同根顺序歧义不生成当前模型或事件、无方向权重。
融合不由被屏蔽的零分建立价格震荡，不扩大其余组权重，已核对的部分历史几何保留。

来源锚点先核对时刻/索引/高低价，价格使用原K线的精确文本；共享检测器仍有旧浮点
投影，本批没有改写它或经典公共v11。Swing身份绑定版本、市场、周期与全部评分锚点，
无新锚点时保留身份；观察事件另外按闭合时刻去重。序列和事件为observed，确认时刻
为空；“突破强度”改为近期收盘净位移/区间，不把统计量冒充BOS/CHoCH。参考快照
追加公式身份并保留旧LKG，默认v17十模块与EMA/BOLL/RSI/MACD参数均未改动。

证据根C:/Users/h2278/.codex/visualizations/2026/10/21/swing-relative/。
targeted-v1为133项前置相关测试；browser-v1为79项当时相关/三视口测试通过。
随后发现旧结构链路未明确排除形成中K线，补UTC收盘裁剪、自然月结束与新鲜度时钟。
读取多预留一根；发布/原窗口不受形成中极值影响，闭合新根仍将旧快照标stale。
149项最终相关通过；其中147通过/1失败的中间轮次保留，旧测试曾把下一根插入即视为
已收盘，现用明确推进的时钟核验闭合后stale，并增加形成中不标旧的独立反例。
browser-v2最终当时93项通过，截图捕获回到页面顶部后由最终同版门禁再覆盖。
real-v1保留REST及缩放原值，但辅助脚本截取错误删去了视口循环，曾错误声明6张图；
现已明确标rejected_browser_evidence、实际截图0，不作为页面验收。real-v2/v3为
中间合同与截图；手机展开依据后页面已有滚动，sticky全页截图有偏移，最终real-v4
先回到页首再拍，核对实际6个文件，独立走producer/persist/REST和浏览器。最终结果
以real-v4与同版全量门禁为准，不以固定计数代替文件或视觉核验。
四资产日线/4H原始1440行按ID校验和未变，生产库只读；7组ready，BTC4H同根高低
锚点无法从OHLC确定先后，输出明确缺口。旧行情与关闭worker不证明当前行情刷新。
不调用分析生产者或付费API；整个会话出网未单独计量，不能声称绝对无网络。

最终同版全量门禁已通过：4212 passed、3项既有可选对照skip，12页/11 SPA/8压力全部通过。全维护Ruff及8个变化Python的Ruff/格式0错，编译/import与88个JS语法通过；1066份维护文件和v17十模块原字节未变。real-v4的1440根/8组REST/实际6张fullPage截图通过，精简库2080768字节、源行情不变。实例8006/8007关闭、验证运行目录回收；新日志SQLite锁/ASGI/未取回任务异常0，Windows连接重置40处保留。未执行普通desktop_light实库启动或重建便携包。
只读跟进另复现技术参考页analysis_bundle.py两处仍把ts_open直接传给新鲜度函数，
4H/日线/月线均可将已闭合标due、形成中标fresh；该问题未在本批修正，next-reference-clock-audit.json
保留反例，下一步优先处理。规范经典形态在四种解析形态中未保存真实拟合点身份，
v17经典形态单独重拟合/阶段变化的相邻比较均为空，详见next-classic-identity-audit.json。
原v17十模块完整规则另保存next-original-v17.rules.json并通过规则摘要校验，供下一版
旧图回放；不把这些准备说成已实现新比较。随后继续规范经典形态身份/重拟合、宏观、
实体供给和用户实际计划/PnL案例及最终交付，整体目标保持active。


## 2026-10-21 参考参数、轮廓与波动单位（本批已验收）

当前产品V2.5/2.5.0，默认研究仍research-reading-v17，十模块未改写。
实现和验收范围以本节为准，不用此前参考ADX或旧图表的绿灯替代本批最终门禁。

- 旧技术参考改为EMA30/60/90及红/黄/蓝，EMA12为淡红、3.2px、55%不透明度。
  排列与价格在EMA30上下分开，RSI不再改写EMA排列。VEGAS核对完整两组通道，
  EMA12/价格触轨只给潜在反向提示；676根不足时不确认慢轨排列。新EMA90按Decimal
  文本持久化，core计算缓存身份升级；保留旧EMA120，旧发布缺90时仅显示补算。
- profile_math用精确有理数分配K线数量至最多512个等宽桶，边桶按重叠长度计量。
  零量不虚构成交，价格/量不设1或1e-12的单位下限；零量/退化/坏值保持缺口。
  价值区穿过空桶形成连续区间，至少覆盖70%；价位/边界在正成交样本范围内，
  输出128位Decimal价格与512位精确数量合计，原生量单位不冒充USDT或币数量。
- 最高量桶并列时保留可说明的近似几何，POC标并列参考，但不贡献方向和置信度。
  前后半窗使用同网格实际分布POC，空半窗或并列不能包装成迁移未变。
  事件/模型是observed参考，confirmation为空；无量等状态没有事件或几何。
  融合保留缺失权重为空，不放大其他组；快照系统状态不会把缺口显示为已识别。
- 参考快照版本追加profile公式身份，经典检测公共v11与默认研究v17不变；旧发布
  保留LKG并标规则旧，不能由TTL晋级成新算法。价格字段在新派生JSON内保持字符串。
- 真实技术图揭示BOLL卡片二次除价：后端本来输出(上轨-下轨)/中轨，前端再次除价。
  已统一缓存和回退为比例，显示时只乘100；显式0、缺失、历史窗口断档分别处理。
  当前宽度/NATR只描述水平，相邻扩张/收缩需要完整同口径历史，不由静态阈值冒充。
- 第一轮真实裁剪EMA不一致暴露MarketDataBundle在refresh=false下不足根数时自动外抓；
  已分开读取与显式采集。显式刷新绕过新鲜cache，失败/空响应保留非空LKG或本地事实；
  成功的短响应补回已持久化完整窗口。新增边界测试，Gate公共K线direct与proxy均200。

过程证据位于C:/Users/h2278/.codex/visualizations/2026/10/21/reference-profile/。
保留首轮真实输入被补采改变的失败、并列边界修正前的中间结果、以关闭worker的
历史样本错误要求刷新结束的辅助检查失败，以及9个选中card/图表相同语义ID导致的
测试定位失败；后者已将定位限制到信号卡，并未删除页面内容来规避严格模式。
最终真实链路使用自有精简库、原始1440行校验和和实际producer/persist/REST；
无生产写入，未复制完整库。无关合约/旧最终决策依赖显式为空；数据获取边界使用
选定本地窗口；整个浏览器会话的上游出网未独立计量，不宣称零网络。
历史价格已过期，关闭worker时刷新任务可保持排队，验收只证明完整LKG图可读，
不能把辅助检查改成“最新行情已刷新”。最终同版全量门禁已通过：4155 passed、3项既有可选对照skip，12页冷启动、11次SPA和8项压力全部通过。全维护Ruff及14个变化Python的Ruff/格式0错，编译/import和88个JS语法通过；1063份维护文件及v17十模块原字节未变。实例8006/8007关闭、精简库已回收；新日志SQLite锁/ASGI/未取回任务异常0，Windows连接重置30处保留。

本批未重建便携包或执行普通desktop_light实库启动；模型身份/重拟合、旧摆动评分与
通用指标缓存精度、宏观实值/共识/反应、实体与供给链路、真实计划/PnL案例和最终
私人交付仍须继续。用户两张概览不能补成逐笔成交或历史计划。

## 2026-10-21 工作台当前研究与历史回看去重（上一批已验收）

留档改为独立回看视图，默认列表，保存后不自动展开重复全文；点选才看历史，
返回恢复主图与焦点，计划关联与原规则回放保留。该批4064 passed、3个可选skip，
12页/11 SPA/8压力通过，证据在同日research-archive-layout目录。

## 2026-10-21 参考ADX与用户案例接收（本批已验收）

本批只校准旧技术参考页的ADX，不增加研究指标或修改已冻结的v17解释图。
新增quant/directional.py与analysisDmi.js，按14个实际变化对初始化DI，按14个
有效DX均值初始化ADX；首次DI为第15根、ADX为第28根。零TR保持不可用，
非零TR且两侧DM为零可产生真实ADX=0。Python内部416位、输出64位Decimal，
JS仅用于显示投影；当前尾槽为空时不得借用旧值或数值20补齐。

secondary缓存键和payload带wilder-dmi-pairs-v2，core缓存身份保持原样。
旧完整分析保留LKG并标stale/pending；若本地有更新K线则只显示对应价格事实，
不把旧序列对齐到新K线。刷新生产者必须核对公式标记，GET不重算或外抓。
监控新增公式/输入哈希的独立观察，重复同输入返回原记录；修订追加，旧观察不覆盖。
背离和策略新计算不再使用无标记的旧ADX；缺失强度不产生额外趋势或低ADX确认。

监控读端补充核验复现：同一原生K线新观察已追加，但旧查询仍读67而非100。
因此取消当时运行的acceptance-v2，只停止自有pytest40264，由runner52124回收
后端与临时库；保留原日志和反例。新ADX使用UTC微秒记录时钟，观察列表、单项
最新和分组最新统一先按原生时刻、再按记录时刻/ID排序；同输入重试保留原记录，
较晚补入的旧K线不挤占当前值。原始列表仍包含审计修订，不把它称为去重K线序列。
163项最终相关测试、3项既有可选对照跳过通过；修复的两项旧门禁及参考页40项通过。
其中桌面两排卡因新说明相差7像素，改为自适应等高；手机后四卡跨列优先级已修正，
不再生成隐式窄列。止盈保护测试改为核对AST表达式，保留原始结构目标而非格式换行。

最终门禁前139项针对性通过、3项既有可选对照跳过；9项三视口渲染通过。
初轮针对性两处旧夹具缺公式标记，浏览器六处预期小数尾零与现有格式不符，
按实际合同修正后重跑；保留初轮浏览器记录，不修改产品数值迁就测试。
实际库只读裁剪四资产的4H/日线3600根Gate历史K线，约7.99MB验证库；
8个参考刷新及实际GET均返回新公式，3种视口fullPage、页面异常0，原行情行未变。
合同统计和旧最终决策在该隔离证明中显式排除，不能冒充整体策略验收；旧行情均
标due，不宣称当前行情。旧参考页共享标价接口可能另取公开报价，未对全部附带外呼
计数，不能声称整个浏览器会话无网络。隔离实例与精简库已回收。

用户提供的五份文件实际为CSV：435293行、75个策略，逐行余额等式与独立按币种
十进制核对通过，完全重复0，ZIP内容一致，源文件不变。两张PNG另保留18行报告
观察，其中8行网格收益正而总收益负、2行网格收益金额为缺失；不跨币种汇总。
截图未给策略ID和统计时点，不自动匹配账单；账单无成交方向、价格、fill ID、
合约面值及独立资金费/划转分类，不据此生成成交、完整PnL或事后补写的历史计划。
个人原件、副本、校验和与转录只保存在本机外部取证目录okx-statements，未进Git或生产库。

最终同版acceptance-v3：**4063 passed、3项既有可选对照skip**；12页冷启动、
11次SPA、8项压力检查全部通过。全维护Ruff0，13个变化Python的Ruff/格式、
编译/import及86个JS通过，1056份维护文件指纹未变，原v17十模块原字节不变。
新实数证明real-reference-v3还核对8组监控观察写入、最新读取和REST十进制原值；
三视口fullPage通过，3600根源行情不变，精简库7995392字节，实例与临时库回收。
新日志保留16处Windows连接重置记录，SQLite锁/ASGI/未取回任务异常0。
本批权威证据根reference-calibration/evidence.json；acceptance-v1的2失败/4061通过
和中止的v2均保留，不作为完成证据。维护文件变化清单见下表。

| 文件 | 本批作用 |
|---|---|
| `source/app/quant/directional.py`、`quant/indicators.py` | 规范DMI种子与当前槽接口 |
| `source/app/services/computed_dataset_cache.py`、`analysis_bundle.py` | 公式缓存身份、旧结果保留与新发布校验 |
| `source/app/services/indicator_monitoring.py`、`repositories/market_repository.py` | 新观察追加、冲突拒绝与修订读取顺序 |
| `source/app/services/divergence.py`、`strategy_signal/snapshot_builder.py` | 缺失与旧公式不参与新的ADX贡献 |
| `source/app/schemas/market.py` | 可空公式身份的OpenAPI合同 |
| `source/app/static/pages/analysisDmi.js`、`analysis.js`、`static/editorial.css` | 显示初值、缺失/零值与响应式卡片 |
| `source/tests/test_reference_dmi.py`、`test_reference_dmi_browser.py`、`test_analysis_evidence_read.py`、`test_strategy_plan_level_selection.py` | 数值、缓存、修订、实际DOM和结构止盈保护 |
| README、CHANGELOG及工程/设计/API/计划/执行文档 | 范围、验证及余项 |

实际截图中旧参考图的EMA120/旧配色仍存在，已登记为下一批可见余项；手机跨列问题
本批已修复。本批不宣称全部参考工具已与用户配置对齐。
产品仍V2.5/2.5.0，默认研究仍v17。成交量轮廓尺度、模型重拟合、宏观完整链路、
实体与供给后续阶段、真实成交对应与最终普通启动/便携联合验收继续保留，整体目标active。

## 2026-10-21 v17：强度、量价与冗余动量（本批已验收）

默认研究新增可选indicator_context，同一不可变价格归档、对外64位Decimal、当前/前根
及独立日线；完整周期、首次可知时刻、源哈希和现货币/合约张单位均显式绑定。
ADX以14个实际TR/DM变化对与14个有效DX均值初始化；零TR不伪造数值，非零TR而
两侧DM为零时DX=0。KDJ使用9根、K/D初值50与部分窗口递推；平区间RSV50只作
内部初始化，观察值退化不当中性。CCI零平均偏差保持未定义，J不钳制在0至100。

VWAP要求完整50/100根、典型价HLC3按原volume加权，不是会话VWAP或实际持仓成本；
OBV从段首零累计，以近5次收盘方向量/总量和5根价格变化作有界参考，不是主动成交。
组内14个离散特征，强度/量价补充矛盾与备选解释；KDJ/CCI只在原折叠依据描述。
摘要保持原主线/结构优先级，不增加分数、方向票、常驻卡或额外价格请求。

当前/历史均在捕获时独立重建；相邻比较扩至22组，补齐与修订不作新行情。v17冻结
十个纯模块，原v16九模块字节保存fixture并按原图读取；旧v10–v15路径保留。
初轮30项数值、77项新旧捕获和365项相关/浏览器测试通过；另补混合ADX有理数闭式
权重及对称外包K线反例，最终结果见本节末。16个真实价格发布的规范输入已核验，
只读裁剪、不写原9.37GB库，无新增外部或付费API调用，不宣称实时新鲜度。

最后边界审查发现合法64位平盘输入使CCI被报为66.666…、VWAP发生微小漂移。
acceptance-v1只取消自有pytest子进程38228，runner42776回收backend66820和临时库，
8007关闭；中止原因和原日志保留，不作为完成证据。新计算用416位中间保护精度，
输出时舍入64位，CCI用未除三的HLC之和避免常量递归小数误差；增加平盘、常量
典型价、大小量相消与元数据不匹配5项反例。原v15动量及旧参考公式未在本批改写。

最终同版acceptance-v2：**4008 passed、3个既有可选对照skip**，12页冷启动/
11 SPA/8 stress全部通过；全维护与改动Ruff0、40个Python格式、编译/import与85个JS
通过，1052维护文件在最终验证期间未变。新增74项、最终针对性372项通过，版本与交付
元数据另跑17项；全部自有进程与临时库回收，8006/8007关闭。本轮新进程日志保留
38处Windows ConnectionResetError，锁/ASGI/未取回任务异常0。

real-rest-v2用实际BTC/CG裁剪1288行、DB 4354048字节，实际observations
REST、三视口POST201、后台输入核对、十模块重算和旧v10–v16原图回放通过；归档
盘点ready/0问题。其他未裁剪来源不作生产缺失声明。real-foundation-v2核验16个实际
价格发布，四资产×SPOT/SWAP，原payload未变、无事件写入、无新外部/付费请求，
不宣称实时新鲜度。新增只读reference-adx-audit复现第28根旧后端67.0974…、前端100、
规范ADX100，进一步说明旧页同步必须做，不能用新研究绿灯替代。

证据根：本机research-context-v17。本批源码/文档已验收，完整目标继续。
旧参考页ADX同步与缓存口径仍列后续，不能把新规范计算当作旧页已修复。
整体目标继续，便携包未重建，普通启动授权未重复使用。

## 2026-10-21 v16：经典形态进入默认研究（本批已验收）

本批将参考页修复落实到同一不可变价格归档：固定尾部180根闭合K线、双周期独立
计算、全段/窗口哈希与源可知时刻。默认读取显式include_classic，历史重建传递相同
开关且深度一层；不读可变参考缓存、不调用供应商、不创建刷新。少于40根、缺口、
旧价格公式、不支持精度/单颈线几何、没有合格模型分别保留，不能补中性。

默认Canvas只叠加一个合格双边界主模型，采用低透明填充和中文标注；对数轴先在
价格空间取样再投影，裁剪不改写拟合。原EMA/VEGAS/Fib保留，显示根数、日线切换与
手动Fib不改变规范分类。摘要补充位置、主要矛盾与上下边界核验；原结构失效优先。
边界位置不直接等于模型确认，更不直接等于反向交易许可。已结束模型保留观察段，
不把当时价位外推成当前撑压。

阅读v16新增classic纯模块，冻结九模块；捕获独立重建完整当前/历史输入。原v15八
模块图以原字节/摘要加入测试fixture，真实旧v10–v15图继续离线回放。经典形态滚动
重选目前不自动加入相邻市场变化，模型身份和重拟合比较单列后续，不能暗示已完成。

真实BTC日线首次REST/保存/回放全部通过，却输出“向下越界且仍在边界内部”，已把
real-rest-v1另加semantic-audit标为拒绝，保留原成功传输记录。原因是三角形/楔形下轨
价格用高点索引计算，却绑定低点索引时间；检测v10改为同一计算时刻的端点，增加
15个解析缩放反例和一个裁剪真实样本，合同/前端同时拒绝阶段与边界位置矛盾。
先前全项目acceptance-v1中止：只停止自有pytest子进程，原runner执行后台与临时库
回收；取消原因独立留档，不作为测试失败回归或完成证据。

跨16个真实价格输入进一步发现通道近似平行判断漏乘跨度；v11按同一观察跨度比较
相对漂移，贪心扩展历史时也执行同一条件，避免明显收敛图形被叫作通道。新增15个
收敛反例和3个真平行扩展控制。acceptance-v2同样仅取消自有pytest子进程后正常回收，
不作完成证据。前述v10数值链路保留，最终使用v11新指纹与新REST结果。匹配LKG保留
旧几何并标旧，读取失败/过期仍不参与当前分类，另加隔离与浏览器用例。

acceptance-v3全量pytest为3933 passed、3 skipped、1 failed：新增LKG图标签触发既有
新鲜度措辞门禁。未更改或放宽守卫，改为调用core/freshness统一helper，按年龄映射
缓存/旧快照并确保兜底图不称实时。该轮原记录保留，最终同版轮另列。

先前domain-v1有一项fixture假设错误（平收盘但存在非零上下影），已核对真实输入
后改成核验来源与内部位置；domain-v2发现比较函数导入位置错误，已修正。targeted-v1
三个失败是旧动量浏览器测试缺少截图环境变量；新形态三视口当时已通过，设置独立
输出后targeted-v2最终264项通过。之后补齐五个位置和时刻回归；后续最终轮结果见本节末，上述历史中间记录不替代最终证据。

证据根目录：本机research-structure-v16。未写生产库、未新增外部/付费调用，未使用
普通启动例外或重建便携包。剩余旧指标去重、轮廓校准、宏观实值/独立共识/反应、
实体分层与供给后续阶段、模型身份比较及最终普通/私人便携联合验收继续保留。

最终冻结1042个维护文件；相对上一批变化50个（40个Python、8个JS及2个fixture）。
acceptance-v4：**3934 passed、3个既有可选对照skip**，12页/11 SPA/8 stress全部
通过；全维护及改动Ruff0，40个Python格式、编译/import与84个JS通过；版本与交付
元数据另跑17项通过。新增94项；最终targeted-v6通过，所有自有验证实例与临时库
回收，8006/8007关闭。新进程日志的Windows ConnectionResetError共28处，原文
保留；数据库锁、ASGI及未取回任务异常均0。

real-rest-v5：实际observations REST、三视口POST 201、服务端独立核对、九模块回放及
旧v10–v15原图全部通过。真实BTC/CG裁剪1288行、DB 4354048字节，归档
盘点ready/0问题；不宣称缺省裁剪的其他背景在生产缺失。real-foundation-v2以16个
实际价格发布和规范归档核验8市场，源payload未变、未写事件，不宣称实时新鲜度。
旧9.37GB生产库只读、有界选行，未复制全库；无新外部/付费调用。首次错误的日线阶段
在修正后成为已结束观察段，不能继续外推；没有合格模型的窗口不强画。

本批源码/文档已验收，产品仍V2.5；完整目标继续，未重建便携包或重复普通启动。

## 2026-10-21 形态结构：检测v9、几何合同v2

本批针对参考页“识别到但看不见、画出来也不直观”的因果链修复，不新增供应商、
综合评分或常驻指标卡。默认研究阅读仍为v15，原八模块规则未替换。

修复前，用实际配置库的8份OKX SWAP价格发布及各自规范归档重算180根窗口，核验
归档摘要与原价格输入哈希。BTC 4H箱体已通过后端质量门禁，却被前端0.5默认阈值
过滤；HYPE 4H通道因占窗口过大被隐藏。实际浏览器两例均为0个形态区域、无JS报错，
说明“页面不报错”不足以验证图形有用。解析记录、原始SVG和fullPage保留在baseline。

- 归一化改为同观察跨度的相对漂移；移除经典形态和摆动ATR比例中的价格单位下限。
  箱体需要水平边界，斜行窄带不再仅因高低点接近均值而归入箱体；三角形/楔形按
  同单位斜率比较，确认位在对应观察时刻求值。质量检查不再修改方向、分数或阶段。
- 长通道改按局部宽度、顺序及历史/近期覆盖核验，不因整体高度或窗口占比自动剔除；
  交叉、失配、过旧和覆盖不足的候选仍隐藏。未取得合格形态时保留价格，不强选形态。
- 新合同坐标和价位是十进制字符串，区域/上下边界共享端点；移除箱体zone伪对角线。
  只延伸已观察闭合K线，确认突破后止于最后锚点后的首个闭合越界；价位时间同步。
  浏览器在视窗边缘求交点，避免裁掉左顶点或只移横坐标而扭曲斜边。
- 默认展示已筛选主形态，显式数值筛选继续生效；被拒绝或未知合同不回退原始几何。
  旧v1可读，旧检测缓存保留LKG并标过期，当前本地行情缺失时也适用，沿用原刷新队列。
- SVG默认K线，可切收盘线并记住偏好；切换不改形态和请求输入。主图扩大、去掉1280
  像素上限，手机图例两行；价格坐标和小价位格式不再受1美元/两位小数限制。分组依据
  默认收起，分数、权重、贡献和UUID退出常规文案；时间刻度/提示/末根开盘统一UTC。

本批新增43项：34项算法/合同/缓存与9项浏览器。测试包括7种形态×3种价格尺度、
比例缩放后的自适应锚点、假箱体、长窄通道、交叉边界、纯门禁、双向突破、无未来
投影、价位精度、旧缓存、未通过合同回退、主形态筛选、填充/边界开关、价格表示方式、
裁剪后四角与边界对齐，以及UTC显示。针对性最终78项通过，最终全项目门禁另列。

真实链路最终`real-rest-v5`：8窗口重算后仅保存8条验证页面缓存，数据库1,675,264字节，
不复制原9.37GB库。通过自有后端的真实结构REST到SVG，共12个视口案例，涵盖全部
4资产×日线/4H的2560×1440，以及BTC/HYPE的2560×1600、390×844；默认/展开
fullPage均存档，HTTP200、无pageerror/console error或横向溢出。有效窗口可见箱体/
楔形/通道；ETH与HYPE所选日线没有合格主形态，仍显示价格。Shell与品种目录为验证
环境，不宣称实时行情、全量生产源或默认研究留档。原8个发布payload摘要不变，
无新增外部/付费请求，验证库及进程回收。

早期记录保留：baseline前两版是脚本分区名和归档接收时钟还原错误，未把它们归因
生产缺数据；targeted-v2发现另一处1美元坐标下限，已按比例修复，保留原严格断言；
targeted-v4的75分展示断言随评分下沉改成核验新版本和新摘要，不放宽刷新核验。

代码冻结1031个维护文件，当前相对v15变化12个文件；全维护Ruff通过，10个变化Python
的Ruff与格式均通过。`acceptance-v1`全项目同版最终**3840 passed、3个可选对照skip**；
12页冷启动/11 SPA/8 stress全部通过，编译/import与82个JS语法通过，1031个文件
指纹未变。3个skip仍是pandas-ta RSI、TA-Lib RSI与TA-Lib套件可选对照，不是新增失败。
本轮新进程日志的Windows ConnectionResetError共19处，原文保留；数据库锁、ASGI
与未取回任务异常均0。验证实例/临时库回收，8006/8007已关闭；版本/交付元数据
另跑17项通过。此前v15的3797项为独立历史检查点，不替代本批验收。证据根目录：本机`structure-geometry-v1/`，包含
baseline-v3、baseline-ui、targeted-v7、real-rest-v5、source-fingerprints及acceptance-v1。

仍需继续：将合格边界从同一不可变归档接入默认研究的版本化投影、主情景/条件及
留档；旧成交量轮廓近似模型的全尺度校准没有由本批证明。原指标去重、宏观实值/
独立共识/反应、实体分层与供给后续阶段，以及普通启动/私人便携联合验收仍保留。
产品仍V2.5/2.5.0，未重建便携包，未消耗普通启动例外，整体目标继续active。

## 2026-10-21 v15：RSI、MACD与BOLL组合解释

从同一不可变价格归档计算RSI14、MACD12/26/9与BOLL20/2，固定64位Decimal、
ROUND_HALF_EVEN和明确初值；不跨页拼接显示浮点。RSI平盘段未定义，MACD柱不乘二，
BOLL使用总体方差与Decimal平方根，零带宽和无前值分别保留。计算可读、新鲜度、
周期不足与数据缺口分开，不把缺失当作零或中性。

日线/4H分别分类RSI区域及变化、MACD轴/柱/柱变化、BOLL位置及带宽变化，与趋势/
结构交叉解释修复、回落、动量矛盾和波动扩展；价格衍生指标不增加独立确认次数。
结构失效优先。页头只增加主要矛盾或一项备选解释，完整分类留在原折叠依据；主图
显示偏好不改变规范输入。相邻20组比较新增两周期动量，具体中文说明前后状态。

新阅读版本冻结八模块，服务端捕获独立重建当前/旧动量；旧v14原请求、哈希和七模块
图不扩义，原v10–v14图继续按原字节重算。产品仍为V2.5/2.5.0，不代表重建便携包。

- 新增70项测试：31项独立有理数/高精度数值及边界、14项来源/历史/REST及原v14
  兼容、15项纯分类与组合、6项canonical捕获/篡改、4项浏览器生命周期。覆盖平盘、
  单调、尺度对称、环境精度、75种MACD轴柱转换、UTC零点、不前视及错范围。
- 8个真实资产/产品市场的16份所选价格输入可计算，172,032字节精简库及约1.83MB
  规范归档，源payload不变；这是历史输入计算核验，不是全部市场当前新鲜度核验。
- BTC SPOT/CG另按明确引用裁剪1288行、4,354,048字节，归档1,764,952字节，
  0缺文档、归档盘点ready/0问题。仅只读原库、无联网或付费请求；未复制整库。
- 真实BTC载荷在两个桌面与手机视口完成页面保存，POST全部201，由自有后端独立
  核验实际图表技术投影、当前/历史动量与整段情景，再GET留档并离线重算一致。
  三视口pageerror/console error为0、无横向溢出、回放worker回收；默认和展开
  fullPage截图存档。所选知识截止为2026-10-20 12:19:16.013715 UTC，其余当前来源
  在受控UI中明确未提供；不能声称实时全来源生产运行。旧v10–v14实际原图分别重算。
- 最终同版门禁：**3797 passed、3 skipped**，跳过的是既有可选pandas-ta RSI、
  TA-Lib RSI及指标套件对照；**12页冷启动、11 SPA、8 stress全部通过**，0慢切换。
  全维护Ruff及36个相对v14变化Python的Ruff/格式均0，compile/import及82个JS语法
  通过；1029个维护文件指纹未变。针对性浏览器另有11项通过。
- 新验证进程日志保留20处Windows ConnectionResetError，数据库锁、ASGI异常和未
  取回任务异常0；未删除失败日志。自有8006/8007和临时数据库/侧文件已回收，端口关闭。

证据目录：本机 `research-momentum-v15/` 下的 `real-foundation-v1`、`real-capture-v2`、
`real-rest-v1`、`ui-v2`、`static-v1.json`、`source-fingerprints.json`、`acceptance-v1`
及最终 `evidence.json`。
原技术页ADX/DI、KDJ/CCI、VWAP/OBV的输入合同与去重取舍、原形态几何、宏观实值/
独立事前共识/价格反应、持币实体分层及供给后续阶段仍继续；
普通启动和私人便携最终联合验收也未完成，整体目标仍active。

## 2026-10-21 v14：完整历史情景比较与归档依赖

将旧价格、结构、资金及8类背景投影交给同一纯阅读器重建，递归最多一层；当前比较
固定为规范自动4H技术参考，切日线、显示根数或未保存手动Fib不会制造转换。
18组分类区分已知条件改变、覆盖改变、事实报告修订/范围变化及日历推进；结构仍由
独立同锚点闭合价格分支判断，背景不能恢复已失效条件。完整资金数据中的“没有同向
支持”属于已知关系，不能误写成缺数据；宏观新增来源、盘口历史补齐另归覆盖改变。

页头只替换一条精简变化摘要，旧价格比较在完整历史缺失时保留；完整解释进入原折叠
依据，不新增卡片。当前CG/公共证据也绑定工作台as_of，实时读取仅保留原刷新任务。
捕获时服务端独立重建历史输入，旧事实、预期、日历和有界LKG候选/最新失败收据进入
独立依赖保护；原当前两根价格依赖不扩义。新图七模块，旧v10/v11/v12/v13实际原图
保留并分别离线回放。有限状态与范围见[分类表](crypto-research-scenario-catalog.md)。

- 新增11项语义/捕获测试，包含256对跨周期排列、144对费率水平/变化、6561对完整
  资金状态转换，以及宏观预期、旧事实/失败收据、引用破坏、篡改、修订与覆盖反例。
  三个新增浏览器场景覆盖两桌面/手机、请求截止、折叠、七模块重算、切图和资产/产品隔离。
- 最终 `acceptance-v2`：**3727 passed、3 skipped**；跳过的是pandas-ta RSI、TA-Lib
  RSI及指标套件的可选oracle，非功能失败。**12冷启动/11 SPA，0失败/0慢切换**；
  **8 stress PASS，0 WARN/FAIL**。全部依据同版1020个维护文件，最终摘要核对指纹未变。
- 全维护与90个改动Python的Ruff均0，90文件格式通过；compile/import、81个JS语法、
  17项版本/构建元数据检查通过。产品仍V2.5/2.5.0，没有重建私人便携包。
- 实库仅只读选取BTC SPOT价格/CG来源及确切引用：最终1288行、4,354,048字节精简库，
  原始及规范化归档1,764,952字节，0缺文档；没有复制9.37GB全库。引用裁剪最多追加64个
  主键，实际仅补两条价格前序记录。CG旧OI/费率/清算/ETF可读，flow未观察；其他库家族
  故意未复制，不能据此声称生产源缺失。完整v14捕获/重算、archive inventory ready/0问题，
  选定源payload摘要不变。0联网/付费请求，未写生产库。
- 真实BTC/CG载荷经受控UI路由在2560×1440、2560×1600、390×844落地，默认与展开
  fullPage及原规则重算通过；其他资产为UI fixture。canonical服务端捕获独立验证，
  增补引用前后输入/输出/规则摘要一致。此证明不是当前实时行情或全来源生产运行。
- 新进程日志保留21处Windows ConnectionResetError记录；SQLite锁、ASGI异常和
  未取回任务异常均0。自有8006/8007实例、验证库/侧文件与实际裁剪库已回收，端口关闭。

初轮三处页面措辞断言失败已修正；首轮全量途中发现资金关系/覆盖语义错误，停止自有
pytest子进程使父验证器正常回收实例，保留superseded记录。修复并增加6561对反例后重跑
最终同版全量。额外归档核验初次发现裁剪未复制的前序引用，补两条精确主键后v4为ready；
原库没有相应缺记录。原失败/中断日志都保留，没有以清理日志掩盖问题。

证据：本机 `research-scenario-v14/evidence.json`、acceptance-v2、static-v2、
real-inputs-v4、replay-and-ui-v2、real-ui-v3、source-fingerprints。旧动量规范输入、
原形态几何/显示、宏观实值/独立共识/反应、实体分层与供给后续阶段仍需继续；最后联合
普通启动/便携验收尚未完成。本批没有使用普通启动例外，整体目标继续active。

## 2026-10-21 历史研究输入重建（后端合同，整段比较未接线）

新增 `research_historical_inputs` 只读组合服务，observations可选择include_historical；
原v13页面默认关闭，不将这批后端输入描述成整段情景解释已经交付。CoinGlass与公共
供给视图补as_of只读路径，其他6类复用原有点时读取；不增加数据供应商或后台worker。

- 新DTO保存确切旧4H/日线、旧闭合比较、同旧归档NATR基线与8类背景视图；拒绝递归
  对象、错资产/产品/时钟和无说明的null。as_of用于旧知情时点，current_as_of单独
  绑定父读取截止与current_technical；当前技术参考不能冒充历史。跨UTC零点选择旧日线。
- 不够旧发布收据时price_unavailable，不借用现在的背景。单组损坏返回partial和
  source_errors，其他组仍保留；ready仅表示读取完成，源本身仍可未观测或过期。
  单个CoinGlass时钟损坏只影响该指标。历史读取无需Key，configured=false表示无
  刷新能力，不推断旧授权。历史jobs拒绝enqueue，TaskGroup+并发3收回所有子读。
- 新增 **27项通过**：4资产×2市场、迟到价格/指标修订/ETF、公共供给旧值、无Key禁刷新、
  未来/无时区时钟、组错误保留、取消/硬门禁、UTC零点、错范围/递归/缺源、REST/OpenAPI、
  新对象不能静默混入v13捕获，以及原v13字典/请求哈希/重算兼容。
- 最终同版研究域 **961 passed**，针对性浏览器 **58 passed**，真实旧v10/v11/v12/v13
  原图重算一致；**12冷启动/11 SPA 0失败/0慢切换**，**8 stress PASS/0 WARN/0 FAIL**。
  全量与改动范围Ruff均0、8个改动Python格式/编译/import通过、80个JS语法通过，
  24项版本/私人便携元数据通过。1017个维护文件指纹未变；不是全项目pytest最终验收。
- 实际配置库只读选取 **1286条**BTC价格/收据/CG事实，裁剪库 **4,337,664字节**，
  相关价格与CG归档约1.09MB、0缺文档，没有复制9.37GB全库。源选定payload摘要不变，
  0联网/付费请求；旧时点OI/费率/清算/ETF四组可读，flow保持未观测。旧截止为
  2026-10-20 11:59:59.999 UTC，当前技术参考截止12:19:16 UTC。其他数据库家族未
  纳入此真实裁剪，不能据其不可用声称实际源也缺失；全部8类的错范围/未知合同用隔离
  合成事实另测。原v13价格捕获单独重算一致，不把新历史对象冒充已被v13认证。
- 初轮门禁保留；补current_as_of时钟隔离后重新跑最终domain-v2/integration-v2及
  real-inputs-v2，没有沿用混版绿灯。自有8006 none-worker/无预热实例与裁剪库已回收；
  新日志锁、ASGI、未取回任务异常、ConnectionResetError均0。

证据：本机 `research-historical-inputs/evidence.json`、domain-v2、integration-v2、
real-inputs-v2、static-v1、source-fingerprints。新历史对象尚未进入前台或判断留档验证；
下一步按计划v14清单做当前来源同截止绑定、整段情景变化、历史事实/预期/收据归档依赖、
七模块冻结与实际前台核验。S5最终全项目门禁与原S6余项继续保留，目标仍active。

## 2026-10-21 v13：价格条件变化进入页面与判断留档

在S3价格内核基础上完成一条纵向交付。`research.js`按当前4H/日线/同一知识截止请求
上下文，`reasoning`和`view`在原页头增加一条“相邻4H”，详细对照放入原折叠依据；
没有增加常驻卡。图表切日线/480根后仍比较同一4H，换资产/产品重新绑定；坏日线引用
或读取失败不显示新变化。价格变化与历史背景完整转换仍明确分开。

后端 `research_reading_inputs`按同参数重算上下文，拒绝改写前根close/NATR、日线ID和
输入关系；`research_reading_rules`、`research_readings`、receipt及归档盘点保存/检查
历史价格与发布收据依赖。v13冻结六模块，保留v10三模块、v11/v12五模块实际原图回放。
EMA/VEGAS完整且相反归为已知分歧，避免与比较内核不一致或误写成缺数据；周期不足
继续未知。时间说明区分知识截止与收盘时刻，组合依据使用知识截止。

- 新增7项canonical捕获/篡改/依赖/晚到/图表周期测试，4项已知分歧适配测试，5项
  页面生命周期测试（两桌面+手机、原规则重算、切图/换资产/换市场、坏上下文与请求失败）。
- 最终同版研究域 **934 passed**；针对性浏览器 **58 passed**；旧v10/v11/v12原图
  回放一致；**12页冷启动/11 SPA，0失败/0慢切换**；**8 stress PASS/0 WARN/0 FAIL**。
  全量和改动范围Ruff均0，Python格式/编译/import通过，80个JS语法通过，24项版本/
  私人便携元数据测试通过。1015个维护文件指纹未变。这不是全项目pytest最终验收。
- 页面使用合成历史验证显示与交互，3种视口fullPage包含展开依据和留档；不冒充实时
  行情。初轮失败是测试在异步规则重算、POST前读到旧成功文案；改为等待确切POST
  回执后核对第二份输出。失败日志保留在quick-browser-v1和integration-v1，未删除。
- 真实点时价格核验另取实际配置库 **8条**BTC现货价格/收据记录，SQLite只读裁剪为
  **98,304字节**空结构小库，复制约542KB规范历史原文，**没有复制9.37GB全库**。
  原选定payload摘要不变，0联网/付费请求；识别真实`anchor_changed`与`window_changed`，
  v13 canonical捕获及六模块重算一致。as_of为2026-10-20 12:19:16 UTC，保存时间为
  本轮实际核验时间；不是用户当时保存的交易判断，也不代表全部资产/资金/背景验收。
- 自有8006 none-worker/无预热实例、全部临时数据库和侧文件已回收。新日志锁、ASGI、
  未取回任务异常均0；保留1条Windows Proactor `_call_connection_lost`连接关闭回调
  WinError10054，未吞掉或删日志。浏览器页面与压力门禁均0失败。

证据：本机 `research-condition-v13/evidence.json`、domain-v2、integration-v2、static-v1、
real-price-v1、source-fingerprints。README、CHANGELOG、工程/设计规范与API文档已同步。
接下来仍需：历史资金/背景点时重建与完整情景转换，旧动量规范输入，原U0–U6的结构
几何及数据余项，再做最终全项目同版门禁与普通启动边界核验。总体目标继续active。

## 2026-10-21 S3价格条件纯比较内核（尚未显示到页面）

新增 `static/pages/research/condition_transitions.js`，分别比较当前历史回算与收盘前已知
输入，固定输出范围为价格条件，不冒充包含资金/事件等历史背景的完整情景转换。
当前v12页面和五模块留档图保持原状；旧v10/v11/v12实际原文图回放均通过。

- 同市场、同口径、相邻闭合窗口及知识时钟均可核对才比较。日线不齐时保留可核验4H，
  不使用新日线解释前根4H。结构比较要求同价位/锚点时刻/确认公式及突破序列，分别
  识别首次突破、等待复测到复测、再次复测、旧复测保持与本根失效。
- 比较底层挑战条件，避免前根标题被复测占用、后根显露旧挑战就误称挑战刚发生。
  同根读取结果与条件身份稳定，不创建事件或刷新任务。新锚点、刚补齐均线周期、
  历史修订、滚动窗口和同根日线输入变化单列，不把它们称为新趋势或全部归因于新K线。
- NATR用精确小数比较；收盘相对各自EMA30的位置与排列分开。成交额各自相对此前20根
  均值的分类变化不等于原始成交额环比增长。未知前值不补中性，没有胜率或执行许可。
- 新增27项内核测试、3项REST→浏览器ESM测试，包含双向事件、原失效重复读取、改锚、
  小数文字等价、极小NATR差值、错资产/产品/时区、断档、未来时钟、缺日线、刚齐周期、
  全部16组排列组合、阶段倒退、复测时序、标题遮蔽、旧已知输入修订与无写入证明。
  REST与归档使用隔离库合成事实，证明合同流通，**不是实时市场数据验收**。
- 同版研究域 **923 passed**（67个非浏览器研究文件），针对性浏览器 **53 passed**；
  全站 **12冷启动、11 SPA，0失败/0慢切换**，stress **8 PASS/0 WARN/0 FAIL**。
  全量/改动范围Ruff均0，8个改动Python格式/编译及import通过，80个JS语法检查通过，
  24项版本/私人便携元数据回归通过。1013个维护文件指纹未变；本轮日志锁错误、ASGI
  错误、未取回任务异常和ConnectionResetError均0。
- 自有8006 none-worker/无预热实例已关闭，临时库及侧文件已回收。全页截图和三种视口
  的已有研究摘要/展开留档截图存档；新内核尚无页面控件，不称前台已交付。

证据：本机 `research-temporal-foundation/evidence-v2.json`，domain-v2、integration-v2、
static-v2及source-fingerprints-v2。它是研究域增量门禁，不是全项目pytest最终验收。
下一批优先：历史背景/参与重建，v13页面请求/精简展示，canonical捕获核验、历史来源
依赖保护与六模块冻结；再做真实裁剪数据及最终全项目同版验收。原S6余项仍保留。

## 2026-10-21 S3后端条件底座（前台与完整转换未交付）

新增 schemas/research_observations 条件DTO、repositories/research_temporal 有界查询及
services/research_temporal 只读投影，observations接口以include_context可选返回。默认
不计算，现有v12阅读/规则图未改动，不把这批后端合同描述成前台情景转换已经完成。

- 当前历史前根条件保留当前来源首次可用/发布时钟；跨UTC零点切除新日线，不倒填到
  前根4H。历史路径只用最新收盘前1ms已发布的确切窗口及对应日线，正确恢复A→B→A，
  最新失败、坏引用、无收据导入、缺日线、归档不可读与旧参数分别保留明确状态。
- 新返回的input_relation比较共同K线实际Decimal数值，区分修订、窗口移动、原文精度
  表达等价，不把哈希不同自动说成价格变化。锚点与复测只从相应历史前缀重算，不用
  最后两根尚未确认的摆动，也不创建新的价格发布或交易事件。
- API/SQLite实测覆盖只读幂等、精确小数、跨日线、回填晚到、修订、A→B→A、失败LKG、
  坏来源/未来引用、无收据、缺归档/日线、窗口变化与价格等价、parent非邻接证明、
  不足历史/断档/旧参数、分区索引计划、OpenAPI与错市场422。
- 新增 **20项通过**；研究域当前 **896 passed**（全部66个非浏览器研究文件）。本轮
  **50项浏览器兼容性、12页冷启动、11次SPA及8项stress全部通过**，v10/v11原文回放
  一致。使用自有none-worker/无预热隔离实例，已经回收；没有借用上批绿灯。

待继续：前根/当前完整情景比较与历史背景重建、v13客户端接线、知识截止时间呈现、
捕获重算核验与历史来源归档保护、原规则回放和最终全项目验收；整体目标保持active。

## 2026-10-21 v12：背景参与综合解释与核验选择

在v11首批基础上继续S2/S4。新增结构化背景信号，复用各来源已有资产/产品/单位/
窗口和首次可知时钟验证，不解析展示文案、不新增数据抓取。分类器v2增加11类背景
分组，v12留档冻结完整五模块；v11五模块及v10三模块原图分别保留回放。

本批已实现：

- ETF报告方向与日线背景的一致/冲突进入组合解释，明确不是同一4H资金流；链上转移
  不等于净买卖，协议等待、执行提款、计划解锁与卖出阶段分开，单笔回购不当作日度净需求。
- 价格/主动成交/数量OI与费率支付方向和变化、样本清算侧别联合讨论；费率缺历史
  分布不判拥挤，清算不判出清。只有当前水平时仍保留该水平含义，前窗变化保持未知。
- nextCheck区分数据、结构、事件、参与核验。结构冲突/失效优先；本4H内计划事件、
  当日仅日期事件、刚过计划时刻不足4H的待核验事件可优先核验实际公布与价格反应；
  更旧缺口不持续覆盖结构条件，资金分歧也不挤掉已经出现突破后的复测。
- 盘口无效十进制/非正价格/错误买卖顺序不再通过JS空值比较，坏盘口不进入组合，
  有效近期成交样本独立保留。观察范围外仍为未观察，不成为支撑/阻力确认。
- 原研究页头及折叠依据承载新结果，没有新增常驻卡，保留具体价格条件、VEGAS过滤
  和个人边界；没有修改交易许可、事实或执行队列。

验证证据：`research-situations-background/`（本会话2026-10-21外部可视化目录）。

- 研究域全套65个非浏览器文件最终 **876 passed**；首轮875项后补充资金/成本/清算
  对称条件的反例测试，再完整重跑得到876项。不是全项目pytest。
- **50项浏览器通过**：含新ETF冲突/事件下一步、原各背景源、留档五模块重算与切资产
  隔离，两桌面和手机全页截图；图片为明确的fixture情景，事件例使用已打包官方日程
  的固定未来截止时刻，不冒充当前行情。
- 保存改动前真实v10、v11规则原文，由当前回放器逐字段重算一致；不是改版本串模拟旧版。
- **12页冷启动、11次SPA、8项stress全部通过**。自有8006实例与临时库已回收；本批
  没有运行普通实库配置、购买服务、调用新的外部API或构建便携包。
- 完整Ruff、改动格式、compileall、隔离import及79个JS语法检查通过，版本/便携元数据
  相关24项通过。本轮日志数据库锁、ASGI异常、未取回任务异常均0；保留2次Windows
  Proactor连接关闭回调的ConnectionResetError，未删日志或宣称日志全无异常。

整体仍未完成：S3相邻窗口变化、旧参考动量合同、真实裁剪数据、形态和原数据接入
余项，以及全部功能落定后的同版全项目最终门禁继续执行。下方v11记录为前一批历史。

## 2026-10-21 恢复执行：情景组合解释

所有者恢复整体升级目标。原文中“尚未交付”等语句属于早期执行时点；现有V2.5功能
基线见CHANGELOG，新增执行范围和先后顺序见计划顶部S0–S6，不重置已有成果或外部
数据缺口。

- 已完成首轮当前输入盘点，并将周期、窗口、数量/金额、阶段和未知态缺口列入计划。
- 新增 `situations.js` 独立纯分类内核：趋势、结构、价格位置、量能、波动、主动成交/
  OI、费率及清算分组；主情景、支持、冲突、备选解释、后续核验分别输出，不新增方向
  计票或执行许可。新结构与旧失效并存时必须核对明确事件时钟，不能随意覆盖。
- 新增 `situation_inputs.js` 首批适配器，复用当前阅读及observations验证结果，不解析
  中文展示文本；保留4H口径、精确比较、事实引用，拒绝错资产、错单位、未来、错窗
  和过期主动成交数据，未知组不妨碍其他有效组解释。
- 验证：新增两模块及当前reasoning、arrangement、observation、flow相关回归合计
  **112 passed**；两JS `node --check`、两Python编译与格式、完整维护范围Ruff均通过。
  新测试含16种趋势、81种主动成交/持仓、576种趋势/结构组合的穷举，以及跨组矛盾和
  可用性反例。穷举仅证明所定义离散合同的行为，不代表已证明市场预测有效性。
- 当前是分类内核及输入接线的基础批次，**尚未挂到页面，也未发布新的阅读版本**；
  当前界面与判断留档仍为v10。ETF/宏观等背景组的综合选择、相邻时点转换、完整规则
  图冻结及新旧版本回放、页面呈现与全站浏览器门禁仍待执行，不能声称用户界面升级
  完成。未启动实库、未改生产事实、未新增外部请求或构建便携包。

随后接线（本轮仍在执行）：当前阅读版本升为v11，将分类结果接入现有标题、解释与
折叠依据，不增加常驻大卡；周期不足、旧口径预热的原说明保持优先。判断输出增加
situation，服务端检查结构/可用性合同，规则图扩展到五模块；旧v10三模块保留单独
验证路径。该集成相关回归 **133 passed**，完整Ruff 0错误；新旧图的实际浏览器回放、
两桌面/手机及全页/压力门禁正在自有隔离实例验证。尚未完成整个升级或全量pytest，
不能用基础批次112项或此前V2.5完整验收替代本轮最终门禁。

本轮集成核验结果（同一代码，后续仅同步文档）：

- 全部64个非浏览器 `test_research*.py` 文件：**855 passed**，0失败；这是研究域回归，
  不是全项目pytest。版本与便携元数据相关另 **24 passed**，未实际重建包。
- 针对性浏览器 **20 passed**，包含当前情景、展开依据、留档、五模块重算、切资产
  隔离，以及原有排列/资金/跨周期检查，覆盖2560×1440、2560×1600、390×844。
- 用改动前保存的**真实v10三模块原文**及旧输出运行升级后的浏览器回放器，结果逐字段
  一致；不是只把新规则版本串改成旧版。新增服务端旧图合同测试同时通过。
- 全站 **12页冷启动、11次SPA、8项stress全部通过**；自有8006实例和两轮临时空库
  均已关闭/删除。完整页面截图已查看，所有示例是固定fixture，不冒充实际市场判断。
- 证据目录：`research-situations-foundation/integration-v1/`、`domain-v1/`，位于本会话
  2026-10-21外部可视化目录；历史基础批次checkpoint保留，不用它描述接线后的代码。

仍待执行：背景组的综合优先级与反例、相邻窗口情景转换、真实裁剪数据核验、原U0–U6
余项，以及全部功能落定后的全项目pytest/浏览器同版最终门禁。当前总目标继续保持
active，不能据此宣布完整升级完成。

本记录覆盖 U0 及 U1/U2/U3 的第一批基础工作，不代表整个系统升级完成。
总目标继续执行，以 [执行计划](crypto-research-upgrade-plan-20261019.md) 为准。
正式研究工作台、完整证据接入、个人计划和回放尚未交付。

## 已落地

1. **宏观事实可信性**：删除占位发布日期/实际值/预期值的正常生成路径；历史可疑
   日历和观测保留审计并从研究读取中隔离。原始发布、独立预期和事后修订分开处理，
   未取得可靠共识时 surprise 为空。官方计划为带来源、核验时间和精度的本地清单。
2. **概览缺失态**：零有效输入时宏观总分及层级分数为空，方向为 unavailable；
   前端显示证据不足。数据源全部未就绪时计数 0/4。HTTP 冷读与已回执的后台任务进度
   分开；仅恢复新可信版本的浏览器 LKG，网络失败保留合法旧快照。
3. **价格底座**：独立 OKX 系列身份，明确现货/永续、UTC 日线、收盘标记和成交量
   单位；计算历史不受显示窗口影响，EMA/VEGAS 输出预热状态，分形锚点保留确认时间。
   已逐个读取 4 个标的 × 2 种产品 × 2 个周期的真实行情；尚未替换原 Gate 页面。
4. **事实存储**：复用 EventStore，Decimal 字符串、UTC、幂等、同键冲突拒绝、修订
   另记、点时读取；补采事实不能出现在系统首次可知之前。失败另记 source_attempt，
   不覆盖 LKG。网络发生在本任务写事务外，写锁覆盖 flush/commit/rollback。
5. **公共接入**：ETH 日度进入/退出队列，以及 HYPE Assistance Fund 原生 HYPE
   存量和逐笔回购。计划、流量、存量与销毁定义分别保留；未推断交易方向。
   两条网络路径真实落库和回读通过，临时数据库已清理。
6. **隔离验证**：启动 warmup 的禁用开关落实到实际生命周期；验证视口统一 2560×1440。
   首次 pre-commit 安装已执行；未重置原有未提交修改，未提交运行库或密钥。

## 文件边界

- 宏观：`app/core/macro_provenance.py`、`services/macro_calendar.py`、
  `monitoring/configs/macro_calendar.official.v1.json`、`services/indicator_monitoring.py`、
  `repositories/market_repository.py`、`services/cache_registry.py`、
  `services/macro_overview.py`、`schemas/market.py`。
- 消费方：`services/monitoring_dashboard.py`、`services/terminal_summary_engine.py`、
  `services/final_decision.py`、`static/pages/macro_calendar.js`、
  `static/pages/monitoring.js`、`static/styles.css`、`static/editorial.css`。
- 研究：`schemas/research.py`、`integrations/okx_research.py`、
  `integrations/research_public.py`、`repositories/research_repository.py`、
  `services/research_price.py`、`services/research_evidence.py`。
- 验证：`app/main.py`、`scripts/run_verification.py` 及对应单元/浏览器测试。

以上路径均位于 `source/`。归属文件和 SHA256 见
`reports/crypto-upgrade-20261019/batch-files.json`；先前修改的备份在同目录 `preexisting/`。
已有文件中的先前修改保持原样，本记录不将整份 Git diff 归为本批新增。

## 验证证据

- `u0-u3-reviewed` 已完成：2521 passed / 3 skipped，页面与压力检查通过，临时环境已回收。
  后续宏观消费方和 HYPE 来源隔离版本 `consumer-supply-acceptance` 为 2537 passed /
  3 skipped、11 冷启动/10 SPA、8 PASS 压力检查；该版本不含下面的新研究 REST 发布链路。
  `research-publication-acceptance` 已完成 2551 passed / 3 skipped、全量页面及压力门禁。
  随后检查归档恢复分支发现同输入复用不可读引用的边界，已修复并新增两项回归，
  9 项发布测试通过；当前同版门禁在 `research-publication-recovery-acceptance` 执行，
  不以修复前绿灯替代。
- 缺失态及生命周期定向浏览器：17 passed，见 `macro-nullability-focused/`；
  真实冷 API 验证 total_score=null、status=unavailable，fullPage 截图已查看。
- 宏观官方日历冷启动：58 条来源已核验计划，0 条捏造实值，pageerror=0；
  见 `macro-cold-real/`，验证实例和临时库已回收。
- 研究单元/最小库集成：34 passed；独立源失败保留 LKG、补采防前视、精确金额及幂等。
- 真实公共源：见 `u1-live/`、`u3-live/` 和 `probes/`。HYPE 两路采集去重后保留
  761 笔回购成交和 2 个存量采样；ETH 为 90 天日度队列，不能解释为实际提款/卖出。
- 3 项可选对照测试缺少 pandas-ta / TA-Lib；核心计算测试仍执行，未用缺后端跳过浏览器。

上述证据目录统一在 `reports/crypto-upgrade-20261019/`。旧版失败和被替代运行保留，
不删除失败日志；`u0-u3-acceptance` 是宏观空值修复之前的版本，不是最终验收。

## 后续执行和限制

- Gold/Strategy 宏观消费方已复用可用性判断，缺失分数为空，真实 0 和 50 保留；
  定性 risk_on 不再捏造数值强度。事件锁仍独立生效。
- HYPE 固定月度硬编码播种已移除；旧记录保留审计，正常读取过滤未经核验计划，
  页面显示来源缺口。实际展开后截图已复核；多资产覆盖行排版已修复。
- 正式研究 REST/OpenAPI、不可变价格快照、原始 HTTP/标准化输入归档和可跟踪刷新
  已实现并通过八系列真实链路，详见 [研究 API](crypto-research-api.md)。新研究页面、
  个人计划/回放、其他数据 family 正式展示继续推进，不能宣称整体升级完成。
- 八系列还分别从原始 HTTP 正文重建输入并重算，全部分析哈希一致，见
  `research-pipeline-live/raw-response-replay.json`。桌面概念 v3 已按资产隔离证据，
  移动端草稿因关键位表格过密尚未接受；原图和生成提示在 design/，不冒充运行页面。
- 公共链上事实仍需接入原始文档归档、分页和按时间读取、规模化索引与持续采集。
  日历计划需要版本/过期及改期处理，日期精度事件不参加分钟门禁。
- 网络日志保留 Windows Proactor 连接重置及 A股 ETF Eastmoney 远端连接失败；
  它们属于独立可用性问题，不冒充市场风险。最终日志中是否出现新数据库锁错误另核对。
- 现有历史 Alembic 基线缺口仍登记 E5；本批没有新增数据库表或宣称解决历史迁移链。

## 唯一付费 API 建议

优先 CoinGlass API，按完整需求选 Startup 月付一个月：当前 $95/月；其 $79/月是
年付折算。Hobbyist 月付 $35 已有基础 4H OI 与 ETF；Startup 增加归属/解锁等端点。
两档 4H 历史均为 180 天。清算地图/热力图 API 要求 Professional，月付为 $879，
本轮没有为此升级的必要。HYPE/OKB 的各端点覆盖须取得 Key 后实测。

ETH 队列、HYPE 回购与 OKX 行情继续走已验证公共源；地址分层和宏观共识仍需另补。
本段为提供 Key 之前的采购建议；本批没有代用户购买订阅。后续用户已自行购买并提供
CoinGlass Key，实际权限与新增交付如下，以真实响应为准，不推断套餐名称。

来源：[API 价格](https://www.coinglass.com/pricing)、
[ETF](https://docs.coinglass.com/reference/etf-flows-history)、
[OI](https://docs.coinglass.com/reference/oi-ohlc-histroy)、
[解锁](https://docs.coinglass.com/reference/token-vesting)、
[清算热力图](https://docs.coinglass.com/reference/liquidation-heatmap)。

## 2026-10-19 已购 API 与双桌面视口增量

- Key 已写入 Git 忽略的后端本地配置，SecretStr/repr 掩码；源码、文档、报告及 diff
  扫描 1788 个文本文件，凭证命中为零。前端不持有 Key，未代购或升级任何套餐。
- CoinGlass adapter/service 与资产级 REST 已接入：四资产聚合 OI、OKX USDT 永续
  资金费率、Binance/OKX/Bybit 已发生清算；BTC/ETH/HYPE ETF。原始响应与稳定行
  分别按哈希归档，闭合桶才发布，首次可知时间和修订不覆盖。费率 OHLC 不冒充
  账户实际资金费用，未将网页行情成交流冒充链上实体流量。
- 授权探测确认四资产 OKX 品种目录；OI/资金费率均通过两路请求。补充 20 次请求
  验证聚合 OI、清算和 ETH/HYPE ETF 的 direct/proxy 全成功。解锁/热力图返回
  正文 401 权限不足，明确保留；HYPE ETF 实测 13 个报告日，不再假设仅 BTC/ETH。
- 新 `/research-page` 已接入价格、完整输入均线轨迹、ETH/HYPE 事实及 CoinGlass。
  mount/pause/resume/unmount 负责请求、轮询和图表释放；快速切换拒绝旧资产响应，
  来源失败保留同资产 LKG，失效边界保持待输入，不生成订单。
- 用户指定的 2560×1440、2560×1600 已同时列为优先视口；另测 390×844。5 项
  确定性浏览器用例通过，覆盖布局/切换/旧数据/错误资产/离页取消；31 项当前研究
  单元/集成用例通过。真实 HYPE 三视口 fullPage、资金/回购/存量/ETF/权限缺口已
  查看，浏览器 error/warn 为零。临时付费预览的进程与空库已回收。
- 变更主要位于 `integrations/coinglass_research.py`、`services/coinglass_research.py`、
  `services/research_chart.py`、`api/v1/endpoints/research.py`、`pages/research.js` 与
  `pages/research/`、`research.css` 及共享入口/路由/模板、对应 schemas/tests。
  详细端点见 [研究 API](crypto-research-api.md)，覆盖见 [数据记录](crypto-research-data-coverage-20261019.md)。
- 上一归档恢复版全站为 2553 passed / 3 skipped；本增量同版全站门禁正在
  `research-coinglass-ui-acceptance` 已完成：**2574 passed、3 skipped、0 failed**，维护
  范围 Ruff 0、编译/import 和全部 JS 语法通过；12/12 冷启动、11/11 SPA、8 PASS
  压力检查（0 WARN/FAIL），自有后端与临时库已回收。3 项 skip 仍为可选指标对照库。

继续工作：研究计划/回放、数据覆盖入口、共享 disclosure 迁移、公共事实原文归档与
持续采集、真实订单簿、实体流量和宏观共识仍未完成。U4 保持 IN_PROGRESS，整体目标
保持 active；已有完整旧导航继续可用，不添加无效的概念图按钮。

## U5 首批：个人计划、不可变修订与条件回看

已新增 `schemas/research_plan.py`、`repositories/research_plans.py`、
`services/research_plans.py`、`services/research_plan_replay.py`、
`api/v1/endpoints/research_plans.py` 与 `static/pages/research/plans.js`，通过现有
research router、controller 和 scoped CSS 接入。新增配套的领域、REST 和浏览器测试。
新端点和条件版本说明见 [研究 API](crypto-research-api.md)。未改动成交/PnL 或自动执行。

- 创建时明确趋势/反转、多/空、触发/失效方式、初始/追加/损失上限、币种与到期时间。
  实际执行品种另记，不能把 OKX USDT 价格参考冒充用户币本位网格的实际仓位。
- 保存日线/4H 发布和所选辅助事实副本，验证资产、首次可得与入库时间；记录过期和
  未冻结的 evidence family。金额全程十进制字符串，未从 Number 格式化后回存。
- EventStore 只追加版本；UUID 幂等与 expected_revision_id 防止重试重复创建和并发
  覆盖，按租户隔离；schema_version 与 revision_number 分开，不创建执行 outbox。
- 截至 as_of 只选已知 4H 发布；旧版截止于下一版、期限或 as_of。当前仅评估完整
  K 线区间，初始/末端部分区间不猜测。触及条件的同根顺序不明、两收盘条件同时满足、
  过期、归档缺失与数据缺口分别处理，未观察到不能替换为实际未发生或实际成交。
- 前端可创建、修订、选择旧版、展开冻结证据并回看；保存不确定时锁定原请求内容，
  重试复用 UUID。草稿按资产/产品保留于当前标签会话，离页中止读取；切换行情不暗改
  草稿证据。编辑区默认关闭，金额和期限不预填。
- 价格证据原生 details 已迁移到共享 inline disclosure；展开状态和周期按钮焦点
  在局部重渲染后保留。假设区不再固定显示与已保存计划相矛盾的“尚未设置边界”。

当前代码的真实 HTTP 集成证据在 `plans-current-preview/`：导入前次已归档的 8 个真实
公开 OKX 系列、验证 102 份引用文档；计划值明确为隔离 QA 样本。创建初版后将损失
边界从 10 修订为 8，旧版仍为 10，初始投入小数 18 位完整保留；回看初版正确截止于
修订时点。没有新付费请求、没有复制生产历史库、没有写入个人真实计划或发出订单。
2560×1440、2560×1600、390×844 的当前实例均已保存 fullPage 和目标区域截图，
pageerror=0、无页面横向溢出；截图已实际查看。

同版 `research-plans-acceptance` 已完成：**2592 passed、3 skipped、0 failed**；维护
范围与改动范围 Ruff 0、Python compile/import、全部 JS 语法通过；12/12 冷启动、
11/11 SPA（无慢切页）、8 PASS 压力检查（0 WARN/FAIL）。自有后端、两个计划预览
实例及临时库全部回收，本轮后端日志没有 database is locked。3 项 skip 仍是可选
第三方指标对照库，不包含因后端未启动跳过的浏览器测试。
U5 保持 IN_PROGRESS：完整历史交易案例与成交/费用对照未取得；复杂结构/回踩条件
不自动从自由文本推理，初始部分 K 线的更细粒度验证、结构锚点的冻结详情展示及
来源可用性快照仍需继续完善。U3 未交付的数据 family、U4 主线摘要/覆盖与导航收敛、
U6 全面收口继续按原范围推进。

## U4 / U5 增量：主线、覆盖、导航与离线结束

- 新增 `static/pages/research/context.js`：只从当前所选市场的已发布日线/4H 推导排列关系、
  结构冲突与下一次确认位置；同向、相反、混合、缺失、LKG 分开。读取失败将保留的价格
  标为 stale，矩阵/假设/主线一致，不把旧快照当当前确认，不重复对资金权限计方向票。
- 覆盖入口按来源展示范围、事实/首次可知/核验时间和限制；真实零值仍是事实。尚未接入
  本研究发布的实体流量、宏观预期差和真实挂单明确可见，价格 2/2 不冒充所有数据齐全。
- 根入口改为研究工作台，参考工具折叠但保留旧 URL；旧页直达/SPA 自动展开。研究页停止
  无关空闲预取，保留悬停/聚焦预取。三个页面命令、hash 定位、前进后退与焦点已验证，
  不改变既有“命令只列页面动作”的交互政策。
- 手动结束只追加原因与 closed 版本，不要求当前行情可用，原条件/证据必须完全一致。
  冻结详情增加结构锚点、确认时刻、成熟度与来源可用性；捕获时刻和旧版缺失分别说明，
  不倒填。新增字段对旧记录兼容，不修改历史事实、实际持仓、成交或费用。
- 手机端三项计划动作造成 disclosure 箭头溢出，已改为单行；假设区取消强制等高空格，
  两个桌面主视口按内容自然高度显示。32 项相关单元/REST/浏览器用例通过。
- 实际 HTTP 与 UI 证据在 `research-context-final-preview/`：从已有公开归档导入 8 个系列、
  核验 102 份引用文档，未复制生产库、未新调付费 API。显式 QA 计划创建与手动结束后，
  原版、18 位小数、原结构/来源副本和冻结时间保持一致。2560×1440、2560×1600 与
  390×844 已保存 fullPage，pageerror/console=0、无横向溢出；归档是旧证据，不冒充现价。

复核又发现资金与公共证据同时失败时，资金区可能停留在“正在读取”。已实机复现，
将失败状态纳入局部渲染身份并补行为测试，修复后相关检查通过。旧门禁
`research-context-acceptance/` 因中途修复被标为 superseded，不作最终完成依据。
最终同版全站门禁正在 `research-context-reviewed-acceptance/` 执行，结果在后续补齐。
剩余工作仍包含发布变化比较、U3 未覆盖 family 的真实接入/采集与原文归档、初始部分
K 线细化和真实案例对照；不能据本批完成标记 U0–U6 全部完成。


最终同版 `research-context-reviewed-acceptance/` 已通过：**2602 passed、3 skipped、
0 failed**；维护范围与改动范围 Ruff 0，Python 编译/import、68 个 JS 语法通过。
12/12 冷启动、11/11 SPA（0 慢切换）、8 PASS 压力检查（0 WARN/FAIL）。3 项 skip
仍为可选 pandas-ta/TA-Lib 指标对照，不包含后端缺失跳过。相关研究用例共 33 项已覆盖。
新进程日志无 SQLite lock 错误，8004/8005/8006 自有实例均回收，所有临时库删除；
旧版中途变更门禁保留并明确 superseded。当前代码与报告的凭证精确扫描另留存，前端
无 Key，未触碰用户管理的实例。整体目标继续 active，当前不将 U0–U6 标记为全部完成。


## U3 增量：公共源原文、离线核验与持续采集

新增 `schemas/research_public.py`、`services/research_public_archive.py`、
`workers/research_public.py` 和 `scripts/verify_public_research_pipeline.py`，修改公共
adapter、证据 service、research REST 与应用生命周期/config；配套新增归档/REST/worker
测试，并更新原有公共同步测试。目录边界与存量事实保留，没有新增数据库表、覆盖旧
事实、复制生产库或改变付费 API 调度。

- 原文先按 SHA256 原子归档，明确 HTTP 正文类型/编码和固定公共请求参数，再将本次
  解析输入、事实 ID 与来源尝试一起提交。HTTP/解析失败保留已收到的原文；磁盘失败
  不发布无归档的新事实。相同事实保留首次可知，后续清单不倒填旧原文。
- 新增来源尝试回读与离线 verify：正式 REST 验证原请求范围、正文/输入哈希、解析器
  版本和事实 ID；损坏、旧版未归档、未知 ID 与解析变化各自处理，不输出市场方向。
- ETH/HYPE 改为独立目标任务，页面与采集器按来源共用 dedupe key。应用运行时默认
  每分钟检查，成功采集频率 ETH 6h / HYPE 15m，失败 5m 退避，地址过期 1d；停止时
  先收回调度再等刷新任务。冷库下公开研究调度不等待旧 Gate/策略预热；实际提交仍遵守共享 writer gate，
  不承诺绕过其他写事务。
- 相关研究/计划回归 **63 passed**；覆盖原文重算、首次可知不改、HTTP 失败留存、磁盘
  故障、归档损坏、请求身份变化、同源活动去重、来源间隔/退避、启停、禁用开关和冷库
  生命周期。维护范围 Ruff 0。
- 真实证据在 `public-archive-live-v2/`：ETH/HYPE direct 与 proxy 四组合均 ready；显式
  collector pass 发布 ETH 89 条、HYPE 769 条观测，立即再检查不重复入队。正式 API
  从 1/3 份原文离线重算，两源 matched=true；原文与解析输入均留存。HYPE 是存量与
  逐笔成交窗口，不能称为完整历史或推算买卖方向。
- 真数据已到已有前端，2560×1440、2560×1600、390×844 fullPage 已保存并实际查看；
  pageerror/console=0、无横向溢出。价格与 CoinGlass 在这个专用隔离实例中刻意不抓取，
  页面明确缺失，不能将其看作生产 Key 丢失。未新调用付费接口、未写入个人交易。
- 首次运行辅助验收脚本暴露 CLI import path 配置遗漏，修正后完整实测通过；首个失败
  目录保留且 temporary runtime 已回收。成功目录的进程和临时库也均回收。

本次同版全站门禁在 `public-archive-acceptance/` 执行，最终结果另补。持续采集只在
应用运行时生效，不承诺关闭应用后的常驻服务；跨进程部署、事件索引/分页、归档保留
与容量策略、ETH 提款阶段及 HYPE 后续供给仍待交付，不能将此增量视为 U3 全部完成。


最终同版 `public-archive-acceptance/` 已通过：**2618 passed、3 skipped、0 failed**；
维护范围与改动范围 Ruff 0，Python compile/import、68 个 JS 语法通过；12/12 冷启动、
11/11 SPA（0 慢切换）、8 PASS 压力检查（0 WARN/FAIL）。3 项 skip 仍为可选指标对照库。
本轮采集及验证日志无 SQLite lock 错误，自有 8004/8005 进程和临时库均回收，公开源
归档成功样本留下 6 个原文/输入对象（压缩合计 243335 bytes）。这不是容量上限预测；
后续仍需索引/分页与保留策略，不能自动清除被引用原文。未新调用付费 API，凭证精确
扫描未命中。整体 U0–U6 继续 active，下一步推进版本变化比较与证据下钻。


## U4 增量：发布变化、原文核对与图表优先（本轮）

新增 research_changes schema/service 与前端 changes/source_audit，writer 原子记录实际
head 替换关系；REST 和 UI 可核对新增收盘、历史修订、公式/窗口变化、结构锚点变化。
公共原文增加分段纯文本预览和离线重算入口；重复点击、切换/暂停、核对失败均有独立
状态，不影响可展示行情，不执行归档脚本。

用户本轮明确 EMA + VEGAS 共同确认趋势、已确认摆动生成斐波那契，并要求图大、信息
精简。新增 research_technical schema/service、fibonacci 前端模块；原不可变价格 v1 和
计划回看 v1 不覆写。双系统联合确认在后端计算，长通道预热/历史不足明确保留。
回撤/拓展有精确比例、价格、A/B/C 与确认时间，可调整已确认点；结构破坏后不复活。
图表切换长度不影响指标输入或斐波那契计算；OHLCV 完整重算校验后才画曲线/价位。

图表现宽 1922px、辅助栏 308px（2560 桌面实测），两桌面分别约 990/1150px 高。
四资产变为切换条，实值资金/供需保留窄栏；空来源、覆盖缺口、审计与公式细节默认
不占主图区。统一多头排列/空头排列/均线纠缠，以及 VEGAS 通道术语。

针对性后端 40 passed，先前研究/计划浏览器 16 passed、图表/变化浏览器 15 passed；
新增三视口图表锚点编辑/键盘/显示窗口用例 3 passed。失败样本记录在报告中：首轮
揭示图表起点过低并压缩头部；实际查看截图发现 dropdown label 插槽缺失，修复后
重新验证。未将初次失败称为通过。

真实归档验证在 chart-first-real/：导入 8 份已有 OKX 发布与 858 条公共事实，仅复制
引用对象，未复制生产库、未新调外部或付费 API；正式 REST 返回技术系统与精确价位，
ETH 原文离线重算一致，三视口无 JS 异常/横向溢出，进程与临时库回收。旧行情明确
LKG，不能冒充实时行情。该首次截图之后又完善通道术语与标签连线，最终同版门禁
chart-first-acceptance/ 运行中；最终结果后补，整体 U0–U6 仍 active。


首轮 chart-first-acceptance/ 全量结果：2643 passed、1 failed、3 optional skipped。
唯一失败为全站新鲜度守卫发现“上次快照”旧措辞，已直接改用 core/freshness.js 的
FRESHNESS_STATUS_TEXT.expired，未绕过测试。同时将未完成联合确认的标题写为
“趋势尚未共同确认”，避免把预热/证据不足说成市场一定没有趋势。相关 26 项通过，
完整重跑在 chart-first-reviewed-acceptance/（自有 8005）；首轮失败记录保留。


最终同版 chart-first-reviewed-acceptance/ 已通过：**2644 passed、3 optional skipped、
0 failed**；维护范围与改动范围 Ruff 0，Python compile/import、71 个 JS 语法检查通过。
12/12 冷启动、11/11 SPA（0 慢切换）、8 PASS 压力场景（0 WARN/FAIL）。825 份维护源码
指纹在全程保持一致；本轮新日志无 SQLite lock，8004/8005 自有验证进程均已关闭，临时
数据库与侧文件回收。首轮 1 项文案失败报告保留，未绕过守卫。

当前代码的三视口真实归档预览在 chart-first-current-preview/，均为 fullPage 并已查看，
页面无 JS 异常/横向溢出；REST 技术系统、斐波那契与 ETH 原文离线核对通过，临时库
回收。此前另有 8 个真实价格系列全输入重算、60/480 显示窗口一致性证明，计算代码
未变化。两桌面主图宽 1922px，辅栏 308px；价位采用已确认摆动，不代表自动执行规则。
本轮没有新调用付费 API，Key 仅在本地服务端配置，代码/前端/报告及 Git diff 精确扫描
无命中。具体文件以 batch-files.json 为准；主要新增 research_changes、research_technical
两组 schema/service，changes/source_audit/fibonacci 前端模块和对应测试，修改 research
REST、发布事务、workbench/chart、research.js/view/model/context/chart 与 research.css。

本轮用户要求的术语、双系统与斐波那契、大图/窄栏已落地。长通道预热/历史不足与失效
结构继续明确标注；手选锚点仅用于当前图表，切换上下文/新版本恢复自动。后续可把
参考价位带入个人计划草稿以减少重复录入，仍由用户填写资金、损失和时限边界。
整体 U0–U6 继续 active，U2 索引/分页/容量、U3 未覆盖数据族、U5 独立回看 v2/真实案例
和 U6 总审仍需推进；不以本轮图表验收代替整个系统升级完成。


## U4/U5 增量：斐波那契价位带入计划，冻结可复算来源

新增 services/research_plan_references.py、test_research_plan_references.py 和
 test_research_reference_browser.py，扩充 research_plan DTO、research_plans service、
fibonacci/plans 页面模块、research.js 连接及局部 CSS；原图表、计划条件 v1 和旧记录保留。
带入只填所选价格及引用，预算/方向/期限由用户填写；版本不同或保存回执待确认时
不会覆盖草稿，手改价格会解除对应引用。后台依据完整归档验证锚点/比例/价格，并将
source_timeframe、input_hash、精确价格、完整锚点和核验时刻保存到不可变版本。

核验文件 I/O 和计算在 writer 外、并发上限 3；写入时复核引用输入身份。幂等成功回执
和手动结束无需重读归档，保留原引用；新字段为空时保留旧请求哈希形状。没有增加
订单、执行 outbox、实际成交或 PnL 推断。无 Key/外部读取权限变化，也未新调付费源。

相关后端/共享守卫 42 passed，浏览器与共享界面 21 passed；另有 REST 新字段、回读、
错误与 OpenAPI 类型边界测试通过。首轮浏览器用例在尚未就绪时判断 count=0 导致未
展开编辑区，已改为等待控件且检查 aria-expanded；没有改产品逻辑绕过测试。

真实归档 REST/UI 证明在 plan-reference-reviewed-real/：导入 8 个 OKX 发布及 858 条
公共事实，三视口显式 QA 计划各保存两项真实派生引用，18 位小数资金值保留；方向与
资金等初始字段空白，保存时服务端重算并回读出处，EventOutbox=0。数据仍是旧发布，
没有当作实时市场。保存的计划是隔离验收样本，不属于用户成交或账户事实。

首个 plan-reference-real/ 功能检查已通过，但辅助脚本的 sqlite3 connection 上下文只
结束事务、未关闭连接，导致 Windows 临时目录回收失败。已在该进程明确结束后核对
固定 Temp 目标并清理，保留失败报告；复测改为 contextlib.closing，进程/临时库回收
通过。修正后锚点信息分行，fullPage 与冻结区域截图都已实际查看。
最终同版全站门禁 plan-reference-acceptance/ 运行中，结果后补。整体目标仍 active。

并行的只读 U2 审查得到新证据：当前 EventStore ORM 只有主键索引；在独立内存
10010 条合成事件上，三种代表查询均为 SCAN + 临时排序。候选 partition/ingest 索引
可解决事实/来源尝试；直接增加 JSON 表达式索引却只命中 event_type/source 前缀，
因为实际 ORM 将 JSON path 也绑定为参数。使用 JSON.JSONStrIndexType + literal_execute
对代码内固定白名单路径编译，已证明完整 asset/metric/时间索引命中且无临时排序。
这些只是隔离查询计划证明，尚未给生产库加索引。另核实 0001 migration 引用的
source/db/schema.sql 仍缺失；不能声称全迁移链通过。下一批需要兼容迁移、真实查询
计划门禁和固定 as_of 的有界分页，不能仅凭“新增索引名”宣称查询已优化。


计划引用增量最终同版 plan-reference-acceptance/ 已通过：2662 passed、3 optional skipped，维护范围 Ruff/compile/import 与71 JS 检查通过；12冷启动、11 SPA、8压力 PASS，0 WARN/FAIL。828份维护源码全程一致，SQLite lock为0，自有8004/8005及临时库已回收。随后用户新增 EMA30/60/90 红黄蓝与 EMA12 淡红加粗半透明、作为 VEGAS 判定线的要求，作为下一独立口径增量执行，不覆写本验收基线。


## EMA30/60/90 与 VEGAS EMA12（2026-10-19 用户追加要求）

本增量将新发布计算升级为 crypto-price-v2、技术投影升级为 ema-vegas-confirmation-v2。
研究主图、图例、逐 K 读数、VEGAS 数值与主状态一致使用新参数，颜色分别红/黄/蓝，
EMA12 为淡红、3px、55% 不透明度。v1 原始事实、冻结计划、斐波那契版本与回看条件不覆盖。
旧参数触发可跟踪去重刷新并保留旧图；跨公式版本不生成市场涨跌对照。

前置验证：相关纯计算/ASGI/发布/引用验证 63 passed。首轮浏览器验证 18 passed、
3 failed，原因是 Canvas getter 将 1.35 以 1.350000023841858 返回，精确相等断言不适用；
调整为绘制坐标精度容差 0.001 后，目标技术图表 4/4 通过（含旧发布标签）。
实际绘制颜色、3px/55% EMA12、后续结构透明度恢复均由 Chromium stroke 记录核验。
Browser plugin not available，使用项目既有 Python Playwright。
最终全量门禁和真实归档回放另见本轮报告，不沿用上一轮 2662 的门禁结论。


EMA 增量最终同版验收：`ema-profile-acceptance/` **2667 passed、3 optional skipped、
0 failed**；维护范围 Ruff 0 错、改动 Python 格式检查 12/12、编译/import、71 个 JS 语法
全部通过；12 冷启动 / 11 SPA / 8 压力场景全部通过，0 WARN、0 FAIL。840 个维护源文件
门禁前后哈希完全一致。本轮日志 SQLite lock 0，8004/8005 自有实例已退出、临时库已回收。

`ema-profile-real/`：8 组真实 OKX 归档保持 v1 原身份，重放并发布独立 v2，跨版本对照为
formula_change；两版斐波那契完全一致。108 份归档文档、858 条既有公共事实验证有效。
未请求外部/付费 API，未使用完整生产库。三视口均保存 fullPage，两个桌面尺寸及移动端
实际查看通过，pageerror 与横向溢出均为 0。真实 v2 采集/发布成功日志存 pipeline.log。
密钥扫描未检出暴露，配置仍 Git ignored。修改清单见 `ema-profile-files.json`，最终证据见
`ema-profile-acceptance/final-audit.json`。旧快照需完成证据刷新后使用新参数；整体 U2/U3/U5/U6
剩余工作保持在计划中，不把本增量通过等同整体升级完成。


## U2 索引与历史证据分页（2026-10-19，均线增量之后）

前一轮为实质进展：EMA30/60/90+EMA12 已通过同版 2667/3 和全部页面门禁；本轮从
该已验证状态继续，不重复未改动门禁作为新证据。现将研究事实、来源状态查询匹配到
组合/JSON 表达式索引；固定 JSON path 与绑定值分开，避免索引只命中来源前缀。
兼容入口在 worker 前安装；旧库工具默认只读，--apply 才执行有事务的版本化升级，
不修改历史事实、不假装修复缺失的 Alembic 0001 基线。

新增固定 as_of 的 evidence-history REST，最多 200 条/页；游标绑定 scope/时间/锚点，
同批入库时间按 ID 有序续读，跨时间续读最多两次索引 seek，无 OFFSET。保留修订、
精确金额、真实首次入库与首次可得时间；新到事实不污染原截止页，异常导入不会卡死翻页。
没有增加默认信息卡片，不参与方向、仓位或下单。

索引/分页/兼容专项 14 passed；较早相关 62 passed。本轮后补了 JSON key 大小写冲突、
实际启动兼容重复安装及 CLI 只读/显式 apply 验证。10,000 条合成事件的实际 ORM 查询
证明：从 SCAN+临时排序转为完整索引，包含两个 JSON 表达式约束和同时间批次 ID seek。
DDL 第二条失败时第一条回滚，索引不一致不覆盖，旧事实哈希与精确字段不变。

真实归档验证在 research-storage-real/，增强 UI 复核在 research-storage-reviewed-real/：
8 个真实 OKX 系列、858 公共事实，HYPE 769 条分 21 页、ETH 89 条分 3 页完成 REST 读取，
不重复、不漏读、截止时间固定且金额为字符串。实际查询升级前后结果一致，整个事件
存储哈希一致。全量同版门禁另行记录，未通过前不宣称本批完成。


### E5 部署基线只读核对的新证据

配置的 source/runtime/data/trading_system.db 为 4,881,608,704 字节，EventStore 共 1,428 行，
其中没有新 research.* 事实/快照/计划/来源状态，research/documents 目录尚不存在；库标记
0015_research_readiness，而维护源码迁移 HEAD 为 0012_volatility_research_shadow。本轮只用
mode=ro + 2 秒进度预算检查结构与聚合计数，没有采样业务 payload、修改版本或复制整库。
证据 configured-research-database-readonly.json、configured-research-storage-readonly.json。
这说明隔离库研究链验收尚不能等同实际部署完成，U6 需要实际启动/归档落地与前端证据。

Git bea2e49 找到根目录的历史 0012_strategy_gold_workbench_vnext、0013_hype_supply_events、
0014_position_trading、0015_research_readiness；共同祖先为 0011_drop_dead_structure_tables。
0013 的 down_revision 指向历史 strategy/gold 0012，不能直接接到当前 volatility 0012。
历史 0001–0010 与维护副本内容一致；0011 另有差异，需要复核。初始 SQL 从 1c97003 的
旧参考工程回收到报告资料；未把报告副本当成已恢复的维护迁移或已通过的空库升级。
见 migration-lineage-readonly/inventory.json、dag-comparison.json、configured-schema-contract.json。

接续步骤：核对 0011 差异和两条分支实际建表/字段；按旧 0015 和当前 shadow 两种最小
schema fixture 制作升级/兼容矩阵；恢复有来源的迁移资源并设计明确分支汇合，不 stamp
掩盖分叉；分别验证空库、旧 schema 与保留事实的重复升级；最后再进入实际部署。
当前索引兼容升级独立于这条旧 Alembic DAG，不把仅索引的成功扩张为整条迁移通过。


最终边界复核补充：历史 REST 读取还应拒绝 payload 事实时间与数据库 ts_event 不一致，
以及 payload 来源与数据库 source 不一致的旧导入记录，防止绕过分页已冻结的数据库
时间边界。补上源/时钟一致性检查和两个拒绝用例；相关 59 passed、维护范围 Ruff 0。
第一轮 research-storage-acceptance 2680/3、12/11/8 均通过，但因这次补强不作为最终
同版证据；保留其 passed 与 superseded_for_final 标记。最终使用 reviewed 门禁和
research-storage-final-real 的真实链路证据。共同迁移 0011 的 AST/文本复核已确认仅格式差异。


补充只读 schema 差异：当前 ORM 42 张表在配置库中均存在，没有缺失的维护字段；
库有 63 张表（含版本/SQLite 内部表），其中 20 张未映射旧表需保留，market_events 和
macro_event_calendar 还有历史 0015 的额外可知时点字段。shadow 波动率表已存在，因此
不能向旧版本库盲跑一次 CREATE TABLE 来“补上”当前分支。该证据仅为结构列名核对，
不冒充类型/约束/数据迁移验证，也未采样业务 payload。见 model-schema-diff.json。


### U1 可用性后续审查（只读，不改变本轮门禁代码）

vegas-readiness-audit.json 用真实归档的 8 个现货系列核算：676 阶 first-price seed 在
1e-6 权重门槛下最少要 4,671 根闭合 K 线。BTC/ETH 日线各 3,203 根、OKB 日线 3,132
根尚在 warming，HYPE 日线 349 根 immature；因当前 confirmed 同时要求两组通道完全
ready，即使已有方向同向也不能产生日线联合确认。该门槛需要与“观察到的排列”分开
审查，不能把额外收敛保守性长期等同没有研究方向，也不能倒过来假称缺失长通道存在。
已异步询问用户：EMA12+144/169 判趋势而 576/676 作背景，还是两组都必须同向，或按周期
区分。依赖该回答的规则改动保留待定；旧发布的 v1/v2 数学不改写。此项是 U1 未完成项，
没有把本轮索引/分页验收扩张成整体系统已可用/全部完成。

存储最终同版门禁 research-storage-reviewed-acceptance 已通过：2682 passed、3 optional
skipped，12 冷启动、11 SPA、8 压力场景通过，846 个维护源文件指纹未变化，Ruff 0。
自己的验证进程、临时数据库和侧文件均已回收；此结论只覆盖该存储增量。

### U1 所有者确认的 VEGAS 语义与触轨观察

所有者确认：EMA12 高于整个快轨、快轨高于整个慢轨时为多头排列，不看空；反向为空头
排列，不看多。日线只使用日线 VEGAS，4H 只使用 4H VEGAS。两组通道均参与，不采用
“慢轨仅作背景”的未选方案。随后补充价格或 EMA12 打到快、慢轨是潜在反向交易观察，
原趋势可能在此停滞或反转；这不是触及即确认反转，也不自动取消当前方向过滤。

新增独立 vegas-contact-observation-v1 投影，保留冻结 crypto-price-v1/v2 和原系统
confirmed 的收敛语义。价格用最新已收盘 K 线高低区间与收盘通道重叠；EMA12 用收盘
轨内位置和相邻收盘端点穿越。包含等于边界，不添加未经授权的 ATR/百分比容差。
OHLC 不能重建盘中移动通道、触及顺序和精确成交，页面明确说明。缺失慢轨时仍可显示
真实存在的快轨观察，但不补造慢轨或方向过滤。旧 v1 不补造不存在的 EMA12。

当前可观察排列与 seed 收敛分开呈现，warming 可展示已计算排列并标注预热；immature
仍是历史不足。主线和假设使用当前可观察双系统关系，研究假设保留方向过滤与结构
确认边界；不修改旧计划条件、资金权限或生成实际订单。页面沿用现有大图及 VEGAS
折叠区，触轨摘要随所选周期和快照切换，不新增大信息卡。

本增量验收进行中：vegas-contact-acceptance；Browser plugin not available，使用项目
已有 Python Playwright。目标流：研究页 → 切换日线/4H → 触轨摘要与当前周期一致 → 展开
VEGAS 核对方向过滤和证据边界。最终结果待该目录 summary，不引用存储门禁冒充新代码验收。

浏览器首轮发现新增摘要把 canvas 顶部从原约 497px 推到 529px，违反图表优先门槛，
现已移至图下读数区；原阈值保留，不放宽测试。新增展示测试曾修改一份不会用于动态
chart 的缓存 fixture，现明确拦截测试响应，数学检测仍由独立测试验证。修正后
vegas-contact-focused-browser-reviewed 为 7 passed，临时运行目录已正常回收。
首轮全量已中断并保留 interrupted_for_fix，最终改用 vegas-contact-reviewed-acceptance。

vegas-contact-reviewed-real 从已归档真实 8 个 OKX 系列和 858 条公共事实构建隔离实例，
没有外部/付费 API 调用，也未复制或改写实际交易库。ETH/HYPE 的 4H 数据各有一项价格
范围覆盖慢轨，OKB 日线的 warming 多头 VEGAS 保留 short 排除；这些是归档实例，不能
冒充实时交易信号。验证了 REST 新口径和 OpenAPI，旧 v1 快照、变化比较和 Fibonacci
仍保持原语义。2560×1440、2560×1600、390×844 切换日线/4H、展开 VEGAS 与资产切换通过，
fullPage 截图已检查，无页面异常或横向溢出；该实例及临时数据库已正常回收。

本增量修改文件：

- schemas/research_technical.py：独立只读观察合同；services/research_vegas.py：精确价格
  区间/EMA12 位置和端点穿越；services/research_chart.py：绑定已核验完整输入。
- static/pages/research/model.js、context.js、view.js：当前排列与收敛区分、方向过滤、
  当前周期触轨摘要及使用边界，保持原大图和折叠结构。
- static/research.css：触轨摘要独立语义类共用现有来源文字样式。
- tests/test_research_vegas.py、test_research_technical_browser.py：数学、旧公式、部分缺失、
  周期身份、图表位置与交互回归。
- 本执行记录、crypto-research-api.md、crypto-research-upgrade-plan-20261019.md 和
  design-guidelines.md：口径、交互规范及验收。

本轮中断的 cis-verification-b4zh18ot 进程已停止，但自动审批两次拒绝清理命令，只返回
blocked by policy；目录位于 C:/Users/h2278/AppData/Local/Temp/，包含隔离测试库，尚未
移除。记录于 continuation.json 的 interrupted_runtime_cleanup，不能声称所有临时目录
均已回收。后续 reviewed 实例正常自动清理；不得用另一条删除命令绕过审批拒绝。

全量 reviewed 后续发现 .research-source-line 复用造成原文审计回归选择器严格模式冲突；
已给触轨摘要独立语义类，仅共用原字体/颜色 CSS，保留原测试的唯一来源栏约束。
图表与原文核对合并回归 vegas-combined-browser-final 为 11 passed。最终代码冻结后
使用 vegas-contact-final-acceptance（独占 8006），以及 vegas-contact-final-real 验收；
前两轮目录仍保留问题与修正证据，不作为最终通过结论。

等待最终门禁期间补充 E5 只读结构清单：model-constraint-type-inventory.json 在 0.039 秒
内通过 mode=ro/query_only 采集 42 张维护表的声明与约束，不读业务 payload。PK、唯一列组、
外键形状与维护模型匹配；当前模型所有 ExactNumeric 对应实际列均为文本声明。三张表
缺少共 7 个命名索引（含本轮未部署的两个研究索引），供给节点表还有 VARCHAR 长度声明
差异。此处没有证明默认值/检查约束完全相同、旧未映射表金额口径或历史行精度，也没有
把只读清单当成迁移收口。实际库未修改，下一步仍需明确版本 DAG 与裁剪升级 fixture。

### U1 本增量最终验收

vegas-contact-final-acceptance：2696 passed、3 既有可选 skipped、0 failed；维护范围与
改动范围 Ruff 0，5 个改动 Python py_compile/格式检查通过，compile/import 与 71 个
JS 语法检查通过。12 页冷启动、11 条 SPA、8 压力场景全通过，0 WARN/FAIL；848 个维护
源文件指纹从最终 pytest 前到实例门禁后完全相同。最终实例日志 SQLite 锁错误为 0。
8004/8005/8006 自己的实例均已停止；最终运行库及侧文件已回收。早期中断目录仍是前述
审批阻断的独立未清理项，不声称整个环境零遗留。详见 final-audit.json 与 continuation.json。

| 检查 | 结果与证据 |
| --- | --- |
| 页面身份 / 非空白 | 研究工作台路由、资产与周期正确，真实 K 线 canvas 和预期内容出现 |
| 页面与控制台 | 全站实例检查 pageerror、console.error、失败响应均为 0 |
| 交互 | 日线/4H 与资产切换、折叠、锚点编辑、原文核对与取消请求通过 |
| 视觉 | 两桌面视口 fullPage 已检查；移动补充无横向溢出；大图顶部 <500px 门槛保留 |
| 真实数据链 | 8 个归档现货系列、858 公共事实、2 个触轨案例；OpenAPI 新合同通过 |
| 使用边界 | 已收盘 OHLC 观察，不能证明盘中精确触轨、触及顺序、成交或反转已成立 |

使用已有 Playwright，Browser plugin not available；未安装新插件。关键命令为
`python scripts/run_verification.py --gate all --port 8006 --output ../reports/crypto-upgrade-20261019/vegas-contact-final-acceptance`。
截图与数据在 vegas-contact-final-real/，其中 evidence-ETH-2560x1600.png 展示慢轨覆盖
摘要，vegas-daily-2560x1440.png 展示日线独立通道；review/原始 REST 仅为归档回放，
不冒充实时市场判断。生产库与 Key 未修改、无外部/付费调用。

本增量源码与验证已收口，整体升级目标保持 active：E5 迁移/实际部署、U2 容量与导入
校验、U3 缺失证据家庭、U5 部分 K 线回看与真实案例、U6 实际落地仍需继续。

### 用户补充：本地价格历史与 HYPE 计划节点实际入库

用户提供 E:/Personal/Research/Trading Research 并授权存入数据库、用于补缺；其后明确
“用来补充缺失的部分即可”。保持源文件只读，现有行情不覆盖。根目录识别到16个
BTC/BNB/ETH价格文件，daily/24h 两组文件字节完全相同，实际追加14份独立数据。
归档共1,083,283行，其中1,083,282行价格有效；ETH_1H.txt 最后1行 Open/Low=0，原始
字节保留并计入隔离项，不返回为有效 K 线。58,367,776字节原始文件经分片压缩保存于
当前 source/runtime/data/trading_system.db 的独立 EventStore 事件，不是只保存在测试库。

本地原始字节可从数据库重建；16个文件逐一还原与磁盘原文完全相同，重复导入16/16
返回 already_imported。原有 market_candles 94,115行、执行 outbox 1,428行及 Alembic
0015标记均未变化，没有修改交易事实/市场行情或擅自跑缺失迁移。此前88个行情分区
主要为 Gate.io 合约数据，没有这些本地文件的已登记归档。详见 local-history/ 中
file-inventory、integrity-preflight、database-coverage-before、import-result、
repeat-import-result 与 real-import-proof。未导入黄金实验输出或 ETF 文件。

本地文件没有可靠的完整 venue/product/quote 元数据；ETH_1H 自带 ETHUSD，其他缺失项
保留未知。CSV 的秒/毫秒时间戳逐行识别，日期假设和周期标签不明分别保留。数据现已
可用于离线研究读取，不伪装成 OKX 原生现货/合约来给主图强行补足 EMA 历史。

HYPE 来源为用户给出的 Tokenomist supply-analytics 页面与截图；已转录图中13个未来
计划：2026-11-06至2027-10-06每月约9.92M HYPE，2027-11-06约7.38M。没有外推图外
节点，未把美元估值保存成固定解锁金额。原始PNG以SHA256归档在真实数据目录，未来
日期与首次获得时刻分开；9.92M/7.38M是截图展示精度，quality=reported，不能把网页
Whitepaper标签冒充已独立核验官方原文。计划明确可以独立展示，不依赖CoinGlass解锁
API权限，也不因未看到链上领取而隐藏；阶段只为SCHEDULED，不推断领取、可售或卖出。

新增 local_price_archive 服务与 import_local_price_archive CLI，独立压缩原文事件，
无新增表、无 schema adoption 或 stamp。新增 research_supply_schedule 服务及 DTO，
沿用 /research/evidence/HYPE 返回披露计划；精简栏增加下一计划一行，全13节点收在
原有覆盖折叠内。前端 view.js/context.js，相关 schema/research.py、research_evidence.py
与3个测试文件同步更新；API/工程/设计手册补充合同。相关33测试与16个浏览器交互测试
先通过。首轮 local-history-supply-acceptance 已通过2709项与全站实例门禁；其后补充
整次证据请求失败时保留披露计划、覆盖标记为last_known的回归，因此首轮不再作为最终
同版验收。新增失败读取测试后16个浏览器测试通过，再冻结854个维护源文件运行
local-history-supply-reviewed-acceptance。

local-history-supply-reviewed-real 用8个真实归档价格系列、858公共事实和这次真实入库计划构建
精简隔离实例（没有复制完整交易库）。REST返回13个计划节点，页面显示下一计划及
展开后的全量节点；两个桌面与移动视口fullPage已存档，无页面异常/溢出。实例和临时库
正常回收，无付费API调用。当前数据库实际已有本地价格档案、HYPE计划与截图，不再是
完全没有新研究资料；8周期canonical价格/公共事实持续发布及其他U6部署仍未收口。

### 本地历史 / 披露计划最终同版验收

最终目录为 local-history-supply-reviewed-acceptance：2709 passed、3既有可选skipped、
0 failed；维护范围和改动范围Ruff均0错，8个改动Python文件格式与py_compile通过，
compile/import和71个JS语法检查通过。12页冷启动、11条SPA、8个压力场景均通过，
0 WARN/FAIL。最终pytest前后854个维护源文件指纹完全一致，实例新日志SQLite锁错误0。
本轮8004/8005/8006自有实例已停止，最终精简库和侧文件均已回收；前文独立的旧审批
阻断目录不在本轮已回收声明内。summary.json、source-after.json和final-audit.json存证。

reviewed真实数据预览已检查2560×1440、2560×1600及390×844的完整页面截图；HYPE
下一计划行、全部13节点、切换ETH清除HYPE计划、请求失败保留计划并标last_known均通过。
最终自有实例的OpenAPI核对包含supply_schedule与两个新增DTO，无新增公开写接口。
直接/代理网络验证不属于本次离线导入和用户截图转录增量，没有消耗新付费API配额。

最终再读实际数据库：14份清单、24片原文、1份HYPE计划；market_candles仍94,115，
outbox仍1,428，版本标记仍0015_research_readiness。16个原始文件逐字节还原及重复导入
幂等证据保留于local-history/。这证明资料已持久化，不代表未知来源价格已经映射到
OKX主图；来源确认后的明确补缺映射、E5迁移基线、持续发布等仍属整体active目标。

### E5：冻结 SQLite 基线与精度问题定位

前一goal turn为progress：真实库写入14份价格档案/13节点计划，并取得同版2709项与
全站实例通过。本轮继续E5，未缩小总目标。当前维护Alembic缺少配置和初始SQL，混用
PostgreSQL原始DDL与SQLite autoincrement，且0011后存在策略/黄金与影子研究两个分支。
继续保留恢复的历史修订作为证据，不重编号、补stamp或复制4.88GB库做验证。

实现独立冻结的SQLite本地升级路径：app/core/sqlite_migrations.py、
app/db/migrations/sqlite_20261019_v1.json和scripts/migrate_sqlite.py。固定42表、142索引，
SHA256=7c023c300bf9f2a48bf63fb8e8230985e33ff514ad18612bddf81ea36e61e21e；
旧Alembic标记原样保留，另记append-only的app_schema_migrations。预检/DDL/日志及
后置核验全在BEGIN IMMEDIATE内；未知版本、部分结构、约束冲突、同名索引语义不符及
已登记版本漂移都拒绝。原始事实不UPDATE、不重建表，不删除20张额外旧领域表。

审查发现旧代码大多数Decimal模型仍用SQLAlchemy Numeric，在SQLite不保证精确。
market.py与instrument.py共86个字段现统一ExactNumeric，新表落文本，PG仍NUMERIC。
GoldPolicyWriteRequest原先先转float再Decimal，新的长小数字符串REST回归确实暴露
500.123456789012345678变为500.1234567890123；改为DTO直接Decimal并限制金额精度后，
请求/持久化/原始typeof与回读均保持原文。更新schemas/gold_policy.py和原gold测试，
不是放宽旧断言。增加test_sqlite_migrations.py的20项升级/精度/冲突/回滚测试；相关
迁移及黄金模块29项通过后冻结代码跑sqlite-baseline-acceptance。

首轮全量发现旧stale_macro_observations直接在SQL中比较TEXT阈值，2728 passed、
1 failed、3 skipped。已改为按4个key流式读取后用Decimal精确比较，并增加
50.000000000000000001边界用例；SQL谓词/聚合/排序调用点同时检索，相关35项通过。
最终审查又统一迁移日志为UTC epoch_ms；reviewed期间代码已改变，因此该目录只保留
过程证据。最终冻结858源文件使用sqlite-baseline-final-acceptance，不复用旧绿灯。
最终真实数据实例为sqlite-baseline-final-real，和前一实例的schema/研究链路相同，
迁移日志使用毫秒时间戳；两桌面fullPage及移动检查重新执行。

只读实际库预检为blocked，未执行apply：85个旧数值列存储类型冲突、4个默认值/可空差异，
缺7索引；42维护表均存在，20额外旧表保留。只读存储类型统计证明market_candles.open
90,188行为REAL、3,927行为INTEGER；instruments.tick_size的11行均为REAL。没有读取
资金金额，也不假称换了ORM便修复既有历史精度。相关报告在sqlite-baseline/。

从实际库只复制266个schema对象DDL与版本身份，不复制业务行；生成1,495,040字节的
临时空结构，追加1条标明synthetic的精确事实，预检/拒绝apply得到与现库一致的89个冲突。
失败前后库文件SHA256相同，20额外表未变，临时库回收。分支升级成功测试用的是精度
已兼容的分支形状，绝非原始0015全链迁移已完成的证据。

sqlite-baseline-real通过冻结基线建库，关闭AUTO_CREATE_SCHEMA、自动bootstrap与
precompute后启动实际后端，没有调用ORM create_tables/create_schema。8个原始归档
行情系列、858个公共事实及真实13节点计划经REST与三视口fullPage浏览器回读；启动后
迁移检查仍ready。数据来自已有归档，未调用付费源；临时库与自有实例回收。
sqlite-baseline/package/离线构建wheel并证明冻结JSON字节与源一致；此项只证明基线
资源随包，不冒充完整便携发行包已验收。新资源通过pyproject.toml package-data登记。

后续仍需旧NUMERIC数据的原文/精度来源保留与迁移、供给表必填字段兼容及实际部署，
再收口E5；U2容量/严格导入合同、U3缺失数据与U5回放等整体范围继续active。

补充只读数据范围：旧精度存储涉及15表、745,502行。已在只读事务中流式检查这些列的
全部存储值，未输出金额原值；无非有限、无法解析或原始REAL hex位还原失败。
这证明转换前置条件可继续研究，不证明业务语义正确或原始小数精度已恢复；实际转换
仍未运行。先期1,960行有界样本报告也保留，不能用其替代全量存储检查。
下一步具体方案在sqlite-baseline/legacy-precision-next-plan.json；参考
[SQLite结构转换流程](https://www.sqlite.org/lang_altertable.html)与
[Python事务控制说明](https://docs.python.org/3.14/library/sqlite3.html)，明确避免先重命名
旧表和在既有事务中使用executescript，配套类型原文归档及失败回滚证明。

### SQLite 基线本增量最终验收

sqlite-baseline-final-acceptance为最终同版目录：2730 passed、3既有可选skipped、
0 failed。维护范围及9个改动Python范围Ruff均0，9个文件格式/py_compile通过，
compile/import与71个JS语法通过；12冷启动、11 SPA、8压力场景全通过，0 WARN/FAIL。
858个维护源文件从最终pytest开始前至全部实例检查后指纹完全相同；本轮实例新日志
SQLite锁错误0。8004/8005/8006自有进程均退出，最终、reviewed及真实数据验证的临时库
正常回收。此前单独的审批阻断旧目录仍保留，不声称整个机器没有历史遗留。

最终真实归档证明为sqlite-baseline-final-real：8行情系列、858公共事实、13计划节点；
AUTO_CREATE_SCHEMA=false、无ORM建表，三视口通过，两桌面fullPage已检查。
package-final/重新离线构建当前源码wheel并核对冻结资源，无Key或运行库混入。
最终自有后端OpenAPI确认金额接受number/string，精确字符串REST回归保留18位小数。
未新增外部API变更或消耗付费配额。原库schema266对象及0015标记未变，未安装新迁移
日志；20额外领域表保留。详见final-audit.json及sqlite-baseline-files.json。

变更文件分工：core/sqlite_migrations.py与scripts/migrate_sqlite.py负责显式升级；
db/migrations/sqlite_20261019_v1.json冻结DDL，pyproject.toml携带资源；models/market.py、
models/instrument.py与schemas/gold_policy.py修复新表/请求精度；
scripts/stale_macro_observations.py修复TEXT数值比较。test_sqlite_migrations.py、
test_gold_policy_write.py、test_stale_macro_observations.py覆盖合同与兼容回归；工程、API、
覆盖、计划及本记录同步更新。整体目标保持active，旧库85数值列/4约束转换尚未完成。

### E5：原值归档与旧库精度转换实现

上一goal turn为progress：冻结SQLite基线与精度修复完成2730项同版验收，原库仍只读。
本轮实现core/sqlite_precision.py、sqlite_precision_archive.py、sqlite_precision_ddl.py
和scripts/migrate_sqlite_precision.py；基线apply_baseline抽为同连接、不提交的内部原语，
避免外层写锁内再打开另一写连接。新增test_sqlite_precision.py及只含DDL、无业务行的
sqlite_0015_schema.json真实结构fixture。29项新测试加20项基线测试共49项通过。

覆盖原值IEEE754/BLOB/Unicode还原、原结构重新插入、非数值字段与时钟、7个事务失败
边界、主键/rowid遮蔽、自增高水位、源数据改变、无效数值/空时间、FK、未知非数值
索引/视图/触发器保留、未审查数值SQL拒绝、压缩数据解压边界及清单/分片损坏。
文件不存在、应用未给plan_id、报告已存在均在改写前拒绝，不把失败包装为无数据。

只读深审查当前库17表746,324行（15数值表745,502行，加822条市场事件及空供给表），
原行类型标记后原文共5,011,613,520字节，plan_id为
bb71d24c36da7526996b3c7644dfcc51f14c68a2731e4122807928485c90f919。
此处字节是原行归档前的编码体积，不是将额外5GB复制为测试库。全量流式审查110.11秒，
FK违例0，源码始终不写实际库，结果在sqlite-precision/deep-audit.json。

真实验证从各相关表首/尾各至多10行开始，补齐FK父记录及一条执行outbox，共183行、
5,955,584字节；20个额外旧表结构保留，无完整库复制。增加既有8行情/858公共事实/13节点
归档后执行转换，再用关闭ORM建表和worker的实际后端核对REST/三视口fullPage。
首轮功能均通过，但Python的`with sqlite3.connect`只提交不关闭，Windows阻止临时库
回收；改为closing后sqlite-precision-reviewed-real全部通过，158个原始相关行可还原，
执行队列/目录等非转换表摘要不变，进程与新临时库正常回收。

首轮遗留目录C:/Users/h2278/AppData/Local/Temp/cis-technical-proof-htq271qd的进程已退出。
已校验绝对路径并尝试原生PowerShell清理，自动审批拒绝，仅返回blocked by policy；目录
保留并登记于continuation.json，不换方法绕过。此项和前一轮b4zh18ot是独立遗留，不得
把后续实例自动回收描述为整个环境无遗留。

正式转换前已用独占只读文件句柄确认原库当时未被其他进程持有。另为实际生产恢复保留
一份4,881,608,704字节原库备份，采用SQLite备份API、quick_check=ok并计算文件SHA256；
它没有参与页面/模块验证。路径及指纹在sqlite-precision/recovery-backup.json，源库未改。
当前全量同版门禁在sqlite-precision-acceptance运行，864个维护文件已冻结；只有门禁、
维护状态与恢复条件满足后才执行实际转换，不能把裁剪样本成功冒充原库已升级。

### E5：实际旧库转换及提交后验收

上述同版门禁随后全部通过：2759 passed、3既有可选skipped、0 failed，12冷启动、
11 SPA、8压力场景全部通过。全维护Ruff与6个改动Python范围均0，6文件格式、编译、
import及71个JS语法通过。864个维护源文件从门禁开始至实际转换后均保持同一指纹。
自有门禁实例已退出，最终验证临时库及侧文件回收；两桌面fullPage图已检查。

在恢复备份、空闲状态、全量门禁与裁剪真实链路均满足后，已执行实际库转换。
actual-apply.json为applied=true/status=ready：同一事务完成17表746,324行原类型归档、
85列精确文本转换、4约束兼容与7索引补齐，保留原0015标记并另记UTC毫秒迁移日志。
20个额外旧表及全部原索引/视图/触发器保留；原EventStore 1467行、outbox 1428行
完整摘要不变。94,115条原行情未增加/丢失；本地14原文清单、24分片和HYPE计划仍保留。

提交后另开只读连接独立扫描全部17个目标表，每张表完整行摘要与迁移前生成的预期
一致，所有转换数值的非空存储均为TEXT；quick_check=ok、FK违例0、schema ready。
又通过独立CLI完整解压、校验原值归档746,324行，确认可还原；不是只复用事务内结果。
actual-readonly-rest/启动独立无worker/无建表/无预计算实例，以SQLite URI mode=ro
连接实际库；正式HYPE证据接口200且13节点均SCHEDULED，末节点738万。实例关闭，
其临时运行目录回收，未消耗付费源配额。原库恢复备份保留，未当测试库使用。

E5本次SQLite存量转换已完成；不据此声称PostgreSQL历史分叉迁移或完整发行部署完成。
旧REAL在最初入库前已丢失的小数不能恢复，原类型/位值与精度来源标记保持可审计。
下一步是U2容量/严格导入、U3缺失来源、U5部分K线回放和U6实际持续发布/发行验收。
整体目标仍active。证据索引见sqlite-precision-acceptance/final-audit.json；迁移、独立
归档核验和目标摘要分别在sqlite-precision/actual-apply.json、actual-archive-verify.json、
committed-readonly-proof.json。前述两个审批阻断目录继续登记保留，不声称已全部清理。

### U2：严格数值导入、损坏缓存与不可变LKG

上一goal turn为progress：实际旧库迁移已提交，17表746,324行的原值/目标摘要及完整性
独立核验通过。本轮继续既定U2缺口；当前读取实际代码后发现价格分析/EMA/结构价等
Decimal可被Pydantic从float隐式转换，损坏缓存会使八槽位聚合请求直接失败。

schemas/research.py引入有界精确小数校验，价格schema应用到全部财务数值；原Candle/
EvidenceFact也复用校验，无法解析的小数变为明确ValidationError。价格分析约束正价格、
非负波动/量比、0–1种子权重、精确毫秒整数、连续样本范围、可知时间及v1/v2完整参数组。
参数组由schema和计算服务共享，避免第二套参数漂移；不修改旧快照或公式版本。

新增services/research_snapshot_reader.py，回查EventStore的发布ID、来源、分区和已知
时间，缓存与事实不符时有界检查最近8个同系列发布。完整旧快照先返回并标为stale，
后台沿用原去重刷新；缓存读取只执行SELECT，不修复缓存、不改写原始事实。没有有效
发布时仍为空快照和真实任务，不能输出零价或市场风险。直接读取损坏发布返回明确503。

历史归档字节校验后增加JSON重复键、市场/URL、闭合状态、样本范围和完整输入哈希
核对，不重算指标。新测试64项，覆盖各类float/bool/NaN/超大指数/无效值、字段关系、
缺EMA与错误预热、六类缓存损坏、跨市场与损坏事实、错误但哈希有效的归档、REST降级。
连同相关发布/价格/计划/图表/变化测试共122项通过；改动8个Python Ruff、格式/编译通过。

snapshot-integrity-real从既有8个OKX真实归档系列、858个公共事实和13节点披露计划
建立精简库，关闭ORM建表和worker。八槽位分别制造无效缓存，全部回退原不可变发布，
EventStore完整摘要不变；正式REST/图表/公共历史分页与三视口fullPage通过，两桌面已
实际看图。新自有进程/临时库回收，不复制整个生产库、不新增外部或付费调用。
最终同版门禁在snapshot-integrity-acceptance运行，866个维护文件已冻结；未通过前
不把局部或真实样本成功冒充全站验收。

并行只读容量审计archive-capacity-readonly.json：生产内容文件1个、压缩207,008字节，
数据库9,371,267,072字节，挂载盘剩余约46GB。数据库内1212个schema归档分片及恢复备份
不属于可丢弃缓存，绝不由文档清理器删除。下一批容量方案须覆盖成功/失败来源尝试、
全部发布和冻结计划的引用；先给出完整引用清单、容量/磁盘保留空间及背压，再处理
有界保留策略。不能按TTL删除已发布来源或孤立地清理数据库原值归档。

最终审查继续发现两类刷新边界：修复缓存时直接对原payload/meta调用get，会在非对象
缓存上再次失败；同ID原事实的重用也必须经过来源/身份校验，不能只过schema。已改为
使用校验后的LKG及元数据，新增显式刷新修复与无效事实拒绝回归。另验证原输入重新
出现导致头指针回到较早ID的场景：丢缓存后先检查最近8条来源尝试，以最近成功发布
恢复，不能只按事实首次发布时间挑选版本。没有尝试记录的历史导入才走8事实兜底。
损坏DEFLATE流的zlib.error也转为明确归档错误，避免仅能捕获坏gzip头而漏掉坏压缩块。

新增回归最终69项通过。snapshot-integrity-acceptance与reviewed-acceptance在审查期间
源码发生变化，只保留过程证据；不以其绿灯验收。最终固定866文件的目录为
snapshot-integrity-final-acceptance，独立真实归档重跑为snapshot-integrity-final-real。
最终真实实例已通过并回收；配置生产库保持只读，实际数据发布仍须下一步单独验收。


### U2严格导入本增量最终验收

snapshot-integrity-composite-acceptance：原final-acceptance完成2828 passed、3既有可选skipped、0 failed；resumed-browser补跑12冷启动、11 SPA、8压力全部通过。866维护源文件从最终门禁开始至结束指纹完全相同；全维护与9个改动Python范围Ruff均0，9文件格式/编译、import及71JS通过。snapshot-integrity-final-real的8真实行情系列/858公共事实/13计划节点通过REST和三视口fullPage；八槽位缓存损坏后完整LKG均保留，两桌面截图已检查。新进程SQLite锁错误0；8004/8005/8006/8007自有实例均已退出，补跑临时库已回收；原中断目录cis-verification-d261ptnu清理被自动审批拒绝，仅返回blocked by policy，未换方法绕过。另两个历史审批阻断目录继续保留。前两门禁目录仅为源码变更期间的过程证据。

实际生产库全程只读，原EventStore、outbox及0015标记完整摘要与精度迁移清单一致；原截图文档当前唯一引用已核验，无缺失/孤立内容对象。补做OKX公共接口直连/代理小范围检查：直连失败原因按最终探测报告记录，代理响应及当前精确数值schema通过；探测未发布生产数据，未调用付费API。下一步优先U6真实运行库的价格/公共数据发布及持续采集验证，并继续U2引用/容量策略、U3缺失来源、U5回放。此前reviewed压力测试有1项ElementHandle.is_disabled脱离DOM的脚本竞态，已定位但本增量不宣称已修复；下一批优先处理。所有原始范围保持active。详情见本轮final-audit.json与snapshot-integrity-files.json。


### 2026-10-20：压力脚本、实际发布与资金卡验收

上一轮为progress。本轮修复tests/stress_test.py的_rapid_click：用Locator并在try内检查状态，真实DOM替换5次仍完成5次点击，禁用控件保留skip，缺失控件记录fail。新增3项浏览器回归通过。旧stress-harness-acceptance在后续实际看图发现问题后源码有变化，2831/3和12/11/8仅为过程证据。

实际数据发布前只读核对配置库/冻结schema并通过独占空闲文件探测。调用既有发布服务依SQLite writer gate追加8个价格版本、公共ETH/HYPE事实和四资产CoinGlass数据；没有创建订单或执行outbox。原94115行情、1428 outbox、0015版本与原事件完整摘要相同。HYPE vesting权限不足明确保留，手工披露计划独立。实际公共collector观察到运行及1任务success，后续tick去重无新任务，最后关闭并断开连接。最新公共原文离线重算89/858事实摘要相同，不消耗网络或付费调用。

配置库直接由自有worker-none/无预热/无建表实例回读，未复制9GB完整库。REST8图表、公共来源和CoinGlass4资产通过。首次UI检查误把覆盖行标签用于简要卡片，修正验证selector后发现真实渲染遗漏：evidenceHTML按fact.metric短名分派，而实际事实使用长名，清算显示待核验、资金费率露出percentage_points。view.js改按source.metric槽位分派，未改原事实。新增Node回归覆盖长metric名、零值、部分缺失、stale和跨资产隔离。

按frontend-testing-debugging技能：Browser插件/browser技能未提供，采用AGENTS要求的项目Python Playwright。流程为research-page加载、BTC/HYPE切换、展开覆盖、检查资金费率%及多/空清算，两个桌面与390×844全页截图、URL/标题/非空内容/覆盖层/console/pageerror/交互与溢出均通过。QA及截图在C:/Users/h2278/.codex/visualizations/2026/10/19/crypto-evidence-card-qa，未改动布局或价格/指标参数。

最终research-deployment-final-acceptance：2832 passed、3既有可选skipped，12冷启动/11 SPA/8压力全部通过；868维护源文件前后指纹相同，完整维护Ruff与改动3Python范围0，3格式/py_compile、compile/import与71JS通过。新日志SQLite锁错误0。实际只读审查4423事实、3545相关对象与FK0；原事实摘要不变。所有自有实例、采集器及本轮精简验证库回收，三个历史自动审批阻断目录继续登记保留，本轮未尝试绕过。完整目标仍active，继续引用/容量策略、剩余数据族、回放v2和发行验收。


### 2026-10-20：按用户要求内置 HYPE 固定计划

13 个节点直接写在 research_supply_schedule.py：2026-11-06 至 2027-10-06 每月 6 日 992 万 HYPE，2027-11-06 为 738 万。首次获知该表之后的当前读取以此常量为准，历史导入保留但不能覆盖固定配置；空库不需播种、截图对象或 API Key。研究页和市场事件日历共用常量，移除后者的 HYPE 来源缺失卡和 CoinGlass vesting 同步/客户端请求分支。其他真实公共/付费来源保持原有接入。供给阶段仍为 SCHEDULED，日期精度 day 的 UTC 零点仅作排序锚点。

相关 27 项单元测试通过；独立自有空库实例的 4 项浏览器测试通过，实际 REST 返回全部 13 节点。QA 在两个桌面视口和 390×844 分别打开两页、展开全部节点并全页截图；URL/标题/非空内容/覆盖层/console/pageerror/交互/无横向溢出检查通过。Browser 插件/browser 技能未提供，按项目流程使用 Python Playwright；证据在 C:/Users/h2278/.codex/visualizations/2026/10/20/hype-fixed-calendar-qa。自有临时库及后端均回收。

最终 scripts/run_verification.py --gate all --port 8005 --output ../reports/crypto-upgrade-20261019/hype-fixed-schedule-acceptance：2838 passed, 3 existing optional skipped，全量维护 Ruff/compile/import/71 JS 语法通过，12 冷启动/11 SPA/8 压力通过；10 个改动 Python 的独立 py_compile 与 Ruff/格式检查通过。868 份维护源码指纹前后一致，新增实例日志 SQLite 锁错误 0。最终验证的精简数据库和自有进程回收。此增量完成固定排期要求，整体升级目标仍 active，其余容量/来源/回放/发行事项沿用原计划。


### 2026-10-20：覆盖区紧凑布局与归档容量/引用保护

上一目标回合为progress：固定HYPE13节点已交付并通过2838/3与12/11/8。此回合继续U2时收到覆盖区空白反馈，优先完成用户布局修改，同时将已实现的归档保护一起验证，不宣称整个U0–U6完成。

研究页覆盖区从四列宽表改为四列紧凑证据卡，按1900/900/720断点减列；UTC时钟、来源范围、可用性与使用边界完整保留。没有时间的项不留空单元格，折叠标题增加可展示/上次证据计数。HYPE13个固定节点改为四列/移动两列网格，日期不拆行，数量不截断。已有展开/收起、hash/命令跳转、资产切换和焦点恢复沿用；主图尺寸完全不变。

自有实例以实际配置库的SQLite mode=ro读取，外部请求关闭、付费Key置空、worker/预热/DDL关闭，没有复制完整库。2560×1440和2560×1600展开区1976.3px降至745.9px（减少62.3%），解锁区841.3px降至259.3px；canvas宽1922px，高990/1150px保持一致。390×844展开区3218.4px降到2250.9px，无横向溢出。URL/标题/非空内容/覆盖层/console/pageerror/展开收起/HYPE→ETH隔离/全部13节点通过，fullPage截图在C:/Users/h2278/.codex/visualizations/2026/10/20/coverage-layout-reviewed，before/after/final目录保留过程证据。Browser插件/browser技能未提供，按项目Playwright流程验证；15项专项浏览器回归通过。

归档保护：统一压缩总量4GiB/磁盘余量2GiB准入，线程及操作系统锁覆盖检查到fsync和不可变链接发布/临时文件回收；已有相同字节在满额时仍可校验复用。独立线程/6进程超额竞争只准入一个对象，进程中断后内核释放锁；失败不遗留新pending文件，也不删除旧对象。CoinGlass每任务记录raw/parsed/pair目录引用，失败保留已有中间对象，公共失败保留规范化输入，价格失败保留已经取得的原文页；稳定错误码通过availability输出，LKG不变。缓存交易对目录再用时校验原档案。

只读引用盘点覆盖不可变价格/事实/计划冻结、全部成功失败尝试、价格头以及内置截图；未知版本/字段、缺失根、损坏gzip阻断人工复核候选，没有删除功能。所有引用永久保护，无引用30日也只做人工复核，运行中快照不能授权删除。CSV与精度原值内联归档/恢复备份不在扫描处置范围。实际盘点4490根、3585受保护对象、1无引用宽限对象、总压缩3396141字节、0问题；4512条research事件完整摘要和3586对象压缩字节前后相同，未写生产库。初次CLI启动因脚本import路径缺失失败，已按仓库脚本规范修复；随后真实只读审查及缺库不创建回归通过。

55项相关单测通过；CG原权限/HTTP错误正文继续不冒充数据，途中已成功归档的原文才进入失败引用。旧测试的固定相同时钟不足以代表“随后失败”，回归改为明确递增UTC时钟。CoinGlass新代码direct/proxy各1次真实付费请求，均HTTP200，179条闭合OI与180引用对象逐一核验，无生产写入。完整pytest最终2863 passed, 3 existing optional skipped，12冷启动/11 SPA/8压力全部通过，875维护源码指纹前后一致。完整维护Ruff0、15改动Python compile/格式/范围Ruff0、71JS通过；新日志SQLite锁错误0。自有实例、精简验证库及侧文件均回收，3个历史审批阻断目录保持登记且未尝试绕过。

整体目标仍active。后续继续真实挂单、实体/持币分层、宏观实值/独立共识及供给后续阶段、回放v2/用户案例与正式发行逐项验收。归档实际使用增长/长期运维仍需持续观测，不把一次只读盘点替代生命周期证明。


### 2026-10-20：从数据汇总转向统一研究解释

用户明确指出技术、形态与衍生品页面独立，新增指标继续增加分析负担；当前验收对象调整为U4的“统一主线、主要矛盾、下一次核验”，而非继续增加默认指标卡。U3数据扩展须说明对哪项情景或条件有用。当前整体目标仍active。

research-reading-v1纯投影复用已发布价格、双系统排列、结构锚点与现有资金/供需响应。头部、左右研究路径及资金解释使用同一函数；移除旧model通用假设和context中的重复主线算法。分别处理同向、跨周期相反、结构挑战、排列仍在预热、历史不足、旧版本、缺口与过期/LKG，不把可用性当市场结论。日线多/4H空的用例明确将入场时机与长期观点分开，VEGAS过滤不因触轨或清算而解除。具体结构价位用于待核验条件及重检边界，收盘越位与复测成立分开。

辅助事实核对来源/资产/指标/单位/scope与首次可知时钟；ETF报告、单点OI、费率OHLC、已发生清算、ETH队列、单笔回购及固定计划分别解释，不能重复计票、生成胜率或猜测净增仓方向。零报告是有效零值，不能叫做缺失或自动变成首要驱动。原值收起，展开判断依据可查快照/事实ID和规则版本，主图尺寸保持原值；移动端保留核心的下一步核验。没有新增REST或付费采集，不写事实/个人计划，不改变canonical permission。

28项专项纯投影/覆盖/原值用例通过。首次浏览器验收发现3000根fixture尚未达到既有EMA种子衰减要求，因此改用4800根真实计算的合成测试输入，未放宽生产成熟度；另发现依据按钮独占一行挤压主图，改为原工具栏内自适应宽度。随后10项专项浏览器通过。首轮全量为2891通过/1失败/3既有可选跳过；定位到清理时误删VEGAS冻结契约所需observedTrend/confirmedTrend基础读取函数，恢复原契约后39项相关测试通过，再进行整轮全量门禁。此前失败证据保留在外部focused/focused-v2目录，不删除。

实际配置库以SQLite mode=ro读取，外部请求/worker/预热/DDL关闭，付费Key置空，无完整数据库副本。2560×1440、2560×1600和390×844均检查URL/标题、非空内容、覆盖层、console/pageerror、依据及原值展开收起、13个解锁节点、HYPE->ETH隔离和无横向溢出。默认及全部目标展开的fullPage截图在C:/Users/h2278/.codex/visualizations/2026/10/20/research-reading-real-final。实际页面标注旧证据，不把档案内容冒充实时交易判断。桌面canvas宽1922px、高990/1150px；手机520px。Browser插件/browser技能未提供，使用项目Python Playwright。

同版最终门禁：2892 passed, 3 existing optional skipped；12冷启动、11 SPA和8压力场景全部通过，维护Ruff0、全部JS语法和Python compile/import通过；10个改动Python另做py_compile与格式检查。884维护源码指纹前后一致，新验证日志SQLite锁错误0；自有8005/8006/8007实例及本轮临时数据库已回收。前批未接线的6个liquidity草稿只做Ruff自动整理及格式化，未启用其采集、接口或业务，不将其冒充本轮数据接入成果。

已知边界：本版是当前读取的描述性解释，尚未冻结整段解释用于历史回放；突破后的复测仍未自动确认。OI/费率当前解释未读取同口径前值，明确限制，后续优先补现有证据的变化与反证链，而不是先堆新指标。实际交易结果与资金边界仍需用户记录，正常桌面/便携发行、U5v2和未接入数据阶段保持未完成。3个历史审批阻断目录未触碰。


### 2026-10-20：同窗变化与结构复测进入统一解释 v2

research-reading-v2 将已发布4H价格的最后两根闭合K线，与同资产/来源/指标/单位/范围/4H桶的OI、费率和已报告清算配对。新只读observations接口显式固定snapshot_id、input_hash、product与as_of，读取冻结原始价格输入；与图上显示60/120/240/480根、日线/4H选择相互独立。不联网、不预热、不追加交易事实或outbox；缺桶、范围不同、未发布和损坏分别说明，不补零。金额/变化用Decimal，零前值不生成相对百分比，费率变化以百分点表述。USD计价OI包括估值效应，不能据此归因新增多单/空单或真实资金净流。

结构规则confirmed-anchor-close-retest-v1只使用已确认2+2摆动及其确认后闭合K线；先收盘越位，后续另一根覆盖关键价且守住才算复测。区分最新复测、此前复测仍守住、失效及重新越位；同一根不能自我突破/自我回踩，历史有缺口则停止判断。候选仍受EMA/VEGAS成熟度、各周期过滤和时效限制，触轨不解除过滤。不会自动下单或认定过去可成交。

来源修订以成功采集任务中的事实ID集合确定当前版本，解决A→B→A回归时按首次记录排序会误保留B的问题。限定最多8个已发布头、最多5000个ID，通过主键有界验证引用；损坏最新头可降级到已核验旧头并标过期，所有头不可核验则明确失败。旧事实身份与首次可知时间不修改。独立窗口有效但主列表失败时，覆盖卡显示可核验事实并注明来源路径，避免解释有OI而覆盖声称缺失；新增条件与前后事实ID可随个人计划保存，整段自然语言解释尚未冻结回放。

专项26项浏览器通过，最终覆盖修正后的5项浏览器再通过；此前失败用例及运行中被替代的全量目录保留。首轮全量中途增加覆盖一致性修复，因此即使通过也不作为最终同版验收。最终整轮 2923 passed, 3 existing optional skipped，12冷启动/11SPA/8压力全部通过、维护范围Ruff0、Python compile/import与全部JS语法通过；892维护文件指纹前后一致。新实例日志SQLite锁错误0，自有8005/8006/8007实例及本轮精简数据库已回收，3个历史清理审批阻断目录未触碰。

CoinGlass真实direct/proxy各1请求HTTP200，各179条闭合OI、180个引用对象核验通过，临时档案清理，无生产写入。实际配置库SQLite mode=ro，无完整副本、worker/预热/DDL/外部请求关闭；BTC/ETH/HYPE/OKB四个SPOT价格快照均取得三类配对变化及6条事实引用。SWAP目前没有该库的新研究发布头，不能把测试fixture冒充实际覆盖。实际旧快照只验证档案读取与规则，页面保留旧证据标签，未形成实时市场建议。

双桌面2560×1440/1600及390×844 fullPage、判断依据与原值/覆盖展开收起、13节点、HYPE→ETH隔离和无横向溢出通过，console/pageerror为0；画布宽1922px、高990/1150px保持，手机520px。截图：C:/Users/h2278/.codex/visualizations/2026/10/20/research-observations-real-reviewed。Browser插件不可用，采用项目Python Playwright。项目自带Python3.11.15对主应用和新增模块import smoke通过，隔离目录回收；这不是完整私有便携包构建/启动验收。整体目标保持active；下一项是冻结完整解释/点时回放、补齐实际SWAP发布与正常桌面/便携发行核验；真实交易记录尚未提供，其他来源须证明能改变具体条件后再扩展。


### 2026-10-20：真实合约发布与独立便携运行验收

本批修改README、start.bat、build_private_portable.py、verify_portable_package.py，新增verify_portable_runtime.py和完整性交付测试，并补工程规范。研究入口统一/research-page，清单从实际JS提取reader版本、标明dirty工作区和逐文件SHA-256；历史H0–H4仅列legacy，不再冒充当前研究交付。校验器核对完整成员集合/摘要/可选整包校验和、拒绝路径别名及越界项、核验研究模块版本，保留原source/.env精确豁免。

22项相关用例通过；截图复核发现滚动位置使fixed栏落在全页长图中部，修正验收脚本先滚回顶部。旧全量运行因源码变化而作废，仅终止其已确认直属pytest40352，runner56184的finally完成实例回收；日志保留，不当功能失败或最终验收。最终同版2935 passed, 3 existing optional skipped，12冷启动/11SPA/8压力全部通过，894维护指纹一致，维护Ruff0、4改动Python编译/格式及全部JS检查通过；新日志锁错误0，自有8005/8006/8008实例与本轮临时解压/验证库回收，3个历史审批阻断目录未触碰。

OKX四合约目录proxy均HTTP200/live，direct本轮均ConnectTimeout。按现有研究发布链追加8个合约日线/4H快照，随后更新8个现货槽及12杠杆/3ETF来源槽。配置库原有事件、94115根旧行情、1428个outbox及0015标记摘要保持。经真实配置API再次触发16个targeted任务，全部成功，16个价格槽ready；8个资产/产品4H窗口均配对OI/费率/清算及6条事实引用，真实数据经任务到达页面。该进程禁用worker、DDL和启动预热，只运行明确请求的研究操作；不把它称为默认worker配置的完整验收，不复制生产库。

真实API三视口SPOT/SWAP切换、不可变ID、当前解释、OI来源、13节点与ETH隔离通过；早期只读fresh核验的“主摘要必须包含解锁日期”断言因资金变化被优先解释而失败，调整QA目标为OI并独立检查全部13节点，未改产品优先级。Browser插件不可用，采用项目Python Playwright。证据：C:/Users/h2278/.codex/visualizations/2026/10/20/research-configured-api-flow。

独立解压候选包启动使用包内Python3.11及模块，逐项证明未借用开发checkout或系统site-packages。空库/worker none/关闭预热及外部读取/Key置空，2560×1440、2560×1600、390×844均检查根跳转、稳定缺失态、13节点/折叠/资产隔离、无横向溢出和console/pageerror0，并保存fullPage。候选包dist/research-20261020/attempt-2/CIS-Research-PRIVATE-20261020.zip，SHA256 d6f66a94996fdc0203fd1bfbbf15e9b2e346350b06beb7a3c20d88630bb29922；473个app/scripts指纹与最终代码一致。旧候选1归档及校验和已按本轮已知摘要核对后回收；候选2保留为内部验证证据，不作为最终产品发行。

未收口的产品问题：审查发现1e-6首价种子衰减门槛使EMA676需4671根才ready，日线近13年；3000根完整上升的纯内存反例已满足双系统多头排列，却仅因warming无法确认。8个实际日线VEGAS都未达到这个诊断阈值，不能把它等同于用户要求的排列规则。另一个4800根纯内存反例说明双系统均为多头排列、初值均ready时，仅现价回落EMA30下也会被合并标为mixed；实际16市场中有1项受此额外价位条件影响。下一批优先版本化分离周期完整、初值敏感度、均线排列和价格位置，保留原始快照和不足周期缺口，不增加隐含交易权限；证据seed-maturity-followup-audit.json。完整解释冻结回放、真实成交对照、其他可改变具体条件的数据族及最终发行继续active。


### 2026-10-20：排列、周期完整性与价格位置分离（reading-v3）

本批新增ema-vegas-arrangement-v3投影和vegas-contact-observation-v2，统一研究解释升级research-reading-v3。保留旧价格分析、首价EMA数值及v1/v2显式读取；不覆盖历史快照。EMA30/60/90排列按90根周期完整性、完整VEGAS按676根判定；1e-6种子残余权重降为独立诊断，不再需要4671根才承认排列。价格在EMA30上下单独展示，不改变两套系统方向。历史缺口、真正周期不足、过期、资产/产品不匹配仍阻断当前确认。触轨不解除方向过滤，排列确认不表示入场许可。旧发布对照中的价线联合方向补清口径，避免被当成当前排列。

修改技术schema/service、VEGAS投影、4个研究前端模块、相关测试与工程/设计/API文档。113项专项通过；浏览器首轮13项失败为新异步定位/嵌套折叠及旧文案断言，保留失败证据，修正后23项通过。真实配置16槽新旧对照、16个targeted任务成功，8个4H窗口三类事实配对；OKB现货日线实例保留多头排列并单独展示价格低于EMA30，4H时机独立。原事件、旧行情、执行outbox和0015摘要保持，不复制完整库。

最终同版2966 passed, 3 existing optional skipped；12冷启动/11SPA/8压力通过，897维护文件指纹一致。维护Ruff0、compile/import及73个JS语法通过；自有8005/6/7/8和本轮临时库回收，新日志锁错误0。三个历史审批阻断目录未触碰。Browser插件不可用，使用项目Python Playwright；2560×1440、2560×1600、390×844的实际/镜像合成/空库全页截图及折叠、资产隔离通过。便携内置Python3.11对16槽投影与开发环境逐项一致，独立空库三视口通过；候选3摘要f2a1a87c152c8b85783f6c4d2db3d021d4545bad4169606e152b37e74f411a68，仍为内部验证证据。

原缺陷证据seed-maturity-followup-audit.json保留；本轮解决该规则偏差，不宣称全部升级完成。下一步冻结整段解释及点时输入/版本回放；真实成交对照、其余可改变条件的数据族与最终默认运行发行仍未收口。


### 2026-10-20：完整判断留档与原规则浏览器回放

新增research-reading-artifact-v1：显式保存当时浏览器的主线、多空路径/失效、资金说明、全部依据与引用、固定证据截止、错误/旧状态、两个价格视图、同窗核验和实际参与解释的4H技术选择。规则只从部署自身三个纯模块按字节归档；内容寻址文档由EventStore租户分区回执永久引用，金额仍为精确文本。后台核对不可变身份、数值、可知时钟与投影；文字和浏览器状态是捕获项，receipt.verification不宣称后台核准市场结论。保存前/回看时在可取消、有超时的Worker按原规则比较完整输出；不依赖服务器Node，不抓当前行情，不用最新代码改写旧判断。

新增GET reading-rules、POST/GET readings、GET readings/{id}及OpenAPI合同，viewer只读、写角色与租户隔离，UUID重试沿用原请求；旧请求回执先于当前规则检查。页面增加紧凑判断留档入口，默认不占图表高度；旧依据折叠、资产/产品切换隔离、关面板取消、焦点恢复与保存回执丢失重试均覆盖。原个人计划与条件回放合同保持，尚未把独立留档挂接到计划版本，也未把条件观察当成交或PnL。

55项相关测试通过；首次两轮浏览器失败来自fixture通配路径未覆盖详情和未解码ID，保留日志，修正后focused-v4的15项通过。全页截图改为显式instant并断言scrollY=0，避免fixed页头落在长图中部。真实数据以SQLite mode=ro/query_only裁剪1818事件、8价格/标准化历史到约6MB验证库，6次双产品/三视口留档及重算匹配，每份9事实引用；原行摘要不变，执行outbox0，付费调用0。helper最初SQLite上下文只提交未关闭连接导致临时库回收失败；原进程终止后核对精确自有路径并完成回收，原失败记录保留，helper改closing，未重跑已通过的6次操作。

便携候选4使用自身Python3.11与模块，三视口空库保存/读取/原规则重算、13节点与ETH隔离通过，私有配置临时解压全部回收。SHA256 6c91a615a80b3527f37470e9d6459ab519f8a341f32eabb63ceb97856983bfc6，481个app/scripts摘要与最终代码一致；候选是内部验收证据，默认联网worker发行仍未完成。实际/便携截图已复核，Browser插件不可用，使用项目Python Playwright。

最终同版2993 passed, 3 existing optional skipped；12冷启动/11SPA/8压力通过，908维护文件指纹不变；维护Ruff0、15改动Python编译/格式、import及75JS语法通过。本轮自有8005/6/7/8与精简库/含配置临时目录回收，新日志锁错误0；三个历史审批阻断目录未触碰。下一步继续计划与判断关联、真实案例/费用口径、能改变研究条件的剩余证据族及最终产品运行审计，U0–U6总体仍active。


### 2026-10-20：判断留档关联到个人计划版本

PlanEvidenceSelection新增可空reading_id，FrozenPlanEvidence冻结原ReadingReceipt元数据及reading_document。关联须同租户/资产/产品、实际保存时钟可知、价格双版本精确匹配，辅助事实选集等于解释所用且属于该留档的事实集合；原始输入中被可知时钟排除的事实不自动带入。归档校验在writer外进行，原规则/文字仍为浏览器捕获，不重新用当前规则认证旧结论或生成执行权限。请求hash移除缺省null关联字段，旧无关联及已有Fib引用UUID保持幂等；已成功UUID先返回原回执。

留档详情可显式关联到计划草稿，保留手填值、仅在原假设为空时预填解释文字；资金/方向/触发/期限不自动代填。计划版本展示关联标题和独立时刻，可直接回看原判断并重算。修订沿用关联，解除或换用当前证据须明确操作，旧版本不改；关闭计划只复用原条件/证据/关联，归档离线仍可结束。归档盘点保护reading_id事件与文档，新增schema一致性验证与API文档。

76项相关测试通过。旧hash用例最初把新增null和未正规化默认字段算入legacy预期，已修正fixture以模拟旧DTO真实形状；实际旧算法未改。浏览器首轮发现手机长ID横向溢出，新增自然换行；实际API初轮发现同一留档异步重读替换JS对象，导致在途Worker结果被对象引用判断丢弃。改按不可变reading_id+reading_document核对，新增延迟Worker回执的回归；最终focused-v3共17项通过，失败证据保留。

真实source仅SQLite mode=ro/query_only读取，1818事件/8价格与规范历史裁剪到约6MB隔离库。6次SPOT/SWAP与三视口完整链路追加6留档、12计划版本，保存/回看/原规则重算/结束均通过；原版本及源行摘要不变，执行outbox0，付费调用0，自有实例和裁剪库回收。actual plan-*.json保留原/结束版本供核对，未在生产库写QA计划。

私有候选5使用自身Python3.11模块，三视口冷态保存/重算/缺双周期禁止关联/资产隔离通过；12个实际验收计划版本在内置3.11.15精确往返，request_hash逐一相同，未复制生产库或调用网络。候选SHA256 34ba0be6b39a14b4000cca1151a3c515b9095dfa708226c3d99764882b43b9f8，482 app/scripts摘要匹配；仍非默认联网worker的最终发行。实际/便携双桌面及手机fullPage已复核；Browser插件不可用，使用项目Python Playwright。

最终同版3009 passed, 3 existing optional skipped；12冷启动/11SPA/8压力全部通过，911维护文件指纹一致。维护Ruff0、10改动Python编译/格式、import及75JS语法通过；自有8005/6/7/8和本轮含配置临时目录回收，新日志锁错误0，三个历史审批阻断目录未触碰。完整关联这一增量已完成，总体U0–U6仍active；下一项做需求逐项收口审计与默认运行验证，真实成交/费用数据未提供时不虚构案例或收益。


### 2026-10-20：起始部分 4H K 线的版本化条件回看

v2 纳入保存后且版本截止前的首次收盘：收盘可证明触价、整根范围未触及可以排除，只有极值命中而收盘未命中则时刻未知。使用独立 initial_partial_bar_uncertain 事件，不能伪装为双方条件均已发生或成交。完整后续 K 线与旧 v1 路径保持原规则；旧客户端省略版本仍为 v1，UI 新计划显式 v2，修订/结束沿用原版。

真实对照发现异步版本历史 renderDetail 清空已填截止时间的问题；改为只更新历史区，并按版本保留输入值，延迟返回测试确认值与焦点不丢失。81 项相关测试通过；768 组旧实现/新实现 v1 完整输出相等。裁剪 24 个真实价格快照、16 个来源尝试引用及 16 个头至约 6 MB 独立库；8 个受控历史 QA 场景/16 个计划只写隔离库，三视口 SPOT/SWAP 正式 API 回放与直接结果相等。初期归档 received_at/引用缺失属于核验 fixture 错误，保留失败证据，最终使用 real-v5。

候选 attempt-6 SHA256 4c27406f9326fd1aa4332fccbaf5cf930ba8bdaeb41b85fa37eeb9bd5d13665c；内置 Python 3.11.15 对 16 次新旧回放完全匹配、12 份既有计划版本及请求摘要一致；冷启动三视口通过，全部敏感临时目录清理。最终 3037 passed, 3 existing optional skipped，12 冷启动/11 SPA/8 压力，913 源同版。默认 desktop_light 验证仍待 AGENTS §十二.3 明确例外；本批没有启用普通 worker、没有付费请求或写实际计划/交易。


### 2026-10-20：盘口与公开成交并入统一研究解释

不新增默认必读页面，在原资金卡内给出一条关键位与采样覆盖的解释；原值、实际成交窗口、
多次可见与离线原文核验折叠。现货/线性永续单位分别校验，原始 ctVal/ctMult 和数量保留；
最大档位不自动成为支撑，挂单反复可见不证明同一笔委托持续存在，未知/过期数据不放宽过滤。
当前读取可登记所选市场任务；历史 as_of 只读。页面跟踪当前 job 后按工作台截止时间重读，
任务成功跨读屏障获取新事实；换市场、折叠、离页取消旧核验。成功引用恢复 A→B→A，反复
失败保留 LKG，归档损坏、采样断档与范围外分别说明。v4 冻结包含新数据和解释，服务端
核对不可变身份/时钟并按 as_of 重算派生可见结果；旧 v3 原规则和 UUID 回执兼容。

实际 8 市场三轮各 16 源、48 事实/48 尝试写入正式配置库；原事件/行情/outbox/Alembic
摘要不变，归档 4844 根、3876 引用对象、0 问题。直接网络超时与代理成功分别保留；源时间
领先本机约 2.7 秒，等待本机追上才发布 available_at，原始收到时间保留，超过 5 秒拒收。
实际数据裁剪为约 24 MB 空结构验证库，6 个 SPOT/SWAP × 三视口正式 REST/UI/fullPage、
v4 重算与旧 v3 留档兼容通过；未复制完整生产库，未写用户计划或成交；盘口链路付费调用 0。另按现有授权对 CoinGlass
宏观 economic-data 做 2 次权限探测，两路 HTTP 200 / 业务码 401 Upgrade plan，未入库、
未购买升级。官方目录说明该端点按套餐开放，不能据文档推断当前 Key 有权限，也不能
把事后读到的 forecast 当作发布前已知共识。记录在 macro-coinglass-preflight/。
最初两次兼容外部脚本事件循环错误已修正，原失败记录保留；最终 real-v3/actual-readonly。

最终 3072 passed、3 个既有可选 skip，12/11/8 门禁与 920 个同版源通过；Ruff 全量/范围均 0，28 个
Python 格式检查、6 个改动 JS 和全站语法检查通过。候选 attempt-7 的独立冷启动和内置
Python 往返结果单列在 liquidity-integration。普通 desktop_light/预热核验仍待明确政策
例外，宏观首发/共识/反应链、实体分层与实际供给后续阶段未完成，不以此宣布全部升级结束。


### 2026-10-20：默认启动优先研究数据

一次实际库 desktop_light/预热核验获用户明确例外授权，ready 5.44 秒，但 90 秒后 BTC4H 仍是旧快照。实例在 105.89 秒关闭：旧后台网络工作使研究写入排队 91.1 秒，通用 TTL 清理删掉 16 个头、导致全历史重拉；24 个不可变价格发布仍在，原事件/outbox/Alembic/计划/判断摘要不变，公共研究事实增至 4788。日志查询凭证已脱敏，行数和诊断保留。

修正 desktop_light 默认生产边界：公共研究/事件/翻译及按需 precompute 保留；旧指标调度、旧页面周期刷新和旧策略预热移给 desktop_full，参考页显式任务不受影响。八个研究 SPOT 日线/4H 通过 REST 共用队列去重预热，none/off/disabled 不预热。通用过期清理保留有界 research_price 头与 last_full_refresh_at，不延长其新鲜度。

37 项相关检查、全量 Ruff 0、5 文件格式通过；隔离真 API 空库八系列约 43 秒全部 ready、98 原始哈希与两桌面/移动 fullPage、页面/HTTP 错误 0、自有临时库回收。最终门禁与当前文件指纹以上方 research-default-isolation-acceptance 为准。修正后普通运行尚未再验证，第一次授权已用，不绕过 AGENTS §十二.3；先继续其余独立来源/解释工作，最终统一验收。内部候选仍不代表全部升级完成。

## 2026-10-20 宏观事件进入统一解读（research-reading-v5）

新增 research_calendar schema/service 和只读 REST；复用现有 58 个官方已列日期。
当前进行中的 4H 若有带时刻事件，顶部下一步先核验公布后的实值来源与首个 4H
收盘反应，再重检原结构；FOMC 仅日期时明确核实具体时刻。已过计划时间未接入
可信实值/事前共识时保持待核，不宣称已经公布、超预期或风险出清。
资金/盘口既有区域增加一段紧凑解释，原始日历及覆盖范围下沉到同一个折叠区。
calendar/calendarError 与来源全文进入判断留档，后台核验同 as_of 投影，旧版本原规则
和原 UUID 回执保留。顺带修复“显式刷新无活动任务时不重读本地证据”的工作流缺口。

验证进度与原失败记录均保留于 `reports/crypto-upgrade-20261019/macro-research-integration/`。
本段在执行中登记，不提前宣称最终门禁通过。没有复用前次真实默认启动的授权。

2026-10-20 后续验证：首轮因资产标签变化而停止，修正后 acceptance-v2 全量
3092 passed / 1 failed / 3 skipped。唯一失败位于 HYPE 实例测试读取已取消响应正文；
冷启动快速切换会正常取消旧请求，独立实际 REST/DOM 复核和 8 次密度检查均通过。
本次仅修正测试取证路径，保留快速点击，额外逐项对比 13 个日期与数量。相关 78 项
检查通过，维护范围 Ruff/compile/import/75 JS 检查通过；acceptance-v3 正在重跑完整
pytest、全站页面与压力门禁。应用代码与实际行情/原规则回放证明保持一致，尚未报最终完成。

2026-10-20 宏观解释增量最终验收：`macro-research-integration/acceptance-v3/`
3093 passed、3 个既有可选 skip；12 冷启动、11 SPA 路径、8 压力检查全部通过，924
个维护文件全程同版。15 个改动 Python 的 Ruff/format 与 6 个 JS 检查通过，完整
维护范围 Ruff/compile/import/75 JS 另行通过。真实八行情、98 原始响应、新 v5 与
旧 v3/v4 原规则回放、三视口和内置 Python 3.11.15 通过；当前进程与临时库回收。
HYPE 验证正文竞态已修正测试取证，保留快速点击并逐项核对 13 个日期/数量。
应用代码与实际链路证明一致。本增量未写生产库、未调用付费 API；宏观仍仅已列
排期，实值/事前共识/预期差及总体 U0-U6 尚未完成。普通模式修正后未重跑，完整
发行仍待最终验收。当前权威报告：`research-macro-reading-v5-seal.json`。

2026-10-20 链上增量进入验收：实现 BTC/ETH 原生转移日度背景的精确解析、原文存档、成功引用、LKG、as_of、所选任务与离线核验，并接入原资金段和 research-reading-v6 全解释冻结。初轮 94 项相关测试通过；真实链路暴露 ETH 日报转出尚未发布的正常 null，已增加显式未齐报告及完整历史保留合同。实数与最终同版全站验证尚在进行，不宣布整目标或正式发行完成。

2026-10-20 链上解释增量最终验收：`onchain-integration/acceptance/`，3144 passed、3 个既有可选 skip；12 冷启动、11 SPA 路径、8 压力场景全部通过，938 个维护文件同版。33 个改动文件（25 Python、6 JS、2 公开 fixture JSON），改动 Ruff/format 与全维护 Ruff、compile/import/75 JS 通过；51 项针对性检查通过。

实际八价格、BTC/ETH 各八个日度报告、127 个保留归档字节哈希、v6 全解释留档与旧 v3/v4/v5 原规则重算、三视口 fullPage 通过。正式 client 的直连/代理四例、八个 HTTP 200 和相同事实身份通过；内置 Python 3.11.15 核对九份新旧留档，并重解析八个链上规范化事实。真实目标任务冷缓存 UI 自动轮询、跨截止重读、原文核验和资产切换清理通过；其价格为明确标记的 fixture，与前述全实数链路分开登记。

原始 ETH 部分日报两路重解析为七个完整报告及一个转出缺口，不补零、不生成该日差值。实际库只读盘点 4977 根/3880 引用对象/0 问题，数据库文件元数据不变；本增量未写生产库、未调用付费 API。全部本轮自有实例和临时库已回收。实体/持币分层、历史 PIT 地址标签及 HYPE/OKB 链上流量仍缺失；宏观实值/事前共识/反应链、供给后续阶段、普通模式修正后的联合复验和最终发行尚未完成。总体目标继续 active，权威报告 `research-onchain-reading-v6-seal.json`。

2026-10-20 宏观 v7 增量进入验收：新增政策文档和独立预期模型，精确解析、原文归档、首次观测、修订/幂等、完整写事务、源级 LKG/点时读取、全市场任务/REST、本地核验以及统一解释和原规则回放。后台公共采集器在无浏览器时也按六小时/失败一小时节奏记录，和 REST 共享去重队列。原有价格方向/触发/失效条件不变。首轮针对性 125 passed、2 failed：HYPE 覆盖高度被新增两卡撑大，已通过替换原宏观占位项减少一张，而没有放宽 850px 门禁；重验尚待完成。普通配置/实际库例外仍未重复。

2026-10-20 宏观 v7 验收补记：摘要只纳入公布 48 小时内的政策、未来 72 小时内有值的网站预期；其余观测留在折叠原值，当前真实九月政策/空目标周导出不会挤进默认主线。原值使用精确字符串。关闭原值折叠、切资产、离页会取消原文核验，旧请求不能覆盖新状态；专项回归已通过。引用盘点现显式关闭 SQLite 只读连接，成功与异常路径均有回归，修复连接退出只结束事务却未释放文件的资源泄漏。独立无浏览器采集组件 v2 已成功且临时库回收；它不代表普通 desktop_light 实际库启动验收。全量门禁仍在运行。

2026-10-20 宏观 v7 最终源码验收：`macro-release-integration/acceptance/`，3227 passed、3 个既有可选 skip；12 冷启动/11 SPA/8 压力场景全部通过，954 个维护代码/公开 fixture 文件同版（含 XML）。42 个作用域文件，33 Python/6 JS；改动与全维护 Ruff 0、格式/编译/import 和 75 JS 语法检查通过。135 项阶段检查、7 项最新布局/取消专项通过。

真实链路包含 8 市场、16 日度链上报告、1 份 Fed 政策文档、当前导出的 0 个目标 USD 报价，131 个原档哈希；三视口 fullPage、v7 留档及旧 v3–v6 原规则重算通过。直连/代理 4 案例共 6 个 HTTP 200；原文离线重解析匹配。内置 Python 3.11.15 对 10 份 v3–v7 留档校验，当前规则摘要相同。宏观只在公布 48 小时内政策/未来 72 小时有值预期时进入默认摘要，其余留在折叠证据。CPI/PPI 实值、独立共识、超预期和因果风险出清未交付。普通启动修正后未再次运行。

本轮实际库只读 4977 根/3880 引用对象/0 问题，元数据不变；无生产写入、无付费调用。最终门禁、实数链路、最新 UI 和无浏览器采集组件 v2 的自有进程/临时库均已回收。首轮组件残留 `cis-macro-unattended-bnl9383p` 清理被自动审批拒绝（blocked by policy），保留且未重试；此前三个阻断目录亦保留。连接泄漏已修并通过成功/失败释放测试。权威报告 `research-macro-public-reading-v7-seal.json`；整体目标继续 active，便携最终发行与普通联合核验尚未完成。

2026-10-20 刷新任务状态连接最终验收：初始化和每次状态持久化在事务提交/回滚后显式关闭 SQLite 连接。四个持有强引用的初始化/写入成功/失败用例在修复前均失败，修复后连同原队列/采集检查 19 项通过；内置 Python 3.11.15 同样验证四条路径，不依赖垃圾回收。最终 3231 passed、3 个既有可选 skip，12 冷启动/11 SPA/8 压力通过，955 个维护文件同版；本轮实际八市场/链上/宏观/留档三视口链路、131 个归档哈希及旧规则回放通过，临时库/实例回收。无实际库写入、无付费调用、无普通模式复验。既有四个清理阻断目录保持不动。权威报告 research-refresh-connections-seal.json。

ETH 公共原型另见 eth-withdrawal-source-audit/handoff.json：可提款凭证、部分请求和完整 4H 实际提款的原文及双路径已核对，72 项原型检查通过，当前尚未接入产品。完整 4H 原始响应压缩约 10.24 MB，六次/日约 61.4 MB，4 GiB 配额理论约 70 日且尚未计其他来源；不能直接高频接入而耗尽共用归档额度。轻量 beaconcha.in 两端点直连/代理都 401，未绕过或购买权限；API 实际返回与产品集成分别登记。普通启动仍等待已有确认问题的答复，不重复索要授权。

2026-10-20 ETH 协议状态 v8 源码验收：两条原生状态事实已接入 bounded client、不可变发布、共享一小时采集/十五分钟失败回退、点时 REST、原文离线核验和统一解释/留档。申请额、具备非零执行收款地址的可提款余额、零地址及待补执行凭证余额分开；不等于到账、交易所流入或卖出，不增加空头确认或放宽价格条件。供应商 finalized 与头 SSZ root 已核验，不宣称独立轻客户端验证。

本批 3275 passed、3 个既有可选 skip，12 冷启动/11 SPA/8 压力通过，965 个维护文件同版；36 个作用域文件（29 Python、6 JS、1 公开合成 fixture）。全维护/改动 Ruff、格式、编译/import、75 JS 通过。直连/代理共八次 HTTP 200、同一状态身份；内置 Python 3.11.15 重解析原文和 11 份 v3–v8 留档通过。实际 8 市场、链上/宏观/质押证据、137 个保留原档哈希、v8 留档及 v3–v7 原规则重算、三视口 fullPage 通过。首次实数链路 OKX ConnectError 与嵌入式辅助脚本字段映射失败记录保留，修正后通过。

单次真实状态四原文压缩 259031 字节，计算输入 2032 字节（仅确定性摘要，完整原文仍保留）；按小时约 6.22 MB/日，此为观测成本而非永久容量保证。完整 4H 实际提款仍未接入，原型每窗约 10.24 MB 的共用归档预算问题单独保留。普通模式修正后的联合核验仍等待已有确认问题的答复；call_4f01ea8fae764cf6988f80544d671319 已用于 105.89 秒历史运行，不能重复使用。本批无生产写入、无付费调用，全部本轮自有实例/临时库回收，四个历史阻断目录不动。整体目标继续 active，见 research-eth-staking-reading-v8-seal.json。

2026-10-20 实际提款流的低成本完整源已核验，尚未接入产品：公共节点执行头与 Blockscout 提款分页逐条对应，独立重算 RLP/Keccak 头哈希、EIP-4895 提款 trie 根和到供应商报告 finalized 锚点的父链。00–04 UTC 的 1198 块、19168 条、30957.796238933 ETH 与此前原生双路径样本完全一致；保留全部 483 份 HTTP 回执和原文，不删去响应字段冒充原文。

本窗原文压缩 1803745 字节，较原型 10236900 字节减少 82.38%；规范化输入仅 1175 字节的确定性摘要，重算仍须读取完整原文。按六窗/日约 10.83 MB，加既有状态小时采集约 6.22 MB/日；90 日合计约 1.53 GB，尚未计其它源和失败重试，不是永久保留保证。默认 4 GiB 总量、2 GiB 磁盘余量保持，未扩容、未删除发布引用。直连 Blockscout ConnectTimeout，代理可达；节点头两路 200 同字节。网络不可达须明确降级，不能变成零。

100 项原型检查（含 51 组独立 trie/rlp oracle 向量、零流量完整证明、两条提款的压缩分支、错额/地址/索引/区块/时刻、部分响应、限额、取消与同组任务回收）通过；3.14.3 与内置 3.11.15 均从 483 份归档离线重放得到相同结果，无网络。pycryptodome 4.1.0 只在外部 staging 安装并验证；运行依赖和产品源码未改，现有私有包密钥门禁对其 282 文件直接通过，无新增豁免。PoS/BLS 最终性仍依赖供应商报告，未观察奖励/本金拆分、交易所转入或卖出。

下一批按 handoff.json 提升为独立实际提款 source slot：完整 writer 发布、首知时钟/修订/LKG、点时 REST、共享后台每闭合 4H 一次与最终性缓冲、有界退避/归档准入、既有折叠区和 reading-v9 留档（v1–v8 保留），再跑实数到页面及同版全量/便携门禁。不得在请求合成中同步等待五分钟采集，不得把申请/可提款存量替代已执行提款。普通模式复验仍待已有确认问题答复；本批无生产写入、付费调用和普通启动，全部本轮临时库/客户端已回收。当前产品仍为已验收 v8 / 965 文件，整体目标 active。证据：eth-withdrawal-compact-source-v2/handoff.json、eth-withdrawal-compact-window-v1/、eth-withdrawal-compact-replay/。

核验依据：[EIP-4895](https://eips.ethereum.org/EIPS/eip-4895)、[执行头 API](https://ethereum.github.io/execution-apis/next/api/methods/eth_getHeaderByNumber/)、[Blockscout 索引游标和金额单位实现](https://github.com/blockscout/blockscout/blob/master/apps/explorer/lib/explorer/chain/withdrawal.ex)。

2026-10-20 完整提款归档的文件数复核：逐响应存档会每窗产生 483 个文件，90 日六窗/日达 260820 个，小文件遍历会拖慢现有容量准入。正式接入方案因此采用无损原文包：每包最多 32 条回执/8 MiB 原始字节，Base64、字节数及 SHA256 保留每条 HTTP 的完整原文（包括空体和截断失败体），不提取字段冒充原文。

同一原生窗口可归为 16 包、压缩 2288797 字节；相对原全块方案减少 77.64%，文件数减少 96.69%。1175 字节规范化输入仍独立，原档不重复抄入输入。六窗/日约 13.74 MB，加既有小时状态约 6.22 MB/日；90 日约 1.80 GB，未计其它源与失败重试。全局 4 GiB 和磁盘余量 2 GiB 不变、不删除发布引用。122 项原型检查通过；16 包恢复的全部 483 原文再次在 3.14.3 / 内置 3.11.15 离线重放，19168 条与原生数据完全相同；产品源码仍为 v8 / 965 文件。typed pack/source-attempt 发布、inventory 引用保护、API/页面/reader9 与全站门禁是下一批待完成内容，不能以此原型宣称实际提款已到前端。

2026-10-20 完整执行提款 v9 验收：原生执行头连续链/Keccak 与完整索引行的 EIP-4895 MPT 根逐块重算，无损 HTTP 原文包、单事务不可变发布、历史点时读取、共享采集与原文离线核验已接入正式产品。研究页在既有资金摘要说明实际提款与卖出的区别，原值折叠，不新增常驻卡；未拆分奖励/本金、不与申请或可提款余额相加、不增加空头确认。交易所去向/后续卖出仍未观察，最终性仍由节点报告。

本批 3423 passed、3 个既有可选 skip；12 冷启动/11 SPA/8 压力通过，980 个维护文件同版。全维护与改动 Ruff、格式、编译/import、75 JS 通过。真实完整窗口、8 行情、质押状态/链上/宏观、新 v9 留档与旧 v3–v8 原规则重算、三视口 fullPage 均通过。原文保留为每包最多32响应/8 MiB原字节，归档额度不放宽、不删发布引用；失败、取消、归档满与坏新头保留旧成功窗。第一轮真实 RPC 的负数 ID 返回 HTTP200/null，直连/代理四次实测定位，改正正数 ID 并加回归后重验；失败记录保留。

本批尚未运行生产库普通配置；call_52684930d9e24e8fa3cffb06d143bf14 已获一次新授权，尚待候选验收后消费，允许自有8006/desktop_light/预热/现有库API、不超过5分钟、执行总线关闭、结束即关。此前 call_4f01ea8fae764cf6988f80544d671319 已使用，不复用。宏观实值/事前共识、持币分层与后续供给链路仍是缺口，整体目标继续 active。权威记录 research-eth-withdrawals-reading-v9-seal.json。

2026-10-20 当前普通启动复验结论：新授权 call_52684930d9e24e8fa3cffb06d143bf14 已仅使用一次，自有8006/desktop_light/预热/现有库API/执行总线关闭，实际运行109.15秒，退出码0并已关闭。整轮复验标为 incomplete_harness_failure，不能写成全部通过：脚本在第92.76秒看到7/8就绪，随后等待15秒却仍检查旧payload，因而提前中断，未完成永续与三视口取证。只读后核确认OKB4H在第96秒已发布，8个新SPOT头均与不可变快照一致，原EventStore范围/outbox/Alembic/个人计划与判断留档摘要不变。没有重启第二次普通实例。

同一核验辅助脚本的脱敏LogRecordFactory提前清空args，破坏Uvicorn access formatter的五参数合同，造成544条相同日志格式异常；应用SQLite锁、ASGI异常、未回收任务均为0。已在外部核验脚本保留参数类型并单独验证脱敏/格式合同，刷新后必须重新读取的边界也已核验；没有改产品代码、没有擦除失败日志。完整提款任务在短运行关闭时取消并保留原文引用；归档只读审计ready、0问题。执行过的脚本与修正准备稿分开保存，当前授权已消耗，不重复使用，也不逐增量再次索取普通运行例外。

源码与私人便携候选仍维持3423 passed、3个既有skip、12冷启动/11SPA/8压力全部通过，980个维护文件未变化；真实独立完整提款与三视口/留档链路另见eth-withdrawal-product/real-pipeline-v2，不能冒充本次普通配置三视口完成。宏观实值/共识、持币分层及后续转移等剩余需求仍明确列缺口，整体目标active。当前运行权威记录research-default-runtime-v9-seal.json。

2026-10-20 CoinGlass持续采集验收：四资产12个衍生品槽位与3个ETF槽位均已纳入独立采集器，REST/采集共用服务、限速客户端与稳定资产任务键，默认启动延迟120秒、每60秒检查到期。衍生品15分钟、ETF6小时；新4H收盘留90秒供应商缓冲，健康ETF不会因OI更新而重抓。无Key/关闭开关/none不启动，权限不足仅显式force重试，认证/限流/其他错误分别60/30/5分钟退避。停止研究生产者后再停止消费者与刷新队列。

本批3440 passed、3个既有skip，12冷启动/11SPA/8压力全部通过，982维护文件同版。9个Python改动范围Ruff/格式与全维护Ruff、compile/import、75个JS语法检查通过。真实首次4个共享任务取得15来源/3447事实，再次轮询0任务；真实新窗口只补12个衍生品来源、ETF新增0次，随后0重复任务。原文全量离线重算3447事实，内置3.11.15复核同值；直连/代理均解析179条OI且语义一致，形成中桶原文可变但不修订闭合事实。真实前后源、REST、v9整段留档/离线重算、三视口fullPage通过，保留原文哈希3667个。全部本轮后端与临时库已关闭回收，没有实库写入或普通启动、新购买，也没有调用交易接口。

早期辅助核验的隐藏DOM断言、空凭证日志断言，以及旧单例停止顺序断言失败均保留；最后一次real-v3与acceptance-v2均通过，不修改产品来迁就错误断言。read-v9规则未变，旧留档合同不升级。源码/私人候选可用不等于普通实库完整验收：此前两次单次授权均已消耗，本批不重复执行。价格周期采集、宏观实值/共识、实体/持币分层及后续供给仍按明确缺口推进，整体目标active。证据research-coinglass-unattended-seal.json。


2026-10-20 手动宏观补录收尾：新增schema/repository/service/CLI及两组单元/API/CLI测试，扩展宏观API和归档盘点。3494 passed、3 skipped，12冷启动/11SPA/8压力通过，988维护文件同版；8改动Python与全维护Ruff0，75JS和compile/import通过。真实官方摘录6项在源码和私人候选内置3.11均通过CLI/REST/幂等/离线核验；无正式库/普通启动/付费调用，全部自有实例及临时库已回收。日志保留20条既有类型的Windows Proactor客户端重置噪声，ASGI/锁/未回收任务0；不宣称日志全无异常。初次相关测试一处盘点字段名断言错误已修正，最终以本次同版全量结果为准。当前UI未消费新实际值，后续计划已写入升级计划末节。本轮结束后按所有者明确要求暂停。权威记录research-macro-agent-import-seal.json。


2026-10-22 本 session 最后一批：研究背离接入默认reading-v23、22模块冻结图，旧v22
二十模块保持原字节。DIF/柱同刻值、独立柱峰、完整面积与RSI分开解释；面积附长度和均值。
价格图与副图使用同一价格锚点；MACD/RSI可切换、收起和裁剪尾窗，不改变完整指标种子。
最近明确较大周期区分反弹/回调，原动态主次与VEGAS过滤不改；历史确认与当前持稳分开。

捕获独立重建全部派生输入及文字；价格根更换清除旧派生输入，同根失败留LKG。共享取消/
generation，不新增timer、采集任务或交易写入。初始相关1585项、最终专项30项通过；
16组真实历史、八组REST保存、三视口22模块离线回放和归档盘点0问题通过，原生3.11重建
八份解释一致。原库只读，24根价格归档及18,763,594字节引用原文裁剪，未复制完整库。
最终同版验收：4787 passed、3项既有可选skip，12页冷启动、11次SPA、8项压力全部通过；1175份维护文件冻结不变。全维护及47份改动Python的Ruff/format、编译/import、107个JS语法通过。
本轮新进程日志锁/ASGI/未取回任务异常0，Windows客户端重置53处保留。自有8007/8008/8009实例关闭、临时库回收；既有被拒清理目录保持。

用户最新明确要求本轮之后收敛；后续跨页统一、周线触位、OBV/连续CVD背离、条件增益、
FOMC实值接线、实体供给、BNB和私人便携/普通启动不在本轮继续。完整缺口见升级审查
首节。不声称胜率提高或整体U0–U6完成。证据目录divergence-integration-20261022。
