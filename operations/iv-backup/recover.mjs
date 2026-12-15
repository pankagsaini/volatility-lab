// Read-only, independent recovery from the private Cloudflare stores.
// Requires Wrangler already signed into the correct account. Outputs private data.
import {spawnSync} from 'node:child_process';
import {openSync, closeSync, writeFileSync} from 'node:fs';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {indices, dayOf, minuteOf} from './capture.mjs';

const symbols=Object.keys(indices);
const validIV=v=>v===null || (Number.isFinite(v) && v>0);
function verify(condition, message) {
  if (!condition) throw new Error(message);
}
export function validate(row, symbol, day) {
  const {minute,expiry,requested_ms:start,received_ms:end,spot,atm,call_key:c,put_key:p,call_iv:ivc,put_iv:ivp}=row;
  const prefix=symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
  verify(Object.hasOwn(indices,symbol) && row.symbol===symbol && /^\d{4}-\d\d-\d\d$/.test(expiry) && expiry>=day &&
    Number.isSafeInteger(start) && Number.isSafeInteger(end) && start<=end &&
    dayOf(end)===day && minuteOf(start)===minute && minuteOf(end)===minute,'invalid date or identity');
  verify(Number.isFinite(spot) && spot>0 && Number.isFinite(atm) && atm>0 &&
    c?.startsWith(prefix) && p?.startsWith(prefix) && c!==p && validIV(ivc) && validIV(ivp),'invalid pair');
  const strikes=JSON.parse(row.strikes);
  verify(Array.isArray(strikes) && strikes.length>0 && strikes.length<=41 && strikes.every(([k,call,put],i)=>
    Number.isFinite(k) && k>0 && (!i || k>strikes[i-1][0]) && validIV(call) && validIV(put)),'invalid smile');
  const center=strikes.reduce((a,b)=>Math.abs(a[0]-spot)<=Math.abs(b[0]-spot)?a:b);
  verify(center[0]===atm && center[1]===ivc && center[2]===ivp,'ATM mismatch');
  return {...row,strikes,atm_iv:ivc===null || ivp===null?null:(ivc+ivp)/2};
}

function query(symbol,from,until) {
  const name='vl-iv-'+symbol.toLowerCase();
  const sql='SELECT * FROM iv WHERE minute >= '+from+' AND minute < '+until+' ORDER BY minute,expiry';
  const args=['d1','execute',name,'--remote','--json','--command',sql];
  const cli=process.env.WRANGLER_JS;
  const executable=cli?process.execPath:'wrangler';
  const result=spawnSync(executable,cli?[cli,...args]:args,{
    cwd:fileURLToPath(new URL('.',import.meta.url)),encoding:'utf8',maxBuffer:8388608,timeout:60000,
    env:{...process.env,WRANGLER_HIDE_BANNER:'true',WRANGLER_SEND_METRICS:'false'}
  });
  verify(result.status===0,'Wrangler read failed for '+symbol+' (check login and WRANGLER_JS)');
  const response=JSON.parse(result.stdout);
  verify(response.length===1 && response[0].success,'No D1 result for '+symbol);
  return response[0].results;
}

export function recover(day,from,until,read=query) {
  verify(/^\d{4}-\d\d-\d\d$/.test(day) && dayOf(Date.parse(day+'T00:00:00+05:30'))===day,'Expected ISO day');
  const parse=t=>{
    verify(/^([01]\d|2[0-3]):[0-5]\d$/.test(t),'Use HH:MM in IST');
    return Date.parse(day+'T'+t+':00+05:30');
  };
  const first=parse(from), end=parse(until)+60000;
  verify(end>first,'Invalid range');
  const report={source:'Upstox independent IV backup',day,from,through:until,timezone:'Asia/Kolkata',
    strikeFields:['strike','call_iv','put_iv'],indices:{}};
  for (const symbol of symbols) {
    const rows=read(symbol,first,end).map(r=>validate(r,symbol,day));
    const slots=new Map();
    for (const r of rows) {
      verify(r.minute>=first && r.minute<end,'Minute outside requested range');
      if (!slots.has(r.minute)) slots.set(r.minute,new Set());
      const set=slots.get(r.minute);
      verify(!set.has(r.expiry),'Duplicate expiry');
      if (r.atm_iv!==null) set.add(r.expiry);
    }
    const incomplete=[];
    for (let t=first;t<end;t+=60000) if (slots.get(t)?.size!==2)
      incomplete.push(new Date(t+19800000).toISOString().slice(11,16));
    report.indices[symbol]={rows,incomplete};
  }
  return report;
}

if (process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href) {
  const [day,from,through,output]=process.argv.slice(2);
  verify(output,'Usage: node recover.mjs YYYY-MM-DD HH:MM HH:MM private-output.json');
  const report=recover(day,from,through);
  const fd=openSync(output,'wx',0o600);
  try { writeFileSync(fd,JSON.stringify(report)+'\n'); } finally { closeSync(fd); }
  for(const [sym,{rows,incomplete}] of Object.entries(report.indices)) {
    console.log(sym,rows.length,'dated observations,',incomplete.length,'minutes without two valid IV pairs');
    if(incomplete.length) process.exitCode=2;
  }
}
