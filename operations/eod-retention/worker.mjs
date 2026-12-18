// Separate from capture and export. No HTTP or broker access.
import {check,clock,dateIST,digest,get,minute,schedule} from '../d1-continuity/archive.mjs';

const dayMs=86400000;
const firstExport='2026-12-17';
export const cron='* 19-22 * * *';
const sha=/^[0-9a-f]{64}$/;

export function target(event,now) {
  const t=Math.floor(event.scheduledTime/minute)*minute;
  if(event.cron!==cron || !Number.isSafeInteger(event.scheduledTime) || !Number.isSafeInteger(now) ||
     now<event.scheduledTime || now>=t+minute)return null;
  const offset=(t%dayMs)/minute-19*60;
  if(offset<0||offset>=240)return null;
  // Strictly older than five days even for the last minute of the target day.
  const day=dateIST(t-6*dayMs);
  if(day<firstExport)return null;
  return {symbol:offset%2?'SENSEX':'NIFTY',day,start:Math.floor(offset/2)*4,cutoff:t-5*dayMs};
}

async function verifiedFiles(db,state,symbol,day,slots) {
  const id='d1-export/v1/'+day;
  const {receipt}=state;
  check(state.done===true && state.next===slots.length && state.expected===slots.length &&
    sha.test(receipt?.hash) && receipt.name===day+'-'+symbol+'-manifest-'+receipt.hash+'.json');
  // Reproduce the exact bytes sealed by transfer.mjs, including per-block
  // gaps. Never trust just a done flag or counts copied from another day.
  const result=await db.prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 241')
    .bind(id+'/',id+'0').all();
  check(result.success && result.results.length>0 && result.results.length<=240);
  const files=result.results.map(r=>JSON.parse(r.data));
  const body=new TextEncoder().encode(JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots,files}));
  check(body.length===receipt.size && await digest(body)===receipt.hash);
  return files;
}

function provenMinutes(files,symbol,day,slots,start,cutoff) {
  const allow={chains:[],books:[]};
  let pos=0;
  for(const f of files){
    const stats=f.stats,n=stats?.expected;
    check(Number.isInteger(n) && n>=1 && n<=4 && pos+n<=slots.length &&
      sha.test(f.hash) && f.size>0 && f.name===day+'-'+symbol+'-'+clock(slots[pos])+'-'+f.hash+'.vl1');
    if(pos<start+4 && pos+n>start) {
      for(let j=Math.max(pos,start);j<Math.min(pos+n,start+4);j++){
        const at=slots[j];
        check(at<cutoff && dateIST(at)===day);
        // An absent IV leg alone is not a missing chain or order book.
        // Skip the entire affected group of a partial block, including late inserts.
        if(stats.chains===n && stats.missing.every(m=>m[2]===false))allow.chains.push(at);
        if(stats.books===n && stats.missing.every(m=>m[3]===false))allow.books.push(at);
      }
    }
    pos+=n;
  }
  check(pos===slots.length);
  return allow;
}

function removal(db,job,table,column,times,labels,expiryCutoff){
  const marks=a=>a.map(()=>'?').join(',');
  // Both tables use a composite primary key. At most 4 x (9 + 10)
  // rows can match, independent of retries, payload size or an old backlog.
  return db.prepare('DELETE FROM '+table+' WHERE minute IN ('+marks(times)+') AND '+column+
    ' IN ('+marks(labels)+') AND symbol=? AND minute<? AND ('+column+'<>? OR minute<?)')
    .bind(...times,...labels,job.symbol,job.cutoff,job.day,expiryCutoff);
}

export async function maintain(env,event,now=Date.now()) {
  if(env.MODE!=='cleanup')return 'disabled';
  const job=target(event,now);
  if(!job)return 'outside';
  const {symbol,day,start,cutoff}=job;
  const db=env[symbol],cache=env['EOD_'+symbol];
  check(db && cache && cache!==db && cache!==env.NIFTY && cache!==env.SENSEX);
  const state=await get(db,'d1-export/v1/'+day);
  if(!state?.done)return 'no sealed export';
  const hours=await get(env.NIFTY,'hours/'+day);
  const {slots,cutoff:expiryCutoff}=schedule(hours,day,symbol);
  check(slots.length<=480);
  if(start>=slots.length)return 'finished';
  const dates=await get(db,'listed/'+day);
  check(Array.isArray(dates) && dates.length>0 && dates.length<=9 &&
    dates.every((d,i)=>typeof d==='string' && /^\d{4}-\d\d-\d\d$/.test(d) && d>=day && (!i||dates[i-1]<d)));
  const files=await verifiedFiles(db,state,symbol,day,slots);
  const {chains,books}=provenMinutes(files,symbol,day,slots,start,cutoff);
  const batch=[];
  if(chains.length)batch.push(removal(cache,job,'chains','expiry',chains,dates,expiryCutoff));
  if(books.length)batch.push(removal(cache,job,'books','label',books,[...dates,'reference'],expiryCutoff));
  if(!batch.length)return 'unverified block';
  const result=await cache.batch(batch);
  check(result.length===batch.length && result.every(r=>r.success));
  return 'checked';
}

export default {
  async scheduled(event,env) {
    event.noRetry();
    return void await maintain(env,event);
  },
  fetch(){return new Response(null,{status:404});}
};
