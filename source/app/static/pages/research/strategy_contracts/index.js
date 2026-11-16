import {requestJson} from '../../../core/api.js';
import {element, button, utc} from './elements.js';
import {createStrategyForm} from './form.js';
import {buildTerms, catalogLookup, canRegister, defaults, explicitWriteRejection, failureText,
  FAMILIES, FormIssue, sameClock, scopeFromState, scopeFromTerms, valuesFromTerms, verifyReceipt} from './model.js';
import {proposalView, reasonText, replayView, revisionView} from './presentation.js';
import {createExperimentWorkbench} from '../experiments/index.js';

// Four assets × two products × two periods; memory only. In-flight write
// identities survive closing/SPA remount and are never replaced automatically.
const drafts=new Map();
const prefix='/research';
export function createStrategyContracts(root, getState, {api=requestJson}={}) {
  let active=true, opened=false, generation=0, operation=0, requests=null, launcher=null;
  let scope=null, draft=null, items=[], cursor=null, listAsOf=null, listStale=false;
  let selected=null, versions=[], replay=null, eventPage=0, form=null, busy=false, historySeq=0;
  let editing=false, closing=false;
  let experimentMode=false;
  let diagnosticMode=false,diagnostics=null;
  const lifetime=new AbortController();
  const dialog=element('dialog',{className:'research-strategy-dialog','data-strategy-dialog':true,
    'aria-labelledby':'research-strategy-title'});
  const caption=element('p');
  const notice=element('p',{'data-strategy-status':true,role:'status','aria-live':'polite'});
  const sourceNotice=element('div',{'data-strategy-source-notice':true});
  const list=element('div',{'data-strategy-list':true});
  const detail=element('div',{'data-strategy-detail':true});
  const editor=element('section',{'data-strategy-editor':true});
  const preview=element('section',{'data-strategy-preview':true});
  const history=element('div',{'data-strategy-history':true});
  const scenario=element('div',{'data-strategy-scenario':true});
  const closeBox=element('div',{'data-strategy-close-box':true});
  const pendingBox=element('div',{'data-strategy-pending':true});
  const experimentRoot=element('section',{'data-strategy-experiments':true,hidden:true});
  const diagnosticRoot=element('section',{'data-strategy-diagnostics':true,hidden:true});
  const experiments=createExperimentWorkbench(experimentRoot,getState,{api});
  const modes=element('nav',{className:'research-strategy-actions','aria-label':'条件策略视图'},button('条件策略','strategy-mode',{'aria-pressed':true}),button('实验验证','experiment-mode',{'aria-pressed':false}),button('历史诊断','diagnostic-mode',{'aria-pressed':false}));
  const toolbar=element('nav',{className:'research-strategy-actions','aria-label':'条件策略操作'},
    button('新建候选','new'),button('刷新登记列表','reload'),button('修订所选策略','revise'),
    button('关闭新入场资格','close-contract'),button('按当前价格版本回放','replay'));
  const primary=element('div',{'data-strategy-primary':true},
    element('p',{text:'价位、仓位与净结果均为研究情景。登记不创建订单；关闭不记录实际平仓。'}),
    toolbar,notice,sourceNotice,pendingBox,element('div',{className:'research-strategy-workspace'},list,
      element('div',{},detail,history,closeBox,scenario)),editor,preview);
  dialog.append(element('header',{},element('div',{},element('h2',{id:'research-strategy-title',text:'条件策略'}),caption),
    button('关闭','dismiss',{'aria-label':'关闭条件策略'})),
    modes,primary,experimentRoot,diagnosticRoot);
  root.append(dialog);
  const read=(path,options={})=>api(prefix+path,{force:true,ttl:0,retry:0,timeoutMs:15000,
    signal:requests?.signal,...options});
  const live=(gen,seq)=>active&&opened&&gen===generation&&seq===operation;
  const status=(text)=>{notice.textContent=text;};
  const current=()=>scopeFromState(getState());
  const head=()=>selected&&items.find((r)=>r.strategy_id===selected.strategy_id)?.revision_id===selected.revision_id;
  function remember() {if(form&&draft) draft.values=form.values();}
  function resetRequests() {
    if(draft?.pending&&busy) draft.pending.uncertain=true;
    requests?.abort(); requests=new AbortController(); ++generation; ++operation; ++historySeq; busy=false;
  }
  function lock(value) {
    busy=value; form?.busy(value||Boolean(draft?.pending));
    for(const node of dialog.querySelectorAll('button')) {
      if(form?.element.contains(node)) continue;
      if(node.dataset.strategyAction==='dismiss') continue;
      if(value) {node.dataset.strategyWasDisabled=String(node.disabled);node.disabled=true;}
      else if(node.hasAttribute('data-strategy-was-disabled')) {
        node.disabled=node.dataset.strategyWasDisabled==='true';delete node.dataset.strategyWasDisabled;
      }
    }
  }
  function renderSources() {
    const latest=current(), changed=draft?.scope.binding!==latest.binding
      || JSON.stringify([...draft.scope.attemptIds].sort())!==JSON.stringify([...latest.attemptIds].sort());
    sourceNotice.dataset.currentCatalogAttempts=String(latest.attemptIds.length);
    caption.textContent=`${scope.asset} · OKX ${scope.product==='SPOT'?'现货':'永续合约'} · ${scope.timeframe==='1d'?'日线':'4H'} · USDT / UTC`;
    sourceNotice.replaceChildren(element('p',{text:`草稿证据截止 ${utc(draft.scope.asOf)}。${changed?'当前页面证据已变化；草稿仍使用原引用。':'与当前页面所选证据一致。'}`}));
    if(changed) sourceNotice.append(button('换用当前证据','evidence',{disabled:busy||Boolean(draft.pending)}));
  }
  function renderToolbar() {
    modes.querySelector('[data-strategy-action="diagnostic-mode"]').disabled=busy||Boolean(draft?.pending);
    modes.querySelector('[data-strategy-action="experiment-mode"]').disabled=busy||Boolean(draft?.pending);
    modes.querySelector('[data-strategy-action="strategy-mode"]').disabled=busy;
    const pending=Boolean(draft?.pending), editable=Boolean(head()&&selected.status==='active');
    toolbar.querySelector('[data-strategy-action="new"]').disabled=busy||pending;
    toolbar.querySelector('[data-strategy-action="reload"]').disabled=busy;
    for(const action of ['revise','close-contract']) toolbar.querySelector(`[data-strategy-action="${action}"]`).disabled=busy||pending||!editable;
    toolbar.querySelector('[data-strategy-action="replay"]').disabled=busy||pending||!selected||selected.status!=='active';
  }
  function renderList() {
    list.replaceChildren(element('h3',{text:'已登记策略'}));
    if(listStale) list.append(element('p',{text:'列表更新失败，以下保留上次成功读取的记录。'}));
    if(!items.length) list.append(element('p',{text:'当前范围尚未读取到策略记录。'}));
    for(const revision of items) {
      const t=revision.proposal.terms;
      list.append(button(`${FAMILIES[t.parameters.family]} · ${t.direction==='long'?'多头':'空头'} · v${revision.revision_number} · ${revision.status==='closed'?'已关闭':'研究中'}`,
        'select',{'data-revision-id':revision.revision_id,'aria-pressed':selected?.revision_id===revision.revision_id,disabled:busy}));
    }
    if(cursor) list.append(button('更多策略','more',{disabled:busy}));
  }
  function renderPending() {
    pendingBox.replaceChildren();
    if(draft?.receipt) pendingBox.append(element('p',{'data-strategy-receipt':draft.receipt.revision_id,
      text:`已确认记录：版本 ${draft.receipt.revision_number}，${utc(draft.receipt.recorded_at)}。该回执独立于列表和当前研究截止。`}));
    if(draft?.pending) pendingBox.append(element('p',{text:'保存结果尚未确认。重试只发送同一请求身份和原始内容；关闭窗口不会撤销已到达服务端的登记。'}),
      button('重试确认原请求','retry-write',{disabled:busy}));
  }
  function renderPreview() {
    preview.replaceChildren();
    if(draft?.preview&&editing) {
      if(draft.previewStale) preview.append(element('p',{text:'本次读取未确认，保留上次完整候选供查看；重新核验成功后才能登记。'}));
      preview.append(proposalView(draft.preview),
        button(draft.base?'追加修订版本':'登记研究候选','register',{className:'primary-button',disabled:busy||Boolean(draft.pending)||draft.previewStale||!canRegister(draft.preview)}));
    }
  }
  function renderDetail() {
    detail.replaceChildren(selected?revisionView(selected):element('p',{text:'选择已登记版本可查看冻结价位、修订历史与情景回放。'}));
    history.replaceChildren();
    if(versions.length) history.append(element('details',{},element('summary',{text:`版本历史（${versions.length}，最多50）`}),
      element('div',{className:'research-strategy-actions'},versions.map((r)=>button(`版本 ${r.revision_number} · ${utc(r.recorded_at)}`,
        'history',{'data-revision-id':r.revision_id,disabled:busy})))));
    scenario.replaceChildren(...(replay?[replayView(replay,eventPage)]:[]));
    closeBox.replaceChildren();
    if(closing&&selected) {
      const reason=element('textarea',{'data-strategy-close-reason':true,rows:'2',maxlength:'500','aria-label':'关闭原因'});
      reason.value=draft.closeReason||'';
      closeBox.append(element('p',{text:'关闭后禁止新的情景入场。已有模拟仓位继续原退出规则；不产生实际成交。'}),
        reason,button('确认关闭新入场资格','confirm-close',{disabled:busy}),button('取消关闭','cancel-close',{disabled:busy}));
    }
    renderToolbar();
  }
  function renderEditor() {
    form?.destroy();form=null;editor.replaceChildren();
    if(!editing) return;
    form=createStrategyForm(draft.values,{onPreview:()=>void previewCandidate(),onChange:(values)=>{
      draft.values=values;draft.preview=null;renderPreview();
    },onExample:()=>status('已填入演示参数；单次建议上限20%，不需要账户数据，综合成本采用单一比例。')});
    form.lockIdentity(Boolean(draft.base));form.busy(busy||Boolean(draft.pending));
    editor.append(element('h3',{text:draft.base?`修订版本 ${draft.base.revision_number} 的研究假设`:'新建研究候选'}),form.element);
  }
  function refreshViews() {renderSources();renderList();renderPending();renderDetail();renderPreview();}
  async function loadList(more=false) {
    if(busy||!opened) return;
    const gen=generation,seq=++operation,context=scope;
    lock(true);status('正在读取当前范围的登记记录。');
    try {
      const result=await read('/strategies',{params:{asset:context.asset,product:context.product,timeframe:context.timeframe,
        ...(more?{cursor,as_of:listAsOf}:{})}});
      if(!live(gen,seq)) return;
      if(!Array.isArray(result.items)||result.items.some((r)=>scopeFromTerms(r.proposal.terms).key!==context.key)) throw new Error('strategy_list_scope_mismatch');
      items=more?[...items,...result.items]:result.items;cursor=result.next_cursor;listAsOf=result.as_of;listStale=false;
      // The receipt remains separately visible if a list is read at an older cutoff.
      status(`登记列表截止 ${utc(listAsOf)}；价格证据截止仍为 ${utc(draft.scope.asOf)}。`);
    } catch(error) {if(live(gen,seq)&&error.name!=='AbortError') {listStale=items.length>0;status('列表暂不可读，已有回执和草稿保持。');}}
    finally {if(live(gen,seq)) {lock(false);refreshViews();}}
  }
  function begin(base=null) {
    if(busy||draft.pending) return;
    remember();draft.base=base;draft.scope=base?scopeFromTerms(base.proposal.terms):current();
    draft.values=base?valuesFromTerms(base.proposal.terms):defaults();
    draft.preview=null;draft.catalog=null;draft.receipt=null;editing=true;closing=false;
    renderEditor();refreshViews();status(base?'保留原证据；本次修订采用单次配置建议，需要更新来源时请显式换用。':'参数与退出规则需先登记，不能按后来走势调整原合同。');
  }
  async function previewCandidate() {
    if(busy||draft.pending) return;
    remember();form?.clearErrors();const d=draft,values=structuredClone(d.values),bound=structuredClone(d.scope);
    d.previewStale=true;
    const gen=generation,seq=++operation;
    lock(true);status('正在核验既有规格回执并从原始价格归档重建候选。');
    try {
      const lookup=catalogLookup(values,bound);
      const discovery=await read('/strategy-instrument/lookup',{method:'POST',body:lookup});
      if(!live(gen,seq)) return;
      if(discovery.status!=='available') {status(reasonText(discovery.error_code));return;}
      const terms=buildTerms(values,bound,discovery.projection);
      const result=await read('/strategy-proposals',{method:'POST',body:terms});
      if(!live(gen,seq)) return;
      if(scopeFromTerms(result.terms).key!==scope.key||result.terms.sources.snapshot_id!==bound.snapshotId
        ||result.terms.sources.primary_snapshot_id!==bound.primarySnapshotId
        ||!sameClock(result.terms.sources.as_of,bound.asOf)) throw new Error('strategy_preview_binding_mismatch');
      d.catalog=discovery.projection;d.preview=result;d.previewStale=false;
      status(canRegister(result)?'候选已生成。登记会在接受时重新核验；条件未齐备的假设不会获得仓位。':'原始来源尚未完整，不能登记为可核验的研究合同。');
    } catch(error) {if(live(gen,seq)&&error.name!=='AbortError') {if(error instanceof FormIssue) form?.issue(error);status(error instanceof FormIssue?error.message:failureText(error));}}
    finally {if(live(gen,seq)) {lock(false);renderPreview();renderToolbar();}}
  }
  async function submitWrite() {
    if(busy||!draft.pending) return;
    const d=draft,pending=d.pending,gen=generation,seq=++operation;
    lock(true);status('正在确认研究记录。关闭窗口不会撤销服务端已经接受的请求。');
    try {
      const receipt=verifyReceipt(await read(pending.path,{method:'POST',body:pending.body}),pending);
      // Bind a late valid receipt to its original draft, never the newly selected market.
      d.receipt=receipt;d.pending=null;d.preview=null;
      if(!live(gen,seq)) return;
      selected=receipt;versions=[];replay=null;editing=false;closing=false;
      form?.destroy();form=null;editor.replaceChildren();
      status('研究记录已确认。没有创建实际订单、成交或账户盈亏。');
    } catch(error) {
      if(d.pending===pending) {
        if(!pending.uncertain&&explicitWriteRejection(error)) d.pending=null;
        else pending.uncertain=true;
      }
      if(live(gen,seq)) status(d.pending?'结果尚未确认，请重试原请求；原内容与身份保持不变。':reasonText(failureText(error)));
    } finally {
      if(live(gen,seq)) {lock(false);form?.busy(Boolean(d.pending));refreshViews();
        if(!d.pending&&d.receipt) void loadList();}
    }
  }
  function register() {
    if(busy||draft.pending||draft.previewStale||!canRegister(draft.preview)) return;
    remember();const reason=String(draft.values.reason||'').trim();
    if(!reason) {form?.issue(new FormIssue('reason','请填写登记或修订原因。'));return;}
    const base=draft.base;
    draft.pending={strategyId:base?.strategy_id||null,uncertain:false,
      path:base?`/strategies/${encodeURIComponent(base.strategy_id)}/revisions`:'/strategies',
      body:{operation:'write',request_id:crypto.randomUUID(),expected_revision_id:base?.revision_id||null,
        reason,terms:structuredClone(draft.preview.terms)}};
    renderPending();void submitWrite();
  }
  function closeContract() {
    if(busy||draft.pending||!head()||selected.status!=='active') return;
    const reason=closeBox.querySelector('textarea')?.value.trim();
    if(!reason) {closeBox.querySelector('textarea')?.focus();status('请填写关闭原因。');return;}
    draft.closeReason=reason;
    draft.pending={strategyId:selected.strategy_id,uncertain:false,path:`/strategies/${encodeURIComponent(selected.strategy_id)}/close`,
      body:{operation:'close',request_id:crypto.randomUUID(),expected_revision_id:selected.revision_id,reason}};
    renderPending();void submitWrite();
  }
  async function selectRevision(revision) {
    if(busy||draft.pending) return;
    selected=revision;replay=null;eventPage=0;closing=false;versions=[];renderDetail();renderList();
    const gen=generation,seq=++historySeq,identity=revision.strategy_id;
    try {
      const result=await read(`/strategies/${encodeURIComponent(identity)}/revisions`,{params:{as_of:listAsOf}});
      if(!active||!opened||gen!==generation||seq!==historySeq||selected?.strategy_id!==identity) return;
      if(!Array.isArray(result)||result.some((r)=>r.strategy_id!==identity)) throw new Error('strategy_history_binding_mismatch');
      versions=result;renderDetail();
    } catch(error) {if(active&&opened&&gen===generation&&seq===historySeq&&error.name!=='AbortError') status('历史版本暂不可读，当前冻结记录保持。');}
  }
  async function runReplay() {
    if(busy||draft.pending||!selected||selected.status!=='active') return;
    const context=current(),revision=selected,gen=generation,seq=++operation;
    if(!context.snapshotId||context.key!==scopeFromTerms(revision.proposal.terms).key) {status('当前范围没有可用的评估价格版本。');return;}
    lock(true);status('正在核验原合同依赖与当前评估价格前缀。');
    try {
      // Use an actual server read barrier; never forge Workbench generated_at to
      // include a later registration in an older research reading.
      const barrier=await read('/strategies',{params:{asset:scope.asset,product:scope.product,timeframe:scope.timeframe,limit:1}});
      if(!live(gen,seq)) return;
      const body={evaluation_snapshot_id:context.snapshotId,as_of:barrier.as_of};
      const result=await read(`/strategy-revisions/${encodeURIComponent(revision.revision_id)}/replay`,{method:'POST',body});
      if(!live(gen,seq)) return;
      if(result.revision_id!==revision.revision_id||result.evaluation_snapshot_id!==context.snapshotId
        ||!sameClock(result.simulation?.as_of,body.as_of)) throw new Error('strategy_replay_binding_mismatch');
      replay=result;eventPage=0;status('情景回放已读取；按冻结口径展示，不读取实际账户。');
    } catch(error) {if(live(gen,seq)&&error.name!=='AbortError') {replay=null;status('原始依赖或价格覆盖暂不满足回放，未生成净结果。');}}
    finally {if(live(gen,seq)) {lock(false);renderDetail();}}
  }
  function dismiss({restore=true}={}) {
    diagnostics?.close();
    experiments.close();
    remember();resetRequests();opened=false;
    form?.destroy();form=null;editor.replaceChildren();if(dialog.open) dialog.close();
    if(restore&&launcher?.isConnected) launcher.focus({preventScroll:true});
  }
  dialog.addEventListener('cancel',(event)=>{event.preventDefault();dismiss();},{signal:lifetime.signal});
  dialog.addEventListener('close',()=>{if(opened&&!dialog.open) dismiss();},{signal:lifetime.signal});
  async function openDiagnostics() {
    if(diagnosticMode)return;
    experiments.close();experimentMode=false;diagnosticMode=true;primary.hidden=true;experimentRoot.hidden=true;diagnosticRoot.hidden=false;
    for(const node of modes.querySelectorAll('button'))node.setAttribute('aria-pressed',String(node.dataset.strategyAction==='diagnostic-mode'));
    const gen=generation;
    try {
      const module=await import('../diagnostics/index.js');
      if(!active||!opened||!diagnosticMode||gen!==generation)return;
      diagnostics ||= module.createDiagnosticWorkbench(diagnosticRoot,getState,{api});
      await diagnostics.open();
    } catch(error) {if(active&&opened&&diagnosticMode&&gen===generation)diagnosticRoot.replaceChildren(element('p',{text:'历史诊断资源暂不可读，请刷新页面后重试。'}));}
  }
  dialog.addEventListener('click',(event)=>{
    const target=event.target.closest('button[data-strategy-action]');if(!target||!dialog.contains(target)) return;
    const action=target.dataset.strategyAction;if(action==='dismiss') {dismiss();return;}if(busy) return;
    if(action==='diagnostic-mode'&&!draft.pending)void openDiagnostics();
    else if(action==='experiment-mode'&&!draft.pending) {
      if(experimentMode)return;
      diagnostics?.close();diagnosticMode=false;
      experimentMode=true;primary.hidden=true;experimentRoot.hidden=false;
      diagnosticRoot.hidden=true;modes.querySelector('[data-strategy-action="diagnostic-mode"]').setAttribute('aria-pressed','false');
      modes.querySelector('[data-strategy-action="strategy-mode"]').setAttribute('aria-pressed','false');
      target.setAttribute('aria-pressed','true');void experiments.open();
    }
    else if(action==='strategy-mode') {
      diagnostics?.close();diagnosticMode=false;diagnosticRoot.hidden=true;modes.querySelector('[data-strategy-action="diagnostic-mode"]').setAttribute('aria-pressed','false');
      experiments.close();experimentMode=false;primary.hidden=false;experimentRoot.hidden=true;
      modes.querySelector('[data-strategy-action="experiment-mode"]').setAttribute('aria-pressed','false');target.setAttribute('aria-pressed','true');
    }
    else if(experimentMode||diagnosticMode) return;
    else if(action==='new') begin();
    else if(action==='reload') void loadList();
    else if(action==='more') void loadList(true);
    else if(action==='register') register();
    else if(action==='retry-write') void submitWrite();
    else if(action==='revise'&&head()&&selected.status==='active') begin(selected);
    else if(action==='close-contract'&&head()&&selected.status==='active') {closing=true;renderDetail();}
    else if(action==='cancel-close') {closing=false;renderDetail();}
    else if(action==='confirm-close') closeContract();
    else if(action==='replay') void runReplay();
    else if(action==='select') {const r=items.find((r)=>r.revision_id===target.dataset.revisionId);if(r) void selectRevision(r);}
    else if(action==='history') {const r=versions.find((r)=>r.revision_id===target.dataset.revisionId);if(r) {selected=r;replay=null;closing=false;renderDetail();renderList();}}
    else if(action==='evidence'&&!draft.pending) {remember();draft.scope=current();draft.preview=null;draft.catalog=null;renderSources();renderPreview();status('已显式换用当前价格与来源；策略参数保留，请重新预览。');}
    else if(action==='events-prev'&&replay&&eventPage>0) {--eventPage;renderDetail();}
    else if(action==='events-next'&&replay&&(eventPage+1)*40<replay.simulation.events.length) {++eventPage;renderDetail();}
  },{signal:lifetime.signal});
  dialog.addEventListener('input',(event)=>{if(event.target.matches('[data-strategy-close-reason]')) draft.closeReason=event.target.value;},{signal:lifetime.signal});
  return {
    open(trigger) {
      if(!active||opened) return;
      launcher=trigger?.isConnected?trigger:document.activeElement;scope=current();
      if(!drafts.has(scope.key)) drafts.set(scope.key,{scope:structuredClone(scope),values:defaults(),base:null,
        preview:null,catalog:null,pending:null,receipt:null});
      draft=drafts.get(scope.key);editing=!draft.receipt;closing=false;items=[];cursor=null;listAsOf=null;listStale=false;
      selected=draft.receipt||null;versions=[];replay=null;eventPage=0;
      resetRequests();opened=true;renderEditor();refreshViews();dialog.showModal();void loadList();
      experimentMode=false;diagnosticMode=false;primary.hidden=false;experimentRoot.hidden=true;diagnosticRoot.hidden=true;
      modes.querySelector('[data-strategy-action="diagnostic-mode"]').setAttribute('aria-pressed','false');
      modes.querySelector('[data-strategy-action="strategy-mode"]').setAttribute('aria-pressed','true');
      modes.querySelector('[data-strategy-action="experiment-mode"]').setAttribute('aria-pressed','false');
    },
    update() {if(!opened) return;const next=current();if(next.key!==scope.key) dismiss({restore:false});else {renderSources();if(experimentMode)experiments.update();if(diagnosticMode)diagnostics?.update();}},
    pause() {dismiss({restore:false});active=false;},
    resume() {active=true;},
    destroy() {dismiss({restore:false});active=false;form?.destroy();experiments.destroy();diagnostics?.destroy();lifetime.abort();dialog.remove();},
  };
}
