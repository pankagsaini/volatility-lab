'use strict';
const assert=require('node:assert/strict'),z=require('node:zlib'),crypto=require('node:crypto');
const {session,unpack,collect,plan,prepare,decode}=require('../../scripts/publish_skew.cjs');
const day='2026-12-18',expiry='2026-12-22',symbol='NIFTY',now=Date.parse(day+'T15:00:00+05:30');
const clock=session(now),start=clock.open, at=start+18000;
function fixture(change=()=>{}){
  const grid=[9800,9900,10000,10100,10200].map((k,i)=>({
    expiry,strike_price:k,underlying_key:'NSE_INDEX|Nifty 50',underlying_spot_price:10000,
    call_options:{instrument_key:'c'+i,option_greeks:{iv:[17,16,12,11,13][i],delta:[.9,.75,.5,.25,.10][i]}},
    put_options:{instrument_key:'p'+i,option_greeks:{iv:[16,14,14,12,9][i],delta:[-.10,-.25,-.5,-.75,-.9][i]}}
  }));
  const entry={kind:'chain',symbol,expiry,minute:start,offset:0,requested_ms:at-20,received_ms:at};
  const header={schema:1,broker:'Upstox',via:'Cloudflare',day,symbol,times:[start,start+60000],dates:[expiry],entries:[entry]};
  change(grid,header);
  const body=z.gzipSync(JSON.stringify(grid));
  entry.size=body.length;
  const raw=Buffer.concat([Buffer.from(JSON.stringify(header)+'\n'),body]);
  const digest=crypto.createHash('sha256').update(raw).digest('hex');
  const file={name:day+'-'+symbol+'-0915-'+digest+'.vl1',id:'fixture',size:raw.length,sha256Checksum:digest,ownedByMe:true,shared:false};
  return {raw,file,summary:()=>unpack(raw,{symbol,start,digest,size:raw.length},clock)};
}
(async()=>{
  const {file,raw}=fixture();
  const data=await collect([file],clock,null,async()=>raw);
  assert.deepEqual(data.blocks,[[symbol,start,[[expiry,at,10000,false,[16,14,13,11,13]]]]]);
  assert.equal(await collect([file],clock,data,async()=>assert.fail('reread')),null);
  assert.equal(fixture(g=>{g[2].put_options=null}).summary()[2].length,0);
  assert.equal(fixture(g=>{g[0].put_options=null}).summary()[2][0][4][0],null);
  for(const change of [
    (g,h)=>h.broker='Nubra',(g,h)=>h.entries[0].received_ms=start+60000,
    (g,h)=>h.entries[0].offset=1,(g,h)=>h.day='2026-12-17',
    g=>g[2].strike_price=g[1].strike_price,g=>g[2].expiry=day,g=>g[0].underlying_key='BSE_INDEX|SENSEX',
    g=>g[1].call_options.instrument_key=g[2].call_options.instrument_key
  ])assert.throws(fixture(change).summary);
  assert.throws(()=>plan([file,file],clock,null));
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
  assert.equal(session(Date.parse('2026-12-20T15:00:00+05:30')),null);
  console.log('Minute archive checks passed for identity, gaps, digest, clocks, incremental reads and restricted output.');
})().catch(e=>{console.error(e);process.exitCode=1});
