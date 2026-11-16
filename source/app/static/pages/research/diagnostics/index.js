import {requestJson} from '../../../core/api.js';
import {clearPageReveals,revealContentOnce} from '../../../core/dom.js';
import {element,utc} from '../strategy_contracts/elements.js';
import {scopeFromState} from '../strategy_contracts/model.js';
import {createDiagnosticForm} from './form.js';
import {action,candidatePageView,detailView,previewView,progressView,registrationView,reportView} from './view.js';
import {checkedCandidatePage,checkedDetail,checkedExecution,checkedInputIndex,checkedRegistration,checkedReport,registrationPattern} from './model.js';

const memories=new Map(),prefix='/research',pageSize=24;
const storageKey=scope=>'cis:historical-diagnostic:v1:'+scope.key;
function memory(scope) {
  if(!memories.has(scope.key)) {
    let saved={};
    try {const raw=localStorage.getItem(storageKey(scope));if(raw&&raw.length<131072)saved=JSON.parse(raw);} catch{}
    memories.set(scope.key,{registrationId:registrationPattern.test(saved.registrationId)?saved.registrationId:null,
      executionId:typeof saved.executionId==='string'?saved.executionId:null,
      pending:saved.pending&&['registration','execution'].includes(saved.pending.kind)?saved.pending:null,
      draft:saved.draft||null,editorOpen:saved.editorOpen===true});
  }
  return memories.get(scope.key);
}
function save(scope,value) {
  try {localStorage.setItem(storageKey(scope),JSON.stringify(value));return true;} catch{return false;}
}
function failure(error) {
  let code=error.message;try{code=JSON.parse(error.message).detail;}catch{}
  return {diagnostic_execution_still_active:'已有任务仍在执行，请先读取状态。',
    diagnostic_local_recovery_unavailable:'浏览器无法保存请求身份，请启用此站点的本地存储后重试。',
    diagnostic_execution_head_conflict:'执行记录已有更新，请重新读取后再运行。',
    diagnostic_campaign_head_conflict:'参数已有更新，请先读取最新记录。',
    diagnostic_previous_attempts_cannot_be_hidden:'此前参数尝试数不足，请核对已保存的次数。',
    diagnostic_frozen_sources_unavailable_or_changed:'原冻结来源无法核验，不能发布新结果。',
    diagnostic_result_not_published:'这次执行尚未发布报告。',
    diagnostic_execution_not_found:'执行记录不可读，请核对当前登录与记录。',
    diagnostic_registration_not_found:'参数记录不可读，请核对当前登录与记录。'}[code]||'读取或核验未完成，已保存的记录保持。';
}
function rejected(error) {
  let detail;try{detail=JSON.parse(error.message).detail;}catch{return false;}
  return Array.isArray(detail)||new Set(['insufficient role','diagnostic_execution_still_active','diagnostic_execution_head_conflict',
    'diagnostic_campaign_head_conflict','diagnostic_previous_attempts_cannot_be_hidden','diagnostic_campaign_scope_or_split_changed',
    'diagnostic_execution_idempotency_conflict','diagnostic_idempotency_conflict']).has(detail);
}
function delay(ms,signal) {
  return new Promise((resolve,reject)=>{
    const cancel=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'));};
    const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve();},ms);
    if(signal.aborted)cancel();else signal.addEventListener('abort',cancel,{once:true});
  });
}

export function createDiagnosticWorkbench(root,getState,{api=requestJson}={}) {
  let active=true,opened=false,sequence=0,requests=null,scope=null,mem=null,busy=false;
  let inputIndex=null,registration=null,execution=null,history=null,published=null,form=null,preview=null;
  let formPrevious=null;
  let message='',split='test',cohort='primary_subsample',family='price_breakout',eventPage=0;
  let pageLimit=pageSize;
  const lifetime=new AbortController();
  const controls=element('nav',{className:'research-strategy-actions','aria-label':'历史诊断操作'},
    action('新建比较','new'),action('读取上次记录','reload'),action('修订参数','revise'),
    action('保存参数','register'),action('返回已存参数','cancel-edit'),action('运行历史诊断','run'),action('读取任务状态','status'),action('确认原请求','retry'));
  controls.append(action('清除被拒绝请求','clear-rejected'),action('重读价格版本','inputs'));
  const notice=element('p',{'data-diagnostic-status':true,role:'status','aria-live':'polite'});
  const progress=element('div',{'data-diagnostic-progress-root':true});
  const metadata=element('section',{'data-diagnostic-registration':true});
  const editor=element('section',{'data-diagnostic-editor':true});
  const previewRoot=element('section');
  const resultRoot=element('section',{'data-diagnostic-result':true});
  const candidateRoot=element('section');
  const detailRoot=element('section');
  const attempts=element('details',{},element('summary',{text:'执行记录'}));
  const attemptItems=element('div',{'data-diagnostic-attempts':true});attempts.append(attemptItems);
  const lookup=element('input',{type:'text','aria-label':'历史诊断参数记录ID',autocomplete:'off',placeholder:'research-diagnostic:…'});
  const recovery=element('details',{},element('summary',{text:'读取其他记录与价格版本'}),lookup,
    action('读取该记录','lookup'),action('刷新价格版本目录','inputs'));
  root.append(element('header',{},element('h3',{text:'历史诊断'}),element('p',{text:'比较价格突破、压缩确认与关键位置试探。'})),
    controls,notice,progress,metadata,editor,previewRoot,resultRoot,candidateRoot,detailRoot,attempts,recovery);
  const read=(path,options={})=>api(prefix+path,{force:true,ttl:0,retry:0,timeoutMs:20000,signal:requests?.signal,...options});
  const live=seq=>active&&opened&&seq===sequence;
  function begin() {requests?.abort();requests=new AbortController();return ++sequence;}
  function remember() {if(form&&mem)mem.draft={...form.draft(),previousId:formPrevious?.registration_id||null};if(mem&&scope)save(scope,mem);}
  function shell() {
    if(!opened)return;
    notice.textContent=message;
    notice.hidden=!message;
    for(const button of controls.querySelectorAll('button')) {
      const name=button.dataset.diagnosticAction;
      button.disabled=busy||(name==='new'||name==='revise'||name==='register'||name==='run')&&Boolean(mem?.pending)
        ||name==='revise'&&!registration||name==='register'&&!preview||name==='run'&&(!registration||form||['queued','running'].includes(execution?.status))
        ||name==='status'&&!execution||name==='retry'&&!mem?.pending;
      button.hidden=name==='register'&&!preview||name==='retry'&&!mem?.pending;
      if(name==='clear-rejected'){button.hidden=!mem?.pending?.rejected;button.disabled=busy;}
      if(name==='cancel-edit'){button.hidden=!form||!registration;button.disabled=busy||Boolean(mem?.pending);}
      if(name==='inputs')button.hidden=Boolean(inputIndex);
    }
    form?.busy(busy||Boolean(mem?.pending));
    progress.replaceChildren(...(execution?[progressView(execution)]:[]));
    attempts.hidden=!history?.items?.length;
  }
  function results() {
    if(!published)return;
    const focused=document.activeElement;
    const focusKey=root.contains(focused)&&focused.dataset.diagnosticAction?Object.fromEntries(
      ['diagnosticAction','offset','split','cohort','family'].filter(k=>focused.dataset[k]).map(k=>[k,focused.dataset[k]])):null;
    resultRoot.replaceChildren(reportView(published.report,{split,cohort,universe:published.registration.request.protocol.universe}));
    if(execution?.attempt.execution_id!==published.execution.attempt.execution_id)
      resultRoot.prepend(element('p',{className:'diagnostic-retained-report',text:'下方保留上次冻结报告；当前执行尚未发布新报告。'}));
    candidateRoot.replaceChildren(...(published.page?[candidatePageView(published.page,published.detail?.candidate.offset)]:[]));
    detailRoot.replaceChildren(...(published.detail?[detailView(published.detail,{family,eventPage})]:[]));
    revealContentOnce(resultRoot,{selector:':scope > article',signal:requests?.signal});
    if(focusKey&&!focused.isConnected){const target=[...root.querySelectorAll('[data-diagnostic-action]')].find(v=>Object.entries(focusKey).every(([k,x])=>v.dataset[k]===x));target?.focus({preventScroll:true});}
  }
  async function index(seq) {
    if(!live(seq))return;
    const value=checkedInputIndex(await read('/historical-diagnostic-inputs'));
    if(live(seq))inputIndex=value;
  }
  function newForm(previous=null,force=false) {
    if(!inputIndex||mem.pending||busy&&!force)return;
    remember();form?.destroy();preview=null;previewRoot.replaceChildren();
    formPrevious=previous;
    mem.editorOpen=true;save(scope,mem);
    const draft=mem.draft&&mem.draft.previousId===(previous?.registration_id||null)?mem.draft:null;
    form=createDiagnosticForm(scope,inputIndex,{draft,previous,onPreview:value=>{
      preview=value;previewRoot.replaceChildren(previewView(value));message='共同参数已核验，保存后才会冻结来源。';shell();
    },onChange:reason=>{preview=null;previewRoot.replaceChildren();message=reason||'';
      if(form){mem.draft={...form.draft(),previousId:previous?.registration_id||null};save(scope,mem);}shell();}});
    editor.replaceChildren(form.element);message='核对UTC窗口和比较范围，再保存参数。';shell();
  }
  function finishEditing() {
    remember();form?.destroy();form=null;formPrevious=null;editor.replaceChildren();preview=null;previewRoot.replaceChildren();
    mem.editorOpen=false;save(scope,mem);
  }
  async function attemptsRead(seq) {
    if(!live(seq))return;
    const value=await read(`/historical-diagnostics/${encodeURIComponent(registration.registration_id)}/executions`,{params:{limit:50}});
    if(!live(seq))return;
    if(value.registration_id!==registration.registration_id||!Array.isArray(value.items))throw new Error('diagnostic_history_binding_invalid');
    history=value;
    historyRender();
  }
  function historyRender() {
    attemptItems.replaceChildren(...history.items.map(v=>action(`执行 ${v.execution_number} · ${utc(v.recorded_at)}`,'attempt',{'data-execution-id':v.execution_id})),
      ...(history.next_cursor?[action('更早执行','history-more')]:[]),action('最新执行','history-latest'));
  }
  async function publication(seq,current) {
    const reg=registration;
    const report=checkedReport(await read(`/historical-diagnostic-executions/${encodeURIComponent(current.attempt.execution_id)}/report`),current,reg);
    if(!live(seq)||registration!==reg)return;
    if(published?.report.report_id!==report.report_id)pageLimit=pageSize;
    published={registration:reg,execution:current,report,page:null,detail:null};family='price_breakout';eventPage=0;results();
    candidateRoot.replaceChildren(element('p',{text:'正在读取候选摘要。'}));
    let page;
    try {page=await readPage({execution:current,registration:reg,report},0);}
    catch(error){if(live(seq))candidateRoot.replaceChildren(element('p',{text:'候选摘要暂不可读，报告保持。'}),action('重读候选','candidate-retry'));throw error;}
    if(!live(seq)||registration!==reg)return;
    published={registration:reg,execution:current,report,page,detail:null};family='price_breakout';eventPage=0;results();
  }
  async function readPage(bundle,offset,{signal=requests.signal}={}) {
    while(true) {
      if(signal.aborted)throw new DOMException('Aborted','AbortError');
      try {return checkedCandidatePage(await read(`/historical-diagnostic-executions/${encodeURIComponent(bundle.execution.attempt.execution_id)}/candidates`,
        {params:{offset,limit:pageLimit},signal}),bundle.execution,bundle.registration,bundle.report,offset,pageLimit);}
      catch(error){let detail;try{detail=JSON.parse(error.message).detail;}catch{}
        if(detail==='diagnostic_candidate_page_byte_budget_reduce_limit'&&pageLimit>1)pageLimit=Math.max(1,Math.floor(pageLimit/2));else throw error;}
    }
  }
  async function follow(seq,identity,expected=null) {
    for(let poll=0;live(seq)&&poll<600;poll++) {
      const next=checkedExecution(await read(`/historical-diagnostic-executions/${encodeURIComponent(identity)}`),registration,expected);
      if(!live(seq))return;
      execution=next;message='';mem.executionId=identity;save(scope,mem);shell();
      if(expected&&mem.pending?.kind==='execution'&&mem.pending.body.request_id===expected.request_id){mem.pending=null;save(scope,mem);expected=null;shell();}
      if(next.status==='published'){await publication(seq,next);await attemptsRead(seq);message='';shell();return;}
      if(['failed','interrupted'].includes(next.status)){message='';shell();return;}
      await delay(Math.min(5000,Math.max(750,next.job.poll_after_ms||1000)),requests.signal);
    }
    if(live(seq)){message='任务仍在执行，可继续读取状态。';shell();}
  }
  async function selectRegistration(seq,identity) {
    if(!live(seq))return;
    const value=checkedRegistration(await read(`/historical-diagnostics/${encodeURIComponent(identity)}`));
    if(!live(seq))return;
    finishEditing();
    const retain=published?.registration.registration_id===identity&&published.registration.input_manifest_hash===value.input_manifest_hash;
    registration=value;execution=null;history=null;mem.registrationId=identity;
    if(!retain){published=null;resultRoot.replaceChildren();candidateRoot.replaceChildren();detailRoot.replaceChildren();}
    metadata.replaceChildren(registrationView(value,null));save(scope,mem);
    await attemptsRead(seq);
    if(!live(seq))return;
    const pending=mem.pending?.kind==='execution'&&mem.pending.body.registration_id===identity?mem.pending:null;
    const recovered=pending&&history.items.find(v=>v.request?.request_id===pending.body.request_id);
    const last=recovered||history.items.find(v=>v.execution_id===mem.executionId)||history.items[0];
    if(last)await follow(seq,last.execution_id,recovered?pending.body:null);
  }
  async function task(operation) {
    if(busy||!opened)return;
    const seq=begin();busy=true;shell();
    try {await operation(seq);}
    catch(error){if(live(seq)&&error.name!=='AbortError')message=failure(error);}
    finally{if(live(seq)){busy=false;shell();}}
  }
  async function write(seq) {
    const pending=mem.pending;
    if(!pending||!save(scope,mem))throw new Error('diagnostic_local_recovery_unavailable');
    const path=pending.kind==='registration'?'/historical-diagnostics':'/historical-diagnostic-executions';
    let response;
    try {response=await read(path,{method:'POST',body:pending.body});}
    catch(error){if(rejected(error)){pending.rejected=true;save(scope,mem);}throw error;}
    if(!live(seq))return;
    if(pending.kind==='registration') {
      const accepted=checkedRegistration(response,pending.body);
      mem.registrationId=accepted.registration_id;mem.executionId=null;mem.pending=null;mem.draft=null;mem.editorOpen=false;save(scope,mem);
      form?.destroy();form=null;editor.replaceChildren();preview=null;previewRoot.replaceChildren();
      await selectRegistration(seq,accepted.registration_id);message='参数和来源已保存，可以显式运行历史诊断。';
    } else {
      const accepted=checkedExecution(response,registration,pending.body);
      mem.executionId=accepted.attempt.execution_id;mem.pending=null;save(scope,mem);
      execution=accepted;shell();results();await follow(seq,accepted.attempt.execution_id);
    }
  }
  function register() {
    if(!preview||mem.pending||busy)return;
    mem.pending={kind:'registration',body:{request_id:crypto.randomUUID(),...structuredClone(preview)}};remember();
    void task(write);
  }
  async function run(seq) {
    await attemptsRead(seq);if(!live(seq))return;
    mem.pending={kind:'execution',body:{request_id:crypto.randomUUID(),registration_id:registration.registration_id,
      expected_execution_id:history.items[0]?.execution_id||null}};save(scope,mem);await write(seq);
  }
  root.addEventListener('click',event=>{
    const button=event.target.closest('[data-diagnostic-action]');
    if(!active||!opened||!button||!root.contains(button)||button.disabled)return;
    const name=button.dataset.diagnosticAction;
    if(name==='new')newForm();else if(name==='revise')newForm(registration);else if(name==='register')register();
    else if(name==='cancel-edit'&&!mem.pending){finishEditing();message='已返回保存的参数。';shell();}
    else if(name==='clear-rejected'&&mem.pending?.rejected){mem.pending=null;save(scope,mem);message='已清除本地被拒绝请求，服务端记录保持。';shell();}
    else if(name==='retry')void task(write);else if(name==='run')void task(run);
    else if(name==='status')void task(seq=>follow(seq,execution.attempt.execution_id));
    else if(name==='reload')void task(async seq=>{if(mem.registrationId)await selectRegistration(seq,mem.registrationId);});
    else if(name==='lookup'){if(registrationPattern.test(lookup.value.trim()))void task(seq=>selectRegistration(seq,lookup.value.trim()));
      else {lookup.setCustomValidity('请填写完整的历史诊断参数记录ID。');lookup.reportValidity();}}
    else if(name==='inputs')void task(async seq=>{await index(seq);if(live(seq)){if(form)newForm(formPrevious,true);preview=null;previewRoot.replaceChildren();message='价格版本目录已更新。';}});
    else if(name==='history-latest')void task(seq=>attemptsRead(seq));
    else if(name==='history-more'&&history?.next_cursor)void task(async seq=>{
      const previous=history,value=await read(`/historical-diagnostics/${encodeURIComponent(registration.registration_id)}/executions`,
        {params:{limit:50,cursor:previous.next_cursor,as_of:previous.as_of,snapshot_id:previous.snapshot_execution_id}});
      if(!live(seq))return;
      if(value.snapshot_execution_id!==previous.snapshot_execution_id||value.registration_id!==registration.registration_id||!Array.isArray(value.items))throw new Error('diagnostic_history_binding_invalid');
      history=value;historyRender();
    });
    else if(name==='attempt')void task(seq=>follow(seq,button.dataset.executionId));
    else if(name==='split'){split=button.dataset.split;results();}
    else if(name==='cohort'){cohort=button.dataset.cohort;results();}
    else if(name==='detail-family'){family=button.dataset.family;eventPage=0;results();}
    else if(name==='events-prev'){eventPage--;results();}else if(name==='events-next'){eventPage++;results();}
    else if(['prev','next','candidate-retry'].includes(name)&&published)void task(async seq=>{
      const bundle=published,offset=name==='candidate-retry'?0:name==='next'?bundle.page.next_offset:Math.max(0,bundle.page.offset-pageLimit);
      const value=await readPage(bundle,offset);
      if(live(seq)&&bundle===published){bundle.page=value;results();}
    });
    else if(name==='candidate'&&published)void task(async seq=>{
      const bundle=published,offset=Number(button.dataset.offset);
      const value=checkedDetail(await read(`/historical-diagnostic-executions/${encodeURIComponent(bundle.execution.attempt.execution_id)}/candidates/${offset}`),
        bundle.execution,bundle.registration,bundle.report,offset);
      if(live(seq)&&bundle===published){bundle.detail=value;eventPage=0;results();detailRoot.scrollIntoView({block:'nearest',behavior:'instant'});}
    });
  },{signal:lifetime.signal});
  return {
    async open(){active=true;opened=true;const nextScope=scopeFromState(getState());
      if(scope&&scope.key!==nextScope.key){registration=null;execution=null;published=null;history=null;preview=null;
        metadata.replaceChildren();progress.replaceChildren();resultRoot.replaceChildren();candidateRoot.replaceChildren();detailRoot.replaceChildren();previewRoot.replaceChildren();}
      scope=nextScope;mem=memory(scope);const restoreEditor=mem.editorOpen;message='正在读取已发布价格版本。';
      await task(async seq=>{await index(seq);if(!live(seq))return;
        if(mem.pending?.kind==='registration'){
          const pending=mem.pending,found=await read(`/historical-diagnostic-campaigns/${encodeURIComponent(pending.body.protocol.campaign_id)}/registrations`,{params:{limit:50}});
          const accepted=found.items?.find(v=>v.request?.request_id===pending.body.request_id);
          if(accepted&&live(seq)){checkedRegistration(accepted,pending.body);mem.registrationId=accepted.registration_id;mem.pending=null;mem.draft=null;save(scope,mem);}
        }
        if(!live(seq))return;
        if(mem.registrationId)await selectRegistration(seq,mem.registrationId);
        if(live(seq)&&registration&&!execution&&!mem.pending)message='参数已读取，可以显式运行历史诊断。';
        if(live(seq)&&!mem.pending&&(!registration||restoreEditor&&mem.draft))newForm(mem.draft?.previousId===registration?.registration_id?registration:null,true);
        if(live(seq)&&mem.pending)message='上次保存结果未确认；仅显式确认原请求，不会自动重发。';
      });},
    close(){remember();requests?.abort();clearPageReveals(resultRoot);++sequence;opened=false;busy=false;form?.destroy();form=null;editor.replaceChildren();},
    update(){if(opened&&scopeFromState(getState()).key!==scope.key)this.close();},
    destroy(){this.close();active=false;lifetime.abort();root.replaceChildren();},
  };
}
