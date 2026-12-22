// Private overnight maintenance only. No HTTP, broker or Drive credentials.
import {check,clock,dateIST,digest,minute,schedule,symbols} from '../d1-continuity/archive.mjs';

const dayMs=86400000;
const firstExport='2026-12-17';
export const cron='* 19-22 * * *';
const sha=/^[0-9a-f]{64}$/;
const lanes=[['NIFTY','SENSEX'],['BANKNIFTY','FINNIFTY','MIDCPNIFTY']];

export function target(event,now,lane=0) {
  const t=Math.floor(event.scheduledTime/minute)*minute;
  if(event.cron!==cron || !Number.isSafeInteger(event.scheduledTime) || !Number.isSafeInteger(now) ||
     now<event.scheduledTime || now>=t+minute || ![0,1].includes(lane))return null;
  const offset=(t%dayMs)/minute-19*60;
  if(offset<0||offset>=240)return null;
  const day=dateIST(t-6*dayMs);
  if(day<firstExport)return null;
  return segment(day,t,lane,offset);
}

function segment(day,t,lane,offset) {
  const group=lanes[lane],span=2*group.length;
  return {symbol:group[offset%group.length],day,start:Math.floor(offset/group.length)*span,
    span,cutoff:t-5*dayMs,t};
}

function charge(meter,result,reads,writes=0) {
  const m=result?.meta;
  check(result?.success && Number.isSafeInteger(m?.rows_read) && m.rows_read>=0 &&
    Number.isSafeInteger(m.rows_written) && m.rows_written>=0,'Unknown maintenance cost');
  meter.reads+=m.rows_read;
  meter.writes+=m.rows_written;
  check(m.rows_read<=reads && m.rows_written<=writes && meter.reads<=400 &&
    meter.writes<=78,'Maintenance budget exceeded');
  return result.results;
}

async function read(db,key,meter) {
  const rows=charge(meter,await db.prepare('SELECT data FROM daily WHERE id=?').bind(key).all(),2);
  check(rows.length<=1);
  return rows.length?JSON.parse(rows[0].data):null;
}

async function verifiedFiles(db,state,symbol,day,slots,meter) {
  const id='d1-export/v1/'+day;
  const {receipt}=state;
  check(state.done===true && state.next===slots.length && state.expected===slots.length &&
    sha.test(receipt?.hash) && receipt.name===day+'-'+symbol+'-manifest-'+receipt.hash+'.json');
  const result=await db.prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 241')
    .bind(id+'/',id+'0').all();
  const rows=charge(meter,result,245);
  check(rows.length>0 && rows.length<=240);
  const files=rows.map(r=>JSON.parse(r.data));
  const body=new TextEncoder().encode(JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots,files}));
  check(body.length===receipt.size && await digest(body)===receipt.hash);
  return files;
}

function provenMinutes(files,symbol,day,slots,start,span,cutoff) {
  const allow=new Map();
  let pos=0;
  for(const f of files){
    const stats=f.stats,n=stats?.expected;
    check(Number.isInteger(n) && n>=1 && n<=4 && pos+n<=slots.length &&
      sha.test(f.hash) && Number.isSafeInteger(f.size) && f.size>0 &&
      f.name===day+'-'+symbol+'-'+clock(slots[pos])+'-'+f.hash+'.vl1');
    if(pos<start+span && pos+n>start) {
      const missing=stats.missing;
      check(Array.isArray(missing) && missing.length<=n &&
        missing.every(m=>Array.isArray(m)&&m.length===4&&m.slice(1).every(x=>typeof x==='boolean')&&
          m.slice(1).some(Boolean)&&slots.slice(pos,pos+n).some(t=>clock(t)===m[0]))&&
        new Set(missing.map(m=>m[0])).size===missing.length);
      for(const [key,k] of [['chains',2],['books',3]])check(stats[key]===n-missing.filter(m=>m[k]).length);
      for(let j=Math.max(pos,start);j<Math.min(pos+n,start+span);j++){
        const at=slots[j];
        check(at<cutoff && dateIST(at)===day);
        // A partial block cannot authorize a later arrival for that group.
        allow.set(at,{chains:stats.chains===n,books:stats.books===n});
      }
    }
    pos+=n;
  }
  check(pos===slots.length);
  return allow;
}

async function expire(env,job,meter,now) {
  const {symbol,day,start,span,cutoff}=job;
  const db=env[symbol],cache=env['EOD_'+symbol];
  check(db && cache && symbols.every(s=>cache!==env[s]));
  const state=await read(db,'d1-export/v1/'+day,meter);
  if(!state?.done)return 'no sealed export';
  const hours=await read(env.NIFTY,'hours/'+day,meter);
  const {slots,cutoff:expiryCutoff}=schedule(hours,day,symbol);
  check(slots.length<=480);
  if(start>=slots.length)return 'finished';
  const dates=await read(db,'listed/'+day,meter);
  check(Array.isArray(dates) && dates.length>0 && dates.length<=(span===4?9:3) &&
    dates.every((d,i)=>typeof d==='string' && /^\d{4}-\d\d-\d\d$/.test(d) && d>=day && (!i||dates[i-1]<d)));
  const files=await verifiedFiles(db,state,symbol,day,slots,meter);
  const allowed=provenMinutes(files,symbol,day,slots,start,span,cutoff);
  let attempted=false;
  // The sealed inventory already identifies every eligible primary key.
  // One atomic minute at a time, at most nine chains and ten books.
  for(const [at,groups] of allowed){
    const active=dates.filter(d=>d>day||at<expiryCutoff);
    check(active.length>0);
    const batch=[];
    if(groups.chains)for(const expiry of active)batch.push(cache.prepare(
      'DELETE FROM chains WHERE minute=? AND expiry=? AND symbol=? AND minute<?').bind(at,expiry,symbol,cutoff));
    if(groups.books)for(const label of [...active,'reference'])batch.push(cache.prepare(
      'DELETE FROM books WHERE minute=? AND label=? AND symbol=? AND minute<?').bind(at,label,symbol,cutoff));
    if(!batch.length)continue;
    check(batch.length<=19 && now()<job.t+minute);
    const result=await cache.batch(batch);
    check(result.length===batch.length);
    for(const row of result)charge(meter,row,2,1);
    attempted=true;
  }
  return attempted?'checked':'unverified block';
}

// A durable, fail-closed latch. One control record per lane and UTC window.
// A crash or anomalous read leaves the latch closed for the rest of that window.
// Never mutate IV, receipts or broker records in this control path.
export async function maintain(env,event,now=Date.now(),lane=0,wall=()=>now) {
  if(env.MODE!=='cleanup')return 'disabled';
  const job=target(event,now,lane);
  if(!job)return 'outside';
  const control=env.NIFTY,key='retention/v2/'+job.day+'/'+lane;
  const meter={reads:0,writes:0};
  const previous=await read(control,key,meter);
  if(previous?.locked || previous?.tick>=job.t)return 'held';
  // Advance once per *completed* visit, never once per elapsed minute.
  // Spare ticks can absorb missed starts. Never change the target date,
  // issue a second visit or retry a locked, invalid or unsealed segment.
  const offset=(job.t%dayMs)/minute-19*60;
  const cursor=previous===null?0:previous.next;
  if(previous!==null){
    // Do not guess progress for a pre-upgrade or malformed record.
    const elapsed=(previous.tick%dayMs)/minute-19*60;
    check(previous.locked===false && Number.isSafeInteger(previous.tick) &&
      job.t-previous.tick===(offset-elapsed)*minute && Number.isInteger(elapsed) &&
      elapsed>=0 && elapsed<offset && Number.isSafeInteger(cursor) &&
      cursor>=1 && cursor<=elapsed+1,'Invalid maintenance cursor');
  }
  const visit=segment(job.day,job.t,lane,cursor);
  const locked=JSON.stringify({tick:job.t,locked:true});
  const claim=previous===null?
    control.prepare('INSERT OR IGNORE INTO daily(id,data) VALUES(?,?)').bind(key,locked):
    control.prepare('UPDATE daily SET data=? WHERE id=? AND data=?').bind(locked,key,JSON.stringify(previous));
  const result=await claim.run();
  charge(meter,result,2,1);
  if(result.meta.changes!==1)return 'held';
  const status=await expire(env,visit,meter,wall);
  const record=JSON.stringify({tick:job.t,locked:false,next:cursor+1,status,
    reads:meter.reads,writes:meter.writes});
  const released=await control.prepare('UPDATE daily SET data=? WHERE id=? AND data=?').bind(record,key,locked).run();
  charge(meter,released,2,1);
  check(released.meta.changes===1);
  return status;
}
