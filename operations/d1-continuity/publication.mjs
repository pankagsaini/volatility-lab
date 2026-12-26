import {dateIST,get,minute,put,symbols} from './archive.mjs';

const forecasts=['live_state.json','index-research.json'];
const snapshots=['latest-snapshot.json','secondary-latest-snapshot.json'];
const closing='eod-chains.json';
const host='https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/';

// Both publishers use ISO timestamps with an explicit zone. Do not let
// Date.parse silently interpret an unzoned exchange clock as UTC.
const stamp=value=>typeof value==='string' &&
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)?Date.parse(value):NaN;

export function closingValid(row,symbol,day,now,end) {
  const at=stamp(row?.as_of);
  if(row?.day!==day || at!==end || !(at<=now) || dateIST(at)!==day || /\.\d*[1-9]/.test(row.as_of) ||
      row.exchange!==(symbol==='SENSEX'?'BSE':'NSE') || !Number.isFinite(row.spot) || row.spot<=0) return false;
  const entries=Object.entries(row.contracts||{}).sort(([a],[b])=>a<b?-1:a>b?1:0);
  return entries.length>0 && entries.every(([expiry,contract],i)=>{
    const strikes=contract?.strikes;
    // The EOD publisher excludes contracts expiring on the session day.
    const date=Date.parse(expiry);
    if(!Number.isFinite(date)||dateIST(date)!==expiry||expiry<=day||!Array.isArray(strikes)||!strikes.length)return false;
    if(!strikes.every((r,j)=>Array.isArray(r)&&r.length===5&&Number.isFinite(r[0])&&r[0]>0&&
      (!j||r[0]>strikes[j-1][0])&&r.slice(1).every(v=>v===null||(Number.isFinite(v)&&v>=0))))return false;
    // Distant illiquid strikes may be unpriced. Require actual paired evidence on the front.
    return i>0 || strikes.some(r=>r[1]>0&&r[3]>0);
  });
}

export async function publication(file,day,hours,now,request=(url,init)=>fetch(url,init)) {
  if(![...forecasts,...snapshots,closing].includes(file))return false;
  const response=await request(host+file,{redirect:'manual',signal:AbortSignal.timeout(12000)});
  if(response.status!==200 || !response.body)return false;
  const index=snapshots.indexOf(file);
  if(index>=0) {
    // Both publishers put the metadata before records. Parse the bounded
    // prefix as an object so nested fields cannot stand in for the envelope.
    // GitHub independently validates the full multi-megabyte chain bodies.
    const reader=response.body.getReader();
    const decoder=new TextDecoder();
    let header='',remaining=8192;
    try {
      while(remaining) {
        const {done,value}=await reader.read();
        if(done)break;
        const part=value.subarray(0,remaining);
        header+=decoder.decode(part,{stream:true});
        remaining-=part.length;
      }
    }finally{await reader.cancel();}
    let meta;
    try {
      if(remaining){
        meta=JSON.parse(header);
        const group=index===0?symbols.slice(0,2):symbols.slice(2);
        if(!Array.isArray(meta?.records)||!meta.records.some(r=>r?.label==='quotes'&&r.data)||
          !group.every(s=>meta.records.some(r=>r?.label?.startsWith(s+'|')&&Array.isArray(r.data)&&r.data.length)))return false;
      }else{
        const records=header.search(/,\s*"records"\s*:\s*\[\s*\{\s*"/);
        if(records<0)return false;
        meta=JSON.parse(header.slice(0,records)+'}');
      }
    }catch{return false;}
    const at=stamp(meta.retrieved_at);
    const end=index===0?hours.NFO.at(-1)[1]:Math.min(hours.NFO.at(-1)[1],hours.BFO.at(-1)[1]);
    return meta.schema===1 && meta.provider==='Upstox' && meta.mode==='snapshot' && meta.status==='complete' &&
      (index===0?meta.nfo_session_validated===true:meta.feed==='index-pilot') &&
      meta.day===day && at>=end-30*minute && at<end+minute && at<=now && dateIST(at)===day;
  }
  const data=await response.json();
  if(data?.schema!==1)return false;
  if(file===closing)return symbols.every(s=>closingValid(data.indices?.[s],s,day,now,
    hours[s==='SENSEX'?'BFO':'NFO'].at(-1)[1]));
  if(file===forecasts[0])return symbols.slice(0,2).every(s=>data.forecasts?.[s]?.training_through===day);
  return symbols.slice(2).every(s=>data.indices?.[s]?.forecast?.training_through===day);
}

export async function checkPublication(db,day,hours,now,runner,read){
  // Allow the two routine evening builds to finish. Check the exchange file
  // later as NSE can publish after the first successful Pages deployment.
  const close=Math.max(hours.NFO.at(-1)[1],hours.BFO.at(-1)[1]);
  const due=Math.max(Date.parse(day+'T19:30:00+05:30'),close+3*60*minute);
  const final=Math.max(Date.parse(day+'T22:30:00+05:30'),due);
  if(now<due)return [];
  const key='publication/'+day;
  const previous=read?read(key):await get(db,key);
  const all=now>=final;
  if(previous&&previous.all===all&&(!previous.bad.length||now-previous.at<15*minute))return previous.bad;
  const files=[...forecasts,...snapshots,...(all?[closing]:[])];
  const result=await Promise.allSettled(files.map(file=>runner.publication(file,day,hours,now)));
  const bad=files.filter((_,i)=>!result[i].value);
  await put(db,key,{at:now,bad,all});
  return bad;
}
