import {check,dateIST,get,minute,put,schedule,symbols} from './archive.mjs';

const dayMs=86400000;
const stateKey='continuity/backlog';
const nextDay=day=>dateIST(Date.parse(day+'T00:00:00+05:30')+dayMs);

function sealed(state,day,symbol,n){
  if(state?.done!==true)return false;
  const {receipt}=state;
  return n>0 && state.next===n && state.expected===n && receipt?.size>0 &&
    /^[0-9a-f]{64}$/.test(receipt.hash) && receipt.name===day+'-'+symbol+'-manifest-'+receipt.hash+'.json';
}

// A prior date remains eligible until the first minute reaches the existing
// five-day rolling deletion threshold. Never attest to expired raw payloads.
// Page on the first unresolved older date until its receipts can be verified.
// The history pointer skips only dates already checked or without saved hours.
export async function backlog(env,day,now){
  const db=env.NIFTY, saved=await get(db,stateKey);
  // Suppress repeated inventory scans during healthy, quiet periods. Do
  // not cache across midnight or when a historical review is unfinished.
  if(saved?.start===env.START_DAY && saved.day===day && saved.oldest===null &&
    saved.recheck>now && saved.recheck<=now+15*minute)return {snapshot:saved,job:null};
  const first=dateIST(now-5*dayMs);
  const since=saved?.start===env.START_DAY ? saved.since : env.START_DAY;
  check(/^\d{4}-\d\d-\d\d$/.test(since) && since>=env.START_DAY && since<=day);
  const days=new Map();
  // At most two indexed ranges and two first-row probes. Prefer full hours.
  for(const prefix of ['partial-hours/','hours/']){
    const data=await db.prepare('SELECT id,data FROM daily WHERE id>=? AND id<=? ORDER BY id LIMIT 7')
      .bind(prefix+(env.START_DAY>first?env.START_DAY:first),prefix+day).all();
    check(data.success && data.results.length<=6);
    for(const row of data.results)days.set(row.id.slice(prefix.length),JSON.parse(row.data));
    if(since<first){
      const old=await db.prepare('SELECT id,data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 1')
        .bind(prefix+since,prefix+first).first();
      if(old)days.set(old.id.slice(prefix.length),JSON.parse(old.data));
    }
  }
  const ordered=[...days.keys()].sort();
  const labels=ordered.map(d=>'d1-export/v1/'+d);
  const count=(d,symbol)=>{
    try{return schedule(days.get(d),d,symbol).slots.length;}catch{return 0;}
  };
  const expected=ordered.map(d=>({NFO:count(d,'NIFTY'),BFO:count(d,'SENSEX')}));
  const missing=new Set();
  if(labels.length){
    const query='SELECT id,data FROM daily WHERE id IN ('+labels.map(()=>'?').join(',')+')';
    for(const symbol of symbols){
      const states=await env[symbol].prepare(query).bind(...labels).all();
      check(states.success);
      const found=new Map(states.results.map(r=>[r.id,JSON.parse(r.data)]));
      ordered.forEach((d,i)=>{
        if(!sealed(found.get(labels[i]),d,symbol,expected[i][symbol==='SENSEX'?'BFO':'NFO']))missing.add(d);
      });
    }
  }
  const old=ordered.find(d=>d<first);
  const cursor=since>=first?since:!old?first:missing.has(old)?old:nextDay(old);
  const waiting=ordered.filter(d=>missing.has(d) && (d!==day || ['NFO','BFO'].some(k=>{
    const open=days.get(d)[k]?.[0]?.[0];
    return Number.isFinite(open)&&now>=open+2*minute;
  })));
  const eligible=[],expired=[];
  for(const d of waiting){
    const hours=days.get(d);
    const open=Math.min(...['NFO','BFO'].map(k=>hours[k]?.[0]?.[0]).filter(Number.isSafeInteger));
    if(d<first || !Number.isFinite(open) || now>=open+5*dayMs)expired.push(d);
    else eligible.push({day:d,hours});
  }
  const recheck=!waiting.length && cursor>=first ? now+15*minute : null;
  const snapshot={start:env.START_DAY,day,since:cursor,oldest:waiting[0]||null,expired:expired[0]||null,recheck};
  if(JSON.stringify(saved)!==JSON.stringify(snapshot))await put(db,stateKey,snapshot);
  // Choose one eligible date per invocation. Alternate fairly when one date
  // has a damaged catalogue or an unavailable binding.
  const tick=now/minute;
  return {snapshot,job:eligible.length?eligible[tick%eligible.length]:null};
}

export function archiveWarning(snapshot){
  if(snapshot?.expired)return 'archive expired '+snapshot.expired;
  if(snapshot?.oldest)return 'archive pending '+snapshot.oldest;
}
