import {element,utc} from '../strategy_contracts/elements.js';
import {createStrategyForm} from '../strategy_contracts/form.js';
import {protocolValues} from '../experiments/model.js';
import {defaults,EXAMPLE} from '../strategy_contracts/model.js';
import {buildDiagnosticProtocol,sameSeries} from './model.js';

const windows={development:'开发窗',validation:'验证窗',test:'留出窗'};
export function createDiagnosticForm(scope,index,{draft=null,previous=null,onPreview,onChange}={}) {
  const lifetime=new AbortController(),inputs=new Map(),choices=[];
  const root=element('section',{'data-diagnostic-form':true});
  const dates=element('div',{className:'diagnostic-date-grid'});
  const end=Math.floor(Date.parse(index.as_of)/86400000)*86400000;
  const span=(scope.timeframe==='1d'?180:30)*86400000;
  const campaign=draft?.campaignId||previous?.request.protocol.campaign_id||crypto.randomUUID();
  const field=(name,label,value,group)=>{
    const input=element('input',{name,type:'text',value,autocomplete:'off'});
    inputs.set(name,input);group.append(element('label',{},document.createTextNode(label),input));
  };
  for(const [i,[name,label]] of Object.entries(windows).entries()) {
    const row=element('fieldset',{},element('legend',{text:label}));
    for(const [j,edge] of ['start','end'].entries()) field(`${name}_${edge}`,`${edge==='start'?'开始':'结束'} UTC`,
      draft?.extras[`${name}_${edge}`]??previous?.request.protocol[name][edge]??new Date(end-(3-i-j)*span).toISOString(),row);
    dates.append(row);
  }
  const universe=element('details',{},element('summary',{text:'比较范围'}));
  const grid=element('div',{className:'diagnostic-universe'});
  for(const item of index.items) {
    const input=element('input',{type:'checkbox','data-diagnostic-scope':true});
    input.checked=draft?draft.universe.some(s=>sameSeries(s,item.series))
      :previous?previous.request.protocol.universe.some(s=>sameSeries(s,item.series)):sameSeries(scope.series,item.series);
    input.disabled=Boolean(previous);
    choices.push({input,item});
    grid.append(element('label',{},input,element('span',{text:`${item.series.asset} · ${item.series.product==='SPOT'?'现货':'永续'} · ${item.series.timeframe==='1d'?'日线':'4H'}`}),
      element('small',{text:item.status==='published'?`${item.closed_bars} 根`:'缺价格版本'})));
  }
  universe.append(grid);
  const options=element('details',{},element('summary',{text:'观察期限与参数尝试'}));
  for(const [name,label,initial] of [['maximum_outcome_bars','最长观察（根）','30'],['embargo_bars','窗口边缘隔离（根）','0'],
    ['minimum_time_groups','最少时间组','20'],['declared_previous_attempts','此前参数尝试（含站外）','0']])
    field(name,label,draft?.extras[name]??(name==='declared_previous_attempts'&&previous
      ?String(Math.max(previous.attempt_number,previous.request.protocol.declared_previous_attempts+1)):previous?.request.protocol[name]??initial),options);
  const parameters=createStrategyForm(draft?.values||(previous?protocolValues({protocol:previous.request.protocol}):{...defaults(),...EXAMPLE}),{experimentMode:true,diagnosticMode:true,
    onChange:()=>onChange?.(),onPreview:values=>{
      try {
        const extras=Object.fromEntries([...inputs].map(([key,input])=>[key,input.value]));
        const selected=choices.filter(v=>v.input.checked).map(v=>v.item.series);
        const protocol=buildDiagnosticProtocol(values,extras,selected,{campaignId:campaign,
          previous:previous?{protocol:previous.request.protocol}:null});
        const needed=[...selected];
        for(const series of selected) if(series.timeframe==='4h'&&!needed.some(s=>sameSeries(s,{...series,timeframe:'1d'}))) needed.push({...series,timeframe:'1d'});
        const sources=index.items.filter(v=>v.status==='published'&&needed.some(s=>sameSeries(s,v.series)))
          .map(v=>({series:structuredClone(v.series),snapshot_id:v.snapshot_id}));
        onPreview?.({protocol,sources,expected_registration_id:previous?.registration_id||null});
      } catch(error) {issue(error);}
    }});
  root.append(element('p',{className:'diagnostic-form-caption',text:`当前 ${scope.asset} · ${scope.product==='SPOT'?'现货':'永续'} · ${scope.timeframe==='1d'?'日线':'4H'}；价格版本目录 ${utc(index.as_of)}`}),
    dates,universe,options,parameters.element);
  root.addEventListener('input',event=>{event.target.setCustomValidity?.('');onChange?.();},{signal:lifetime.signal});
  function issue(error) {
    const input=inputs.get(error.field);
    if(input){const details=input.closest('details');if(details)details.open=true;input.setCustomValidity(error.message);input.focus();input.reportValidity();}
    else parameters.issue(error);
    onChange?.(error.message||'请核对历史窗口和共同参数。');
  }
  return {element:root,issue,draft(){return {campaignId:campaign,values:parameters.values(),
    extras:Object.fromEntries([...inputs].map(([key,input])=>[key,input.value])),universe:choices.filter(v=>v.input.checked).map(v=>v.item.series)};},
    busy(value){parameters.busy(value);for(const input of inputs.values())input.disabled=value;
      for(const c of choices)c.input.disabled=value||Boolean(previous);},
    destroy(){lifetime.abort();parameters.destroy();}};
}
