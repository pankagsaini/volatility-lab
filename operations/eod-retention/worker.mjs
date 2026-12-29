// Private overnight maintenance only. No HTTP, broker or Drive credentials.
import {check,clock,dateIST,digest,minute,schedule,symbols} from '../d1-continuity/archive.mjs';

import {gzipSync,gunzipSync} from 'node:zlib';
import {Buffer} from 'node:buffer';
import {sealedBatch} from './guarded.mjs';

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
    meter.writes<=79,'Maintenance budget exceeded '+m.rows_read+'/'+reads+' '+m.rows_written+'/'+writes);
  return result.results;
}

async function read(db,key,meter,raw=false) {
  const rows=charge(meter,await db.prepare('SELECT data FROM daily WHERE id=?').bind(key).all(),2);
  check(rows.length<=1);
  if(!rows.length)return null;
  return raw?rows[0].data:JSON.parse(rows[0].data);
}

// Only the first eligible visit of each symbol can request this read-only
// pass. The ordinary visit always verifies the bytes against the live seal.
export async function loadProof(env,symbol,day) {
  check(env.MODE==='cleanup' && symbols.includes(symbol) && /^\d{4}-\d\d-\d\d$/.test(day));
  const id='d1-export/v1/'+day;
  const result=await env[symbol].prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 241')
    .bind(id+'/',id+'0').all();
  const meter={reads:0,writes:0};
  const rows=charge(meter,result,245);
  check(rows.length>0 && rows.length<=240);
  const raw=JSON.stringify(rows.map(r=>JSON.parse(r.data)));
  check(raw.length<120000);
  // Compress once, in the read-only call. The lane's lock, pending and
  // confirmation writes otherwise carry up to three escaped manifests.
  const bytes=Buffer.from(raw);
  check(bytes.length<120000);
  const packed='gz1:'+gzipSync(bytes,{level:1}).toString('base64');
  return {raw:packed.length<raw.length?packed:raw,reads:meter.reads};
}

async function selected(state,raw,job,slots){
  const {symbol,day,start,span}=job;
  const {receipt}=state;
  check(state.done===true && state.next===slots.length && state.expected===slots.length &&
    sha.test(receipt?.hash) && receipt.name===day+'-'+symbol+'-manifest-'+receipt.hash+'.json');
  check(typeof raw==='string' && raw.length<120000);
  // Old v2 cursors carry plain JSON. Neither representation grants a
  // permit. Recheck the exact complete manifest on every visit.
  if(raw.startsWith('gz1:')){
    const packed=raw.slice(4),bytes=Buffer.from(packed,'base64');
    check(bytes.toString('base64')===packed);
    raw=gunzipSync(bytes,{maxOutputLength:119999}).toString('utf8');
    check(raw.length<120000);
  }
  const prefix=JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots});
  const body=new TextEncoder().encode(prefix.slice(0,-1)+',"files":'+raw+'}');
  check(body.length===receipt.size && await digest(body)===receipt.hash);
  const files=JSON.parse(raw);
  check(Array.isArray(files) && files.length===Math.ceil(slots.length/2) && files.length<=240);
  const parts=[];
  for(let i=start;i<Math.min(slots.length,start+span);i+=2){
    const file=files[i/2],times=slots.slice(i,i+2);
    check(file.stats.expected===times.length && sha.test(file.hash) &&
      file.name===day+'-'+symbol+'-'+clock(times[0])+'-'+file.hash+'.vl1' &&
      Number.isSafeInteger(file.size) && file.size>0 && file.size<4900000);
    parts.push({times,file});
  }
  return parts;
}

// Request only the current manifest plus this visit's sealed parts. Accept
// a proof for exactly this symbol, minute, file set and order. No durable
// token can authorize a later deletion. Never send payloads or credentials.
export async function confirmArchive(service,job,receipt,parts,now){
  const {symbol,t}=job;
  const files=[receipt,...parts.map(p=>p.file)].map(({name,hash,size})=>({name,hash,size}));
  const sent=now();
  const hold=reason=>{
    console.warn(JSON.stringify({event:'archive_hold',symbol,t,reason}));
    return null;
  };
  if(!Number.isSafeInteger(sent)||sent<t||sent>=t+45000)return hold('deadline');
  const nonce=crypto.randomUUID();
  try{
    const proof=await service.verify({symbol,t,files,nonce});
    if(!proof)return hold('null_proof');
    // A matching nonce cannot vouch for an impossible clock. Retain the part on clock skew.
    const received=now();
    if(proof.t!==t || proof.symbol!==symbol || proof.nonce!==nonce)return hold('identity');
    if(!Number.isSafeInteger(proof.at) || proof.at<sent || proof.at>=t+45000 ||
      !Number.isSafeInteger(received) || proof.at>received || received>=t+minute)return hold('clock_skew');
    if(!Array.isArray(proof.hashes) || files.length!==proof.hashes.length ||
      !files.every((file,i)=>file.hash===proof.hashes[i]))return hold('hash_mismatch');
    return proof;
  }catch{return hold('rpc_error');/* A lost or unavailable service response cannot permit a delete. */}
}

// Execute a single sealed part with its own CPU budget. The parent has
// checked the entire manifest, schedule and cursor. No HTTP entry point.
export async function comparePart(env,info,now=Date.now){
  const {symbol,day,times,file,t,cutoff,proof}=info;
  const started=now();
  check(proof?.t===t && proof.symbol===symbol && Number.isSafeInteger(proof.at) &&
    Number.isSafeInteger(started) && proof.at>=t && proof.at<=started &&
    proof.at<t+45000 && proof.hashes.slice(1).includes(file.hash),'Missing fresh archive proof');
  check(env.MODE==='cleanup' && symbols.includes(symbol) && started<t+minute &&
    cutoff===t-5*dayMs && day===dateIST(t-6*dayMs) && day>=firstExport);
  const db=env[symbol],cache=env['EOD_'+symbol],meter={reads:0,writes:0};
  check(cache && symbols.every(s=>cache!==env[s]));
  const n=times.length,wide=lanes[0].includes(symbol),width=wide?9:3;
  check(n===1 || n===2);
  // Use one contiguous primary-key range. Split sessions use two point
  // lookups. IN can build a temporary index and charge extra D1 reads.
  const query=(base,columns,table,key,limit)=>{
    const select='SELECT '+columns+' FROM '+table+' WHERE minute';
    const sql=n===1?select+'=?':times[1]===times[0]+minute?select+' BETWEEN ? AND ?':
      select+'=? UNION ALL '+select+'=?';
    return base.prepare(sql+' ORDER BY minute,'+key+' LIMIT '+(limit+1)).bind(...times);
  };
  const meta=await db.batch([
    db.prepare('SELECT data FROM daily WHERE id=?').bind('d1-export/v1/'+day+'/'+clock(times[0])),
    query(db,'*','iv','expiry',2*n)
  ]);
  const saved=charge(meter,meta[0],2);
  check(saved.length===1 && JSON.stringify(JSON.parse(saved[0].data))===JSON.stringify(file),'Part receipt changed');
  const iv=charge(meter,meta[1],2*n+2);
  check(iv.length<=2*n);
  const group=await cache.batch([
    query(cache,'minute,expiry,symbol,requested_ms,received_ms,hex(payload) AS body','chains','expiry',width*n),
    query(cache,'minute,label,symbol,requested_ms,received_ms,expected,received,fresh,usable,hex(payload) AS body',
      'books','label',(width+1)*n)
  ]);
  const chains=charge(meter,group[0],width*n+2),books=charge(meter,group[1],(width+1)*n+2);
  check(chains.length<=width*n && books.length<=(width+1)*n);
  const plan=await sealedBatch(cache,info,iv,chains,books);
  const count=plan.length/2;
  // Each guard and delete is a primary-key lookup. Reserve the entire
  // transaction before issuing it. Any changed or missing key aborts it.
  const committing=now();
  check(count<=(2*width+1)*n && Number.isSafeInteger(committing) && committing>=started && committing<t+minute);
  if(count){
    const result=await cache.batch(plan);
    check(result.length===plan.length);
    for(let i=0;i<count;i++){
      const guard=charge(meter,result[i],1);
      check(guard.length===1 && guard[0].verified===1);
      charge(meter,result[i+count],2,1);
      check(result[i+count].meta.changes===1 && result[i+count].meta.rows_written===1);
    }
  }
  check(meter.reads<=(wide?164:68) && meter.writes===count);
  return meter;
}

async function expire(env,job,meter,now,proofs,rpc,holds) {
  const {symbol,day,start,span}=job;
  const db=env[symbol],cache=env['EOD_'+symbol];
  check(db && cache && symbols.every(s=>cache!==env[s]));
  const state=await read(db,'d1-export/v1/'+day,meter);
  if(!state?.done){
    if(start===0)proofs[symbol]=null;
    return 'no sealed export';
  }
  // A seal that arrives after the first visit cannot retroactively clear
  // this symbol. Keep it protected without pausing the other lane members.
  if(start>0 && proofs[symbol]===null)return 'no sealed export';
  const hours=await read(env.NIFTY,'hours/'+day,meter);
  const {slots,cutoff:expiryCutoff}=schedule(hours,day,symbol);
  check(slots.length<=480);
  // Only reuse an otherwise idle visit of this same symbol. The queue contains
  // offsets, never permissions. Consume before checking, without re-enqueuing.
  const spare=start>=slots.length;
  const queue=holds[symbol]??[];
  if(spare){
    if(!queue.length)return 'finished';
    const offset=queue.shift();
    check(offset<slots.length && typeof proofs[symbol]==='string','Invalid deferred segment');
    job={...job,start:offset};
    if(!queue.length)delete holds[symbol];
  }
  const dates=await read(db,'listed/'+day,meter);
  check(Array.isArray(dates) && dates.length>0 && dates.length<=(span===4?9:3) &&
    dates.every((d,i)=>typeof d==='string' && /^\d{4}-\d\d-\d\d$/.test(d) && d>=day && (!i||dates[i-1]<d)));
  if(start===0){
    check(!Object.hasOwn(proofs,symbol));
    const proof=await rpc.load(symbol,day);
    check(Number.isSafeInteger(proof.reads) && proof.reads>=0 && proof.reads<=245);
    meter.proof=proof.reads;
    proofs[symbol]=proof.raw;
  }
  const parts=await selected(state,proofs[symbol],job,slots);
  const proof=await confirmArchive(env.ARCHIVE_READBACK,job,state.receipt,parts,now);
  if(!proof){
    // No compare or delete has run. Never defer a missing seal, failed
    // comparison, unknown write outcome or a second failed readback.
    const idle=Math.floor(480/span)-Math.ceil(slots.length/span);
    if(!spare && queue.length<idle){
      queue.push(start);
      holds[symbol]=queue;
    }
    if(start+span>=slots.length && !queue.length)delete proofs[symbol];
    return 'archive hold';
  }
  let attempted=false;
  for(const part of parts){
    const max=span===4?164:68;
    check(now()<job.t+minute && meter.reads+max+4<=390 && meter.writes+(span===4?38:14)+2<=79);
    const cost=await rpc.compare({...job,...part,dates,expiryCutoff,proof});
    check(Number.isSafeInteger(cost.reads) && cost.reads>=0 && cost.reads<=max &&
      Number.isSafeInteger(cost.writes) && cost.writes>=0 && cost.writes<=(span===4?38:14));
    meter.reads+=cost.reads;
    meter.writes+=cost.writes;
    attempted ||= cost.writes>0;
  }
  if(start+span>=slots.length && !queue.length)delete proofs[symbol];
  return attempted?'checked':'unverified block';
}

// A durable, fail-closed latch. One control record per lane and UTC window.
// A crash or anomalous read leaves the latch closed for the rest of that window.
// Never mutate IV, receipts or broker records in this control path.
export async function maintain(env,event,now=Date.now(),lane=0,wall=()=>now,rpc={
  load:(symbol,day)=>loadProof(env,symbol,day),compare:info=>comparePart(env,info,wall)
}) {
  if(env.MODE!=='cleanup')return 'disabled';
  const job=target(event,now,lane);
  if(!job)return 'outside';
  const control=env.NIFTY,key='retention/v2/'+job.day+'/'+lane;
  const meter={reads:0,writes:0};
  const stored=await read(control,key,meter,true);
  const previous=stored===null?null:JSON.parse(stored);
  check(stored===null || (previous && typeof previous==='object' && !Array.isArray(previous)),'Invalid maintenance cursor');
  if(previous?.locked || previous?.locked===null || previous?.tick>=job.t)return 'held';
  // Advance once per *completed* visit, never once per elapsed minute.
  // Spare ticks can absorb missed starts. Never change the target date,
  // retry a locked, invalid or unsealed segment or reuse a prior permit.
  const offset=(job.t%dayMs)/minute-19*60;
  const cursor=previous===null?0:previous.next;
  if(previous!==null){
    // Do not guess progress for a pre-upgrade or malformed record.
    const elapsed=(previous.tick%dayMs)/minute-19*60;
    check(previous.locked===false && previous.confirmed===true &&
      Number.isSafeInteger(previous.reads) && previous.reads>=0 && previous.reads<=388 &&
      Number.isSafeInteger(previous.writes) && previous.writes>=2 && previous.writes<=78 &&
      Number.isSafeInteger(previous.tick) &&
      job.t-previous.tick===(offset-elapsed)*minute && Number.isInteger(elapsed) &&
      elapsed>=0 && elapsed<offset && Number.isSafeInteger(cursor) &&
      cursor>=1 && cursor<=elapsed+1,'Invalid maintenance cursor');
  }
  const visit=segment(job.day,job.t,lane,cursor);
  const holds=previous && Object.hasOwn(previous,'holds')?previous.holds:{};
  check(holds && typeof holds==='object' && !Array.isArray(holds),'Invalid hold state');
  for(const [symbol,queue] of Object.entries(holds)){
    const group=lanes[lane],index=group.indexOf(symbol),span=2*group.length;
    check(index>=0 && typeof previous?.proofs?.[symbol]==='string' &&
      Array.isArray(queue) && queue.length>0 && queue.length<=240/span &&
      queue.every((n,i)=>Number.isSafeInteger(n) && n>=0 && n%span===0 &&
        n/2+index<cursor && (!i || queue[i-1]<n)),'Invalid deferred segment');
  }
  const locked=JSON.stringify({tick:job.t,locked:true});
  const claim=previous===null?
    control.prepare('INSERT OR IGNORE INTO daily(id,data) VALUES(?,?)').bind(key,locked):
    control.prepare('UPDATE daily SET data=? WHERE id=? AND data=?').bind(locked,key,stored);
  const result=await claim.run();
  charge(meter,result,2,1);
  if(result.meta.changes!==1)return 'held';
  const proofs=previous===null?{}:previous.proofs;
  check(proofs && typeof proofs==='object' && !Array.isArray(proofs) &&
    Object.keys(proofs).every(s=>lanes[lane].includes(s)),'Invalid proof cache');
  const status=await expire(env,visit,meter,wall,proofs,rpc,holds);
  // A pending result is never a permit. An ambiguous response must require
  // no compensating write, even when the process dies or D1 goes offline.
  const record={tick:job.t,locked:null,next:cursor+1,status,proofs,proofReads:meter.proof??0,
    reads:meter.reads,writes:meter.writes};
  if(Object.keys(holds).length)record.holds=holds;
  const pending=JSON.stringify(record);
  const update='UPDATE daily SET data=? WHERE id=? AND data=?';
  const saved=await control.prepare(update).bind(pending,key,locked).run();
  charge(meter,saved,2,1);
  check(saved.meta.changes===1 && saved.meta.rows_written===1 &&
    meter.reads+2<=390 && meter.writes+1<=79 && wall()<job.t+minute);
  // Only acknowledged work reaches this point. Reserve the fixed indexed
  // confirmation in advance. If its reply is lost, the next visit either
  // sees this exact confirmed result or stops on the pending record.
  const confirmed=JSON.stringify({...record,locked:false,confirmed:true,reads:meter.reads,writes:meter.writes});
  const permit=await control.prepare(update).bind(confirmed,key,pending).run();
  charge(meter,permit,2,1);
  check(permit.meta.changes===1 && permit.meta.rows_written===1 && meter.reads<=390);
  return status;
}
