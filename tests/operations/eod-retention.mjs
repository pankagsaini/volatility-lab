// In-memory SQLite only, no remote bindings or broker requests.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {createHash} from 'node:crypto';
import worker,{cron,maintain,target} from '../../operations/eod-retention/worker.mjs';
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
  return {records,files,prepare(sql){
    assert.match(sql,/^SELECT data FROM daily/);
    return {bind:(k,end)=>({
      first:async()=>records[k]?{data:JSON.stringify(records[k])}:null,
      all:async()=>{
        assert.equal(k,id+'/');assert.equal(end,id+'0');
        return {success:true,results:files.map(f=>({data:JSON.stringify(f)}))};
      }
    })};
  }};
}

function staging(){
  const db=new DatabaseSync(':memory:');
  db.exec(schema);
  const chain=db.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)');
  const book=db.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)');
  function insert(sym,t,d){
    const args=[t,d,sym,t,t+10];
    if(d!=='reference')chain.run(...args,Buffer.from('x'));
    book.run(...args,2,2,2,2,Buffer.from('x'));
  }
  const cache={db,insert,peak:0,removed:0,
    count:()=>db.prepare('SELECT (SELECT count(*) FROM chains)+(SELECT count(*) FROM books) AS n').get().n,
    prepare(sql){
      assert.match(sql,/^DELETE FROM (chains|books) WHERE minute IN/);
      return {bind:(...args)=>()=>{
        const plan=db.prepare('EXPLAIN QUERY PLAN '+sql).all(...args);
        assert(plan.some(p=>p.detail.includes('USING PRIMARY KEY')));
        return db.prepare(sql).run(...args).changes;
      }};
    },
    async batch(statements){
      db.exec('BEGIN');
      try{
        const changes=statements.map(f=>f()).reduce((s,v)=>s+v,0);
        assert(changes<=76);
        cache.peak=Math.max(cache.peak,changes);cache.removed+=changes;
        db.exec('COMMIT');
        return statements.map(()=>({success:true}));
      }catch(err){db.exec('ROLLBACK');throw err;}
    }
  };
  return cache;
}

assert.equal((await worker.fetch()).status,404);
assert.equal(await maintain({},event(0),night),'disabled');
for(const offset of [-1,240,600,1020])assert.equal(target(event(offset),event(offset).scheduledTime),null);
assert.equal(target(event(0),night+minute),null);
assert.equal(target(event(0),night-1),null);
assert.equal(target({...event(0),cron:'* * * * *'},night),null);
assert.equal(target(event(-1440),night-86400000),null); // Before the first verified archive day.
assert.equal(target(event(0),night).day,day);
assert.equal(target(event(1),night+minute).symbol,'SENSEX');
assert.equal(target(event(239),night+239*minute).start,476);

const env={MODE:'cleanup'};
for(const s of ['NIFTY','SENSEX']){
  const store=env['EOD_'+s]=staging();
  env[s]=archive(s);
  for(const t of slots)for(const d of [...dates,'reference'])store.insert(s,t,d);
  // An unknown contract, a foreign symbol and a newer session must survive.
  store.insert(s,open,'2028-01-01');
  store.insert('FINNIFTY',open,'2028-01-02');
  store.insert(s,open+86400000,dates[1]);
}
for(let i=0;i<240;i++){
  const status=await run(env,i);
  assert.equal(status,i<196?'checked':'finished');
  if(!i)assert.equal(env.EOD_SENSEX.removed,0);
}
for(const s of ['NIFTY','SENSEX']){
  const store=env['EOD_'+s];
  assert.equal(store.peak,76);
  assert.equal(store.removed,391*19-16*2);
  assert.equal(store.count(),6+16*2); // Exclude the expired series at and after 15:30.
}
await run(env);
assert.equal(env.EOD_NIFTY.count(),38);
const before=env.EOD_NIFTY.count();
env.NIFTY=archive('NIFTY');
env.NIFTY.records[id].done=false;
assert.equal(await run(env),'no sealed export');
for(const change of [
  db=>db.files.pop(), db=>db.files[0].hash=sha('tamper'),
  db=>db.records[id].receipt.size++,db=>db.records[id].next--,
  db=>db.records[id].receipt.name='wrong',
  db=>db.records['listed/'+day]=[...dates,'2028-01-01'],
  db=>delete db.records['hours/'+day]
]){
  env.NIFTY=archive('NIFTY');change(env.NIFTY);
  await assert.rejects(run(env));
  assert.equal(env.EOD_NIFTY.count(),before);
}
env.NIFTY=archive('NIFTY',files=>{
  files[0].stats.chains=1;files[0].stats.missing=[['0915',false,true,false]];
  files[1].stats.books=1;files[1].stats.missing=[['0917',false,false,true]];
});
const cache=env.EOD_NIFTY;
for(const t of slots.slice(0,4))cache.insert('NIFTY',t,dates[1]);
await run(env);
assert.equal(cache.count(),before+4);
assert.equal(cache.db.prepare('SELECT min(minute) m FROM chains WHERE expiry=?').get(dates[1]).m,open);
assert.equal(cache.db.prepare('SELECT min(minute) m FROM books WHERE label=?').get(dates[1]).m,open+2*minute);
env.NIFTY=archive('NIFTY');
cache.db.exec("CREATE TRIGGER interrupted BEFORE DELETE ON books BEGIN SELECT RAISE(ABORT,'busy'); END");
await assert.rejects(run(env),/busy/);
assert.equal(cache.count(),before+4);
cache.db.exec('DROP TRIGGER interrupted');
await run(env);
assert.equal(cache.count(),before);
assert.equal(cache.db.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
for(const s of ['NIFTY','SENSEX'])env['EOD_'+s].db.close();
console.log('Passed all 240 cron slots, 76-row bound, expiry and symbol isolation, manifest tampering, rollback and retry.');
