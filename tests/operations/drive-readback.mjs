// Isolated fault injection. The default transport is never used.
import assert from 'node:assert/strict';
import {createHash,randomBytes} from 'node:crypto';
import {fixture} from './retention-fixture.mjs';
import {database} from './retention-db.mjs';
import {readback,readMedia} from '../../operations/d1-continuity/readback.mjs';
import {cron,maintain,confirmArchive} from '../../operations/eod-retention/worker.mjs';
const day='2026-12-17',t=Date.parse('2026-12-23T00:30:00+05:30');
const secret=JSON.stringify({folder:'fixture_folder_1'});
const fileStatus={ownedByMe:true,trashed:false,shared:false};
const account=()=>Response.json({scope:'https://www.googleapis.com/auth/drive.file',access_token:'test'});
const sha=b=>createHash('sha256').update(b).digest('hex');

export function driveService(files,fault=''){
  const calls=[],now=()=>t+2;
  const ids=new Map();
  let transientHit=false;
  const fetch=async(url,init)=>{
    assert.equal(init.redirect,'manual');
    assert.equal(init.cache,'no-store');
    const u=new URL(url);
    calls.push(u.pathname);
    if(u.hostname==='oauth2.googleapis.com')return account();
    assert.equal(u.hostname,'www.googleapis.com');
    assert.equal(init.headers.Authorization,'Bearer test');
    assert(!init.method || init.method==='GET');
    if(u.pathname.endsWith('fixture_folder_1'))return Response.json({...fileStatus,
      trashed:fault==='unknownFolder'?undefined:fault==='nullFolder'?null:fault==='trashedFolder',
      appProperties:{lab:'vl-d1-v1'}});
    if(u.searchParams.has('q')){
      const items=[];
      for(const [,name] of u.searchParams.get('q').matchAll(/name = '([^']+)'/g)){
        const bytes=files.get(name);
        if(!bytes)continue;
        const id='file_'+items.length;
        ids.set(id,bytes);
        items.push({id,name,...fileStatus,size:String(bytes.length),sha256Checksum:sha(bytes)});
      }
      if(fault==='shared')items[1].shared=true;
      if(fault==='duplicate'||fault==='conflict')items.push({...items[1],id:'twin',shared:fault==='conflict'});
      if(fault==='mismatch')items[1].size='1';
      if(fault==='empty')items.length=0;
      return Response.json({files:items,incompleteSearch:fault==='incomplete',nextPageToken:fault==='more'?'page':undefined});
    }
    assert.equal(u.searchParams.get('alt'),'media');
    const id=u.pathname.split('/').at(-1);
    const body=ids.get(id);
    if(fault==='throttle')return new Response(null,{status:429});
    if(fault==='transient_429' && id==='file_1' && !transientHit){
      transientHit=true;
      return new Response(null,{status:429});
    }
    if(id==='file_1'){
      if(fault==='gone')return new Response(null,{status:404});
      if(fault==='short')return new Response(body.subarray(1));
      if(fault==='overflow')return new Response(Buffer.concat([body,body]));
      if(fault==='mediaBad')return new Response(Buffer.alloc(body.length));
      if(fault==='redirect')return new Response(null,{status:302});
    }
    return new Response(body,{headers:{'Content-Length':String(body.length)}});
  };
  return {calls,async verify(bundle){
    const proof=await readback(secret,bundle,(...args)=>readMedia(...args,now,fetch),now,fetch);
    if(fault==='stale')proof.t-=60000;
    if(fault==='wrongTick')proof.at=t+60000;
    if(fault==='future')proof.at=t+3;
    if(fault==='beforeRequest')proof.at=t+1;
    if(fault==='fractional')proof.at=t+1.5;
    if(fault==='replay')proof.nonce=crypto.randomUUID();
    if(fault==='swapped')proof.hashes.reverse();
    if(fault==='incompleteProof')proof.hashes.pop();
    if(fault==='wrongGroup')proof.symbol='SENSEX';
    return proof;
  }};
}

// Node test doubles reproduce the workerd stream contract. Buffers here
// are synthetic and the transport is always injected.
async function nativeStreams(){
  const original=globalThis.FixedLengthStream,origDigest=crypto.DigestStream;
  let native=0;
  try{
    globalThis.FixedLengthStream=class extends TransformStream{
      constructor(size){
        let seen=0;
        super({transform(chunk,controller){
          seen+=chunk.length;
          if(seen>size)throw Error('overflow');
          controller.enqueue(chunk);
        },flush(){if(seen!==size)throw Error('short');}});
      }
    };
    crypto.DigestStream=class extends WritableStream{
      constructor(algorithm){
        assert.equal(algorithm,'SHA-256');
        const hash=createHash('sha256');
        let finish;
        const digest=new Promise(resolve=>{finish=resolve;});
        super({write:chunk=>hash.update(chunk),close:()=>finish(hash.digest())});
        this.digest=digest;
        native++;
      }
    };
    const body=randomBytes(65537),file={size:body.length,hash:sha(body)};
    const get=(b,now=()=>t)=>readMedia('test','file',file,t,now,async()=>new Response(
      new ReadableStream({start(c){c.enqueue(b.slice(0,10));c.enqueue(b.slice(10));c.close();}})));
    assert.equal(await get(body),file.hash);
    await assert.rejects(get(body.slice(1)),/short/);
    await assert.rejects(get(Buffer.concat([body,body])),/overflow/);
    await assert.rejects(get(Buffer.alloc(body.length)),/readback_checksum/);
    let calls=0;
    await assert.rejects(get(body,()=>++calls>2?t+45000:t),/readback_deadline/);
    assert.equal(native,5);
  }finally{
    if(original)globalThis.FixedLengthStream=original;else delete globalThis.FixedLengthStream;
    if(origDigest)crypto.DigestStream=origDigest;else delete crypto.DigestStream;
  }
}

export async function testReadback(){
  await nativeStreams();
  const faults=['intact','lost_part','lost_manifest','bad_part','missing','mediaBad','shared','mismatch',
    'empty','duplicate','conflict','gone','short','overflow','redirect','throttle','more','incomplete','stale',
    'unknownFolder','nullFolder','trashedFolder','wrongTick','future','beforeRequest','fractional','swapped','incompleteProof','wrongGroup','replay'];
  for(const fault of faults){
    const f=await fixture('NIFTY',4,9,32);
    const db=database(f.meta),stage=database(f.stage,true);
    const service=driveService(f.files,fault);
    const env={MODE:'cleanup',NIFTY:db,EOD_NIFTY:stage,ARCHIVE_READBACK:fault==='missing'?undefined:service};
    try{
      assert((await f.run()).snapshotMatch);
      const iv=f.meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all();
      if(fault==='lost_part')f.files.delete(f.parts[0].name);
      if(fault==='lost_manifest')f.files.delete([...f.files.keys()].find(k=>k.endsWith('.json')));
      if(fault==='bad_part')f.files.get(f.parts[0].name)[0]^=1;
      const healthy=fault==='intact'||fault==='duplicate';
      const result=await maintain(env,{scheduledTime:t,cron},t+2);
      assert.equal(result,healthy?'checked':'archive hold',fault);
      assert.equal(stage.writes,healthy?76:0,fault);
      assert.deepEqual(f.meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all(),iv);
      assert(service.calls.length<=6);
      if(healthy)assert.equal(service.calls.length,6);
      // A failed segment is retained without poisoning the next symbol's cursor.
      const control=JSON.parse(f.meta.prepare('SELECT data FROM daily WHERE id=?').get('retention/v2/'+day+'/0').data);
      assert(control.confirmed && control.next===1 && control.status===result);
      assert.equal(Object.hasOwn(control.proofs,'NIFTY'),!healthy);
      assert.deepEqual(control.holds,healthy?undefined:{NIFTY:[0]});
    }finally{f.close();}
  }

  // A single transient 429 retries once within the deadline without weakening verification.
  {
    const f=await fixture('NIFTY',4,9,32);
    const db=database(f.meta),stage=database(f.stage,true);
    const service=driveService(f.files,'transient_429');
    const env={MODE:'cleanup',NIFTY:db,EOD_NIFTY:stage,ARCHIVE_READBACK:service};
    try{
      assert((await f.run()).snapshotMatch);
      assert.equal(await maintain(env,{scheduledTime:t,cron},t+2),'checked');
      assert.equal(stage.writes,76);
      assert.equal(service.calls.length,7);
      const control=JSON.parse(f.meta.prepare('SELECT data FROM daily WHERE id=?').get('retention/v2/'+day+'/0').data);
      assert(!Object.hasOwn(control.proofs,'NIFTY'));
    }finally{f.close();}
  }

  // No D1 access. Exercise the largest possible sealed payload as a separate digest.
  const bytes=randomBytes(4899999),file={size:bytes.length,hash:sha(bytes)};
  assert.equal(await readMedia('fake','id',file,t,()=>t,async()=>new Response(bytes)),file.hash);
  const f=await fixture('BANKNIFTY',6,3,100),service=driveService(f.files);
  try{
    const receipt=JSON.parse(f.meta.prepare('SELECT data FROM daily WHERE id=?').get('d1-export/v1/'+day).data).receipt;
    const job={symbol:'BANKNIFTY',t},parts=f.parts.map(file=>({file}));
    assert(await confirmArchive(service,job,receipt,parts,()=>t+2));
    assert.equal(service.calls.length,7);
    assert.equal(await confirmArchive(service,job,receipt,parts,()=>t+45000),null);
    assert.equal(await confirmArchive(service,job,receipt,[...parts,parts[0]],()=>t+2),null);
    assert.equal(await confirmArchive(service,{...job,symbol:'NIFTY'},receipt,parts,()=>t+2),null);
    assert.equal(service.calls.length,7);
  }finally{f.close();}
  console.log('Drive readback passed',faults.length,'maintenance cases, full-size digest and 6/7 request bounds');
}
