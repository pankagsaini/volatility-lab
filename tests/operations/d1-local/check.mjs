// Isolated workerd + D1 emulation. No Wrangler login, remote bindings or original data.
import {strict as assert} from 'node:assert';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {build} from 'esbuild';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {fixture} from '../retention-fixture.mjs';
import {symbols,minute} from '../../../operations/d1-continuity/archive.mjs';
import {guardRow} from '../../../operations/eod-retention/guarded.mjs';

const bundle=await build({stdin:{contents:`
  import entry from './operations/eod-retention/entry.mjs';
  import {Maintenance as Lane,ArchiveProof as Proof} from './operations/eod-retention/entry.mjs';
  export class Maintenance extends Lane {
    async run(...args){
      try{return await super.run(...args);}
      catch(e){console.error('Lane refused',e.message,e.stack);throw e;}
    }
  }
  export class ArchiveProof extends Proof {
    async load(...args){return super.load(...args);}
    async compare(...args){
      try{return await super.compare(...args);}
      catch(e){console.error('Part refused',e.message,e.stack);throw e;}
    }
  }
  export default {async fetch(req,env,ctx){
    const scheduledTime=Number(new URL(req.url).pathname.slice(1));
    Date.now=()=>scheduledTime+200;
    await entry.scheduled({scheduledTime,cron:'* 19-22 * * *',noRetry(){}},env,ctx);
    return new Response('ok');
  }};`,resolveDir:process.cwd()},write:false,bundle:true,platform:'neutral',format:'esm',external:['node:*','cloudflare:*']});
const continuity=await build({stdin:{contents:`
  import {ArchiveReadback as Reader,Task as Digest} from './operations/d1-continuity/worker.mjs';
  export class ArchiveReadback extends Reader {
    async verify(bundle){Date.now=()=>bundle.t+200;return super.verify(bundle);}
  }
  export class Task extends Digest {
    async media(...args){Date.now=()=>args[3]+200;return super.media(...args);}
  }
  export default {fetch(){return new Response(null,{status:404})}};
`,resolveDir:process.cwd()},write:false,bundle:true,platform:'neutral',format:'esm',external:['node:*','cloudflare:*']});
const files=new Map(),media=new Map();
let requests=0;
async function drive(request){
  requests++;
  const url=new URL(request.url),attrs={shared:false,ownedByMe:true,trashed:false};
  if(url.hostname==='oauth2.googleapis.com')return Response.json({
    scope:'https://www.googleapis.com/auth/drive.file',access_token:'fixture'});
  assert.equal(url.hostname,'www.googleapis.com');
  assert.equal(request.method,'GET');
  assert.equal(request.headers.get('Authorization'),'Bearer fixture');
  if(url.pathname.endsWith('fixture_folder_1'))return Response.json({...attrs,appProperties:{lab:'vl-d1-v1'}});
  if(url.searchParams.has('q')){
    const matches=[];
    for(const [,name] of url.searchParams.get('q').matchAll(/name = '([^']+)'/g)){
      const body=files.get(name),id='file_'+media.size;
      media.set(id,body);
      matches.push({...attrs,id,name,size:String(body.length),sha256Checksum:createHash('sha256').update(body).digest('hex')});
    }
    return Response.json({files:matches,incompleteSearch:false});
  }
  assert.equal(url.searchParams.get('alt'),'media');
  return new Response(media.get(url.pathname.split('/').at(-1)));
}
const options={modules:true,compatibilityDate:'2026-12-01',compatibilityFlags:['nodejs_compat']};
const mf=new Miniflare(convertV4MiniflareOptions({workers:[
  {...options,name:'maintenance',script:bundle.outputFiles[0].text,bindings:{MODE:'cleanup'},
    d1Databases:symbols.flatMap(s=>[s,'EOD_'+s]),
    serviceBindings:{ARCHIVE_READBACK:{name:'continuity',entrypoint:'ArchiveReadback'}}},
  {...options,name:'continuity',script:continuity.outputFiles[0].text,
    bindings:{DRIVE:JSON.stringify({folder:'fixture_folder_1'})},outboundService:drive}
]}));
const night=Date.parse('2026-12-23T00:30:00+05:30'),day='2026-12-17';
const ddl=k=>readFileSync('operations/iv-backup/'+k+'.sql','utf8').replace(/--[^\r\n]*/g,'')
  .replace(/\s+/g,' ').split(';').filter(v=>v.trim());
const meta={},stage={};
async function copy(db,source,table,limit){
  const rows=source.prepare('SELECT * FROM '+table+' ORDER BY 1,2 LIMIT ?').all(limit);
  for(let i=0;i<rows.length;i+=20){
    await db.batch(rows.slice(i,i+20).map(row=>{
      const values=Object.values(row);
      return db.prepare('INSERT INTO '+table+' VALUES ('+values.map(()=>'?').join(',')+')').bind(
        ...values.map(v=>v instanceof Uint8Array?Uint8Array.from(v).buffer:v));
    }));
  }
}
const total=async db=>(await db.prepare('SELECT (SELECT count(*) FROM chains)+(SELECT count(*) FROM books) AS n').first()).n;
try{
  for(const s of symbols){
    const wide=['NIFTY','SENSEX'].includes(s),width=wide?9:3,n=12;
    const f=await fixture(s,480,width,wide?8192:1600);
    for(const file of f.parts.slice(0,6))files.set(file.name,f.files.get(file.name));
    for(const [name,body] of f.files)if(name.endsWith('.json'))files.set(name,body);
    const db=meta[s]=await mf.getD1Database(s,'maintenance'),cache=stage[s]=await mf.getD1Database('EOD_'+s,'maintenance');
    await db.batch(ddl('schema').map(q=>db.prepare(q)));
    await cache.batch(ddl('buffer').map(q=>cache.prepare(q)));
    await copy(db,f.meta,'daily',300);
    await copy(db,f.meta,'iv',n*2);
    await copy(cache,f.stage,'chains',n*width);
    await copy(cache,f.stage,'books',n*(width+1));
    f.close();
  }
  const probe=stage.NIFTY;
  const rows=(await probe.prepare('SELECT minute,expiry,symbol,requested_ms,received_ms,hex(payload) AS body FROM chains ORDER BY minute,expiry LIMIT 2').all()).results;
  const [first,second]=rows.map(r=>guardRow(probe,'chains',r,night));
  const changed=guardRow(probe,'chains',{...rows[1],received_ms:rows[1].received_ms+1},night)[0];
  const before=await total(probe);
  // Force an error after a real DELETE. The original key must still exist.
  await assert.rejects(probe.batch([...first,changed]));
  assert.equal(await total(probe),before);
  const verified=await probe.batch([first[0],second[0]]);
  assert(verified.every(x=>x.success && x.results[0].verified===1 && x.meta.rows_read<=1));
  for(let i=0;i<6;i++){
    const at=night+i*minute;
    requests=0;
    const response=await mf.dispatchFetch('https://local.invalid/'+at);
    const text=await response.text();
    if(text!=='ok')console.log('Schedule result',response.status,text.slice(0,300));
    for(const lane of [0,1]){
      const row=await meta.NIFTY.prepare('SELECT data FROM daily WHERE id=?').bind('retention/v2/'+day+'/'+lane).first();
      const state=JSON.parse(row.data);
      const {next,reads,writes,proofReads,locked}=state;
      console.log({i,lane,next,reads,writes,proofReads,locked});
      // The result must have received an independent, durable confirmation.
      // Reserve its fixed final write separately from the 78 measured writes.
      assert(locked===false && state.confirmed===true && next===i+1);
      assert(reads+2<=390 && writes<=78 && writes+1<=79);
      assert(i<(lane?3:2)?proofReads>=240 && proofReads<=245:proofReads===0);
    }
    assert.equal(text,'ok');
    assert.equal(requests,13);
  }
  for(const s of symbols){
    assert.equal(await total(stage[s]),0);
    assert.equal((await meta[s].prepare('SELECT count(*) AS n FROM iv').first()).n,24);
  }
  console.log('PASS isolated D1 rollback, metering, scheduled calls, receipt reuse and permanent IV');
} finally {await mf.dispose();}
