import {strict as assert} from 'node:assert';
import worker,{target,project,publish,refresh,names} from '../../operations/desk-reader/publisher.mjs';

const slot=Date.parse('2026-12-18T09:20:00+05:30');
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
    assert.deepEqual(Object.keys(JSON.parse(opts.body).manifest),names.map(s=>'/v1/'+s));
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
  assert.ok(meta.assets.config._headers.includes('Access-Control-Allow-Origin: https://volatilitylab.in'));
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
