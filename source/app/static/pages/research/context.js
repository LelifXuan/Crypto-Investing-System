import { priceView } from "./model.js";
import { researchReading } from "./reading_v28.js";
import { matchesParticipationTrace } from "./participation_reads.js";

const errors = {
  okx_liquidity_clock_ahead_excessive:"行情源与本机时钟偏差超过接收上限，保留旧证据",
  okx_liquidity_book_stale:"来源返回的盘口时间过旧，保留旧证据",
  liquidity_attempt_metadata_invalid:"采集回执的时钟或身份待核对，保留旧证据",
  liquidity_publication_invalid:"发布引用待核对，保留可核验旧证据",
  "okx_unavailable:ConnectTimeout":"当前配置的网络路径超时，保留旧证据",
  coinglass_api_key_missing: "未配置来源权限",
  coinglass_endpoint_not_entitled: "当前套餐未开放",
  coinglass_scheduled_supply_mapping_pending: "计划阶段映射尚未纳入",
  research_archive_quota_exceeded: "归档容量已达上限，保留已有证据",
  research_archive_disk_reserve: "磁盘余量不足，保留已有证据",
  research_archive_writer_busy: "归档写入繁忙，保留已有证据",
  research_archive_unavailable: "归档暂不可写，保留已有证据",
  research_capture_reference_missing: "采集发布引用不完整，保留历史观察",
  research_capture_reference_invalid: "发布引用待核对，保留上次可核验数据",
};

function observation({ id, label, scope, view, record, failed = false, note = "" }) {
  const exists = Boolean(record), status = view?.status;
  const state = failed ? (exists ? "last_known" : "read_failed") : exists ? (
    status === "ready" ? "published" : "last_known"
  ) : status === "building" ? "building" : view?.error_code === "coinglass_endpoint_not_entitled" ? "permission" : "missing";
  return { id, label, scope, state, displayable: exists, current: state === "published",
    eventTime: record?.fact?.event_time || record?.analysis?.event_time_ms,
    knownAt: record?.fact?.available_at || record?.analysis?.available_at,
    checkedAt: view?.checked_at,
    note: errors[view?.source_error_code || view?.error_code] || note || (state === "building" ? "任务进行中，尚无事实" : state === "missing" ? "未取得可展示的观测" : "") };
}

export function coverageRows(state) {
  const reading=researchReading(state);
  const windowNote = {ready:"窗口对照及复测见判断依据",last_known:"保留上次窗口核验，待更新",last_known_error:"窗口对照与复测核验读取失败，保留上次核验",read_failed:"窗口对照与复测核验读取失败，保留同版本上次核验",pending:"窗口对照及复测尚待核验"}[reading.windowStatus];
  const rows = ["1d", "4h"].map((timeframe) => {
    const view = priceView(state, state.asset, timeframe), snapshot = view?.snapshot;
    const weekly = timeframe === "1d" ? state.observations?.weekly_context : null;
    const weeklyNote = weekly && snapshot && weekly.source_snapshot_id === snapshot.snapshot_id && weekly?.source_series?.asset === state.asset && weekly?.source_series?.product === state.product
      ? `；完整周 ${weekly.closed_weeks}${weekly.status === "history_gapped" ? " · 断档" : ""} / VEGAS需676周` : "";
    return observation({ id: `price_${timeframe}`, label: timeframe === "1d" ? "日线价格 / 均线" : "4H 价格 / 结构", scope: `OKX ${state.product} · UTC · USDT`, view, record: snapshot, failed: state.priceReadError,
      note: (snapshot?.analysis?.ema?.["676"]?.status === "immature" ? "EMA676 历史不足" : "均线排列与已确认分形锚点") + (timeframe === "4h" ? `；${windowNote}` : weeklyNote) });
  });
  const cg = state.coinglass?.asset === state.asset ? state.coinglass : null;
  const addCG = (id, label, scope, note) => {
    const view = cg?.sources?.find((source) => source.metric === id);
    const paired=reading.windowSources.find((source)=>source.slot === id);
    if (!view?.record && paired?.after) {
      rows.push(observation({id,label,scope,view:{status:reading.windowStatus === "ready" && paired.availability === "ready" ? "ready" : "stale",checked_at:paired.observed_at},record:paired.after,note:`由独立同窗核验提供事实；最新列表暂缺。${note}`}));
    } else rows.push(observation({id, label, scope, view, record:view?.record, failed:state.coinglassError, note}));
  };
  addCG("oi", "持仓量 OI", "CoinGlass 跨所汇总 · USD · 4H", "USD名义持仓；CVD与数量OI另列");
  addCG("funding", "资金费率", "OKX USDT 永续 · 4H", "费率 OHLC");
  addCG("liquidation", "已发生清算", "Binance / OKX / Bybit · 4H", "样本交易所已发生量");
  if (state.asset !== "OKB") addCG("etf", "ETF 净流量", `${state.asset} 供应商 ETF 名单 · 报告日`, "日度净流量");
  else rows.push({id:"etf",label:"ETF 净流量",state:"not_applicable",scope:"OKB",note:"暂无对应 ETF 来源"});
  if (["ETH", "HYPE"].includes(state.asset)) {
    const view = state.evidence?.asset === state.asset ? state.evidence : null;
    const metrics = state.asset === "ETH" ? [["validator_queue_eth", "ETH 进入 / 退出队列", "公开日度报告，尚无实际提款 / 卖出阶段"]] : [
      ["assistance_buyback_gross", "HYPE 最近一笔回购", "最近一笔成交"],
      ["assistance_fund_burned_stock", "HYPE 基金存量", "累计公开销毁量"],
    ];
    for (const [id,label,note] of metrics) rows.push(observation({id,label,scope:state.asset === "ETH" ? "Validator Queue · ETH" : "Hyperliquid Assistance Fund · HYPE",view,record:view?.records?.find((item) => item.fact.metric === id),failed:state.evidenceError,note}));
  }
  if(state.asset==="ETH") {
    const staking=state.ethStaking?.asset==="ETH" ? state.ethStaking : null;
    const current=staking && Date.parse(staking.as_of)===Date.parse(state.data?.generated_at);
    rows.push(observation({id:"eth_staking_state",label:"ETH 协议提款等待状态",scope:"公共节点 · 同一最终确认状态",view:staking && !current && staking.status==="ready" ? {...staking,status:"stale"} : staking,record:staking?.records?.find((r)=>r.fact.metric==="full_withdrawal_eligible_balances"),failed:state.ethStakingError,note:"提款等待状态；实际卖出去向未知"}));
    const withdrawals=state.ethWithdrawals?.asset==="ETH" ? state.ethWithdrawals : null;
    const flowCurrent=Date.parse(withdrawals?.as_of)===Date.parse(state.data?.generated_at);
    rows.push(observation({id:"eth_withdrawals_4h",label:"ETH 已执行提款",scope:"完整 UTC 4H · 执行头与提款根核验",view:withdrawals && !flowCurrent && withdrawals.status==="ready" ? {...withdrawals,status:"stale"} : withdrawals,record:withdrawals?.records?.[0],failed:state.ethWithdrawalsError,note:"奖励与本金未拆分；卖出去向未知"}));
  }
  if (state.asset === "HYPE") {
    const schedule = state.evidence?.asset === "HYPE" ? state.evidence.supply_schedule : null;
    if (schedule) rows.push({id:"vesting",label:"计划解锁",scope:"计划排期 · HYPE",state:"published",displayable:true,current:true,eventTime:schedule.observed_at,knownAt:schedule.observed_at,
      note:`${schedule.nodes.length} 个计划节点；实际领取与可售量待核验。`});
    else rows.push({id:"vesting",label:"计划解锁",scope:"计划排期 · HYPE",state:"missing",displayable:false,note:"计划排期待读取"});
  }
  rows.push(
    {id:"onchain",label:"持币分层 / 实体流量",state:"not_included",scope:state.asset,note:"暂无实体买卖数据"},
  );
  const calendar=state.calendar;
  const listed=calendar?.scope === "GLOBAL" && calendar.status === "schedule_only" && calendar.coverage?.length;
  const current=listed && !state.calendarError && Date.parse(calendar.as_of) === Date.parse(state.data?.generated_at);
  rows.push({id:"macro_schedule",label:"宏观官方排期",scope:"全市场背景 · CPI / PPI / 非农 / FOMC",state:listed ? current ? "published" : "last_known" : state.calendarError ? "read_failed" : "missing",displayable:Boolean(listed),current:Boolean(current),
    checkedAt:listed ? calendar.as_of : null,note:listed ? "已列官方排期；日期级 FOMC 按纽约日期展示。" : "当前排期待核验。"});
  const liquidity=state.liquidity?.asset === state.asset && state.liquidity.product === state.product ? state.liquidity : null;
  const macro=state.macroContext?.scope==="GLOBAL" ? state.macroContext : null;
  const policy=macro?.sources?.find((s)=>s.source==="fed_policy");
  const macroCurrent=Date.parse(macro?.as_of)===Date.parse(state.data?.generated_at);
  rows.push(observation({id:"macro_policy",label:"政策公布文档",scope:"美国 · 联邦基金目标区间",view:policy && !macroCurrent && policy.status==="ready" ? {...policy,status:"stale"} : policy,record:policy?.facts?.[0],failed:state.macroContextError,
    note:"已核验政策区间；修订版本待核验。"}));
  // Registered statements are the same Federal Reserve source, not an extra
  // independent confirmation. Fill its existing coverage slot when native
  // latest-policy capture is absent; never count the source twice.
  const history=reading.fomcPolicy;
  if(!policy?.facts?.length&&(history?.events?.length||state.fomcReading||state.fomcContextError)){
    const row=rows.find(r=>r.id==='macro_policy'),latest=history?.events?.[0];
    Object.assign(row,{label:'FOMC政策记录',scope:'美国 · 已注册决定',
      state:latest?history.status==='last_known'?'last_known':'published':state.fomcReading?'building':'read_failed',
      displayable:Boolean(latest),current:Boolean(latest&&history.status!=='last_known'),
      eventTime:latest?.publishedAt,knownAt:latest?.knownAt,checkedAt:history?.asOf,
      note:latest?`${latest.localDate} 决定：${latest.label}`:state.fomcReading?'正在读取政策记录':'政策记录暂不可读'});
  }
  const releases=reading.macroReleases,actualCount=releases.events.reduce((n,event)=>n+event.actualMetrics.length,0);
  const pairedCount=releases.events.reduce((n,event)=>n+event.pairedMetrics.length,0),hasRelease=releases.status!=="unknown";
  rows.push({id:"macro_forecast",label:"公布、预期与价格反应",scope:"美国 CPI / PPI · 同一月份与分项",state:hasRelease ? releases.status==="observed" ? "published" : "last_known" : state.macroReleasesError ? "read_failed" : "missing",
    displayable:hasRelease,current:releases.status==="observed",checkedAt:state.macroReleases?.current?.as_of,
    note:hasRelease ? `${actualCount} 项公布值，${pairedCount} 项具名来源预期对照；价格窗口与来源时点见判断依据。` : "—"});
  const chain=state.onchain?.asset===state.asset ? state.onchain : null;
  rows.push(observation({id:"onchain_transfers",label:"交易所链上转移",scope:`${state.asset} 原生单位 · 供应商日度标签`,view:!chain?.records?.length && state.onchainRefreshing ? {...chain,status:"building"} : chain,
    record:chain?.records?.[0],failed:state.onchainError,note:chain?.status==="not_applicable" ? "该公共来源未覆盖。" : "供应商当前地址标签 · 初值/复核状态另列。"}));
  if (chain?.status==="not_applicable") rows[rows.length-1]={...rows[rows.length-1],state:"not_applicable"};
  for (const [kind,label,note] of [["book","真实挂单与多次采样","每侧最多400档 · 15分钟内最多8次采样"],["trades","近期公开成交","最多500条消息 · 实际样本时长另列"]]) {
    const source=liquidity?.sources?.find((item)=>item.kind === kind);
    rows.push(observation({id:`liquidity_${kind}`,label,scope:`OKX ${state.product} · ${liquidity?.instrument_id || `${state.asset}-USDT${state.product === "SWAP" ? "-SWAP" : ""}`}`,view:!source?.record && state.liquidityRefreshing ? {...source,status:"building"} : source,record:source?.record,failed:state.liquidityError,note}));
  }
  for(const [tf,key] of [['4h','fourHour'],['1d','daily']]){
    const row=reading.compressionContext[key];
    // These diagnostics derive from the existing price source, so show their
    // independent availability inside that source instead of counting it twice.
    const price=rows.find(item=>item.id===`price_${tf}`);
    const diagnostic=row.status==='observed'?'已有核验':row.status==='last_known'?'上次核验':state.compressionError?'读取失败':'尚待核验';
    const episode={observed:'已绑定',last_known:'上次观察',unknown:'读取未确认',none:'未记录'}[row.episodeStatus];
    price.compressionNote=`压缩（价格派生）：${diagnostic}；箱体：${episode}`;
    const participation=reading.participationContext[key];
    const paired=participation.status==='observed'?'已有核验':participation.status==='last_known'?'上次核验':state.participationError?'读取失败':'尚待核验';
    const trace=matchesParticipationTrace(state.participationTrace,state)?state.participationTrace[key==='daily'?'daily':'four_hour']:null;
    const curve=trace?(state.participationTraceError||Date.parse(state.participationTrace.as_of)!==Date.parse(state.data?.generated_at)?'上次曲线':'已读取'):state.participationTraceError?'读取失败':'尚待读取';
    price.participationNote=`量能配对：${paired}；曲线：${curve}`;
  }
  return rows;
}

export function marketContext(state) {
  const reading = researchReading(state), rows = coverageRows(state);
  const applicable = rows.filter((r) => r.state !== "not_applicable");
  return {...reading, rows, coverage:`${applicable.filter((r) => r.displayable).length}/${applicable.length} 项可展示，${applicable.filter((r) => r.state === "last_known").length} 项使用上次证据`,
    text:reading.implication, conflict:reading.boundary, versionIds:reading.inputIds};
}
