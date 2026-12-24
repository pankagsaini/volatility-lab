import {block,check,clock,get,minute,put,schedule,symbols} from './archive.mjs';
import {authorize,manifest,upload,DriveFailure,TemporaryDriveError,temporaryDriveStatus} from './drive.mjs';

export const prefix='d1-export/v1/';
const chunkSize=2;
const stages=new Set(['source','drive_unconfirmed','response','listing','receipt',
  'http_401','http_403','http_404','http_408','http_409','http_413','http_other']);

export function readyParts(slots,index,now,limit) {
  check(Number.isSafeInteger(index)&&index>=0&&index<=slots.length,'Invalid cursor');
  const out=[];
  for(let i=index;i<slots.length&&out.length<limit;i+=chunkSize){
    const times=slots.slice(i,i+chunkSize);
    if(now<times.at(-1)+2*minute)break;
    out.push(times);
  }
  return out;
}

export async function part(env,symbol,day,dates,times,cutoff,auth){
  const data=await block(env,symbol,day,dates,times,cutoff).catch(()=>null);
  if(!data)return {archiveFailure:'source'};
  const {bytes,hash,stats}=data;
  const name=day+'-'+symbol+'-'+clock(times[0])+'-'+hash+'.vl1';
  try{return {...await upload(auth,name,bytes,hash),stats};}
  catch(error){
    // Carry only a verified status across RPC. Never classify exception text.
    if(error instanceof TemporaryDriveError)return {driveRetry:error.code};
    return {archiveFailure:error instanceof DriveFailure?error.stage:'drive_unconfirmed'};
  }
}

export function orderedReceipts(slots,files,day,symbol) {
  let offset=0,front=0,full=0;
  for(const file of files){
    const n=file.stats.expected;
    check(Number.isSafeInteger(n)&&n>0&&offset+n<=slots.length&&
      file.name===day+'-'+symbol+'-'+clock(slots[offset])+'-'+file.hash+'.vl1','Incomplete archive');
    offset+=n;front+=file.stats.front;full+=file.stats.full;
  }
  check(offset===slots.length,'Incomplete archive');
  return {front,full};
}

export async function writeIndex(db,symbol,day,hours,auth,now,limit,writePart,seal=manifest) {
  const id=prefix+day;
  const {slots,cutoff}=schedule(hours,day,symbol);
  const state=await get(db,id) || {next:0};
  if(state.done)return 'verified';
  const dates=await get(db,'listed/'+day);
  check(dates?.length,'Missing catalogue');
  const chunks=readyParts(slots,state.next,now,limit);
  if(!chunks.length && state.next!==slots.length)return 'waiting';
  // Only one writer per index. Expire abandoned claims on a subsequent tick.
  const lease=await db.prepare("INSERT INTO daily(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data WHERE json_extract(daily.data,'$.at')<?")
    .bind('lease/'+id,JSON.stringify({at:now}),now).run();
  if(!lease.meta.changes)return 'busy';

  // A request delayed past the next lease must never replace a newer receipt
  // or mutate a manifest once sealed. Check the saved cursor after acquiring
  // the lease, and fence every write in the same atomic D1 batch.
  const current=await get(db,id);
  if(current?.done || (current?.next??0)!==state.next)return 'busy';
  const sql='INSERT INTO daily(id,data) SELECT ?,? WHERE EXISTS (SELECT 1 FROM daily WHERE id=? AND data=?) '+
    'ON CONFLICT(id) DO UPDATE SET data=excluded.data';
  const guarded=(key,value)=>db.prepare(sql).bind(key,JSON.stringify(value),'lease/'+id,JSON.stringify({at:now}));
  if(state.next===slots.length) {
    const entries=await db.prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id')
      .bind(id+'/',id+'0').all();
    check(entries.success!==false,'D1 unavailable');
    const files=entries.results.map(r=>JSON.parse(r.data));
    const totals=orderedReceipts(slots,files,day,symbol);
    check(totals.front===state.front&&totals.full===state.full,'Incomplete archive');
    const receipt=await seal(auth,{day,symbol,source:'Upstox via Cloudflare',slots,files});
    if(!(await guarded(id,{...state,done:true,receipt}).run()).meta.changes)return 'busy';
    return 'sealed';
  }
  const files=await Promise.all(chunks.map(times=>writePart(symbol,day,dates,times,cutoff,auth)));
  if(files.some(file=>temporaryDriveStatus(file?.driveRetry))){
    check(limit===1 && files.length===1,'Drive archive failed');
    return {driveRetry:files[0].driveRetry};
  }
  // A partial Drive outage leaves the cursor unchanged. Already uploaded files
  // are checked by name and SHA-256 on retry, even after a process exit.
  const next={...state,expected:slots.length,at:now,front:state.front||0,full:state.full||0};
  const writes=files.map((file,i)=>{
    check(file.stats.expected===chunks[i].length);
    next.next+=file.stats.expected;
    next.front+=file.stats.front;next.full+=file.stats.full;
    return guarded(id+'/'+clock(chunks[i][0]),file);
  });
  writes.push(guarded(id,next));
  const persisted=await db.batch(writes);
  if(persisted?.some(r=>!r.meta.changes))return 'busy';
  return next.next;
}

export async function archive(env,runner,day,hours,now,catchUp=false,cursors) {
  const ready=[],failed=[],temporary=[];
  const causes={};
  const clocks={};
  for(const symbol of symbols) {
    try {
      // This hint only selects work. writeIndex independently reloads the
      // cursor and still checks the lease before committing each receipt.
      const state=cursors?.has(symbol)?cursors.get(symbol):await get(env[symbol],prefix+day);
      if(state?.done)continue;
      const segment=symbol==='SENSEX'?'BFO':'NFO';
      const {slots}=clocks[segment]??=schedule(hours,day,symbol);
      const index=state?.next??0;
      if(index===slots.length||readyParts(slots,index,now,1).length)ready.push(symbol);
    }catch{failed.push(symbol);causes[symbol]='selection';}
  }
  if(ready.length){
    check(env.DRIVE,'Drive absent');
    // If another index already failed, even a temporary folder error is urgent.
    let auth;
    try{auth=await authorize(env.DRIVE);}
    catch(error){
      if(failed.length)throw Error('Drive archive failed');
      throw error;
    }
    // During catch-up 5 index tasks + 5 x 4 parts. During market hours
    // reserve loopback calls for all five inspections and stream checks.
    const work=await Promise.allSettled(ready.map(s=>runner.archive(s,day,hours,auth,now,catchUp?4:1)));
    let contested=false;
    for(const [i,r] of work.entries()){
      if(r.status==='fulfilled' && temporaryDriveStatus(r.value?.driveRetry)){
        temporary.push(r.value.driveRetry);
        causes[ready[i]]='http_'+r.value.driveRetry;
      }else if(r.status==='fulfilled' && (Number.isSafeInteger(r.value) && r.value>0 ||
        r.value==='verified'||r.value==='sealed'))continue;
      else if(r.status==='fulfilled' && (r.value==='busy'||r.value==='waiting')){
        contested=true;
        continue;
      }
      // The private row accepts fixed categories only, even after an RPC error.
      const stage=r.value?.archiveFailure;
      failed.push(ready[i]);
      causes[ready[i]]??=stages.has(stage)?stage:'index_or_rpc';
    }
    // A competing writer is not evidence that a pending retry succeeded.
    if(contested && (temporary.length || (await get(env.NIFTY,'continuity/status'))?.retryAt))
      throw Error('Drive archive failed');
  }
  if(failed.length){
    await put(env.NIFTY,'continuity/latest-error',{day,now,failed,causes,...(temporary.length?{temporary}:{})});
    if(!catchUp && failed.length===temporary.length)throw new TemporaryDriveError(temporary[0]);
    throw Error('Drive archive failed');
  }
  return ready.length?'exported':'current';
}
