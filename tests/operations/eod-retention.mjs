// In-memory SQLite only, no remote bindings or broker requests.
import assert from 'node:assert/strict';
import {gzipSync,gunzipSync} from 'node:zlib';
import {readFileSync} from 'node:fs';
import {fixture} from './retention-fixture.mjs';
import {database} from './retention-db.mjs';
import {clock,minute,symbols} from '../../operations/d1-continuity/archive.mjs';
import {cron,maintain,target} from '../../operations/eod-retention/worker.mjs';
const day='2026-12-17',night=Date.parse('2026-12-23T00:30:00+05:30');
const dates=[day,'2026-12-24','2026-12-31','2027-01-07','2027-01-14','2027-01-21','2027-01-28','2027-02-04','2027-02-25'];
const id='d1-export/v1/'+day,control='retention/v2/'+day+'/0';
const event=i=>({scheduledTime:night+i*minute,cron});
import {testReadback} from './drive-readback.mjs';
await testReadback();
// These full-session tests isolate D1 and metering after a verified readback.
// Actual bytes, missing files and proof binding are exercised above.
const run=(env,i=0,lane=0)=>maintain({...env,ARCHIVE_READBACK:{
  verify:({t,nonce,symbol,files})=>({t,at:t+20,nonce,symbol,hashes:files.map(f=>f.hash)})
}},event(i),event(i).scheduledTime+20,lane);
// An ambiguous final response must not advance the next scheduled visit.
for (const fault of ['before','lost','missing-cost','excess-cost','lost-and-offline','interrupted-confirm']) {
  const env={MODE:'cleanup'}, files=[];
  for (const name of ['NIFTY','BANKNIFTY','FINNIFTY']) {
    const f=await fixture(name,14,name==='NIFTY'?9:3,64);
    files.push(f);
    env[name]=database(f.meta);
    env['EOD_'+name]=database(f.stage,true);
  }
  const prepare=env.NIFTY.prepare.bind(env.NIFTY);
  let offline=false;
  env.NIFTY.prepare=sql=>{
    if(offline)throw Error('offline after commit');
    const stmt=prepare(sql);
    if (!sql.startsWith('UPDATE')) return stmt;
    return {bind(...args) {
      const bound=stmt.bind(...args);
      const state=JSON.parse(args[0]);
      if (state.locked===true) return bound;
      if (fault==='interrupted-confirm' && state.confirmed) return {run(){throw Error('interrupted')}};
      return {run() {
        if (fault==='before') throw Error('before commit');
        const result=bound.run();
        if(fault==='lost-and-offline'){offline=true;throw Error('lost and offline');}
        if(fault==='interrupted-confirm')return result;
        if (fault==='lost') throw Error('reply lost');
        if (fault==='missing-cost') delete result.meta;
        else result.meta.rows_read=999;
        return result;
      }};
    }};
  };
  await assert.rejects(run(env,0,1));
  // Restart using the same durable files, without the fault injector.
  env.NIFTY=database(files[0].meta);
  assert.equal(await run(env,1,1),'held');
  assert.equal(await run(env,2,1),'held');
  assert.equal(env.EOD_FINNIFTY.writes,0);
  files.forEach(f=>f.close());
}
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


const count=db=>db.prepare('SELECT (SELECT count(*) FROM chains)+(SELECT count(*) FROM books) AS n').get().n;
const group=(f,s)=>({[s]:database(f.meta),['EOD_'+s]:database(f.stage,true)});
for(const [n,skip] of [[391,0],[391,42],[480,0]]){
  const env={MODE:'cleanup'},fixtures=[];
  for(const s of symbols){
    const width=['NIFTY','SENSEX'].includes(s)?9:3;
    const f=await fixture(s,n,width,80,false,n===391?dates:undefined);
    fixtures.push(f);
    Object.assign(env,group(f,s));
    f.expected=count(f.stage);
    f.iv=f.meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all();
    const t=night+minute;
    f.stage.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)').run(t,dates[2],s,t,t+50,Buffer.from('late'));
  }
  let peak=0;
  for(let i=0;i<240;i++){
    if(i<skip*5 && i%5===0)continue;
    for(const lane of [0,1]){
      const status=await run(env,i,lane);
      assert(['checked','finished'].includes(status));
      const last=JSON.parse(env.NIFTY.sql.prepare('SELECT data FROM daily WHERE id=?').get(control.slice(0,-1)+lane).data);
      if(i===4 && lane===1 && !skip){
        assert.equal(Object.keys(last.proofs).length,3);
        for(const raw of Object.values(last.proofs)){
          assert(raw.startsWith('gz1:'));
          assert(raw.length*2<gunzipSync(Buffer.from(raw.slice(4),'base64')).length);
        }
      }
      peak=Math.max(peak,last.reads+2);
      assert(last.confirmed===true && last.reads+2<=390 && last.writes+1<=79 && last.proofReads<=245);
      if(i===0 && lane===0)assert.equal(env.EOD_SENSEX.writes,0);
      if(skip)assert.equal(await run(env,i,lane),'held');
    }
  }
  let reads=0,writes=0;
  for(const [i,s] of symbols.entries()){
    const f=fixtures[i];
    assert.equal(env[s].proofLoads,1);
    assert.equal(env['EOD_'+s].writes,f.expected);
    assert.equal(count(f.stage),1);
    assert.deepEqual(f.meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all(),f.iv);
    assert.equal(f.stage.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
    reads+=env[s].reads+env['EOD_'+s].reads;writes+=env[s].writes+env['EOD_'+s].writes;
    f.close();
  }
  assert(reads<=188425 && writes<=(n===391?24509:29760));
  console.log({n,skip,reads,writes,peak});
}
// Both lanes advanced past visit 33 on the 23 December archive. Reproduce
// both held segments with the original widths. No work may crowd out another
// symbol or reuse the proof from the original minute.
for(const mode of ['fresh','second-hold','payload-drift','stale-proof']){
  const env={MODE:'cleanup'},sources={},calls=[],first=new Map();
  for(const s of symbols){
    const f=await fixture(s,74,s==='SENSEX'?8:s==='NIFTY'?7:3,80);
    sources[s]=f;
    Object.assign(env,group(f,s));
  }
  const held={SENSEX:68,BANKNIFTY:42};
  env.ARCHIVE_READBACK={verify(request){
    const {symbol,t,files,nonce}=request;
    calls.push({symbol,t,nonce});
    if(t===night+33*minute){
      first.set(symbol,request);
      return null;
    }
    if(t>=night+39*minute){
      const prior=first.get(symbol);
      assert(prior);
      assert.deepEqual(files,prior.files);
      assert.notEqual(nonce,prior.nonce);
      if(mode==='second-hold')return null;
      if(mode==='stale-proof')return {...prior,at:prior.t+20,hashes:files.map(x=>x.hash)};
    }
    return {t,at:t+20,nonce,symbol,hashes:files.map(x=>x.hash)};
  }};
  try{
    for(let i=0;i<46;i++){
      if(i===38){
        for(const [s,n] of Object.entries(held)){
          assert.equal(count(sources[s].stage),n);
          if(mode==='payload-drift')sources[s].stage.exec('UPDATE chains SET payload=zeroblob(length(payload))');
        }
      }
      for(const lane of [0,1]){
        const action=()=>maintain(env,event(i),event(i).scheduledTime+20,lane);
        if(mode==='payload-drift' && i===39){
          await assert.rejects(action());
          assert.equal(await action(),'held');
          continue;
        }
        const result=await action();
        if(i===33)assert.equal(result,'archive hold');
        if(mode==='payload-drift' && i>39)assert.equal(result,'held');
        if(i===39 && mode!=='payload-drift')assert.equal(result,mode==='fresh'?'checked':'archive hold');
      }
    }
    for(const s of symbols){
      assert.equal(count(sources[s].stage),mode==='fresh'?0:held[s]??0);
      assert.equal(env[s].proofLoads,1);
      assert.equal(sources[s].meta.prepare('SELECT count(*) AS n FROM iv').get().n,148);
    }
    assert.equal(calls.filter(c=>c.t>=night+39*minute).length,2);
    assert.equal(new Set(calls.map(c=>c.symbol+':'+c.t)).size,calls.length);
  }finally{for(const f of Object.values(sources))f.close();}
}
// A full 480-slot session has no spare visits. A denied proof stays denied.
{
  const f=await fixture('NIFTY',480,9,64);
  const env={MODE:'cleanup',...group(f,'NIFTY'),ARCHIVE_READBACK:{verify:()=>null}};
  try{
    const initial=count(f.stage);
    assert.equal(await maintain(env,event(0),night+20),'archive hold');
    const row=JSON.parse(f.meta.prepare('SELECT data FROM daily WHERE id=?').get(control).data);
    assert.equal(row.holds,undefined);
    assert.equal(count(f.stage),initial);
  }finally{f.close();}
}
// First and last held groups retain the original manifest only. Consume them
// in order on that symbol's idle visits. A duplicate tick never runs twice.
{
  const n=await fixture('NIFTY',8,9,60),s=await fixture('SENSEX',8,9,60);
  const env={MODE:'cleanup',...group(n,'NIFTY'),...group(s,'SENSEX')};
  const get=()=>JSON.parse(n.meta.prepare('SELECT data FROM daily WHERE id=?').get(control).data);
  try{
    for(const i of [0,2]){
      assert.equal(await maintain({...env,ARCHIVE_READBACK:{verify:()=>null}},event(i),night+i*minute+20),'archive hold');
      assert.equal(await run(env,i+1),'checked');
    }
    assert.deepEqual(get().holds,{NIFTY:[0,4]});
    const good=get();
    for(const holds of [null,{NIFTY:[]},{BANKNIFTY:[0]},{NIFTY:[0,0]},{NIFTY:[4,0]},
                        {NIFTY:[-4]},{NIFTY:[2]},{NIFTY:[8]},{NIFTY:['0']}]){
      n.put(control,{...good,holds});
      await assert.rejects(run(env,4),/Invalid hold state|Invalid deferred segment/);
      assert.equal(env.EOD_NIFTY.writes,0);
    }
    n.put(control,good);
    assert.equal(await run(env,4),'checked');
    assert.equal(await run(env,4),'held');
    assert.deepEqual(get().holds,{NIFTY:[4]});
    assert.equal(count(n.stage),76);
    assert.equal(await run(env,5),'finished');
    assert.equal(await run(env,6),'checked');
    assert.equal(count(n.stage),0);
    assert.equal(get().holds,undefined);
    assert.equal(get().proofs.NIFTY,undefined);
    assert.equal(env.NIFTY.proofLoads,1);
  }finally{n.close();s.close();}
}
async function scenario(test,missing=false){
  const f=await fixture('NIFTY',10,9,40,missing),env={MODE:'cleanup',...group(f,'NIFTY')};
  const get=k=>JSON.parse(f.meta.prepare('SELECT data FROM daily WHERE id=?').get(k).data);
  try{await test(env,f,get);}finally{f.close();}
}
for(const next of [undefined,-1,0,2.5,2,900]){
  await scenario(async(env,f)=>{
    f.put(control,{tick:night,locked:false,next});
    await assert.rejects(run(env,1),/Invalid maintenance cursor/);
  });
}
await scenario(async(env,f,get)=>{
  f.put(id,{...get(id),done:false});
  assert.equal(await run(env),'no sealed export');
  f.put(id,{...get(id),done:true});
  f.put(control,{...get(control),tick:night+minute,next:2});
  assert.equal(await run(env,2),'no sealed export');
  assert.equal(env.NIFTY.proofLoads,0);
  assert.equal(env.EOD_NIFTY.writes,0);
});
const broken=[
  (f,get)=>f.put(id,{...get(id),next:8}),
  (f,get)=>f.put(id,{...get(id),receipt:{...get(id).receipt,size:1}}),
  (f,get)=>f.put(id,{...get(id),receipt:{...get(id).receipt,name:'wrong'}}),
  f=>f.meta.exec("DELETE FROM daily WHERE id LIKE 'hours/%'"),
  f=>f.meta.exec("DELETE FROM daily WHERE id LIKE '%/0915'"),
  f=>f.meta.exec("UPDATE iv SET call_iv=99"),
  f=>f.put('listed/'+day,dates),
  f=>f.stage.exec("UPDATE books SET usable=0"),
  f=>f.stage.exec("UPDATE chains SET payload=zeroblob(length(payload))"),
  f=>f.stage.exec("UPDATE chains SET symbol='FOREIGN'"),
  f=>f.stage.exec("DELETE FROM books WHERE label='reference'"),
  f=>f.stage.exec("INSERT INTO chains SELECT minute,'2028-01-01',symbol,requested_ms,received_ms,payload FROM chains LIMIT 1"),
  f=>f.stage.exec("CREATE TRIGGER interrupted BEFORE DELETE ON books BEGIN SELECT RAISE(ABORT,'busy'); END"),
  (f,get,env)=>env.EOD_NIFTY.cost=10000,
  (f,get,env)=>env.EOD_NIFTY.cost=NaN
];
for(const change of broken)await scenario(async(env,f,get)=>{
  change(f,get,env);
  const before=count(f.stage);
  await assert.rejects(run(env));
  assert.equal(await run(env,2),'held');
  assert.equal(count(f.stage),before);
});
for(const change of [
  (f,get)=>f.put(control,{...get(control),proofs:{NIFTY:'[]'}}),
  (f,get)=>f.put(control,{...get(control),proofs:{NIFTY:'gz1:corrupt'}}),
  (f,get)=>f.put(control,{...get(control),proofs:{NIFTY:'gz1:'+gzipSync(' '.repeat(120000)).toString('base64')}}),
  (f,get)=>f.put(control,{...get(control),proofs:{NIFTY:'gz1:'+gzipSync('[]').toString('base64')}}),
  (f,get)=>f.put(id,{...get(id),receipt:{...get(id).receipt,hash:'0'.repeat(64)}}),
  f=>f.put(id+'/0919',{})
])await scenario(async(env,f,get)=>{
  await run(env);
  const prev=get(control);
  f.put(control,{...prev,tick:night+minute,next:2});
  change(f,get);
  const before=count(f.stage);
  await assert.rejects(run(env,2));
  assert.equal(count(f.stage),before);
});
await scenario(async(env,f)=>{
  await run(env);
  const first=Date.parse(day+'T09:15:00+05:30');
  assert.equal(f.stage.prepare('SELECT count(*) n FROM books WHERE minute<?').get(first+4*minute).n,19);
  assert.equal(f.stage.prepare('SELECT count(*) n FROM chains WHERE minute<?').get(first+4*minute).n,0);
},true);
// A confirmed legacy cursor still requires the complete, unmodified seal.
await scenario(async(env,f,get)=>{
  await run(env);
  const prev=get(control),raw=prev.proofs.NIFTY;
  assert(raw.startsWith('gz1:'));
  const plain=gunzipSync(Buffer.from(raw.slice(4),'base64')).toString();
  f.put(control,{...prev,tick:night+minute,next:2,proofs:{NIFTY:plain}});
  assert.equal(await run(env,2),'checked');
});
await scenario(async(env,f)=>{
  const old=count(f.stage);
  env.EOD_NIFTY.beforeBatch=()=>f.stage.exec('UPDATE books SET usable=0');
  await assert.rejects(run(env),/malformed JSON/);
  assert.equal(count(f.stage),old);
});
await scenario(async(env,f)=>{
  await assert.rejects(maintain(env,event(0),night,0,()=>night+minute));
  assert.equal(env.EOD_NIFTY.writes,0);
});
await scenario(async env=>assert.deepEqual((await Promise.all([run(env),run(env)])).sort(),['checked','held']));
console.log('Sealed parts, expiry, budgets, missed starts, cache corruption, races and atomic rollback passed');

// Byte-for-byte compatibility with a previously sealed export independent of
// the current exporter. Neither scope nor row guards may depend on payload size.
{
  const {createHash} = await import('node:crypto');
  const {sealedBatch} = await import('../../operations/eod-retention/guarded.mjs');
  const {frameParts,frame} = await import('../../operations/d1-continuity/archive.mjs');
  const time=Date.parse(day+'T09:15:00+05:30');
  const symbol='FINNIFTY',dates=[day],times=[time],cutoff=time+375*minute;
  const quote={minute:time,expiry:day,symbol,requested_ms:time+10,received_ms:time+20};
  const iv=[{...quote,spot:101,atm:100,call_key:'C',put_key:'P',call_iv:12,put_iv:11}];
  const body=gzipSync(Buffer.alloc(420000,11),{level:0});
  const chains=[{...quote,body:body.toString('hex').toUpperCase()}];
  const stats={expected:1,chains:1,books:0,front:1,full:0,missing:[['0915',false,false,true]]};
  const header={schema:1,broker:'Upstox',via:'Cloudflare',symbol,day,times,dates,cutoff,stats,iv,
    entries:[{...quote,kind:'chain',offset:0,size:body.length}]};
  const expected=Buffer.concat([Buffer.from(JSON.stringify(header)+'\n'),body]);
  const hash=createHash('sha256').update(expected).digest('hex');
  const file={hash,size:expected.length,stats,name:day+'-'+symbol+'-0915-'+hash+'.vl1'};
  const info={symbol,day,dates,times,expiryCutoff:cutoff,cutoff:night-5*86400000,file};
  const args=[symbol,day,dates,times,cutoff,iv,chains,[]];
  const framed=frameParts(...args);
  assert.equal(framed.size,expected.length);
  assert.deepEqual(Buffer.concat(framed.segments),expected);
  assert.deepEqual((await frame(...args)).bytes,expected);
  const db={prepare:sql=>({bind:(...params)=>({sql,params})})};
  const plan=await sealedBatch(db,info,iv,chains,[]);
  assert.equal(plan.length,2);
  assert.match(plan[0].sql,/hex\(payload\)/);
  assert.equal(plan[0].params.at(-2),chains[0].body);
  for(const i of [6,Math.floor(body.length/2),body.length-1]){
    const changed=Buffer.from(body);
    changed[i]^=1;
    await assert.rejects(sealedBatch(db,info,iv,[{...quote,body:changed.toString('hex')}],[]),/differ/);
  }
  await assert.rejects(sealedBatch(db,info,[{...iv[0],call_iv:0}],chains,[]),/differ/);
}
