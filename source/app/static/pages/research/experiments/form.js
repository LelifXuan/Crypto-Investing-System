import {element} from '../strategy_contracts/elements.js';
import {createStrategyForm} from '../strategy_contracts/form.js';
import {defaults,FormIssue} from '../strategy_contracts/model.js';
import {buildProtocol,protocolValues} from './model.js';

const periods={development:'开发窗',validation:'验证窗',test:'留出窗'};
export function createExperimentForm(scope,{previous=null,draft=null,onPreview,onChange}={}) {
  const root=element('section',{'data-study-form':true});
  const inputs=new Map(),choices=[];
  const field=(name,label,value='',numeric=false)=>{
    const input=element('input',{type:'text',name,value,inputmode:numeric?'numeric':null,autocomplete:'off'});
    inputs.set(name,input);return element('label',{},document.createTextNode(label),input);
  };
  const universe=element('details',{},element('summary',{text:'实验市场范围'}));
  const grid=element('div',{className:'research-strategy-field-grid'});
  for(const asset of ['BTC','ETH','HYPE','OKB']) for(const product of ['SPOT','SWAP']) for(const timeframe of ['4h','1d']) {
    const series={provider:'okx',asset,quote:'USDT',product,timeframe,bar_timezone:'UTC'};
    const input=element('input',{type:'checkbox','data-study-universe':true});
    input.checked=draft?draft.universe.some(s=>s.asset===asset&&s.product===product&&s.timeframe===timeframe):previous?previous.protocol.universe.some(s=>s.asset===asset&&s.product===product&&s.timeframe===timeframe):scope.asset===asset&&scope.product===product&&scope.timeframe===timeframe;
    choices.push({input,series});
    grid.append(element('label',{className:'research-strategy-check'},input,document.createTextNode(`${asset} · ${product==='SPOT'?'现货':'永续'} · ${timeframe==='1d'?'日线':'4H'}`)));
  }
  universe.append(grid);
  const dates=element('fieldset',{},element('legend',{text:'开发、验证与留出窗口（UTC）'}));
  const dateGrid=element('div',{className:'research-strategy-field-grid'});
  for(const [name,label] of Object.entries(periods)) for(const edge of ['start','end']) dateGrid.append(field(`${name}_${edge}`,`${label}${edge==='start'?'开始':'结束'} UTC`,draft?.extras[`${name}_${edge}`]??previous?.protocol[name][edge]??''));
  dates.append(dateGrid,element('p',{text:'格式如2026-10-24T00:00:00Z。登记参数时留出窗尚未开始；登记机会时须已进入留出窗且未到最早可能入场。窗口不自动移动。'}));
  const options=element('details',{},element('summary',{text:'结果期限、隔离与参数尝试'}));
  const optionGrid=element('div',{className:'research-strategy-field-grid'});
  for(const [key,label,initial] of [['maximum_outcome_bars','最长结果期限（根）','100'],['embargo_bars','窗口边缘隔离（根）','1'],['minimum_time_groups','最少非重叠时间组','20'],['declared_previous_attempts','此前调参尝试数（含站外自报）','0']]) {
    const prior=key==='declared_previous_attempts'&&previous?Math.max(previous.attempt_number,previous.protocol.declared_previous_attempts+1):previous?.protocol[key];
    optionGrid.append(field(key,label,String(draft?.extras[key]??prior??initial),true));
  }
  options.append(optionGrid,element('p',{text:'站外次数是你的申报，系统不声称已独立核验。新参数尝试保留旧版本；同一实验不能更换市场、方向与时间分窗。'}));
  let valid=null;
  const parameters=createStrategyForm(draft?.values||(previous?protocolValues(previous):defaults()),{experimentMode:true,
    onChange:()=>{valid=null;onChange?.();},onPreview:()=>{
      try {
        const values=parameters.values(),extras=Object.fromEntries([...inputs].map(([key,input])=>[key,input.value]));
        const campaignId=previous?.protocol.campaign_id||campaign;
        if(!String(values.reason||'').trim()) throw new FormIssue('reason','请填写登记原因。');
        const reason=`${String(values.reason).trim()}；假设：${String(values.thesis||'').trim()}`;
        if(reason.length>500) throw new FormIssue('reason','原因与假设合计不超过500字，两者会一并留档。');
        valid={protocol:buildProtocol(values,extras,choices.filter(c=>c.input.checked).map(c=>c.series),{campaignId,previous}),reason};
        onPreview?.(structuredClone(valid));
      } catch(error) {issue(error);}
    }});
  const campaign=draft?.campaignId||crypto.randomUUID();
  root.append(element('h3',{text:previous?'登记参数新尝试':'新建三族比较实验'}),universe,dates,options,parameters.element);
  const lifetime=new AbortController();
  root.addEventListener('input',event=>{event.target.setCustomValidity?.('');valid=null;onChange?.();},{signal:lifetime.signal});
  function issue(error) {
    const input=inputs.get(error.field);
    if(input) {const details=input.closest('details');if(details) details.open=true;input.setCustomValidity(error.message);input.focus();input.reportValidity();}
    else parameters.issue(error);
    onChange?.(error.message||'请核对实验参数。');
  }
  return {element:root,issue,draft(){return {values:parameters.values(),extras:Object.fromEntries([...inputs].map(([key,input])=>[key,input.value])),universe:choices.filter(c=>c.input.checked).map(c=>c.series),previous,campaignId:campaign};},busy(value){parameters.busy(value);for(const input of inputs.values())input.disabled=value;for(const c of choices)c.input.disabled=value||Boolean(previous);},
    destroy(){lifetime.abort();parameters.destroy();}};
}
