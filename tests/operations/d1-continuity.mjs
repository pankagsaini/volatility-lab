import assert from 'node:assert/strict';
import {symbols,minute,schedule,quality,frame,digest} from '../../operations/d1-continuity/archive.mjs';
import {authorize,upload} from '../../operations/d1-continuity/drive.mjs';
import {captureStatus,match,heartbeat} from '../../operations/d1-continuity/monitor.mjs';
import {gzipSync,gunzipSync} from 'node:zlib';
const day='2026-12-17', start=Date.parse(day+'T09:15:00+05:30'),end=start+390*minute;
const hours={BFO:[[start,end]],NFO:[[start,end]]};
const auth={folder:'0123456789abcdef',token:'fake'};
const details={id:'a',ownedByMe:true,shared:false,trashed:false};
const dates=[day,'2026-12-24'];
const ts=start+1040;
for(const symbol of symbols){
  const {slots,cutoff}=schedule(hours,day,symbol);
  assert.equal(slots.length,391);
  assert.equal(cutoff,start+375*minute);
  const base={symbol,minute:start,requested_ms:start+10,received_ms:ts};
  const payload=gzipSync('verified '+symbol);
  const chains=dates.map(expiry=>({...base,expiry,body:payload.toString('hex')}));
  const books=[...dates,'reference'].map(label=>({...base,label,body:payload.toString('hex')}));
  const up={...base,call_iv:14,put_iv:16,spot:100,atm:100,call_key:'a',put_key:'b',expiry:day};
  const {bytes,hash,stats}=await frame(symbol,day,dates,[start],cutoff,[up],chains,books);
  assert.equal(stats.full,1);
  assert.equal(quality(symbol,day,dates,[start],cutoff,[up],chains,[]).full,0);
  assert.equal(quality(symbol,day,dates,[start],cutoff,[],chains,books).front,0);
  assert.equal(quality(symbol,day,dates,[start],cutoff,[{...up,call_iv:null}],chains,books).front,0);
  const offset=bytes.indexOf(10)+1;
  for(const item of JSON.parse(bytes.subarray(0,offset-1)).entries){
    const a=offset+item.offset;
    assert.equal(gunzipSync(bytes.subarray(a,a+item.size)).toString(),'verified '+symbol);
  }
  assert.equal(await digest(bytes),hash);
  const receipt={...details,sha256Checksum:hash,size:bytes.length};
  let count=0;
  await upload(auth,'day.vl1',bytes,hash,async (url,opts)=>{
    count++;
    if(!opts.method)return Response.json({files:[]});
    assert.equal(opts.method,'POST');
    const data=Buffer.from(await opts.body.arrayBuffer());
    assert.ok(data.includes(bytes));return Response.json(receipt);
  });
  assert.equal(count,2);
  await upload(auth,'day.vl1',bytes,hash,()=>Response.json({files:[receipt]}));
  for(const file of [{...receipt,shared:true},{...receipt,sha256Checksum:'unknown'}]){
    await assert.rejects(upload(auth,'day.vl1',bytes,hash,()=>Response.json({files:[file]})));
  }
  const leg={statsAt:ts,iv:15};
  const sample={source:'Nubra',symbol,day,mode:'live',spot:100,spotAt:ts,asof:ts,rows:[{expiry:day,chain:[[100,leg,leg]]}]};
  assert.equal(match(symbol,day,sample,up,ts),'matched');
  const cancelled={...sample,rows:[{expiry:day,chain:[[100,{...leg,iv:23},{...leg,iv:7}]]}]};
  assert.equal(match(symbol,day,cancelled,up,ts),'divergence');
  assert.equal(match(symbol,day,sample,{...up,atm:90},ts),'unpaired');
  assert.equal(match(symbol,day,sample,{...up,expiry:dates[1]},ts),'unpaired');
  assert.equal(match(symbol,day,sample,up,ts+7000),'clock');
  assert.equal(match(symbol,day,sample,{...up,spot:110},ts),'divergence');
}
assert.throws(()=>schedule({NFO:[]},day,'NIFTY'));
assert.equal(schedule({NFO:[[start,start+minute],[end-minute,end]]},day,'NIFTY').slots.length,3);
await assert.rejects(authorize(JSON.stringify(auth),async()=>Response.json({scope:'full',access_token:'fake'})));
let seen;
await heartbeat({HEARTBEAT:'https://hc-ping.com/'+crypto.randomUUID()},{findings:['NIFTY capture']},(url,init)=>{
  seen=url;assert.equal(init.body,'NIFTY capture');return new Response('ok');
});
assert.ok(seen.endsWith('/fail'));
console.log('Five indices passed. Session, close, missing side, books, binary round-trip, authentication, retry, alert and memory-only comparison verified.');

import {orderedReceipts,readyParts,writeIndex,archive} from '../../operations/d1-continuity/transfer.mjs';
import {checkDesk,inspect,sessionDue,siteAvailable} from '../../operations/d1-continuity/monitor.mjs';
import {clock} from '../../operations/d1-continuity/archive.mjs';
const slots=schedule(hours,day,'NIFTY').slots;
assert.deepEqual(readyParts(slots,0,start+2*minute,1),[]);
assert.equal(readyParts(slots,0,start+3*minute,1).length,1);
assert.equal(readyParts(slots,0,end,5).flat().length,10);
assert.throws(()=>readyParts(slots,392,end,5));
const dbRows=new Map([['listed/'+day,JSON.stringify(dates)]]);
const db={
  prepare(sql){return {bind(...args){return {
    async first(){return dbRows.has(args[0])?{data:dbRows.get(args[0])}:null;},
    async all(){return {results:Array.from(dbRows.keys()).filter(k=>k>=args[0]&&k<args[1]).sort().map(k=>({data:dbRows.get(k)}))};},
    async run(){
      if(sql.includes("'$.at'")&&dbRows.has(args[0])&&JSON.parse(dbRows.get(args[0])).at>=args[2])return {meta:{changes:0}};
      dbRows.set(args[0],args[1]);return {meta:{changes:1}};
    }
  };}};},
  async batch(writes){for(const w of writes)await w.run();}
};
const key='d1-export/v1/'+day;
const write=async(s,d,dates,times)=>({name:d+'-'+s+'-'+clock(times[0])+'-xyz.vl1',hash:'xyz',
  stats:{expected:times.length,front:times.length,full:times.length}});
const baseArgs=[db,'NIFTY',day,hours,auth];
const later=end+3*minute;
await assert.rejects(writeIndex(...baseArgs,later,5,async(...args)=>{
  if(args[3][0]===start+2*minute)throw Error('Drive 503');
  return write(...args);
}));
assert.equal(dbRows.has(key),false);
assert.equal(await writeIndex(...baseArgs,later,5,write),'busy');
for(let i=1;i<=40;i++)await writeIndex(...baseArgs,later+i*minute,5,write);
assert.equal(JSON.parse(dbRows.get(key)).next,391);
const seal=async(auth,data)=>{
  assert.deepEqual(data.slots,slots);
  assert.equal(data.files.length,196);
  assert.throws(()=>orderedReceipts(slots,data.files.slice(1),day,'NIFTY'));
  assert.throws(()=>orderedReceipts(slots,[...data.files,data.files[0]],day,'NIFTY'));
  return {hash:'verified'};
};
assert.equal(await writeIndex(...baseArgs,later+41*minute,5,write,seal),'sealed');
assert.equal(await writeIndex(...baseArgs,later+42*minute,5,write,seal),'verified');
assert.equal(await archive(Object.fromEntries(symbols.map(s=>[s,db])),{},day,hours,later),'current');
const url='https://script.google.com/macros/s/test/exec';
const reply=d=>()=>Response.json(d);
assert.equal(await checkDesk(url,'primary',start,reply({interval:'1',mode:'intraday',triggers:['scheduledCapture','scheduledWatchdog'],last_snapshot_at_ms:start})),true);
assert.equal(await checkDesk(url,'primary',start,reply({interval:'1',mode:'intraday',triggers:['scheduledCapture','scheduledWatchdog'],last_snapshot_at_ms:start-4*minute})),false);
const secondary={runtime_limit_minutes:85,runtime_used_ms:79*minute,watchdog_installed:true,archive_folder_ready:true,primary_archive_configured:true,last_archive_writer:{writer:'primary'},
  minute_schedule:'enabled',last_archived_at:new Date(start).toISOString(),last_archived_symbols:symbols.slice(2)};
assert.equal(await checkDesk(url,'secondary',start,reply(secondary)),true);
assert.equal(await checkDesk(url,'secondary',start,reply({...secondary,last_archived_symbols:['SENSEX']})),false);
assert.equal(await checkDesk(url,'secondary',start,reply({...secondary,runtime_used_ms:80*minute})),false);
assert.equal(await siteAvailable('volatilitylab.in',async()=>new Response(null,{status:503})),false);
assert.equal(await sessionDue(day,reply({schema:1,years:{2026:{closed:[day]}}})),false);
const probe={prepare:()=>({bind:()=>({first:()=>({data:JSON.stringify(dates)}),all:()=>({results:[],meta:{size_after:1}}),run:()=>true})})};
assert.equal((await inspect({NIFTY:probe,EOD_NIFTY:probe},'NIFTY',day,hours,start+3*minute)).ok,false);
await heartbeat({HEARTBEAT:'https://hc-ping.com/'+crypto.randomUUID()},{findings:[]},(url,init)=>{
  assert.equal(url.endsWith('/fail'),false);assert.equal(init.body,'OK');return new Response('received');
});
console.log('Drive outage, lease, full-session catch-up, sealing, clocks, both collectors and recovery ping passed.');
import {checkPublication,publication} from '../../operations/d1-continuity/publication.mjs';
const due=Date.parse(day+'T19:30:00+05:30'),final=due+180*minute;
for(const file of ['latest-snapshot.json','secondary-latest-snapshot.json']){
  const primary=file==='latest-snapshot.json',group=primary?symbols.slice(0,2):symbols.slice(2);
  const snapshot={schema:1,provider:'Upstox',status:'complete',day,mode:'snapshot',retrieved_at:new Date(end).toISOString(),
    ...(primary?{nfo_session_validated:true}:{feed:'index-pilot'}),
    records:[{label:'quotes',data:{}},...group.map(s=>({label:s+'|2026-12-24',data:[{}]}))]};
  assert.equal(await publication(file,day,hours,due,reply(snapshot)),true);
  for(const invalid of [{schema:0},{retrieved_at:new Date(start).toISOString()},
    {retrieved_at:new Date(end+minute).toISOString()},{retrieved_at:new Date(end).toISOString().slice(0,-1)},
    {records:[]},{records:snapshot.records.slice(1)},{records:snapshot.records.slice(0,-1)},
    {provider:undefined,nested:{provider:'Upstox'}},{nfo_session_validated:false,feed:'other'}]){
    assert.equal(await publication(file,day,hours,due,reply({...snapshot,...invalid})),false);
  }
  const partial=JSON.stringify(snapshot).split('"records":')[0]+'"records":[';
  assert.equal(await publication(file,day,hours,due,()=>new Response(partial)),false);
  assert.equal(await publication(file,day,hours,due,()=>Response.json(snapshot,{status:206})),false);
  // A normal large release has a short header. Its chain tail must never be read.
  const large=structuredClone(snapshot);
  large.retrieved_at=new Date(end+minute-1).toISOString();
  large.records[0].data={value:'x'.repeat(9000)};
  const bytes=new TextEncoder().encode(JSON.stringify(large));
  let cancelled=false;
  const body=new ReadableStream({start(c){
    c.enqueue(bytes.slice(0,100));c.enqueue(bytes.slice(100,8192));
  },pull(){throw Error('Exceeded snapshot byte budget');},cancel(){cancelled=true;}},{highWaterMark:0});
  assert.equal(await publication(file,day,hours,due,()=>new Response(body)),true);
  assert.equal(cancelled,true);
}
const valid=Object.fromEntries(symbols.map(s=>[s,{day,as_of:new Date(end).toISOString(),exchange:s==='SENSEX'?'BSE':'NSE',
  spot:100,contracts:{'2026-12-24':{strikes:[[100,15,1,16,2]]}},forecast:{training_through:day}}]));
const checkClose=(indices,window=hours)=>publication('eod-chains.json',day,window,final,reply({schema:1,indices}));
assert.equal(await checkClose(valid),true);
assert.equal(await publication('eod-chains.json',day,hours,final,reply({indices:valid})),false);
for(const symbol of symbols){
  assert.equal(await checkClose({...valid,[symbol]:undefined}),false);
  for(const as_of of [null,undefined,'invalid',new Date(start).toISOString(),new Date(end+1).toISOString(),
    day+'T10:15:00',day+'T15:45:00.000001+05:30']){
    assert.equal(await checkClose({...valid,[symbol]:{...valid[symbol],as_of}}),false);
  }
}
const split={...hours,BFO:[[start,end-minute]]};
assert.equal(await checkClose(valid,split),false);
assert.equal(await checkClose({...valid,SENSEX:{...valid.SENSEX,as_of:day+'T15:44:00+05:30'}},split),true);
for(const expiry of [day,'2027-02-29']){
  const contracts={[expiry]:valid.NIFTY.contracts['2026-12-24']};
  assert.equal(await checkClose({...valid,NIFTY:{...valid.NIFTY,contracts}}),false);
}
for(const strikes of [[],[[100,null,1,null,1]],[[100,15,1,16,2],[100,10,3,14,2]]]){
  const copy=structuredClone(valid);
  copy.NIFTY.contracts['2026-12-24'].strikes=strikes;
  assert.equal(await checkClose(copy),false);
}
valid.NIFTY.day='2026-12-16';
assert.equal(await checkClose(valid),false);
assert.equal(await publication('index-research.json',day,hours,final,reply({schema:1,indices:valid})),true);
let calls=0;
const runner={async publication(file){calls++;return file!=='eod-chains.json';}};
assert.deepEqual(await checkPublication(db,day,hours,due-1,runner),[]);
assert.equal(calls,0);
assert.deepEqual(await checkPublication(db,day,hours,due,runner),[]);
assert.equal(calls,4);
assert.deepEqual(await checkPublication(db,day,hours,final,runner),['eod-chains.json']);
assert.equal(calls,9);
assert.deepEqual(await checkPublication(db,day,hours,final+minute,runner),['eod-chains.json']);
assert.equal(calls,9);
assert.deepEqual(await checkPublication(db,day,hours,final+15*minute,{async publication(){return true;}}),[]);
console.log('Publication dates checked independently of the deployment job.');

import {opening,streamTest,closeQuality,modelReview} from '../../operations/d1-continuity/health.mjs';
{
  const cache=new Map();
  const db={prepare:()=>({bind:(key,data)=>({first:()=>cache.has(key)?{data:cache.get(key)}:null,run:()=>cache.set(key,data)})})};
  const unavailable={probe:async()=>({connected:false,ok:false})};
  assert.equal((await opening(db,day,hours,start-minute,unavailable)).length,1);
  assert.equal((await opening(db,day,hours,start+2*minute,unavailable)).length,5);
  assert.deepEqual(await opening(db,day,hours,start+7*minute,{probe:async()=>({ok:true})}),[]);
  assert.equal(JSON.parse(cache.get('opening/'+day)).checks.NIFTY.attempts,2);
  for(const symbol of symbols){
    const test=streamTest(symbol,day);
    const quote=t=>({source:'Nubra',mode:'live',symbol,day,front:dates[1],asof:t,spotAt:t,spot:100,
      rows:[{expiry:dates[1],atm:100,iv:12,chain:[[100,{statsAt:t,iv:11},{statsAt:t,iv:13}]]}]});
    test(quote(ts),ts);test(quote(ts),ts+1);test(quote(ts+1000),ts+10000);
    assert.deepEqual(test(),{ok:false,spots:1,pairs:1});
    assert.equal(test(quote(ts+2000),ts+2000).ok,true);
    for(const leg of [1,2])for(const shift of [0,-100]){
      const probe=streamTest(symbol,day);
      probe(quote(ts),ts);
      const moved=quote(ts+1000);
      moved.rows[0].chain[0][leg].statsAt=ts+shift;
      probe(moved,ts+1000);
      assert.equal(probe().ok,false);
      assert.equal(probe(quote(ts+2000),ts+2000).ok,true);
    }
    const roll=streamTest(symbol,day);
    roll(quote(ts),ts);
    const shifted=quote(ts+1000);
    shifted.rows[0].atm=shifted.rows[0].chain[0][0]=200;
    roll(shifted,ts+1000);
    assert.equal(roll().ok,false);
    const close={source:'Nubra',kind:'capture',symbol,day,close:end,
      rows:{[dates[1]]:{at:end-100,atm:100,spot:100,chain:[[100,[11],[13]]]}}};
    assert.equal(closeQuality(close,symbol,day,dates,end).ok,true);
    assert.deepEqual(closeQuality(close,symbol,day,[...dates,'2027-01-05'],end).missing,['2027-01-05']);
    assert.equal(closeQuality(close,symbol,day,dates,end+minute).ok,false);
  }
  const model={through:day,variance:Array(375).fill(1)};
  const profiles={indices:Object.fromEntries(symbols.map(s=>[s,model]))};
  assert.deepEqual(modelReview(profiles,day),[]);
  assert.deepEqual(modelReview(profiles,'2027-04-01'),symbols);
  const quality={expected:12,received:12,fresh:10,usable:6};
  let checked=[start],later=dates[1];
  const probe={prepare:sql=>({bind:()=>({first:()=>({data:JSON.stringify(dates)}),run:()=>true,
    all:()=>({results:checked.flatMap(minute=>sql.includes('FROM books')
      ? [{minute,label:day,...quality},{minute,label:later,...quality,usable:0},
        {minute,label:'reference',expected:3,received:3,fresh:3,usable:3}]
      : dates.map(expiry=>({minute,expiry,call_iv:11,put_iv:12}))),meta:{size_after:10}})})})};
  const audit=()=>inspect({NIFTY:probe,EOD_NIFTY:probe},'NIFTY',day,hours,start+3*minute);
  const warning=await audit();
  assert.equal(warning.ok,false);
  assert.deepEqual(warning.missing,[start+minute]);
  checked.push(start+minute);
  const liquid=await audit();
  assert.equal(liquid.ok,true);
  assert.equal(liquid.depth[0].emptyLater,1);
  later='2099-01-01';
  assert.deepEqual((await audit()).missing,checked);
  later=dates[1];
  quality.usable=0;
  const empty=await audit();
  assert.equal(empty.ok,false);
  assert.deepEqual(empty.missing,[]);
  assert.deepEqual(empty.empty,checked);
  console.log('Startup failure, retry, stale replay, single missed trigger, close omissions and profile expiry passed.');
}

// Exercise the actual permission and receipt gates with no network.
{
  const scope='https://www.googleapis.com/auth/drive.file';
  const folder={ownedByMe:true,shared:false,trashed:false,appProperties:{lab:'vl-d1-v1'}};
  const grant=JSON.stringify({folder:auth.folder,client_id:'offline',client_secret:'fixture',refresh_token:'fixture'});
  const approved=async (change={},renewal=200)=>authorize(grant,async(url,opts)=>{
    assert.equal(opts.redirect,'manual');
    if(url.startsWith('https://oauth2.'))return Response.json({scope,access_token:'fixture'},{status:renewal});
    assert.equal(opts.headers.Authorization,'Bearer fixture');
    return Response.json({...folder,...change});
  });
  for(const status of [302,401,403,429,503])await assert.rejects(approved({},status),/renewal/);
  for(const bad of [{shared:true},{ownedByMe:false},{trashed:true},{appProperties:{}}])
    await assert.rejects(approved(bad),/privacy/);
  const session=await approved();
  const bytes=Buffer.from('immutable'),hash=await digest(bytes);
  const file={...details,size:bytes.length,sha256Checksum:hash};
  const duplicate={...file,id:'second'};
  const accepted=await upload(session,'day.vl1',bytes,hash,()=>Response.json({files:[file,duplicate]}));
  assert.deepEqual(accepted,{name:'day.vl1',hash,size:bytes.length});
  for(const listing of [{files:[file,file]},
    ...[{ownedByMe:false},{shared:true},{trashed:true},{size:1},{sha256Checksum:'0'.repeat(64)}]
      .map(bad=>({files:[file,{...duplicate,...bad}]})),{files:[file],incompleteSearch:true},{files:[file],nextPageToken:'next'},
    ...[{ownedByMe:false},{trashed:true},{size:0}].map(bad=>({files:[{...file,...bad}]}))])
    await assert.rejects(upload(session,'day.vl1',bytes,hash,()=>Response.json(listing)));
  let stored=null,writes=0;
  const interrupted=async(url,opts)=>{
    assert.equal(opts.redirect,'manual');
    if(!opts.method)return Response.json({files:stored?[stored]:[]});
    stored=file;writes++;
    throw Error('response lost after commit');
  };
  await assert.rejects(upload(session,'day.vl1',bytes,hash,interrupted),/response lost/);
  assert.equal((await upload(session,'day.vl1',bytes,hash,interrupted)).hash,hash);
  assert.equal(writes,1);
  // The primary check must transition to DOWN during a Nubra outage.
{
  const events=[];
  const optional=['Nubra publisher absent','Nubra startup NIFTY','Nubra close SENSEX','Nubra MIDCPNIFTY,FINNIFTY'];
  for(const msgs of [[],optional,[...optional,'NIFTY capture'],['NIFTY capture'],optional,[]]){
    const status=captureStatus({findings:msgs});
    assert.equal((status.advisory||[]).length,msgs.includes(optional[0])?4:0);
    await heartbeat({HEARTBEAT:'https://hc-ping.com/'+crypto.randomUUID()},status,async(url,init)=>{
      events.push([url.endsWith('/fail'),init.body]);
      return {ok:true};
    });
  }
  assert.deepEqual(events.map(x=>x[0]),[false,false,true,true,false,false]);
  assert.equal(events[2][1],'NIFTY capture');
  for(const msg of ['archive pending','check live.volatilitylab.in','Nubra startup NIFTY | archive pending','Nubra unknown','status unavailable','0DTE profile NIFTY']){
    assert.deepEqual(captureStatus({findings:[msg]}).findings,[msg]);
  }
}
const target={HEARTBEAT:'https://hc-ping.com/'+crypto.randomUUID()};
  for(const status of [302,401,500]){
    await assert.rejects(heartbeat(target,{findings:['failed']},async(url,opts)=>{
      assert.equal(opts.redirect,'manual');assert.equal(opts.body,'failed');
      return new Response(null,{status});
    }),/Monitor offline/);
  }
}

// Accelerated time, in-memory SQL and storage. No production queues or clocks.
{
  const resume=Date.parse('2026-12-17T16:00:00+05:30');
  let receipts=0;
  for(const date of ['2026-12-14','2026-12-15','2026-12-16','2026-12-17']){
    const begin=Date.parse(date+'T09:15:00+05:30'),finish=begin+390*minute;
    const windows={NFO:[[begin,finish]],BFO:[[begin,finish]]};
    for(const symbol of symbols){
      dbRows.clear();
      dbRows.set('listed/'+date,JSON.stringify([date,'2026-12-24']));
      const args=[db,symbol,date,windows,auth], state='d1-export/v1/'+date;
      const offline=async()=>{throw Error('provider outage')};
      for(let t=finish+15*minute;t<resume;t+=60*minute){
        await assert.rejects(writeIndex(...args,t,5,offline),/provider outage/);
        assert(!dbRows.has(state));
      }
      let hash;
      const verify=async(_,manifest)=>{
        assert.equal(manifest.files.length,196);
        assert.deepEqual(manifest.slots,schedule(windows,date,symbol).slots);
        const h=await digest(Buffer.from(JSON.stringify(manifest)));
        if(!hash){hash=h;throw Error('manifest response lost');}
        assert.equal(h,hash);
        receipts+=manifest.files.length;
        return {hash};
      };
      for(let n=0;n<40;n++)await writeIndex(...args,resume+n*minute,5,write,verify);
      assert.equal(JSON.parse(dbRows.get(state)).full,391);
      await assert.rejects(writeIndex(...args,resume+40*minute,5,write,verify),/response lost/);
      assert(!JSON.parse(dbRows.get(state)).done);
      assert.equal(await writeIndex(...args,resume+41*minute,5,write,verify),'sealed');
      assert.equal(await writeIndex(...args,resume+42*minute,5,write,verify),'verified');
    }
  }
  assert.equal(receipts,3920);
  console.log('Accelerated 72h interruption, 20 index-days, 7820 slots, 3920 part receipts and safe retries passed.');
}

await import('./continuity-outage.mjs');
