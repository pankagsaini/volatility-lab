import {check,minute,dateIST,get,put,schedule} from './archive.mjs';
import {streamTest} from './health.mjs';
import {omittedDates} from '../iv-backup/capture.mjs';
import {reference} from '../desk-reader/latest.mjs';
import {gunzipSync} from 'node:zlib';
import {Buffer} from 'node:buffer';

function referenceReady(row,symbol,slot){
  if(!(row?.fresh>0 && row.fresh<=row.received && row.received<=row.expected))return false;
  if(row.fresh===row.expected)return true;
  // A fresh future cannot stand in for the cash index. Only a partial
  // batch needs its small payload decoded, using the desk's clock checks.
  try{
    const book=JSON.parse(gunzipSync(Buffer.from(row.partial,'hex'),{maxOutputLength:1000000}).toString());
    const last=book.batches.at(-1);
    book.at=last[3]??last[1];
    reference(book,symbol,[],slot);
    return true;
  }catch{return false;}
}
export async function inspect(env,symbol,day,hours,now,catalogue){
  const {slots,cutoff}=schedule(hours,day,symbol);
  const last=now-2*minute;
  const times=[last-minute,last].filter(t=>slots.includes(t));
  const dates=catalogue===undefined?await get(env[symbol],'listed/'+day):catalogue;
  const omitted=await omittedDates(env[symbol],dates,{day,cutoff},times[0]);
  const result=await env[symbol].prepare('SELECT minute,expiry,call_iv,put_iv FROM iv WHERE minute BETWEEN ? AND ?')
    .bind(times[0],last).all();
  const index=env['EOD_'+symbol];
  const rows=await index.prepare("SELECT minute,expiry FROM chains WHERE minute BETWEEN ? AND ?")
    .bind(times[0],last).all();
  const books=await index.prepare("SELECT minute,label,expected,received,fresh,usable,CASE WHEN label='reference' AND fresh>0 AND fresh<expected THEN hex(payload) END AS partial FROM books WHERE minute BETWEEN ? AND ?")
    .bind(times[0],last).all();
  const depth=[],empty=[],missing=[];
  for(const t of times){
    const listed=dates.filter(d=>d>day||t<cutoff);
    const chains=new Set(rows.results.filter(r=>r.minute===t).map(r=>r.expiry));
    const groups=new Map(books.results.filter(r=>r.minute===t).map(r=>[r.label,r]));
    const paired=result.results.some(r=>r.minute===t && r.expiry===listed[0] && r.call_iv>0 && r.put_iv>0);
    const back=listed.length<2 || result.results.some(r=>r.minute===t && r.expiry===listed[1]);
    if(!listed.length||!paired||!back||!referenceReady(groups.get('reference'),symbol,t)||
      !listed.every(d=>chains.has(d)&&groups.has(d)))missing.push(t);
    // A liquid reference or later expiry cannot mask an empty front book.
    // Distant unpriced groups are reported separately and do not page the owner.
    const front=groups.get(listed[0]);
    if(front&&!(front.expected>=front.received&&front.received>=front.fresh&&front.fresh>=front.usable&&front.usable>0)){
      empty.push(t);
    }
    depth.push({minute:t,expiry:listed[0],wanted:front?.expected,received:front?.received,
      fresh:front?.fresh,usable:front?.usable,emptyLater:listed.slice(1).filter(d=>groups.get(d)?.usable===0).length});
  }
  const count=times.length-missing.length;
  const ok=times.length>0&&!empty.length&&!missing.length&&!omitted.length&&rows.meta.size_after<350000000&&result.meta.size_after<350000000;
  if(!ok)await put(env[symbol],'continuity/latest-warning',{day,last,count,missing,omitted,empty,depth});
  return {ok,missing,empty,depth};
}
export function match(symbol,day,frame,up,now) {
  const fresh=t=>Number.isSafeInteger(t)&&now-t<=6000&&t<=now+1000;
  if(!up||up.symbol!==symbol||frame?.source!=='Nubra'||frame.symbol!==symbol||frame.day!==day||
    !['live','partial'].includes(frame.mode)||!fresh(frame.spotAt)||!fresh(frame.asof)||
    !(frame.spot>0&&up.spot>0&&up.call_iv>0&&up.put_iv>0)||
    dateIST(up.received_ms)!==day || Math.abs(frame.asof-up.received_ms)>30000)return 'clock';
  const row=frame.rows?.find(r=>r.expiry===up.expiry);
  const atm=row?.chain?.find(x=>x[0]===up.atm);
  if(!atm||!atm.slice(1,3).every(x=>fresh(x?.statsAt)&&x.iv>0)||!atm[2])return 'unpaired';
  const ts=[frame.spotAt,atm[1].statsAt,atm[2].statsAt];
  if(Math.max(...ts)-Math.min(...ts)>3000||ts.some(t=>Math.floor(t/minute)!==up.minute/minute))return 'clock';
  // Alert only. A broker discrepancy must never alter a source observation.
  const delta=Math.max(Math.abs(atm[1].iv-up.call_iv),Math.abs(atm[2].iv-up.put_iv));
  return delta<=2 && Math.abs(frame.spot/up.spot-1)<=0.003 ? 'matched':'divergence';
}
export async function compare(env,symbol,day,mode='compare'){
  const probe=mode==='ticks'?streamTest(symbol,day):null;
  const host='https://live.volatilitylab.in';
  const res=await fetch(host+'/live?symbol='+symbol,{headers:{Upgrade:'websocket',Origin:host},
    redirect:'manual',signal:AbortSignal.timeout(8000)});
  const ws=res.webSocket;
  if(!ws)return mode==='compare'?'no_stream':{ok:false,reason:'no_stream'};
  ws.binaryType='arraybuffer';
  return new Promise(resolve=>{
    let done=false,busy=false;
    const finish=result=>{
      if(done)return;
      done=true;clearTimeout(timer);
      try{ws.close(1000,'done');}catch{}
      if(mode==='compare')return resolve(result);
      if(mode==='connect')return resolve({connected:result==='frame'||result==='idle'});
      resolve({...probe(),reason:result});
    };
    const timer=setTimeout(()=>finish(mode==='connect'?'idle':'timeout'),mode==='connect'?3000:17000);
    ws.addEventListener('error',()=>finish('offline'));
    ws.addEventListener('close',()=>finish('closed'));
    ws.addEventListener('message',async ({data})=>{
      if(done||busy)return;
      if(data==='offline')return finish('offline');
      if(!(data instanceof ArrayBuffer)||data.byteLength>1048576)return;
      if(mode==='connect')return finish('frame');
      busy=true;
      try{
        const stream=new Blob([data]).stream().pipeThrough(new DecompressionStream('gzip'));
        const frame=await new Response(stream).json();
        if(probe){
          if(probe(frame,Date.now())?.ok)finish('advanced');
          else await new Promise(r=>setTimeout(r,800));
          return;
        }
        const t=Math.floor(frame.asof/minute)*minute;
        const up=await env[symbol].prepare('SELECT symbol,minute,expiry,spot,atm,call_iv,put_iv,received_ms FROM iv WHERE minute=? ORDER BY expiry LIMIT 1').bind(t).first();
        const verdict=match(symbol,day,frame,up,Date.now());
        if(verdict==='matched'||verdict==='divergence')finish(verdict);
        else await new Promise(r=>setTimeout(r,2200));
      }catch{finish('invalid');}
      finally{busy=false;}
    });
    ws.accept();
  });
}
// Nubra is optional. Keep diagnostics in the existing status record.
// Only the known, bounded broker messages are advisory. Unknowns fail closed.
export function captureStatus(status) {
  const advisory=[],findings=[];
  for(const message of status.findings){
    const optional=typeof message==='string' && (message==='Nubra publisher absent' ||
      /^Nubra (?:startup |close )?(?:NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|SENSEX)(?:,(?:NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|SENSEX))*$/.test(message));
    (optional?advisory:findings).push(message);
  }
  return {...status,findings,...(advisory.length?{advisory}:{})};
}
export async function heartbeat(env,status,send=(url,init)=>fetch(url,init)){
  if(!env.HEARTBEAT)return;
  check(/^https:\/\/hc-ping\.com\/[0-9a-f-]{36}$/.test(env.HEARTBEAT),'Invalid monitor');
  const failed=status.findings.length>0;
  const resp=await send(env.HEARTBEAT+(failed?'/fail':''),{method:'POST',redirect:'manual',
    body:failed?status.findings.join(' | '):'OK',signal:AbortSignal.timeout(5000)});
  check(resp.ok,'Monitor offline');
  await resp.body?.cancel();
}

export function runtimeRisk(data){
  const limit=data.runtime_limit_minutes,used=data.runtime_used_ms;
  return !(Number.isFinite(limit)&&limit>5&&Number.isFinite(used)&&used>=0&&used<(limit-5)*minute);
}

export async function checkDesk(url,group,now,request=(url,init)=>fetch(url,init),detail=false){
  check(/^https:\/\/script\.google\.com\/macros\/s\/[\w-]+\/exec$/.test(url),'Unknown relay');
  const res=await request(url+'?action=status',{signal:AbortSignal.timeout(12000)});
  if(!res.ok)return false;
  const data=await res.json();
  if(detail&&group==='secondary'&&runtimeRisk(data))return 'runtime';
  const at=group==='primary'?Number(data.last_snapshot_at_ms):Date.parse(data.last_archived_at);
  if(!(at>=now-180000&&at<=now+30000))return false;
  return group==='primary'?data.mode==='intraday'&&Number(data.interval)===1&&
    ['scheduledCapture','scheduledWatchdog'].every(t=>data.triggers?.includes(t)):
    !runtimeRisk(data)&&data.minute_schedule==='enabled'&&data.watchdog_installed===true&&data.archive_folder_ready===true&&
    data.primary_archive_configured===true&&data.last_archive_writer?.writer==='primary'&&
    ['SENSEX','FINNIFTY','MIDCPNIFTY'].every(s=>data.last_archived_symbols?.includes(s));
}

export async function siteAvailable(host,request=(url,init)=>fetch(url,init)){
  const res=await request('https://'+host+'/',{redirect:'manual',signal:AbortSignal.timeout(8000)});
  await res.body?.cancel();
  return res.ok;
}

export async function sessionDue(day,request=(url,init)=>fetch(url,init)){
  const weekend=[0,6].includes(new Date(day+'T06:00:00Z').getUTCDay());
  const defaults=!weekend && !day.endsWith('-12-25');
  try {
    const calendar=await (await request('https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/exchange-calendar.json',
      {signal:AbortSignal.timeout(6000)})).json();
    const entry=calendar.years?.[day.slice(0,4)];
    if(calendar.schema!==1||!entry)return defaults;
    if(entry.special?.[day])return true;
    if(entry.closed?.includes(day))return false;
  }catch{}
  return defaults;
}
