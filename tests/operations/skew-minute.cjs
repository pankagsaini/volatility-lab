'use strict';
const assert=require('node:assert/strict'),z=require('node:zlib'),crypto=require('node:crypto');
const {session,unpack,collect,plan,prepare,decode}=require('../../scripts/publish_skew.cjs');
const day='2026-12-18',expiry='2026-12-22',symbol='NIFTY',now=Date.parse(day+'T15:00:00+05:30');
const clock=session(now),start=clock.open, at=start+18000;
clock.reference={day,ids:Object.fromEntries([9800,9900,10000,10100,10200].flatMap((k,i)=>[
  ['NSE_FO|1'+i,[symbol,expiry,k,'CE']],['NSE_FO|2'+i,[symbol,expiry,k,'PE']]
]))};
const {due,overdue,reportAge}=require('../../scripts/publish_skew.cjs');
const {readerForm}=require('../../scripts/publish_skew.cjs');
const isolatedReader={VL_DRIVE_MODE:'isolated',VL_ARCHIVE_READER:JSON.stringify({
  role:'reader',client_id:'fixture',client_secret:'dummy',refresh_token:'fake'
})};
assert.equal(readerForm(isolatedReader).form.get('scope'),'https://www.googleapis.com/auth/drive.readonly');
for(const key of ['VL_ARCHIVE_WRITER','DHAN_DRIVE_CLIENT_ID','DHAN_DRIVE_CLIENT_SECRET','DHAN_DRIVE_REFRESH_TOKEN'])
  assert.throws(()=>readerForm({...isolatedReader,[key]:'unexpected'}),/mixed reader mode/);
assert.throws(()=>readerForm({...isolatedReader,VL_DRIVE_MODE:''}),/mixed reader mode/);
const period=360000,first=start+120000;
function job(id,time,event='schedule',conclusion=null){
  return {id,run_number:id,event,created_at:new Date(time).toISOString(),conclusion};
}
const eligible=(when,runs,attempt=1)=>due(session(when),{workflow_runs:runs},runs[0].id,runs[0].event,attempt);
for(let i=0;i<68;i++){
  const t=first+i*period, backup=job(1,t,'workflow_run','success'), normal=job(2,t+5000);
  assert(eligible(t+6000,[backup]));
  assert(!eligible(t+6000,[normal,backup]));
  assert(!eligible(t+6000,[normal,{...backup,conclusion:'failure'}]));
  assert(eligible(t+6000,[normal,{...backup,conclusion:'skipped'}]));
  assert(!eligible(t+6000,[normal],2));
  assert(!eligible(t+period,[normal]));
  assert(!eligible(t+6000,[job(3,t+6000,'workflow_run'),normal]));
  assert(eligible(t+6000,[normal,job(1,t-1)]));
}
for(const t of [first-1,first+68*period])assert(!eligible(t,[job(1,t)]));
assert.throws(()=>due(clock,{workflow_runs:[]},1,'schedule',1),/missing run/);
assert(overdue(clock,null));
const sample=at=>({schema:1,broker:'Upstox',day,blocks:[[symbol,Math.floor(at/60000)*60000,[[expiry,at,10000,false,[10,11,12,13,14]]]]]});
const all=at=>({...sample(at),blocks:['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']
  .map(s=>[s,...sample(at).blocks[0].slice(1)])});
assert(overdue(clock,sample(now-1000)));
assert(!overdue(clock,all(now-period+1)));
assert(overdue(clock,all(now-period)));
const mixed=all(now-1000);
mixed.blocks[0]=sample(now-period).blocks[0];
mixed.blocks[1][2]=[];
assert(overdue(clock,mixed));
const ages=reportAge(clock,mixed);
assert.deepEqual(ages.map(a=>a.seconds),[360,null,1,1,1]);
assert.deepEqual(ages.map(a=>a.late),[true,true,false,false,false]);
mixed.blocks.unshift(sample(now-1000).blocks[0]);
assert.equal(reportAge(clock,mixed)[0].seconds,1);
assert.throws(()=>overdue(clock,all(now+1)));
console.log('68 shared slots, overlapping triggers, missed starts, failed attempts and six-minute freshness verified.');
function fixture(change=()=>{}){
  const grid=[9800,9900,10000,10100,10200].map((k,i)=>({
    expiry,strike_price:k,underlying_key:'NSE_INDEX|Nifty 50',underlying_spot_price:10000,
    call_options:{instrument_key:'NSE_FO|1'+i,option_greeks:{iv:[17,16,12,11,13][i],delta:[.9,.75,.5,.25,.10][i]}},
    put_options:{instrument_key:'NSE_FO|2'+i,option_greeks:{iv:[16,14,14,12,9][i],delta:[-.10,-.25,-.5,-.75,-.9][i]}}
  }));
  const entry={kind:'chain',symbol,expiry,minute:start,offset:0,requested_ms:at-20,received_ms:at};
  const header={schema:1,broker:'Upstox',via:'Cloudflare',day,symbol,times:[start,start+60000],dates:[expiry],entries:[entry]};
  change(grid,header);
  const body=z.gzipSync(JSON.stringify(grid));
  entry.size=body.length;
  const raw=Buffer.concat([Buffer.from(JSON.stringify(header)+'\n'),body]);
  const digest=crypto.createHash('sha256').update(raw).digest('hex');
  const file={name:day+'-'+symbol+'-0915-'+digest+'.vl1',id:'fixture',size:raw.length,sha256Checksum:digest,ownedByMe:true,shared:false,trashed:false};
  return {raw,file,summary:()=>unpack(raw,{symbol,start,digest,size:raw.length},clock)};
}
(async()=>{
  const {file,raw}=fixture();
  const data=await collect([file],clock,null,async()=>raw);
  assert.deepEqual(data.blocks,[[symbol,start,[[expiry,at,10000,false,[16,14,13,11,13]]]]]);
  assert.equal(await collect([file],clock,data,async()=>assert.fail('reread')),null);
  assert.equal(fixture(g=>{g[2].put_options=null}).summary()[2].length,0);
  assert.equal(fixture(g=>{[g[2].call_options,g[3].call_options]=[g[3].call_options,g[2].call_options]}).summary()[2].length,0);
  assert.equal(fixture(g=>{g.splice(0,g.length,g[1],g[3])}).summary()[2].length,0);
  assert.throws(()=>unpack(raw,{symbol,start,digest:file.sha256Checksum,size:raw.length},
    {...clock,reference:{...clock.reference,day:'2026-12-19'}}),/option directory/);
  const delayed=unpack(raw,{symbol,start,digest:file.sha256Checksum,size:raw.length},
    {...clock,reference:{...clock.reference,day:'2026-12-17'}});
  assert.deepEqual(delayed,data.blocks[0]);
  assert.equal(fixture(g=>{g[0].put_options=null}).summary()[2][0][4][0],null);
  for(const change of [
    (g,h)=>h.broker='Nubra',(g,h)=>h.entries[0].received_ms=start+60000,
    (g,h)=>h.entries[0].offset=1,(g,h)=>h.day='2026-12-17',
    g=>g[2].strike_price=g[1].strike_price,g=>g[2].expiry=day,g=>g[0].underlying_key='BSE_INDEX|SENSEX',
    g=>g[1].call_options.instrument_key=g[2].call_options.instrument_key
  ])assert.throws(fixture(change).summary);
  const twin={...file,id:'alternate'};
  assert.equal(plan([file,file,twin],clock,null).pending.length,1);
  const fetched=[];
  assert.deepEqual(await collect([file,twin],clock,null,async f=>{
    fetched.push(f.id);
    if(f.id===twin.id)throw Object.assign(new Error('missing'),{status:404});
    return raw;
  }),data);
  assert.deepEqual(fetched,['alternate','fixture']);
  for(const change of [{shared:true},{trashed:true},{ownedByMe:false},{size:raw.length+1},{sha256Checksum:'0'.repeat(64)}])
    assert.throws(()=>plan([file,{...twin,...change}],clock,null));
  await assert.rejects(collect([file,twin],clock,null,async f=>f.id===twin.id?Buffer.alloc(raw.length):raw),/digest/);
  await assert.rejects(collect([file,twin],clock,null,async f=>{
    assert.equal(f.id,twin.id);throw Object.assign(new Error('throttled'),{status:429});
  }),/throttled/);
  assert.throws(()=>plan([{...file,shared:true}],clock,null));
  await assert.rejects(collect([file],clock,null,async()=>Buffer.alloc(raw.length)),/digest/);
  const {digest,parts}=prepare(data,null);
  assert.deepEqual(decode(digest,parts,clock),{base:null,data});
  assert.throws(()=>decode('bad',parts,clock));
  for(const bad of [{...data,extra:'forbidden'},{...data,blocks:[...data.blocks,...data.blocks]},
    {...data,day:'2026-12-15'},{...data,blocks:[[symbol,start,[[expiry,now+1,10000,false,[1,2,3,4,5]]]]]}]){
    const p=prepare(bad,null);
    assert.throws(()=>decode(p.digest,p.parts,clock));
  }
  const live=Array.from({length:196},(_,i)=>({...file,name:file.name.replace('0915',new Date(start+120000*i+19800000).toISOString().slice(11,16).replace(':',''))}));
  assert(plan(live,clock,null).pending.length<=47);
  const queue=['1331','1333','1335','1337'].map(hhmm=>{
    const delta=Date.parse(day+'T13:'+hhmm.slice(2)+':00+05:30')-start;
    const part=fixture((g,h)=>{
      h.times=h.times.map(t=>t+delta);
      for(const key of ['minute','requested_ms','received_ms'])h.entries[0][key]+=delta;
    });
    return {file:{...part.file,id:hhmm,name:part.file.name.replace('0915',hhmm)},raw:part.raw};
  });
  const listing=queue.map(f=>f.file), media=f=>queue.find(p=>f.id===p.file.id).raw;
  assert.equal((await collect(listing,clock,null,media)).blocks.length,4);
  let calls=0;
  await assert.rejects(collect(listing,clock,null,async f=>{
    if(++calls===1)throw Object.assign(new Error('throttled'),{status:429});
    await new Promise(resolve=>setImmediate(resolve));
    return media(f);
  }),/throttled/);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,3,'no new media work after one lane fails');
  assert.equal(session(Date.parse('2026-12-20T15:00:00+05:30')),null);
  console.log('Minute archive checks passed for identity, gaps, digest, clocks, incremental reads and restricted output.');
})().catch(e=>{console.error(e);process.exitCode=1});
