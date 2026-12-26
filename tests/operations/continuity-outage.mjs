// No network or file-backed databases. Capture source and worker schedules never called in production.
import {driveService} from './drive-readback.mjs';
import {registerHooks} from 'node:module';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {gzipSync,gunzipSync} from 'node:zlib';
const realNow=Date.now,realFetch=globalThis.fetch;
const at=path=>new URL('../../operations/'+path,import.meta.url);
const continuity=path=>at('d1-continuity/'+path+'.mjs');
const hooks=registerHooks({resolve(s,ctx,next){
  if(s==='cloudflare:workers')return {shortCircuit:true,url:'data:text/javascript,export class WorkerEntrypoint {}'};
  return next(s,ctx);
}});
const {get,put,dateIST,minute,schedule,symbols,clock}=await import(continuity('archive'));
const {default:worker,Task}=await import(continuity('worker'));
const {writeIndex}=await import(continuity('transfer'));
const {maintain,cron}=await import(at('eod-retention/worker.mjs'));
const schemas=['schema.sql','buffer.sql'].map(p=>readFileSync(at('iv-backup/'+p),'utf8'));
const day='2026-12-17',midnight=Date.parse(day+'T00:00:00+05:30'),open=midnight+555*minute,d=86400000;
const h={NFO:[[open,open+390*minute]],BFO:[[open,open+390*minute]]},all=schedule(h,day,'NIFTY').slots;
const key='d1-export/v1/'+day,expiry='2026-12-24',hash=b=>createHash('sha256').update(b).digest('hex');
let now=midnight,failPut=false,failDrive=0,failPulse=0,ack=false,lost=false,lastPulse,stats;
Date.now=()=>now;
const objects=new Map();
function db(i){
  const sql=new DatabaseSync(':memory:');sql.exec(schemas[i]);
  return {sql,prepare(query){const stmt=sql.prepare(query);return {bind(...args){
    return {reading:query.startsWith("SELECT "),first:async()=>{stats.calls++;return stmt.get(...args)},all:async()=>{stats.calls++;const results=stmt.all(...args);return {success:true,results,meta:{size_after:100,rows_read:results.length,rows_written:0}}},run:async()=>{stats.calls++;if(failPut && args[0]==='continuity/status')throw Error('quota'); const info=stmt.run(...args);return {success:true,meta:{...info,rows_read:1,rows_written:info.changes}}}}
  }}},async batch(statements){
    sql.exec('BEGIN');
    try{const entries=[];for(const stmt of statements)entries.push(await (stmt.reading?stmt.all():stmt.run()));sql.exec('COMMIT');return entries;}
    catch(e){sql.exec('ROLLBACK');throw e}
  }};
}
const env={MODE:'cleanup',START_DAY:day,DRIVE:JSON.stringify({folder:'fixture_folder_1',refresh_token:'fixture',client_id:'test',client_secret:'test'}),HEARTBEAT:'https://hc-ping.com/'+crypto.randomUUID()};
const privateFile={ownedByMe:true,trashed:false,shared:false};
const meta=(name,b)=>({id:name,size:b.length,sha256Checksum:hash(b),...privateFile});
const record=()=>{stats={calls:0,external:0,service:0};lastPulse=null};
record();
globalThis.fetch=async function(url,init={}){
  stats.external++;
  assert.equal(init.redirect,'manual');
  const u=new URL(url);
  if(u.hostname==='hc-ping.com'){
    lastPulse=init.body;
    return new Response(null,{status:failPulse||200});
  }
  if(u.hostname==='oauth2.googleapis.com')return Response.json({scope:'https://www.googleapis.com/auth/drive.file',access_token:'fixture'},{status:failDrive||200});
  assert.equal(u.hostname,'www.googleapis.com');
  if(u.pathname.endsWith('fixture_folder_1'))return Response.json({...privateFile,appProperties:{lab:'vl-d1-v1'}});
  if(init.method==='POST'){
    const b=Buffer.from(await init.body.arrayBuffer());
    const first=b.indexOf('\r\n\r\n')+4,end=b.indexOf('\r\n--',first),start=b.indexOf('\r\n\r\n',end)+4;
    const m=JSON.parse(b.subarray(first,end)),body=b.subarray(start,b.lastIndexOf('\r\n--'));
    assert.equal(hash(body),m.appProperties.sha256);
    assert(!objects.has(m.name),'Duplicate upload');
    objects.set(m.name,body);
    if(ack&&!lost){lost=true;throw Error('Simulated lost acknowledgement')}
    return Response.json(meta(m.name,body));
  }
  const name=u.searchParams.get('q').match(/name = '([^']+)'/)[1];
  return Response.json({files:objects.has(name)?[meta(name,objects.get(name))]:[]});
};
const runner=new Task();
runner.env=env;
const ctx={exports:{Task:new Proxy(runner,{get(t,k){return (...args)=>{stats.service++;return t[k](...args)}}})}};
runner.ctx=ctx;
function reset(){
  record();objects.clear();ack=false;lost=false;failDrive=0;failPulse=0;failPut=false;
  for(const sym of symbols)for(const [i,p] of ['','EOD_'].entries()){
    env[p+sym]?.sql.close();env[p+sym]=db(i);
  }
}
async function seed(day= '2026-12-17',dates=[expiry]){
  const diff=Date.parse(day+'T00:00:00+05:30')-midnight,window={NFO:[[open+diff,open+390*minute+diff]],BFO:[[open+diff,open+390*minute+diff]]};
  await put(env.NIFTY,'hours/'+day,window);
  for(const symbol of symbols){
    const perm=env[symbol],tmp=env['EOD_'+symbol];
    await put(perm,'listed/'+day,dates);
    const iv=perm.sql.prepare('INSERT INTO iv VALUES(?,?,?,?,?,?,?,?,?,?,?,?)');
    const chains=tmp.sql.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)');
    const books=tmp.sql.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)');
    for(const slot of all){
      const t=slot+diff;
      const raw=gzipSync(JSON.stringify({day,symbol,t,example:true}));
      const head=[symbol,t,t+1];
      iv.run(t,dates[0],...head,20000,20000,'call','put',10,12,'[]');
      for(const date of dates)chains.run(t,date,...head,raw);
      for(const label of [...dates,'reference'])books.run(t,label,...head,1,1,1,1,raw);
    }
  }
}
async function tick(t,lag=0){
  now=t+lag;record();let failure;
  try{await worker.scheduled({scheduledTime:t,noRetry(){}},env,ctx)}
  catch(e){failure=e.message}
  const status=await get(env.NIFTY,'continuity/status');
  return {t:dateIST(t)+' '+clock(t),at:status?.at,archive:status?.archive,findings:status?.findings,pulse:lastPulse,failure,calls:stats.calls-1,external:stats.external,service:stats.service}
}
async function summaries(day){
  const list=await Promise.all(symbols.map(s=>get(env[s],'d1-export/v1/'+day)));
  return {sealed:list.filter(s=>s?.done).length,slots:list.reduce((a,v)=>a+(v?.full||0),0)};
}
function count(db,table){return db.sql.prepare('SELECT count(*) AS n FROM '+table).get().n}
const sample={};
// Local five-index replay. Keep the market checks, committed archive bytes
// and publication deadlines fixed while bounding scheduled traffic.
{
  reset();await seed();
  const provider=globalThis.fetch;
  let retired=0,site=0,models=0,published=0,collectors=0;
  runner.desk=async()=>{collectors++;return true;};
  runner.publication=async()=>{published++;return true;};
  globalThis.fetch=async(url,init={})=>{
    const u=new URL(url);
    if(u.hostname==='live.volatilitylab.in'){retired++;throw Error('Retired');}
    if(u.hostname==='volatilitylab.in')throw Error('Custom domain unavailable');
    if(url==='https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/expiry-volatility-models.json'){
      models++;
      return Response.json({indices:Object.fromEntries(symbols.map(s=>[s,{through:day,variance:Array(375).fill(1)}]))});
    }
    if(url!=='https://pankagsaini.github.io/lab/')return provider(url,init);
    site++;
    return new Response(null,{status:200});
  };
  let readsAndWrites=0,internal=0;
  for(let i=-2;i<398;i++){
    const run=await tick(open+i*minute);
    assert.equal(run.pulse,'OK');
    readsAndWrites+=run.calls;internal+=run.service;
  }
  assert.equal(collectors,260);
  assert.equal(site,130);
  assert(readsAndWrites<=20000 && internal<=4200);
  assert.equal(objects.size,985);
  for(const s of symbols){
    const sealed=await get(env[s],key);
    assert(sealed.done && sealed.front===391 && sealed.full===391);
    const contents=objects.get(sealed.receipt.name);
    assert.equal(hash(contents),sealed.receipt.hash);
    const files=JSON.parse(contents).files;
    assert.equal(files.length,196);
    for(const file of files)assert.equal(hash(objects.get(file.name)),file.hash);
  }
  const due=midnight+1170*minute;
  await put(env.NIFTY,'close-check/'+day,{at:due,bad:['Nubra close NIFTY']});
  let eveningCalls=0;
  for(let i=0;i<240;i++){
    const run=await tick(due+i*minute);
    assert.equal(run.pulse,'OK');
    eveningCalls+=run.calls;
    assert.equal(published,i<180?4:9);
  }
  assert(eveningCalls<=640);
  assert.equal(retired,0);
  assert.equal(models,1);
  assert.deepEqual((await get(env.NIFTY,'close-check/'+day)).bad,['Nubra close NIFTY']);
  // Keep the model failure retry and the separate publication cache.
  await put(env.NIFTY,'model-check/'+day,{at:due+239*minute,bad:['model review unavailable']});
  assert.match((await tick(due+268*minute)).pulse,/model review unavailable/);
  assert.equal(models,1);
  assert.equal((await tick(due+269*minute)).pulse,'OK');
  assert.equal(models,2);
  reset();await seed();
  const prepare=env.NIFTY.prepare;
  let injected=false;
  env.NIFTY.prepare=sql=>{
    if(!injected&&sql.startsWith('SELECT (SELECT data FROM daily')){
      injected=true;throw Error('Interrupted grouped read');
    }
    return prepare(sql);
  };
  assert.match((await tick(open+8*minute)).pulse,/status unavailable/);
  assert(injected);
  for(const s of symbols)assert.equal((await get(env[s],key)).next,2);
  runner.desk=async group=>group!=='primary';
  assert.match((await tick(open+9*minute)).pulse,/check primary/);
  assert.match((await tick(open+10*minute)).pulse,/check primary/);
  runner.desk=async()=>true;
  assert.equal((await tick(open+12*minute)).pulse,'OK');
  reset();globalThis.fetch=provider;delete runner.desk;delete runner.publication;
}
// Use the real archive, RPC entry points, cursor and heartbeat logic. Only
// simulate the provider responses. The scheduled minute is the sole retry.
{
  const providers=globalThis.fetch,inspect=runner.inspect,archive=runner.archive;
  const t=open+8*minute;
  let code,upload,challenge;
  runner.desk=async()=>true;
  globalThis.fetch=async(url,init={})=>{
    const u=new URL(url);
    if(url==='https://pankagsaini.github.io/lab/')return new Response(null,{status:200});
    if(code && u.hostname==='www.googleapis.com' && !u.pathname.endsWith('fixture_folder_1') &&
        (init.method==='POST')===upload){
      if(challenge==='unknown')throw Error('Drive 503');
      if(challenge==='response')return new Response('private response body');
      if(challenge==='listing')return Response.json({files:[],incompleteSearch:true});
      if(challenge==='mixed' && u.searchParams.get('q')?.includes('-SENSEX-'))return new Response(null,{status:401});
      if(challenge==='receipt')return Response.json({...privateFile,id:'file',size:0,sha256Checksum:'wrong'});
      return new Response(null,{status:code});
    }
    return providers(url,init);
  };
  const begin=async()=>{
    reset();await seed();challenge=null;code=0;
    const healthy=await tick(t-minute);
    assert.equal(healthy.pulse,'OK');
    assert.equal((await get(env.NIFTY,key)).next,2);
  };
  for(const post of [false,true]){
    upload=post;
    for(const error of [401,403,408,429,500,501,502,503,504]){
      await begin();code=error;
      const first=await tick(t),status=await get(env.NIFTY,'continuity/status');
      const receipt=await get(env.NIFTY,'continuity/latest-error');
      assert.deepEqual(receipt.failed,symbols);
      assert.deepEqual(receipt.causes,Object.fromEntries(symbols.map(s=>[s,code===501?'http_other':'http_'+code])));
      assert.equal((await get(env.NIFTY,key)).next,2);
      assert.equal(status.archive,'failed');
      assert.deepEqual(status.findings,['archive pending']);
      if([429,500,502,503,504].includes(code)){
        assert.equal(first.pulse,null);
        assert.equal(first.failure,undefined);
        assert.equal(status.retryAt,t+minute);
        assert.equal((await get(env.NIFTY,'continuity/last-reason')).reason,'Drive '+code);
      }else assert.equal(first.pulse,'archive pending');
      code=0;
      assert.equal((await tick(t+minute)).pulse,'OK');
      assert.equal((await get(env.NIFTY,key)).next,4);
    }
  }
  for(const mode of ['repeat','different','busy','unknown','response','listing','mixed','receipt','auth','capture','database','gap','backlog']){
    await begin();
    upload=mode==='receipt';code=503;challenge=mode;
    if(mode==='auth')failDrive=503;
    if(mode==='capture')runner.inspect=async()=>({ok:false});
    if(mode==='database')failPut=true;
    if(mode==='gap')await put(env.NIFTY,'continuity/status',{at:t-2*minute,archive:'current',findings:[]});
    if(mode==='backlog')await put(env.NIFTY,'continuity/backlog',{oldest:day});
    const result=await tick(t);
    const error=await get(env.NIFTY,'continuity/latest-error');
    if(mode==='auth')assert.equal(error,null);
    if(['unknown','response','listing','receipt'].includes(mode)){
      const stage=mode==='unknown'?'drive_unconfirmed':mode;
      assert.deepEqual(error,{day,now:t,failed:symbols,causes:Object.fromEntries(symbols.map(s=>[s,stage]))});
      assert.equal((await get(env.NIFTY,'continuity/status')).retryAt,undefined);
    }
    if(mode==='mixed'){
      assert.deepEqual(error.causes,Object.fromEntries(symbols.map(s=>[s,s==='SENSEX'?'http_401':'http_503'])));
      assert.deepEqual(error.temporary,[503,503,503,503]);
    }
    if(['repeat','different','busy'].includes(mode)){
      assert.equal(result.pulse,null);
      if(mode==='different')code=429;
      if(mode==='busy')runner.archive=async()=>'busy';
      assert.match((await tick(t+minute)).pulse,/archive pending/);
      runner.archive=archive;
    }else{
      assert.match(result.pulse,/archive pending/);
      if(mode==='capture')assert.match(result.pulse,/NIFTY capture/);
      if(mode==='database')assert.match(result.pulse,/status unavailable/);
    }
    runner.inspect=inspect;
  }
  // One source failure must not poison other indices, commit its part, or
  // transmit the underlying exception. Untrusted RPC fields are discarded.
  await begin();
  const failing=env.EOD_BANKNIFTY;
  const prepare=failing.prepare;
  failing.prepare=q=>{
    if(q.includes('hex(payload) AS body FROM chains'))throw Error('private detail');
    return prepare(q);
  };
  const interrupted=await tick(t);
  assert.equal(interrupted.pulse,'archive pending');
  assert.deepEqual(await get(env.NIFTY,'continuity/latest-error'),
    {day,now:t,failed:['BANKNIFTY'],causes:{BANKNIFTY:'source'}});
  for(const s of symbols)assert.equal((await get(env[s],key)).next,s==='BANKNIFTY'?2:4);
  failing.prepare=prepare;
  assert.equal((await tick(t+minute)).pulse,'OK');
  assert.equal((await get(env.BANKNIFTY,key)).next,4);
  await begin();
  runner.archive=async s=>{
    if(s==='SENSEX')throw Error('private RPC details');
    return {archiveFailure:'private RPC label'};
  };
  assert.equal((await tick(t)).pulse,'archive pending');
  assert.deepEqual(await get(env.NIFTY,'continuity/latest-error'),
    {day,now:t,failed:symbols,causes:Object.fromEntries(symbols.map(s=>[s,'index_or_rpc']))});
  runner.archive=archive;
  reset();globalThis.fetch=providers;delete runner.desk;delete runner.inspect;delete runner.archive;
}
for(const n of [4,5,6]){
  reset();await seed();const begin=midnight+n*d+minute*30;
  failDrive=429;
  for(let t=open+405*minute;t<begin;t+=d){
    const outage=await tick(t);
    assert(outage.pulse!=='OK'||t>=midnight+5*d);
  }
  failDrive=0;ack=true;
  let first,tail,peak=0,peakHttp=0,recoveryTick=0;
  for(let i=0;i<58;i++){
    tail=await tick(begin+i*minute);
    if(i===0)first=tail;
    peak=Math.max(peak,tail.service);
    peakHttp=Math.max(peakHttp,tail.external);
    if(!recoveryTick&&objects.size===985)recoveryTick=i+1;
  }
  const status=await summaries(day),raw=count(env.EOD_NIFTY,'chains');
  const job={scheduledTime:midnight+6*d+minute*30,cron};
  const cleanup=await maintain({...env,ARCHIVE_READBACK:driveService(objects)},job,job.scheduledTime+2);
  const removed=raw-count(env.EOD_NIFTY,'chains');assert.equal(count(env.NIFTY,'iv'),391);
  let restored=0,members=0;
  for(const [name,value] of objects)if(name.endsWith('json')){
    const manifest=JSON.parse(value);
    for(const file of manifest.files){
      const b=objects.get(file.name);assert.equal(hash(b),file.hash);
      const pos=b.indexOf(10),hdr=JSON.parse(b.subarray(0,pos));
      for(const entry of hdr.entries){
        const start=pos+1+entry.offset;
        const row=JSON.parse(gunzipSync(b.subarray(start,start+entry.size)));
        assert.equal(row.symbol,manifest.symbol);assert.equal(row.t,entry.minute);members++;
      }
      restored+=hdr.iv.length;
    }
  }
  sample['day'+n]={first,tail,peak,peakHttp,recoveryTick,...status,lost,objects:objects.size,restored,members,raw,cleanup,removed};
}
reset();await seed();
const t0=midnight+4*d+minute*31;
sample.r429=await (async()=>{failDrive=429;return tick(t0)})();
failDrive=401;sample.revoked=await tick(t0+minute);
failDrive=503;sample.unavailable=await tick(t0+2*minute);
failDrive=0;failPulse=500;sample.heartbeat=await tick(t0+3*minute);
failPulse=0;failPut=true;sample.dbQuota=await tick(t0+4*minute);
failPut=false;sample.recover=await tick(t0+5*minute);
reset();await seed();await seed('2026-12-18');
env.NIFTY.sql.prepare('DELETE FROM daily WHERE id=?').run('listed/'+day);
for(let i=0;i<124;i++)await tick(t0+i*minute);
sample.starvation={old:await summaries(day),young:await summaries('2026-12-18')};
reset();
await put(env.NIFTY,'listed/'+day,[expiry]);
const tiny={NFO:[[open,open+minute]],BFO:[[open,open+minute]]};
let pending,started;
const startJob=new Promise(r=>{started=r});
const deferred=new Promise(r=>{pending=r});
const fake=b=>async()=>({name:day+'-NIFTY-0915-'+b+'.vl1',hash:b,size:10,stats:{expected:2,front:2,full:2,chains:2,books:2,missing:[]}});
const run=(t,write)=>writeIndex(env.NIFTY,'NIFTY',day,tiny,{},t,1,write,async(a,manifest)=>({hash:hash(JSON.stringify(manifest)),first:manifest.files[0].hash}));
const slow=run(t0,async()=>{started();await deferred;return fake('older')()});
await startJob;
assert.equal(await run(t0,fake('same')),'busy');
await run(t0+minute,fake('newer'));
await run(t0+2*minute,fake('ignored'));
pending();await slow;
const state=await get(env.NIFTY,key),file=await get(env.NIFTY,key+'/0915');
sample.lateWriter={done:state.done,manifest:state.receipt.first,actual:file.hash,intact:state.receipt.first===file.hash};
reset();await seed();
sample.lateTick=await tick(t0,minute);
sample.earlyTick=await tick(t0,-1);
sample.onTime=await tick(t0+minute,1000);
reset();await seed();
const backupAlert=env.HEARTBEAT; delete env.HEARTBEAT;
sample.noAlert=await tick(t0);
env.HEARTBEAT=backupAlert;
reset();await seed();
sample.hours120=await tick(open+5*d+minute*405);
sample.hours144=await tick(open+6*d+minute*405);
sample.hours168=await tick(open+7*d+minute*405);
reset();
const dayLoad={max:0,queries:0};
for(let i=0;i<60;i++){
  const result=await tick(t0+i*minute);
  dayLoad.queries+=result.calls;dayLoad.max=Math.max(dayLoad.max,result.calls);
}
sample.quietHour=dayLoad;
hooks.deregister();
globalThis.fetch=realFetch;
Date.now=realNow;
for(const sym of symbols)for(const p of ['','EOD_'])env[p+sym].sql.close();
{
  for(const group of [sample.day4,sample.day5]){
    assert.equal(group.sealed,5);
    assert.equal(group.slots,1955);
    assert.equal(group.objects,985);
    assert.equal(group.members,5865);
    assert.equal(group.restored,1955);
    assert.equal(group.removed,4);
    assert.equal(group.tail.pulse,'OK');
    assert(group.lost && group.peak<=25 && group.peakHttp<=43);
  }
  for(const row of [sample.day6.tail,sample.hours120,sample.hours144,sample.hours168]){
    assert.match(row.pulse,/archive expired 2026-12-17/);
    assert.equal(row.service,0);
  }
  assert.equal(sample.day6.removed,0);
  assert.equal(sample.starvation.young.sealed,5);
  assert.equal(sample.starvation.old.sealed,4);
  assert.equal(sample.lateWriter.intact,true);
  assert.equal(sample.lateTick.pulse,null);
  assert.equal(sample.earlyTick.pulse,null);
  assert(sample.onTime.service>0);
  assert(sample.noAlert.findings.includes('monitor unconfigured'));
  for(const row of [sample.r429,sample.revoked,sample.unavailable])assert.match(row.pulse,/archive pending/);
  assert.match(sample.dbQuota.pulse,/status unavailable/);
  assert.equal(sample.heartbeat.failure,'Monitor offline');
  assert(sample.quietHour.queries<400);
}
console.log('Continuity retries, guarded receipts, pre-market catch-up, expired alerts and concurrent writes passed.');
