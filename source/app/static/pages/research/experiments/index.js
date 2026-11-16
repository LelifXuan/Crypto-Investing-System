import {requestJson} from '../../../core/api.js';
import {element,utc} from '../strategy_contracts/elements.js';
import {canRegister,catalogLookup,defaults,FAMILIES,failureText,sameClock,scopeFromState,verifyReceipt} from '../strategy_contracts/model.js';
import {proposalView,reasonText} from '../strategy_contracts/presentation.js';
import {createExperimentForm} from './form.js';
import {createExperimentReportPanel} from './reports.js';
import {checkRegistration,families,OPPORTUNITY,sameScope,submittedMatches,termsForProtocol,protocolValues} from './model.js';

// Pending bodies and accepted partial receipts survive SPA remount. They are
// never auto-submitted on open, and never substituted with newer source roots.
const memories=new Map();
const action=(text,name,attrs={})=>element('button',{type:'button',className:'secondary',text,'data-study-action':name,...attrs});
const memory=key=>{if(!memories.has(key)) memories.set(key,{registration:null,sync:null,studies:new Map(),lastId:null,formDraft:null});return memories.get(key);};
const study=(mem,id)=>{if(!mem.studies.has(id)) mem.studies.set(id,{batch:null,evaluations:new Map()});return mem.studies.get(id);};
const rejectionCodes=new Set(['experiment_prospective_test_already_started','experiment_previous_attempts_cannot_be_hidden',
  'experiment_campaign_head_conflict','experiment_campaign_scope_or_split_changed','experiment_opportunity_outside_registered_test_window',
  'experiment_opportunity_entry_horizon_already_started','experiment_opportunity_price_root_already_registered',
  'experiment_opportunity_requires_current_parameter_attempt','experiment_opportunity_contract_already_changed','experiment_evaluation_head_conflict','insufficient role']);
function explicitRejection(error) {try{const detail=JSON.parse(error.message).detail;return Array.isArray(detail)||rejectionCodes.has(detail);}catch{return false;}}
function problem(error) {
  const code=failureText(error);
  const text={experiment_prospective_test_already_started:'留出窗已开始；请重新核对未来窗口。',
    experiment_opportunity_outside_registered_test_window:'机会登记须在已登记留出窗内。',
    experiment_opportunity_entry_horizon_already_started:'已到最早可能入场时点，不能补登记为事前机会。',
    experiment_opportunity_price_root_already_registered:'该价格根已有机会，不重复计数。',
    experiment_opportunity_requires_current_parameter_attempt:'已有更新的参数尝试，请刷新并核对。',
    experiment_opportunity_contract_already_changed:'合同已经修订或关闭，原批次不再接受新机会。',
    experiment_evaluation_head_conflict:'已有更新评估；请重新读取后再显式评估。'}[code];
  if(text)return text;
  return /^[\u3400-\u9fff]/.test(error.message||'')?error.message:'来源或回执未通过核验；旧记录和未确认请求保持。';
}

export function createExperimentWorkbench(root,getState,{api=requestJson}={}) {
  let active=true,opened=false,sequence=0,requests=null,busy='',scope=null,mem=null;
  let registration=null,registrationId=null,parameterReady=false,currentHead=null,form=null,preview=null,previous=null;
  let catalog={items:[],next_cursor:null},opportunities={items:[],next_cursor:null},selectedOpportunity=null,evaluations=null;
  let message='',staleCatalog=false;
  const lifetime=new AbortController();
  const toolbar=element('nav',{className:'research-strategy-actions','aria-label':'实验验证操作'});
  const notice=element('p',{'data-study-status':true,role:'status','aria-live':'polite'});
  const list=element('div',{'data-study-catalog':true});
  const summary=element('section',{'data-study-summary':true});
  const editor=element('section',{'data-study-editor':true});
  const parameterPreview=element('section',{'data-study-parameter-preview':true});
  const opportunityList=element('section',{'data-study-opportunities':true});
  const proposals=element('section',{'data-study-proposals':true});
  const reportsRoot=element('section',{'data-study-reports':true});
  const reports=createExperimentReportPanel(reportsRoot,{api});
  root.replaceChildren(element('p',{text:'事前登记参数与三族机会，显式评估原始行情，再冻结报告。此流程不下单，不读取账户，不宣称已覆盖全部市场或验证盈利。'}),
    toolbar,notice,list,summary,editor,parameterPreview,opportunityList,proposals,reportsRoot);
  const read=(path,options={})=>api('/research'+path,{force:true,ttl:0,retry:0,timeoutMs:15000,signal:requests?.signal,...options});
  const live=(seq)=>active&&opened&&sequence===seq;
  function start(kind) {requests?.abort();requests=new AbortController();++sequence;busy=kind;return sequence;}
  function controls() {
    const writing=busy==='write',pending=mem?.registration&&!mem.registration.receipt;
    toolbar.replaceChildren(action('刷新实验目录','catalog',{disabled:writing}),action('新建实验','new',{disabled:Boolean(busy)||pending}),
      action('登记参数新尝试','revise',{disabled:Boolean(busy)||pending||!parameterReady||!registration||currentHead!==registrationId}));
    if(catalog.unindexed_registrations_at_cutoff>0||mem?.sync&&!mem.sync.receipt) toolbar.append(action(mem?.sync&&!mem.sync.receipt?'重试确认原补录':'补录已有实验目录','sync',{disabled:Boolean(busy)}));
    if(pending) toolbar.append(action('重试确认原参数登记','retry-registration',{disabled:Boolean(busy)}));
    if(mem?.registration?.receipt&&mem.registration.receipt.registration_id!==registrationId)toolbar.append(action('查看已确认参数回执','receipt',{disabled:writing}));
    notice.textContent=message;
    form?.busy(Boolean(busy)||Boolean(pending));
  }
  function renderCatalog() {
    list.replaceChildren(element('h3',{text:'实验目录'}));
    if(staleCatalog) list.append(element('p',{text:'目录读取失败，保留上次索引；不代表没有实验。'}));
    if(!catalog.items.length) list.append(element('p',{text:busy==='read'?'正在读取实验目录':'尚无已索引实验；旧登记需显式补录目录，原登记时间不会改变。'}));
    const details=element('details',{'data-study-catalog-list':true},element('summary',{text:`已读取 ${catalog.items.length} 个参数尝试`}),element('div',{className:'research-strategy-actions'}));
    for(const item of catalog.items) details.lastChild.append(action(`${item.universe.map(s=>`${s.asset}/${s.product}/${s.timeframe}`).slice(0,3).join('、')}${item.universe.length>3?'等':''} · 第${item.attempt_number}次 · ${utc(item.registration_recorded_at)}`,'select',
      {'data-registration-id':item.registration_id,'aria-pressed':registrationId===item.registration_id,disabled:busy==='write'}));
    if(catalog.items.length) list.append(details);
    if(catalog.items.length)list.append(element('p',{text:'目录按索引发布顺序排列，原登记时间单列；补录不代表新建实验。'}));
    if(catalog.next_cursor) list.append(action('更早目录项','catalog-more',{disabled:Boolean(busy)}));
  }
  function renderSummary() {
    summary.replaceChildren();
    if(!registration) {if(registrationId) summary.append(element('p',{text:'参数暂不可读；已有报告独立保留，禁止用未知参数登记新机会。'}));return;}
    summary.append(element('h3',{text:`参数尝试 ${registration.attempt_number} · ${registration.protocol.direction==='long'?'多头情景':'空头情景'}`}),
      element('p',{text:`登记于 ${utc(registration.recorded_at)}；该回执独立于当前页面的行情截止。${parameterReady?'':'本次参数读取未确认，保留上次回执。'}`}),
      element('p',{text:registration.request.reason}));
    const details=element('details',{},element('summary',{text:'已冻结范围与时间窗'}));
    details.append(element('p',{text:registration.protocol.universe.map(s=>`${s.asset} ${s.product} ${s.timeframe}`).join('；')}));
    for(const name of ['development','validation','test']) details.append(element('p',{text:`${{development:'开发窗',validation:'验证窗',test:'留出窗'}[name]}：${utc(registration.protocol[name].start)} 至 ${utc(registration.protocol[name].end)}，不含结束时刻。`}));
    details.append(element('pre',{text:JSON.stringify({registration_id:registrationId,protocol_hash:registration.protocol_hash},null,2)}));
    summary.append(details);
  }
  function renderOpportunities() {
    opportunityList.replaceChildren();proposals.replaceChildren();
    if(!registrationId) return;
    const cache=study(mem,registrationId),batch=cache.batch;
    const supported=parameterReady&&registration&&registration.protocol.universe.some(s=>sameScope(s,scope.series));
    opportunityList.append(element('h3',{text:'事前机会与派生结果'}),element('p',{text:'只有三份合同与事前清单全部确认，才算登记成功。资格未通过的族仍保留；没有入场后数据时结果保持未知。'}),
      action('按当前证据预览三族','preview',{disabled:Boolean(busy)||!supported||Boolean(batch&&!batch.receipt&&!batch.terminalRejected&&batch.steps.some(s=>s.sent))}),
      action('刷新机会列表','opportunities',{disabled:Boolean(busy)}));
    if(!supported) opportunityList.append(element('p',{text:'当前市场不在已确认实验范围，或参数尚未读到；仍可查看旧报告。'}));
    for(const item of opportunities.items) opportunityList.append(action(`机会 ${item.opportunity_number} · ${item.episode.series.asset} ${item.episode.series.product} ${item.episode.series.timeframe} · ${utc(item.recorded_at)}`,'select-opportunity',
      {'data-opportunity-id':item.opportunity_id,'aria-pressed':selectedOpportunity?.opportunity_id===item.opportunity_id,disabled:busy==='write'}));
    if(opportunities.next_cursor) opportunityList.append(action('更早机会','opportunities-more',{disabled:Boolean(busy)}));
    if(batch) {
      proposals.append(element('p',{'data-study-batch-status':true,text:`三族合同已确认 ${batch.steps.filter(s=>s.receipt).length}/3；${batch.receipt?'事前清单已确认':'事前清单尚未确认'}。原证据截止 ${utc(batch.scope.asOf)}。`}));
      for(const candidate of batch.proposals) proposals.append(proposalView(candidate));
      if(batch.previewStale)proposals.append(element('p',{text:'本次预览未确认；保留旧草稿，重新核验成功后才能登记。'}));
      if(batch.terminalRejected)proposals.append(element('p',{text:'原批次已明确拒绝；已接受合同仍保留，可显式预览当前证据建立新批次。'}));
      if(!batch.receipt) proposals.append(action(batch.steps.some(s=>s.sent)?'继续确认原批次':'登记三族与事前机会','register-opportunity',{disabled:Boolean(busy)||batch.previewStale||batch.terminalRejected||!batch.proposals.every(canRegister)}));
      else proposals.append(element('p',{text:`事前机会已确认于 ${utc(batch.receipt.recorded_at)}；没有产生实际订单或成交。`}));
    }
    if(selectedOpportunity) {
      const current=scopeFromState(getState());
      const canEvaluate=Boolean(current.ready&&sameScope(current.series,selectedOpportunity.episode.series));
      opportunityList.append(element('p',{text:`所选机会 ${selectedOpportunity.opportunity_number}，按当前同市场价格发布显式评估；不会自动生成结果。`}),
        action(cache.evaluations.get(selectedOpportunity.opportunity_id)&&!cache.evaluations.get(selectedOpportunity.opportunity_id).receipt?'重试确认原评估':'评估所选机会','evaluate',{disabled:Boolean(busy)||!canEvaluate}));
      if(evaluations?.items?.length) {
        const latest=evaluations.items[0];
        opportunityList.append(element('p',{'data-study-evaluation':latest.evaluation_id,text:`评估第${latest.evaluation_number}版 · ${utc(latest.recorded_at)}。${latest.rows.map(r=>`${FAMILIES[r.arm]}：${r.status==='completed'?'情景已结束':r.status==='no_trade'?'已确认未交易':'结果未知或未结束'}`).join('；')}`}));
      }
    }
  }
  function render() {if(!active||!opened)return;controls();renderCatalog();renderSummary();renderOpportunities();}
  async function postOnce(step,check) {
    if(step.receipt) return step.receipt;
    step.sent=true;
    try {const value=check(await read(step.path,{method:'POST',body:step.body}));step.receipt=value;return value;}
    catch(error){if(!step.uncertain&&explicitRejection(error))step.rejected=true;else step.uncertain=true;throw error;}
  }
  async function loadCatalog(more=false) {
    if(busy==='write'||more&&!catalog.next_cursor) return;
    const seq=start('read'),old=catalog;
    message='正在读取实验目录，已有内容保留。';render();
    try {
      const page=await read('/experiment-catalog',{params:{limit:20,...(more?{cursor:old.next_cursor,as_of:old.as_of,snapshot_id:old.snapshot_catalog_id}:{})}});
      if(!live(seq))return;
      if(!Array.isArray(page.items)||page.items.some(e=>!/^research-experiment-catalog:[0-9a-f]{64}$/.test(e.catalog_id))) throw new Error('experiment_catalog_scope_invalid');
      catalog={...page,items:more?[...old.items,...page.items]:page.items};staleCatalog=false;message='已读取实验目录。';
    }catch(error){if(live(seq)){staleCatalog=Boolean(catalog.items.length);message='实验目录暂不可读，原记录与未确认请求保持。';}}
    finally{if(live(seq)){busy='';render();}}
  }
  async function select(id) {
    if(busy==='write')return;
    const changed=registrationId!==id,seq=start('read');registrationId=id;mem.lastId=id;
    if(changed){registration=mem.registration?.receipt?.registration_id===id?mem.registration.receipt:null;opportunities={items:[]};selectedOpportunity=null;evaluations=null;form?.destroy();form=null;editor.replaceChildren();preview=null;parameterPreview.replaceChildren();}
    parameterReady=false;currentHead=null;render();void reports.open(id);
    try {
      const record=checkRegistration(await read(`/experiments/${id}`),id);
      if(!live(seq))return;
      registration=record;parameterReady=true;reports.setRegistration(record);
      const outcomes=await Promise.allSettled([
        read(`/experiments/${id}/opportunities`,{params:{limit:20}}),
        read(`/experiment-campaigns/${record.protocol.campaign_id}/registrations`,{params:{limit:1}}),
      ]);
      if(!live(seq))return;
      if(outcomes[0].status==='fulfilled') applyOpportunities(outcomes[0].value,false,id);
      if(outcomes[1].status==='fulfilled')currentHead=outcomes[1].value.items?.[0]?.registration_id||null;
      message=outcomes.every(o=>o.status==='fulfilled')?'已读取冻结参数及事前清单。':'部分列表读取失败；已有参数、机会与报告分别保留。';
    }catch(error){if(live(seq)){reports.setRegistration(null);message='实验参数暂不可读或为旧协议；不据此创建新机会，旧报告独立保留。';}}
    finally{if(live(seq)){busy='';render();}}
  }
  function applyOpportunities(page,more,id) {
    if(!Array.isArray(page.items)||page.items.some(i=>i.registration_id!==id||!OPPORTUNITY.test(i.opportunity_id)))throw new Error('experiment_opportunity_scope_invalid');
    opportunities={...page,items:more?[...opportunities.items,...page.items]:page.items};
    if(!selectedOpportunity&&page.items.length)selectedOpportunity=page.items[0];
  }
  async function loadOpportunities(more=false) {
    if(!registrationId||busy==='write'||more&&!opportunities.next_cursor)return;
    const id=registrationId,seq=start('read'),page=opportunities;
    message='正在读取事前清单，已有机会保留。';render();
    try {const result=await read(`/experiments/${id}/opportunities`,{params:{limit:20,...(more?{cursor:page.next_cursor,as_of:page.as_of,snapshot_id:page.snapshot_opportunity_id}:{})}});
      if(live(seq)){applyOpportunities(result,more,id);message='事前清单已读取。';}}
    catch(error){if(live(seq))message='机会列表暂不可读，已有清单保持。';}
    finally{if(live(seq)){busy='';render();}}
  }
  function newForm(base=null) {
    if(busy||mem.registration&&!mem.registration.receipt)return;
    form?.destroy();previous=base;preview=null;parameterPreview.replaceChildren();
    const saved=mem.formDraft?.previous?.registration_id===base?.registration_id?mem.formDraft:null;
    form=createExperimentForm(scope,{previous:base,draft:saved,onPreview:value=>{preview=value;parameterPreview.replaceChildren(element('h3',{text:'待登记的三族协议'}),
      element('p',{text:`${value.protocol.universe.length}个市场；综合成本、配置上限、退出与三段窗口将一并冻结。`}),
      element('details',{},element('summary',{text:'核对完整实验协议'}),element('pre',{text:JSON.stringify(value.protocol,null,2)})),action('登记实验参数','register'));
      message='参数核验完成；登记时仍以服务端实际时钟检查留出窗。';controls();},onChange:text=>{if(form)mem.formDraft=form.draft();preview=null;parameterPreview.replaceChildren();if(text){message=text;controls();}}});
    editor.replaceChildren(form.element);controls();
  }
  async function registerParameters() {
    if(busy)return;
    if(!mem.registration||mem.registration.receipt) {
      if(!preview)return;
      mem.registration={path:'/experiments',body:{request_id:crypto.randomUUID(),expected_registration_id:previous?.registration_id||null,reason:preview.reason,protocol:structuredClone(preview.protocol)}};
    }
    const pending=mem.registration,seq=start('write');message='正在确认参数登记；原请求身份保持。';render();
    let accepted=null;
    try {accepted=await postOnce(pending,value=>{checkRegistration(value);if(!submittedMatches(value.request,pending.body))throw new Error('experiment_registration_receipt_mismatch');return value;});
      if(live(seq)){registration=accepted;registrationId=accepted.registration_id;mem.lastId=registrationId;mem.formDraft=null;parameterReady=true;form?.destroy();form=null;editor.replaceChildren();parameterPreview.replaceChildren();message='参数已登记；当前未登记任何新机会。';}}
    catch(error){if(pending.rejected&&!pending.uncertain)mem.registration=null;if(live(seq))message=`${pending.rejected?'参数请求已明确拒绝，可修改后重新核验。':'参数保存结果未确认，请重试原请求。'}${problem(error)}`;}
    finally{if(live(seq)){busy='';render();}}
    if(accepted&&live(seq)){const after=sequence+1;await loadCatalog();if(live(after))await select(accepted.registration_id);}
  }
  async function syncCatalog() {
    if(busy)return;
    if(!mem.sync||mem.sync.receipt)mem.sync={path:'/experiment-catalog/sync',body:{request_id:crypto.randomUUID(),limit:50,reason:'显式补录旧实验目录，保留原登记时间'}};
    const pending=mem.sync,seq=start('write');render();
    try {await postOnce(pending,value=>{if(!/^research-experiment-catalog-sync:[0-9a-f]{64}$/.test(value?.sync_id)||!submittedMatches(value.request,pending.body)||!Array.isArray(value.catalog_ids)||value.catalog_ids.length!==value.registration_ids?.length||value.catalog_ids.length>pending.body.limit)throw new Error('experiment_sync_receipt_mismatch');return value;});message='本批旧实验目录补录已确认。';}
    catch(error){if(live(seq))message='目录补录尚未确认，请重试原请求。';}
    finally{if(live(seq)){busy='';render();}}
    if(live(seq)&&pending.receipt)await loadCatalog();
  }
  async function previewOpportunity() {
    if(busy||!parameterReady||!registration)return;
    const record=registration,id=registrationId,bound=structuredClone(scopeFromState(getState())),seq=start('read');message='正在从当前同源归档核验三个方案。';render();
    const old=study(mem,id).batch;if(old)old.previewStale=true;
    try {
      if(opportunities.items.some(i=>i.episode.price_snapshot_id===bound.snapshotId&&sameScope(i.episode.series,bound.series)))throw new Error('该价格根已经登记，请查看已有机会。');
      const projection=await read('/strategy-instrument/lookup',{method:'POST',body:catalogLookup({...defaults(),...protocolValues(record)},bound)});
      if(!live(seq))return;
      if(projection.status!=='available')throw new Error(reasonText(projection.error_code));
      const terms=termsForProtocol(record,bound,projection.projection);
      const proposals=await Promise.all(terms.map(body=>read('/strategy-proposals',{method:'POST',body})));
      if(!live(seq))return;
      if(proposals.some((p,index)=>!submittedMatches(p.terms,terms[index])))throw new Error('experiment_three_arm_source_mismatch');
      study(mem,id).batch={scope:bound,proposals,steps:proposals.map(p=>({path:'/strategies',body:{operation:'write',request_id:crypto.randomUUID(),expected_revision_id:null,reason:`实验第${record.attempt_number}次参数：${FAMILIES[p.terms.parameters.family]}`,terms:p.terms}})),opportunity:null,receipt:null};
      message='三族已核验；条件未通过的方案仍会留在清单，来源不足时禁止登记。';
    }catch(error){if(live(seq))message=problem(error);}
    finally{if(live(seq)){busy='';render();}}
  }
  async function registerOpportunity() {
    if(busy||!registrationId)return;
    const id=registrationId,batch=study(mem,id).batch;
    if(!batch||batch.receipt||batch.previewStale||batch.terminalRejected||!batch.proposals.every(canRegister))return;
    const seq=start('write');message='正在逐步确认三族合同与事前清单；中途失败不冒充全部成功。';render();
    try {
      for(const step of batch.steps) {await postOnce(step,value=>verifyReceipt(value,step));if(!live(seq))return;render();}
      if(!batch.opportunity)batch.opportunity={path:'/experiment-opportunities',body:{request_id:crypto.randomUUID(),registration_id:id,revision_ids:batch.steps.map(s=>s.receipt.revision_id),reason:'三族同源合同全部确认后，冻结事前机会'}};
      batch.receipt=await postOnce(batch.opportunity,value=>{
        if(!OPPORTUNITY.test(value?.opportunity_id)||!submittedMatches(value.request,batch.opportunity.body)||value.registration_id!==id
          ||value.episode?.price_snapshot_id!==batch.scope.snapshotId||!sameScope(value.episode?.series,batch.scope.series))throw new Error('experiment_opportunity_receipt_mismatch');
        return value;
      });
      if(live(seq)){selectedOpportunity=batch.receipt;evaluations=null;message='三族合同与事前清单全部确认；没有创建真实订单。';}
    }catch(error){if([...batch.steps,batch.opportunity].filter(Boolean).some(s=>s.rejected)&&![...batch.steps,batch.opportunity].filter(Boolean).some(s=>s.uncertain&&!s.receipt))batch.terminalRejected=true;
      if(live(seq))message=`本批登记未全部确认，已接受的步骤保持；未确认请求沿用原身份。${problem(error)}`;}
    finally{if(live(seq)){busy='';render();}}
    if(live(seq)&&batch.receipt)await loadOpportunities();
  }
  async function selectOpportunity(item) {
    if(busy==='write')return;
    selectedOpportunity=item;evaluations=null;const seq=start('read');render();
    try {const page=await read(`/experiment-opportunities/${item.opportunity_id}/evaluations`,{params:{limit:20}});
      if(!live(seq))return;if(!Array.isArray(page.items)||page.items.some(e=>e.opportunity_id!==item.opportunity_id))throw new Error('experiment_evaluation_scope_mismatch');evaluations=page;}
    catch(error){if(live(seq))message='评估历史暂不可读，尚未生成新的结果。';}
    finally{if(live(seq)){busy='';render();}}
  }
  async function evaluateOpportunity() {
    if(busy||!selectedOpportunity)return;
    const id=registrationId,item=selectedOpportunity,cache=study(mem,id),seq=start('write'),current=scopeFromState(getState());render();
    try {
      let pending=cache.evaluations.get(item.opportunity_id);
      if(!pending||pending.receipt) {
        const history=await read(`/experiment-opportunities/${item.opportunity_id}/evaluations`,{params:{limit:1}});
        if(!live(seq))return;
        if(!current.ready||!sameScope(current.series,item.episode.series))throw new Error('experiment_evaluation_current_price_unavailable');
        pending={path:'/experiment-evaluations',body:{request_id:crypto.randomUUID(),opportunity_id:item.opportunity_id,evaluation_snapshot_id:current.snapshotId,
          expected_evaluation_id:history.items?.[0]?.evaluation_id||null,reason:'显式按当前已发布价格评估已登记机会，不补造未来行情'}};
        cache.evaluations.set(item.opportunity_id,pending);
      }
      const accepted=await postOnce(pending,value=>{if(value.registration_id!==id||value.opportunity_id!==pending.body.opportunity_id||!submittedMatches(value.request,pending.body)
        ||!/^research-experiment-evaluation:[0-9a-f]{64}$/.test(value.evaluation_id)||!Array.isArray(value.rows)||value.rows.length!==3
        ||families.some(f=>!value.rows.some(r=>r.arm===f)))throw new Error('experiment_evaluation_receipt_mismatch');return value;});
      if(live(seq)){evaluations={items:[accepted]};message='派生评估已确认；缺覆盖和未结束情景仍为未知。报告不会自动更新，请显式冻结新版本。';}
    }catch(error){const pending=cache.evaluations.get(item.opportunity_id);if(pending?.rejected&&!pending.uncertain)cache.evaluations.delete(item.opportunity_id);if(live(seq))message=`评估未确认，旧结果保持。${problem(error)}`;}
    finally{if(live(seq)){busy='';render();}}
  }
  root.addEventListener('click',event=>{
    const target=event.target.closest('[data-study-action]');if(!target||!root.contains(target)||target.disabled||!active||!opened)return;
    const name=target.dataset.studyAction;
    if(name==='catalog')void loadCatalog();else if(name==='catalog-more')void loadCatalog(true);
    else if(name==='new')newForm();else if(name==='revise')newForm(registration);
    else if(name==='register'||name==='retry-registration')void registerParameters();else if(name==='sync')void syncCatalog();
    else if(name==='select')void select(target.dataset.registrationId);
    else if(name==='receipt')void select(mem.registration.receipt.registration_id);
    else if(name==='preview')void previewOpportunity();else if(name==='register-opportunity')void registerOpportunity();
    else if(name==='opportunities')void loadOpportunities();else if(name==='opportunities-more')void loadOpportunities(true);
    else if(name==='select-opportunity'){const item=opportunities.items.find(i=>i.opportunity_id===target.dataset.opportunityId);if(item)void selectOpportunity(item);}
    else if(name==='evaluate')void evaluateOpportunity();
  },{signal:lifetime.signal});
  return {
    async open(){active=true;opened=true;scope=scopeFromState(getState());mem=memory(scope.key);message='正在读取实验目录。';render();const seq=sequence+1;await loadCatalog();
      if(!live(seq))return;const id=mem.lastId||mem.registration?.receipt?.registration_id||catalog.items.find(e=>e.universe.some(s=>sameScope(s,scope.series)))?.registration_id;
      const after=sequence+(id?1:0);if(id)await select(id);if(live(after)&&mem.formDraft&&(!mem.registration||mem.registration.receipt))newForm(mem.formDraft.previous);},
    close(){if(form&&mem)mem.formDraft=form.draft();requests?.abort();++sequence;busy='';opened=false;reports.close();},
    update(){if(opened){scope=scopeFromState(getState());render();}},
    destroy(){requests?.abort();++sequence;active=false;opened=false;form?.destroy();reports.destroy();lifetime.abort();root.replaceChildren();},
  };
}
