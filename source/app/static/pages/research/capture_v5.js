// Versioned envelope: reuse the frozen v2 codec without changing its whitelist.
import { compactCaptureInputs, expandCaptureInputs } from "./evolution_context.js";
import { expandReadingInputs as expandPriorInputs } from "./capture_v4.js";

const VERSION='research-capture-envelope-v5';
const FIELDS=['observations','classicModels','macroReleases','divergences','divergenceEvolution','compression','compressionEpisodes','participation','fomcContext'];
const sameKeys=(value,keys)=>value&&typeof value==='object'&&!Array.isArray(value)&&Object.keys(value).sort().join(',')===[...keys].sort().join(',');
// Frame the new family separately inside the existing dictionary envelope.
// This avoids consuming its 20k encoded-node allowance twice for two frames;
// the fully restored input still faces the original 40k-node/1MB text budget.
function framePolicy(value){
  if(value===null)return null;
  const text=Array.from(JSON.stringify(value).replace(/[~'\\"]/g,c=>({'~':'~~',"'":'~s','\\':'~b','"':"'"})[c])),chunks=[];
  for(let i=0;i<text.length;i+=60000)chunks.push(text.slice(i,i+60000).join(''));
  return {schema_version:'research-fomc-json-v1',payload:{encoding:'json-quote-v1',chunks}};
}
function restorePolicy(value){
  if(value?.schema_version!=='research-fomc-json-v1')return value;
  if(!sameKeys(value,['schema_version','payload'])||!sameKeys(value.payload,['encoding','chunks'])
    ||value.payload.encoding!=='json-quote-v1')throw new Error('Invalid FOMC capture framing');
  return quoteUnpack(value.payload.chunks,value.payload.encoding);
}
// Bounded LZ byte framing: literals 1..128; backreferences 3..130 bytes with
// a 16-bit positive distance. Only transport bytes change, never domain data.
function lzPack(text){
  const input=new TextEncoder().encode(text),out=[],last=new Map();let literals=[];
  const flush=()=>{if(literals.length){out.push(literals.length-1,...literals);literals=[];}};
  const key=i=>input[i]*65536+input[i+1]*256+input[i+2];
  for(let i=0;i<input.length;){
    const k=i+2<input.length?key(i):null,previous=k===null?undefined:last.get(k);let length=0;
    if(previous!==undefined&&i-previous<=65535){
      while(length<130&&i+length<input.length&&input[previous+length]===input[i+length])length++;
    }
    if(length>=3){
      flush();const distance=i-previous;out.push(128+length-3,distance>>8,distance&255);
      for(let j=0;j<length;j++)if(i+j+2<input.length)last.set(key(i+j),i+j);
      i+=length;
    }else {if(k!==null)last.set(k,i);literals.push(input[i++]);if(literals.length===128)flush();}
  }
  flush();return btoa(out.map(v=>String.fromCharCode(v)).join(''));
}
function lzUnpack(text){
  if(!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(text))throw new Error('Invalid capture base64');
  const input=atob(text);if(btoa(input)!==text)throw new Error('Noncanonical capture base64');
  const out=new Uint8Array(1000000);let i=0,size=0;
  while(i<input.length){
    const token=input.charCodeAt(i++),length=token<128?token+1:token-128+3;
    if(size+length>out.length)throw new Error('Capture byte expansion exceeded');
    if(token<128){
      if(i+length>input.length)throw new Error('Truncated capture literal');
      for(let j=0;j<length;j++)out[size++]=input.charCodeAt(i++);
    }else {
      if(i+2>input.length)throw new Error('Truncated capture reference');
      const distance=input.charCodeAt(i++)*256+input.charCodeAt(i++);
      if(!distance||distance>size)throw new Error('Invalid capture distance');
      for(let j=0;j<length;j++){out[size]=out[size-distance];size++;}
    }
  }
  return new TextDecoder('utf-8',{fatal:true}).decode(out.subarray(0,size));
}
function quoteUnpack(chunks,encoding='json-quote-v1'){
  if(!Array.isArray(chunks)||!chunks.length||chunks.length>32||chunks.some(c=>typeof c!=='string'||Array.from(c).length>60000))throw new Error('Invalid capture chunks');
  const text=chunks.join('');if(new TextEncoder().encode(text).length>(encoding==='lz-bytes-v1'?1350000:1000000))throw new Error('Capture text budget exceeded');
  let raw='';
  if(encoding==='lz-bytes-v1')raw=lzUnpack(text);
  else for(let i=0;i<text.length;i++){
    const c=text[i];
    if(c==='~'){const code=text[++i],mapped={'~':'~',s:"'",b:'\\'}[code];if(mapped===undefined)throw new Error('Invalid capture escape');raw+=mapped;}
    else if(c==="'")raw+='"';
    else {if(c==='"'||c==='\\')throw new Error('Noncanonical capture escape');raw+=c;}
  }
  // Bound the encoded JSON's lexical depth BEFORE JSON.parse/recursive decode.
  let depth=0,quoted=false,escaped=false;
  for(const c of raw){if(quoted){if(escaped)escaped=false;else if(c==='\\')escaped=true;else if(c==='"')quoted=false;}
    else if(c==='"')quoted=true;else if(c==='{'||c==='['){if(++depth>30)throw new Error('Capture JSON depth exceeded');}else if(c==='}'||c===']')depth--;}
  const value=JSON.parse(raw);if(JSON.stringify(value)!==raw)throw new Error('Noncanonical capture JSON');return value;
}
function budget(value){
  let nodes=40000,bytes=1000000;
  function walk(v,depth=0){
    if(--nodes<0||depth>30)throw new Error('Capture expansion budget exceeded');
    if(typeof v==='string')bytes-=new TextEncoder().encode(v).length;
    else if(Array.isArray(v))v.forEach(x=>walk(x,depth+1));
    else if(v&&typeof v==='object')for(const [key,child] of Object.entries(v)){
      if(['__proto__','constructor','prototype'].includes(key)||Array.from(key).length>120)throw new Error('Invalid capture key');
      bytes-=new TextEncoder().encode(key).length;walk(child,depth+1);
    }else if(v!==null&&typeof v!=='boolean'&&!Number.isSafeInteger(v))throw new Error('Invalid capture value');
    if(bytes<0)throw new Error('Capture expansion too large');
  }
  walk(value);return 40000-nodes;
}
export function expandReadingInputs(state){
  const p=state?.capturePool;
  if(p?.schema_version!==VERSION)return expandPriorInputs(state);
  if(!sameKeys(p,['schema_version','payload'])||FIELDS.some(k=>state[k]!==null))throw new Error('Invalid v5 capture envelope');
  if(!sameKeys(p.payload,['encoding','chunks'])||!['json-quote-v1','lz-bytes-v1'].includes(p.payload.encoding))throw new Error('Invalid v5 capture encoding');
  const inner=quoteUnpack(p.payload.chunks,p.payload.encoding);
  if(!sameKeys(inner,['observations','capturePool'])||inner.observations!==null
    ||inner.capturePool?.schema_version!=='research-capture-json-pool-v2'
    ||!sameKeys(inner.capturePool.fields,['observations']))throw new Error('Invalid v5 capture payload');
  const fields=expandCaptureInputs(inner).observations;
  if(!sameKeys(fields,FIELDS))throw new Error('Invalid v5 capture fields');
  fields.fomcContext=restorePolicy(fields.fomcContext);
  const {capturePool,...rest}=state,result={...rest,...fields};
  budget(result);return result;
}
export function compactReadingInputs(state,{minimumBytes=350000}={}){
  state=expandReadingInputs(state);
  if(!FIELDS.every(k=>Object.hasOwn(state,k)))return state;
  const nodes=budget(state),raw=JSON.stringify(state);
  if(new TextEncoder().encode(raw).length<minimumBytes&&nodes<18000)return state;
  const fields=Object.fromEntries(FIELDS.map(k=>[k,state[k]]));
  const pack=(values)=>{
    const inner=compactCaptureInputs({observations:values},{minimumBytes:0});
    if(!inner.capturePool)return null;
    // The frozen dictionary deduplicates the old families. Both representations
    // are lossless and face the same encoded and fully restored budgets.
    const text=Array.from(lzPack(JSON.stringify(inner))),chunks=[];
    for(let i=0;i<text.length;i+=60000)chunks.push(text.slice(i,i+60000).join(''));
    const packed={...state,...Object.fromEntries(FIELDS.map(k=>[k,null])),capturePool:{schema_version:VERSION,payload:{encoding:'lz-bytes-v1',chunks}}};
    if(JSON.stringify(packed).length>=raw.length)return null;
    try{expandReadingInputs(packed);return packed;}catch{return null;}
  };
  return pack(fields)||pack({...fields,fomcContext:framePolicy(fields.fomcContext)})||state;
}
