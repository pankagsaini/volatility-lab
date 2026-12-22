// In-memory SQLite only, no remote bindings or broker requests.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {createHash} from 'node:crypto';
import {clock,minute} from '../../operations/d1-continuity/archive.mjs';

const day='2026-12-17',open=Date.parse(day+'T09:15:00+05:30'),night=Date.parse('2026-12-23T00:30:00+05:30');
const slots=Array.from({length:391},(_,i)=>open+i*minute);
const dates=[day,'2026-12-24','2026-12-31','2027-01-07','2027-01-14','2027-01-21','2027-01-28','2027-02-04','2027-02-25'];
const id='d1-export/v1/'+day;
const sha=b=>createHash('sha256').update(b).digest('hex');
const hours={BFO:[[open,slots.at(-1)]],NFO:[[open,slots.at(-1)]]};
const schema=readFileSync(new URL('../../operations/iv-backup/buffer.sql',import.meta.url),'utf8');
const event=i=>({scheduledTime:night+i*minute,cron});
const run=(env,i=0)=>maintain(env,event(i),event(i).scheduledTime+20);

function archive(symbol,change=()=>{}){
  const files=[];
  for(let i=0;i<slots.length;i+=2){
    const count=Math.min(2,slots.length-i),hash=sha(String(i));
    files.push({name:day+'-'+symbol+'-'+clock(slots[i])+'-'+hash+'.vl1',hash,size:123,
      stats:{expected:count,chains:count,books:count,front:count,full:count,missing:[]}});
  }
  change(files);
  const raw=JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots,files}),hash=sha(raw);
  const receipt={name:day+'-'+symbol+'-manifest-'+hash+'.json',hash,size:Buffer.byteLength(raw)};
  const records={[id]:{expected:391,next:391,done:true,receipt},['hours/'+day]:hours,['listed/'+day]:dates};
  return {records,files};
}

const D=await import('../../operations/eod-retention/worker.mjs');
const {target,maintain,cron}=D;
const script=readFileSync(new URL('../../operations/iv-backup/capture.mjs',import.meta.url),'utf8');
assert.doesNotMatch(script,/\bDELETE\s+FROM\b/i);
assert.equal(await maintain({},event(0),night),'disabled');
for(const i of [-1,240,600,1020])assert.equal(target(event(i),event(i).scheduledTime),null);
assert.equal(target(event(0),night+minute),null);
assert.equal(target(event(0),night-1),null);
assert.equal(target({...event(0),cron:'* * * * *'},night),null);
assert.equal(target(event(-1440),night-86400000),null);
assert.equal(target(event(0),night).day,day);
assert.equal(target(event(1),night+minute).symbol,'SENSEX');
assert.equal(target(event(239),night+239*minute).start,476);
assert.equal(target(event(239),night+239*minute,1).start,474);

function database(kind) {
  const sql=new DatabaseSync(':memory:');
  sql.exec(kind==='cache'?schema:'CREATE TABLE daily(id TEXT PRIMARY KEY,data TEXT NOT NULL) WITHOUT ROWID');
  const result=(n=0,rows=[],read=0)=>({success:true,meta:{changes:n,rows_read:read,rows_written:n},results:rows});
  const env={sql,peak:0,reads:0,writes:0,prepare(q){
    if(kind==='cache'){
      assert.match(q,/^DELETE FROM (?:chains|books) WHERE minute=\? AND (?:expiry|label)=\? AND symbol=\? AND minute<\?$/);
      const plan=sql.prepare('EXPLAIN QUERY PLAN '+q).all(0,'','',0);
      assert(plan.some(p=>/USING PRIMARY KEY \(minute=\? AND (label|expiry)=\?\)/.test(p.detail)));
    }else assert.match(q,/^(?:SELECT data FROM daily|INSERT OR IGNORE INTO daily|UPDATE daily SET data=)/);
    const stmt=sql.prepare(q);
    return {bind:(...args)=>({
      async all(){
        const rows=stmt.all(...args);
        env.reads+=rows.length;
        return result(0,rows,rows.length);
      },
      async run(){
        const n=stmt.run(...args).changes;
        env.writes+=n;
        env.reads++;
        return result(n,[],env.cost??1);
      }
    })};
  },async batch(items){
    assert(items.length>0 && items.length<=19);
    env.peak=Math.max(env.peak,items.length);
    sql.exec('BEGIN');
    try{
      const out=[];
      for(const item of items)out.push(await item.run());
      sql.exec('COMMIT');
      return out;
    }catch(e){sql.exec('ROLLBACK');throw e;}
  }};
  return env;
}
const names=['NIFTY','SENSEX','BANKNIFTY','FINNIFTY','MIDCPNIFTY'];
const env={MODE:'cleanup'};
const labels=s=>dates.slice(0,names.indexOf(s)<2?9:3);
function setup(s,change=()=>{},tamper=()=>{}){
  env[s]?.sql.close();
  const data=archive(s,change);
  data.records['listed/'+day]=labels(s);
  tamper(data);
  const db=(env[s]=database('control')).sql;
  const add=db.prepare('INSERT INTO daily VALUES(?,?)');
  for(const [k,v] of Object.entries(data.records))add.run(k,JSON.stringify(v));
  data.files.forEach((f,i)=>add.run(id+'/'+clock(slots[i*2]),JSON.stringify(f)));
}
function insert(s,t,d,owner=s){
  const db=env['EOD_'+s].sql,args=[t,d,owner,t,t+10];
  if(d!=='reference')db.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)').run(...args,Buffer.from('x'));
  db.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)').run(...args,2,2,2,2,Buffer.from('x'));
}
const count=(s='NIFTY')=>env['EOD_'+s].sql.prepare('SELECT (SELECT count(*) FROM chains)+(SELECT count(*) FROM books) AS n').get().n;
for(const s of names){
  setup(s);
  env['EOD_'+s]=database('cache');
  for(const t of slots)for(const d of [...labels(s),'reference'])insert(s,t,d);
  insert(s,open,'2028-01-01');insert(s,open,'2028-01-02','FOREIGN');insert(s,open+86400000,dates[1]);
}
for(let i=0;i<240;i++){
  const statuses=await Promise.all([0,1].map(lane=>maintain(env,event(i),event(i).scheduledTime+20,lane)));
  assert.deepEqual(statuses,[i<196?'checked':'finished',i<198?'checked':'finished']);
  if(!i)assert.equal(env.EOD_SENSEX.writes,0);
}
let reads=0,writes=0;
for(const s of names){
  const cache=env['EOD_'+s];
  assert.equal(cache.peak,labels(s).length*2+1);
  assert.equal(cache.writes,391*cache.peak-16*2);
  assert.equal(count(s),6+16*2);
  reads+=cache.reads+env[s].reads;writes+=cache.writes+env[s].writes;
}
assert(reads<=192000 && writes<=30000);
assert.equal(await run(env),'held');
// Omit 42 ticks, including the first, in both lanes. 198 completed
// visits still cover all 391 minutes for each symbol. No extra dispatch.
for(const s of names){
  setup(s);
  for(const n of [0,1,193,390])insert(s,slots[n],dates[1]);
}
for(let n=0;n<240;n++){
  if(n<210 && n%5===0)continue;
  for(const lane of [0,1]){
    const status=await maintain(env,event(n),event(n).scheduledTime+20,lane);
    assert(['finished','checked'].includes(status));
    assert.equal(await maintain(env,event(n),event(n).scheduledTime+30,lane),'held');
  }
}
for(const s of names)assert.equal(count(s),6+16*2);
const before=count();
for(const next of [undefined,-1,0,2.5,2,900]){
  setup('NIFTY');
  env.NIFTY.sql.prepare('INSERT INTO daily VALUES(?,?)').run('retention/v2/'+day+'/0',
    JSON.stringify({tick:night,locked:false,next}));
  await assert.rejects(run(env,1),/Invalid maintenance cursor/);
  assert.equal(count(),before);
}
setup('NIFTY',undefined,a=>{a.records[id].done=false});
assert.equal(await run(env),'no sealed export');
for(const change of [
  db=>db.files.pop(),db=>db.files[0].hash=sha('tamper'),
  db=>db.records[id].receipt.size++,db=>db.records[id].next--,
  db=>db.records[id].receipt.name='wrong',db=>db.records['listed/'+day]=[...dates,'2028-01-01'],
  db=>delete db.records['hours/'+day]
]){
  setup('NIFTY',undefined,change);
  await assert.rejects(run(env));
  assert.equal(await run(env,2),'held');
  assert.equal(count(),before);
}
setup('NIFTY',files=>{
  files[0].stats.chains=1;files[0].stats.missing=[['0915',false,true,false]];
  files[1].stats.books=1;files[1].stats.missing=[['0917',false,false,true]];
});
const cache=env.EOD_NIFTY;
for(const t of slots.slice(0,4))insert('NIFTY',t,dates[1]);
await run(env);
assert.equal(count(),before+4);
assert.equal(cache.sql.prepare('SELECT min(minute) m FROM chains WHERE expiry=?').get(dates[1]).m,open);
assert.equal(cache.sql.prepare('SELECT min(minute) m FROM books WHERE label=?').get(dates[1]).m,open+2*minute);
setup('NIFTY');
insert('NIFTY',open,dates[2]); // force interruption inside the first atomic minute
cache.sql.exec("CREATE TRIGGER interrupted BEFORE DELETE ON books BEGIN SELECT RAISE(ABORT,'busy'); END");
await assert.rejects(run(env),/busy/);
assert.equal(count(),before+6);
cache.sql.exec('DROP TRIGGER interrupted');
assert.equal(await run(env,2),'held');
for(const bad of [10000,null]){
  setup('NIFTY');
  cache.cost=bad===null?NaN:bad;
  await assert.rejects(run(env),/cost|budget/);
  assert.equal(await run(env,2),'held');
}
delete cache.cost;
setup('NIFTY');
await assert.rejects(maintain(env,event(0),night,0,()=>night+minute));
assert.equal(await run(env,2),'held');
setup('NIFTY');
assert.deepEqual((await Promise.all([run(env),run(env)])).sort(),['checked','held']);
assert.equal(count(),before);
for(const s of names){
  assert.equal(env['EOD_'+s].sql.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
  env['EOD_'+s].sql.close();env[s].sql.close();
}
console.log('Five indices, 240 ticks, exact deletes, guarded rollback, stale ticks and circuit checks passed.',{reads,writes});
