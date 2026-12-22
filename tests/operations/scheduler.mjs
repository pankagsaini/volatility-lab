import assert from 'node:assert/strict';
import {generateKeyPairSync, verify} from 'node:crypto';
import {readFileSync} from 'node:fs';
import worker,{tick,installationToken,workAt,publishHistory} from '../../operations/worker.mjs';
const now=Date.parse('2026-12-14T05:11:00Z');
const run=(age,status='completed')=>({status,conclusion:'success',actor:{login:'volatility-lab-scheduler[bot]'},
  display_title:'Cloudflare backup',created_at:new Date(now-age*60000).toISOString()});
async function check(state,manual,native) {
  const writes=[];
  const result=await tick(now,'dummy',async (url,opts)=>{
    assert.equal(opts.redirect,'manual');
    assert.equal(opts.headers.Authorization,'Bearer dummy');
    assert(url.startsWith('https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/capture-health.yml'));
    if(opts.method!=='GET') {
      writes.push([url.split('/').pop(),opts.body && JSON.parse(opts.body)]);
      return new Response(null,{status:204});
    }
    return Response.json(url.includes('/runs?') ? {workflow_runs:[url.endsWith('schedule')? native : manual].filter(Boolean)} : {state});
  });
  return [result,writes];
}
assert.equal((await worker.fetch()).status,404);
assert.deepEqual(await check('disabled_manually'),['operator pause',[]]);
assert.deepEqual(await check('active',run(4)),['current',[]]);
assert.deepEqual(await check('active',run(17,'queued')),['pending',[]]);
assert.deepEqual(await check('active',run(45),run(5)),['current',[]]);
assert.equal((await check('active',{...run(4),display_title:'Notification test'}))[0],'dispatched');
assert.equal((await check('active',{...run(4),conclusion:'cancelled'},{...run(3),conclusion:'failure'}))[0],'dispatched');
assert.equal((await check('active',{...run(2),actor:{login:'manual'}}))[0],'dispatched');
const [result,writes]=await check('disabled_inactivity',run(130),run(1));
assert.equal(result,'dispatched');
assert.deepEqual(writes,[['enable',undefined],['dispatches',{ref:'master',inputs:{cloudflare:'true'}}]]);
await assert.rejects(tick(now,'dummy',async()=>new Response('private',{status:403})),/returned 403/);

// Exercise an entire outage with a throwaway key. No requests leave this process.
const {privateKey,publicKey}=generateKeyPairSync('rsa',{modulusLength:2048});
const env={VL_APP_ID:'123',VL_INSTALLATION_ID:'456',VL_APP_PRIVATE_KEY:privateKey.export({format:'pem',type:'pkcs1'})};
const grant={token:'short-lived',expires_at:new Date(now+3600000).toISOString(),
  repositories:[{full_name:'pankagsaini/volatility-lab'}],permissions:{actions:'write',metadata:'read'}};
for (const change of [{expires_at:new Date(now).toISOString()},{repositories:[]},{permissions:{actions:'write',contents:'write'}}]) {
  await assert.rejects(installationToken(now,env,async()=>Response.json({...grant,...change})),/Invalid scheduler/);
}
await assert.rejects(installationToken(now,{VL_ACTIONS_TOKEN:'expired'}),/Missing/);
await assert.rejects(installationToken(now,env,async()=>new Response('private',{status:401})),/returned 401$/);
const redirected=async (url,opts)=>{
  assert.equal(opts.redirect,'manual');
  return new Response(null,{status:307,headers:{Location:'https://example.invalid/'}});
};
await assert.rejects(installationToken(now,env,redirected),/returned 307$/);
await assert.rejects(tick(now,'dummy',redirected),/returned 307$/);
let state='disabled_inactivity', offline=true, dispatches=0, enables=0, issued=0, receipt;
async function simulate(url,opts) {
  assert.equal(opts.redirect,'manual');
  if(url==='https://api.github.com/app/installations/456/access_tokens') {
    const [head,data,sig]=opts.headers.Authorization.slice(7).split('.');
    assert(verify('RSA-SHA256',Buffer.from(head+'.'+data),publicKey,Buffer.from(sig,'base64url')));
    assert.deepEqual(JSON.parse(Buffer.from(data,'base64url')), {iat:now/1000-60,exp:now/1000+540,iss:'123'});
    assert.deepEqual(JSON.parse(opts.body),{repositories:['volatility-lab'],permissions:{actions:'write'}});
    issued++;
    return Response.json({...grant,token:grant.token+issued});
  }
  assert.equal(opts.headers.Authorization,'Bearer '+grant.token+issued);
  if(offline) return new Response(null,{status:503});
  if(url.endsWith('/enable')) {state='active'; enables++; return new Response(null,{status:204});}
  if(url.endsWith('/dispatches')) {
    assert.equal(state,'active');
    dispatches++;receipt=run(1,'queued');
    return new Response(null,{status:204});
  }
  if(url.includes('/runs?')) return Response.json({workflow_runs:receipt && url.endsWith('dispatch')?[receipt]:[]});
  return Response.json({state});
}
async function exercise() {return tick(now,await installationToken(now,env,simulate),simulate);}
await assert.rejects(exercise(),/returned 503/);
assert.equal(dispatches,0);
offline=false;
assert.equal(await exercise(),'dispatched');
assert.equal(await exercise(),'pending');
receipt=run(2);
assert.equal(await exercise(),'current');
assert.deepEqual([enables,dispatches,issued],[1,1,4]);
console.log('503 -> re-enabled once -> dispatched once -> pending -> healthy. App scope and key checks passed.');

{
  const source=readFileSync(new URL('../../operations/wrangler.toml',import.meta.url),'utf8');
  const crons=JSON.parse(source.match(/^crons = (.*)$/m)[1]);
  assert.equal(crons.length,1);
  const minutes=crons[0].split(' ')[0].split(',').map(Number);
  assert.equal(new Set(minutes).size,12);
  let health=0,skew=0;
  for(let i=0;i<7*1440;i++){
    const t=Date.parse('2026-12-21T00:00Z')+i*60000;
    const jobs=workAt(t,t+100);
    const mins=i%1440;
    assert.equal(jobs.health,i%15===11);
    assert.equal(jobs.skew,i<5*1440 && mins>=227 && mins<=617 && (mins-227)%6===0);
    if(jobs.health||jobs.skew)assert(minutes.includes(i%60));
    if(jobs.health)health++;
    if(jobs.skew)skew++;
    assert(!workAt(t,t+60000).skew);
  }
  assert.equal(health,672);
  assert.equal(skew,330);
  const fake=async(url,init)=>{
    assert.equal(url,'https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/skew-minute.yml/dispatches');
    assert.equal(init.method,'POST');
    assert.equal(init.redirect,'manual');
    assert.deepEqual(JSON.parse(init.body),{ref:'master'});
    return new Response(null,{status:204});
  };
  assert.equal(await publishHistory('dummy',fake),'requested');
  for(const status of [307,401,403,429,503]){
    await assert.rejects(publishHistory('dummy',async()=>new Response(null,{status})),/dispatch returned/);
  }
  console.log('Full week passed. 672 health checks and 330 bounded publication requests.');
}
