import {strict as assert} from 'node:assert';
import {checkGroup} from '../../scripts/check_static_feed.cjs';
import worker,{target,project,publish,refresh,names} from '../../operations/desk-reader/publisher.mjs';

const slot=Date.parse('2026-12-18T09:20:00+05:30');
// Exercise the same public read path the health job uses, entirely offline.
{
  const context={due:{NFO:slot,BFO:slot},listing:{}};
  const view=t=>new Date(t).toISOString();
  const keys={NIFTY:'NSE_INDEX|Nifty 50',BANKNIFTY:'NSE_INDEX|Nifty Bank',
    SENSEX:'BSE_INDEX|SENSEX',FINNIFTY:'NSE_INDEX|Nifty Fin Service',MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const expiry='2026-12-29';
  for(const s of Object.keys(keys))context.listing[s]={contracts:{[expiry]:{lot_size:10,weekly:false}}};
  const serve=(corrupt=()=>{},cors='https://volatilitylab.in',status=200)=>async (url,opts)=>{
    const symbol=url.split('/').at(-1),k=keys[symbol],t=view(slot+30000);
    assert.equal(opts.headers.Origin,'https://volatilitylab.in');
    assert.equal(opts.credentials,'omit');
    const start=slot-300000,end=slot+60000;
    const row={schema:1,via:'Cloudflare',symbol,day:'2026-12-18',slot,session:{start,end,windows:[{start,end}]},
      expiries:[expiry],futures:[],quotes:{retrieved_at:t,data:{[k]:{instrument_token:k,timestamp:t,last_price:100}}},
      records:[{label:symbol+'|'+expiry,retrieved_at:t,chain_retrieved_at:t,data:[{expiry,underlying_key:k}]}]};
    corrupt(row);
    return new Response(JSON.stringify(row),{status,headers:{'Access-Control-Allow-Origin':cors}});
  };
  for(const group of ['primary','secondary']){
    const validate=get=>checkGroup(group,context,get,()=>slot+55000);
    assert.equal(await validate(serve()),'ok');
    await assert.rejects(validate(serve(undefined,'*',503)), /HTTP 503/);
    for(const bad of [serve(undefined,'https://example.invalid'),
      serve(r=>{r.slot-=180000}),serve(r=>{r.symbol='wrong'}),serve(r=>{r.records=[]}),
      serve(r=>{r.records[0].chain_retrieved_at=view(slot-1000)})])await assert.rejects(validate(bad));
    await assert.rejects(checkGroup(group,context,serve(),()=>slot+180000));
    for(const mode of ['boundary','late','permanent','dual','missingIV','zeroIV','duplicate','valid']){
      const count=group==='primary'?2:3;
      const measured={...context,backup:{[group]:mode!=='dual'},verifyPairs:true};
      let calls=0, pauses=0, now=slot+62000;
      const read=serve(row=>{
        const attempt=Math.floor(calls/count);
        const first=calls++%count===0;
        const leg=(id,iv)=>({instrument_key:id,option_greeks:{iv}});
        Object.assign(row.records[0].data[0],{strike_price:100,underlying_spot_price:100,
          call_options:leg('call',13),put_options:leg(mode==='duplicate'?'call':'put',
            mode==='missingIV'?undefined:mode==='zeroIV'?0:16)});
        if(!attempt && first && ['dual','boundary'].includes(mode))row.slot-=60000;
        if((mode==='late'&&!attempt)||mode==='permanent')row.slot-=180000;
      });
      const result=checkGroup(group,measured,read,()=>now,async delay=>{pauses++;now+=delay;});
      if(['late','valid','boundary'].includes(mode))assert.equal(await result,'ok');
      else await assert.rejects(result,mode==='dual'?/mixed/:mode==='permanent'?/overdue/:/IV/);
      assert.equal(pauses,Number(['boundary','late','permanent'].includes(mode)));
      assert.equal(calls,(1+pauses)*count);
    }
    if(group==='secondary') for(const mode of ['verified','put only','both','slot','expiry','strike','ids','mask','no book',
        'no other pair','volume','ltp','incomplete','other index','repeated ID','stale book']) {
      const proof={slot,expiry,strike:100,keys:['NSE_FO|1','NSE_FO|2'],missing:[true,false]};
      if(mode==='slot')proof.slot-=60000;
      if(mode==='expiry')proof.expiry='2027-01-25';
      if(mode==='strike')proof.strike=150;
      if(mode==='ids')proof.keys[0]='NSE_FO|11';
      if(mode==='mask'||mode==='put only')proof.missing.reverse();
      if(mode==='both')proof.missing[1]=true;
      const read=serve(row=>{
        const leg=(id,iv)=>({instrument_key:'NSE_FO|'+id,option_greeks:{iv}});
        const data=row.records[0].data;
        Object.assign(data[0],{strike_price:100,underlying_spot_price:100,call_options:leg(1,14),put_options:leg(2,15)});
        if(row.symbol!=='FINNIFTY'){
          if(mode==='other index'&&row.symbol==='MIDCPNIFTY')data[0].put_options.option_greeks.iv=0;
          return;
        }
        if(mode!=='put only')data[0].call_options.option_greeks.iv=0;
        data[0].call_options.market_data={ltp:mode==='ltp'?13:0,volume:mode==='volume'?60:mode==='incomplete'?null:0};
        if(mode!=='no book')data[0].put_options.market_data={bid_price:11,ask_price:12,bid_qty:60,ask_qty:60,
          quote_timestamp:view(slot+(mode==='stale book'?-7000:1000)),quote_source:'Upstox /v2/market-quote/quotes'};
        if(mode==='both'||mode==='put only'){
          data[0].put_options.option_greeks.iv=0;
          Object.assign(data[0].put_options.market_data,{volume:0,ltp:0});
        }
        data.push({...data[0],strike_price:150,call_options:leg(mode==='repeated ID'?1:3,mode==='no other pair'?0:15),
          put_options:leg(4,14)});
      });
      const r=checkGroup(group,{...context,noTrade:proof,verifyPairs:true},read,()=>slot+55000);
      if(['verified','put only','both'].includes(mode))assert.equal(await r,'untraded');
      else await assert.rejects(r,/IV/,mode);
    }
    for(const mode of ['recovered','repeated','rollback','invalid','far','aborted','tooSlow']){
      let calls=0,waits=0,now=slot+55000;
      const count=group==='primary'?2:3;
      const get=serve(row=>{
        const attempt=Math.floor(calls/count);
        if(mode==='tooSlow' && !calls)now+=8000;
        if(mode==='aborted' && !calls)throw Error('transport');
        const first=(calls++%count)===0;
        if((first && (!attempt||mode==='repeated')) || (attempt && mode==='rollback'))
          row.slot-=mode==='far'?120000:60000;
        if(attempt && mode==='invalid')row.records=[];
      });
      const work=checkGroup(group,context,get,()=>now,async delay=>{
        assert.equal(delay,5100);waits++;now+=delay;
      });
      if(mode==='recovered')assert.equal(await work,'ok');
      else await assert.rejects(work);
      const retry=!['aborted','far','tooSlow'].includes(mode);
      assert.equal(waits,Number(retry));
      if(mode!=='aborted')assert.equal(calls,count*(1+Number(retry)));
    }
  }
}
const make=(symbol,t=slot,end=slot+60000)=>JSON.stringify({
  schema:1,via:'Cloudflare',symbol,day:'2026-12-18',slot:t,
  session:{start:slot-300000,end,windows:[]},records:[{chain_retrieved_at:'original',data:[{iv:null}]}]});
let reads=0;
const reader=fn=>({fetch:async(url,opts)=>{
  reads++;
  const key=url.split('/').at(-1);
  assert.equal(url,'https://reader.internal/v1/'+key);
  assert.equal(opts.redirect,'manual');
  return new Response(fn(key),{headers:{'content-type':'application/json'}});
}});
const env={READER:reader(s=>make(s)),STATIC_EDITOR:'test-only',ACCOUNT:'0'.repeat(32)};
const files=await Promise.all(names.map(s=>project(env.READER,s,slot)));
for(const f of files)assert.equal(new TextDecoder().decode(f.bytes),make(f.symbol));
assert.equal(worker.fetch,undefined);
assert.equal(await project(env.READER,names[0],slot+60000),null);
assert.equal(await project(env.READER,names[0],slot+86400000,true),null);
const last=reader(s=>make(s,slot,slot));
assert.equal(await project(last,names[0],slot+86400000),null);
assert.equal((await project(last,names[0],slot+86400000,true)).slot,slot);
for(const invalid of [()=>make('OTHER'),s=>make(s,slot+60000),s=>make(s).replace('Cloudflare','Google'),s=>make(s).replace('2026-12-18','2026-12-19')])
  await assert.rejects(project(reader(invalid),'NIFTY',slot));
let commits=0;
reads=0;
assert.equal(await refresh(env,slot,false,async(e,f,t)=>{
  commits++;
  assert.deepEqual(f,files);
  return t;
}),slot);
assert.equal(reads,5);
assert.equal(commits,1);
// One previously delayed book arrived at +48.224s after a +44.258s read.
// The four good files and the original receipt clocks must survive the retry.
{
  const trial=async(mode,delayed='BANKNIFTY')=>{
    let now=slot+(mode==='lateStart'?51000:44258),waits=0,committed=0;
    const seen=[];
    const source={fetch:async url=>{
      const s=url.split('/').at(-1);
      seen.push(s);
      if(mode==='other' && s==='NIFTY')return new Response(null,{status:429});
      if(mode==='transport' && s==='NIFTY')throw Error('reader 503');
      if(mode==='double' && s==='NIFTY')return new Response(null,{status:503});
      const again=seen.length===6;
      if(s===delayed && (now<slot+48224||mode==='lateStart'||mode==='persistent'))
        return new Response(null,{status:503});
      if(again && mode==='lateFinish')now=slot+55000;
      let data=make(s);
      if(again && mode==='identity')data=make('NIFTY');
      if(again && mode==='wrongSlot')data=make(s,slot-60000,slot-60000);
      if(mode==='oldPeer' && s==='NIFTY')data=make(s,slot-60000,slot-60000);
      if(mode==='stalePeer' && s==='NIFTY')data=make(s,slot-60000);
      return new Response(data,{headers:{'content-type':'application/json'}});
    }};
    const commit=async(e,f,t)=>{
      committed++;assert.equal(t,slot);assert.deepEqual(f,files);
      if(mode==='upload')throw Error('upload 503');
      return t;
    };
    const work=refresh({...env,READER:source},slot,mode==='seed',commit,project,
      ()=>now,async ms=>{waits++;now+=ms;if(mode==='lateWake')now=slot+52000;});
    if(mode==='success')assert.equal(await work,slot);
    else await assert.rejects(work,mode==='upload'?/upload 503/:/reader|provenance/);
    const repeated=['success','persistent','lateFinish','identity','wrongSlot','upload'].includes(mode);
    assert.deepEqual(seen,repeated?[...names,delayed]:names);
    assert.equal(waits,repeated||mode==='lateWake'?1:0);
    assert.equal(committed,['success','upload'].includes(mode)?1:0);
  };
  for(const s of names)await trial('success',s);
  for(const mode of ['lateStart','lateWake','lateFinish','seed','double','other','transport',
    'oldPeer','stalePeer','persistent','identity','wrongSlot','upload'])await trial(mode);
}
// Exercise the scheduled path with real projection and mock private loopbacks.
{
  const originalNow=Date.now,previousFetch=globalThis.fetch;
  let calls=0,skipped=false;
  try{
    Date.now=()=>slot+46000;
    const ctx={exports:{
      Projection:{read:async(s,t,seed)=>{
        assert.equal(t,slot);
        assert.equal(seed,false);
        calls++;
        return project(env.READER,s,t,seed);
      }},
      AssetUpload:{send:()=>assert.fail('no upload without an accepted manifest')}
    }};
    globalThis.fetch=async()=>Response.json({success:false},{status:429});
    await assert.rejects(worker.scheduled({scheduledTime:slot,noRetry(){skipped=true;}},env,ctx),/manifest 429/);
    assert.equal(calls,5);
    assert.ok(skipped);
    Date.now=()=>slot+56000;
    await assert.rejects(worker.scheduled({scheduledTime:slot,noRetry(){}},env,ctx),/late trigger/);
    assert.equal(calls,5);
  }finally{Date.now=originalNow;globalThis.fetch=previousFetch;}
}
assert.equal(await refresh(env,slot+60000,false,()=>assert.fail('stale commit')),null);
const phase=()=>slot+47000;
for(const broken of [files.slice(1),files.toReversed(),files.map((f,i)=>i?f:null),files.map((f,i)=>i?f:{...f,slot:slot-60000})])
  await assert.rejects(publish(env,broken,slot,()=>assert.fail('network'),phase),/incomplete/);
const attempted=[];
async function stub(url,opts){
  attempted.push(url);
  assert.equal(opts.redirect,'manual');
  const ok=result=>Response.json({success:true,result});
  if(url.endsWith('/assets-upload-session')){
    assert.equal(opts.headers.Authorization,'Bearer test-only');
    const manifest=JSON.parse(opts.body).manifest;
    assert.deepEqual(Object.keys(manifest),['/v1/','/github/v1/'].flatMap(prefix=>names.map(s=>prefix+s)));
    for(const s of names)assert.deepEqual(manifest['/v1/'+s],manifest['/github/v1/'+s]);
    assert.equal(new Set(Object.values(manifest).map(f=>f.hash)).size,5);
    return ok({jwt:'upload-only',buckets:[files.slice(0,2).map(f=>f.hash),files.slice(2).map(f=>f.hash)]});
  }
  if(url.endsWith('/assets/upload?base64=true')){
    assert.equal(opts.headers.Authorization,'Bearer upload-only');
    for(const [hash,file] of opts.body.entries()){
      const original=files.find(f=>f.hash===hash);
      assert.equal(file.type,'application/json');
      assert.equal(Buffer.from(await file.text(),'base64').toString(),make(original.symbol));
    }
    return ok(attempted.length===3?{jwt:'finished'}:{});
  }
  assert.ok(url.endsWith('/scripts/'+target));
  assert.equal(opts.method,'PUT');
  assert.equal(opts.headers.Authorization,'Bearer test-only');
  const meta=JSON.parse(opts.body.get('metadata'));
  assert.deepEqual(Object.keys(meta).sort(),['assets','compatibility_date']);
  assert.equal(meta.assets.jwt,'finished');
  const rules=meta.assets.config._headers.trim().split(/\n(?=\/)/);
  assert.equal(rules.length,2);
  for(const [i,site] of ['https://volatilitylab.in','https://pankagsaini.github.io'].entries()){
    const rule=rules[i];
    assert.equal(rule.split('\n')[0],i?'/github/v1/*':'/v1/*');
    assert.deepEqual(rule.split('\n').filter(l=>l.includes('Allow-Origin')),['  Access-Control-Allow-Origin: '+site]);
    assert.ok(!rule.includes('Allow-Credentials'));
  }
  return ok({id:target,has_assets:true,has_modules:false});
}
assert.equal(await publish(env,files,slot,stub,phase),slot);
assert.equal(attempted.length,4);
await assert.rejects(publish(env,files,slot,stub,()=>slot+70000),/late/);
for(const code of [401,403,429,500]){
  let count=0;
  await assert.rejects(publish(env,files,slot,async()=>{
    count++;
    return Response.json({success:false,errors:[{code:123,message:'sensitive'}]},{status:code});
  },phase),new RegExp('^Error: manifest '+code+' 123$'));
  assert.equal(count,1);
}
await assert.rejects(publish(env,files,slot,async()=>Response.json({success:true,result:{jwt:'a',buckets:[['outside']]}}),phase),/unknown asset/);
await assert.rejects(publish(env,files,slot,async url=>Response.json({success:true,result:url.endsWith('session')?{jwt:'a',buckets:[[files[0].hash]]}:{}}),phase),/missing receipt/);
assert.equal(attempted.length,4);
console.log('Static-only manifest, byte parity, clocks, private source, wrong symbol, quota errors and interrupted releases passed');

// A fresh browser on each hostname should use the corresponding five aliases.
// Never include credentials. Do not accept lookalike hosts as the free site.
{
  const vm=await import('node:vm'),fs=await import('node:fs');
  const src=fs.readFileSync(new URL('../../docs/scripts/d1-feed.js',import.meta.url),'utf8');
  for(const [origin,base] of [['https://volatilitylab.in','/v1/'],
    ['https://pankagsaini.github.io','/github/v1/'],['https://pankagsaini.github.io.invalid','/v1/']]){
    const calls=[];
    const client=vm.runInNewContext(src+'\n;D1Feed',{location:{origin},AbortSignal,
      fetch:async(url,opts)=>{calls.push([url,opts.credentials]);return {ok:false};}});
    for(const group of ['primary','secondary'])await client.latest(group,null,async()=>null);
    assert.deepEqual(calls,names.map(s=>[client.origin+base+s,'omit']));
  }
}
