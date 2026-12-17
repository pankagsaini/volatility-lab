import {block,check,clock,get,minute,put,schedule,symbols} from './archive.mjs';
import {authorize,manifest,upload} from './drive.mjs';

const prefix='d1-export/v1/';
const chunkSize=2;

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
  const {bytes,hash,stats}=await block(env,symbol,day,dates,times,cutoff);
  const name=day+'-'+symbol+'-'+clock(times[0])+'-'+hash+'.vl1';
  return {...await upload(auth,name,bytes,hash),stats};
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
  if(state.next===slots.length) {
    const entries=await db.prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id')
      .bind(id+'/',id+'0').all();
    const files=entries.results.map(r=>JSON.parse(r.data));
    const totals=orderedReceipts(slots,files,day,symbol);
    check(totals.front===state.front&&totals.full===state.full,'Incomplete archive');
    const receipt=await seal(auth,{day,symbol,source:'Upstox via Cloudflare',slots,files});
    await put(db,id,{...state,done:true,receipt});
    return 'sealed';
  }
  const chunks=readyParts(slots,state.next,now,limit);
  if(!chunks.length)return 'waiting';
  // Only one writer per index. Expire abandoned claims on a subsequent tick.
  const lease=await db.prepare("INSERT INTO daily(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data WHERE json_extract(daily.data,'$.at')<?")
    .bind('lease/'+id,JSON.stringify({at:now}),now).run();
  if(!lease.meta.changes)return 'busy';
  const files=await Promise.all(chunks.map(times=>writePart(symbol,day,dates,times,cutoff,auth)));
  // A partial Drive outage leaves the cursor unchanged. Already uploaded files
  // are checked by name and SHA-256 on retry, even after a process exit.
  const next={...state,expected:slots.length,at:now,front:state.front||0,full:state.full||0};
  const sql='INSERT INTO daily(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data';
  const writes=files.map((file,i)=>{
    check(file.stats.expected===chunks[i].length);
    next.next+=file.stats.expected;
    next.front+=file.stats.front;next.full+=file.stats.full;
    return db.prepare(sql).bind(id+'/'+clock(chunks[i][0]),JSON.stringify(file));
  });
  writes.push(db.prepare(sql+" WHERE json_extract(daily.data,'$.next') < ?").bind(id,JSON.stringify(next),next.next));
  await db.batch(writes);
  return next.next;
}

export async function archive(env,runner,day,hours,now,catchUp=false) {
  const ready=[],failed=[];
  for(const symbol of symbols) {
    try {
      const state=await get(env[symbol],prefix+day);
      if(state?.done)continue;
      const {slots}=schedule(hours,day,symbol);
      const index=state?.next??0;
      if(index===slots.length||readyParts(slots,index,now,1).length)ready.push(symbol);
    }catch{failed.push(symbol);}
  }
  if(ready.length){
    check(env.DRIVE,'Drive absent');
    const auth=await authorize(env.DRIVE);
    // During catch-up 5 index tasks + 5 x 5 parts. During market hours
    // reserve loopback calls for all five inspections and stream checks.
    const work=await Promise.allSettled(ready.map(s=>runner.archive(s,day,hours,auth,now,catchUp?5:1)));
    failed.push(...ready.filter((_,i)=>work[i].status==='rejected'));
  }
  if(failed.length){
    await put(env.NIFTY,'continuity/latest-error',{day,now,failed});
    throw Error('Drive archive failed');
  }
  return ready.length?'exported':'current';
}
