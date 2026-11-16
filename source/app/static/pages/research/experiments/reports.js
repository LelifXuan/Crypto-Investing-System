import {requestJson} from '../../../core/api.js';
import {element,utc} from '../strategy_contracts/elements.js';
import {checkedReport} from './report_model.js';
import {reportView} from './report_view.js';

const pendingByRegistration=new Map();
const reportId=/^research-experiment-report:[0-9a-f]{64}$/;
const registrationId=/^research-experiment:[0-9a-f]{64}$/;
const action=(text,name,extra={})=>element('button',{type:'button',className:'secondary',text,'data-experiment-action':name,...extra});

// Opening/reading never creates a result or report.
export function createExperimentReportPanel(root,{api=requestJson}={}) {
  let active=true,opened=false,scope=null,sequence=0,requests=null,busy=false;
  let items=[],cursor=null,asOf=null,snapshotId=null,selected=null,message='',stale=false,registration=null;
  const lifetime=new AbortController();
  const status=element('p',{role:'status','aria-live':'polite','data-experiment-status':true});
  const toolbar=element('nav',{'aria-label':'实验报告操作',className:'research-strategy-actions'});
  const list=element('div',{'data-experiment-list':true});
  const history=element('details',{'data-experiment-history':true,open:matchMedia('(min-width:681px)').matches},element('summary',{text:'冻结报告历史'}),list);
  const detail=element('div',{'data-experiment-detail':true});
  root.dataset.experimentPanel='';
  root.replaceChildren(toolbar,status,element('div',{className:'research-strategy-workspace'},history,detail));
  const live=(seq,key)=>active&&opened&&sequence===seq&&scope===key;
  const apiCall=(path,options={})=>api('/research'+path,{force:true,ttl:0,retry:0,timeoutMs:15000,signal:requests?.signal,...options});
  function restart() {requests?.abort();requests=new AbortController();return ++sequence;}
  function render() {
    if(!active||!opened) return;
    const pending=pendingByRegistration.get(scope);
    toolbar.replaceChildren(action('刷新报告列表','reload',{disabled:busy}),
      action(pending?'重试确认原报告':'冻结当前报告','snapshot',{disabled:busy}));
    status.textContent=message+(pending?' 保存结果尚未确认，重试将使用原请求身份和内容。':'');
    root.dataset.experimentStale=String(stale);
    list.replaceChildren();
    if(!items.length) list.append(element('p',{text:busy?'正在读取报告列表':'当前列表没有已确认的报告。'}));
    for(const item of items) list.append(action(`第${item.report_number}版 · ${utc(item.recorded_at)}`,'select',
      {'data-report-id':item.report_id,'aria-pressed':selected?.report_id===item.report_id,disabled:busy}));
    if(cursor) list.append(action('更早报告','more',{disabled:busy}));
    detail.replaceChildren(selected?reportView(selected,{registration}):element('p',{text:'选择已有报告，或显式冻结当前已登记清单。读取不会补算缺失结果。'}));
  }
  async function load(more=false) {
    if(!active||!opened||busy||(more&&!cursor)) return;
    const key=scope, seq=restart(), old=items;
    const params={limit:10};
    if(more) Object.assign(params,{cursor,as_of:asOf,snapshot_id:snapshotId});
    busy=true;message='正在读取冻结报告';render();
    try {
      const page=await apiCall(`/experiments/${key}/reports`,{params});
      if(!live(seq,key)) return;
      if(!Array.isArray(page.items)||page.items.length>10||!Number.isSafeInteger(page.total_reports)
        ||page.total_reports<page.items.length||!Number.isFinite(Date.parse(page.as_of))
        ||(page.items.length&&!reportId.test(page.snapshot_report_id))
        ||(page.next_cursor&&!reportId.test(page.next_cursor))) throw new Error('experiment_report_page_invalid');
      const received=page.items.map(item=>checkedReport(item,key));
      const all=more?[...old,...received]:received;
      if(new Set(all.map(item=>item.report_id)).size!==all.length) throw new Error('experiment_report_duplicate_history');
      items=all;cursor=page.next_cursor;asOf=page.as_of;snapshotId=page.snapshot_report_id;
      if(!selected&&items.length) selected=items[0];
      stale=false;message=items.length?'已读取冻结报告；新结果不会改写旧版。':'尚未生成报告；可显式冻结当前已登记清单。';
    } catch(error) {
      if(live(seq,key)) {stale=Boolean(items.length||selected);message=stale?'读取失败；保留上次报告与列表，尚未确认有新版本。':'报告暂不可读；没有据此生成零收益或市场方向。';}
    } finally {if(live(seq,key)) {busy=false;render();}}
  }
  async function snapshot() {
    if(!active||!opened||busy) return;
    const key=scope, seq=restart();
    if(!pendingByRegistration.has(key)) {
      if(pendingByRegistration.size>=64) {message='请先确认已有未确认的报告请求。';render();return;}
      pendingByRegistration.set(key,{request_id:crypto.randomUUID(),registration_id:key,reason:'显式冻结全部已登记机会及当前已存评估，保留缺失结果'});
    }
    const body=pendingByRegistration.get(key);
    busy=true;message='正在确认报告快照';render();
    try {
      const receipt=checkedReport(await apiCall('/experiment-reports',{method:'POST',body}),key);
      if(receipt.request?.request_id!==body.request_id||receipt.request?.reason!==body.reason) throw new Error('experiment_report_receipt_invalid');
      // A valid receipt is recoverable even if the panel was closed meanwhile.
      pendingByRegistration.delete(key);
      if(!live(seq,key)) return;
      selected=receipt;stale=false;message='已确认冻结报告。';
    } catch(error) {
      if(live(seq,key)) message='尚未确认保存结果；已有报告保留。';
    } finally {if(live(seq,key)) {busy=false;render();}}
    if(live(seq,key)&&!pendingByRegistration.has(key)) await load();
  }
  root.addEventListener('click',(event)=>{
    const target=event.target.closest('[data-experiment-action]');
    if(!target||!root.contains(target)||target.disabled||!opened||!active) return;
    const name=target.dataset.experimentAction;
    if(name==='reload') void load();
    else if(name==='more') void load(true);
    else if(name==='snapshot') void snapshot();
    else if(name==='select') {selected=items.find(item=>item.report_id===target.dataset.reportId)||selected;if(matchMedia('(max-width:680px)').matches) history.open=false;render();}
  },{signal:lifetime.signal});
  return {
    open(key) {
      if(!registrationId.test(key)) throw new Error('experiment_registration_identity_invalid');
      requests?.abort();++sequence;busy=false;active=true;opened=true;
      if(scope!==key) {scope=key;items=[];cursor=null;asOf=null;snapshotId=null;selected=null;stale=false;registration=null;}
      render();return load();
    },
    close() {requests?.abort();++sequence;opened=false;busy=false;},
    setRegistration(value){registration=value?.registration_id===scope?value:null;render();},
    destroy() {requests?.abort();++sequence;active=false;opened=false;lifetime.abort();root.replaceChildren();},
  };
}
