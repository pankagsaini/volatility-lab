import assert from 'node:assert/strict';
import worker,{tick} from '../../operations/worker.mjs';
const now=Date.parse('2026-12-14T05:11:00Z');
const run=(age,status='completed')=>({status,conclusion:'success',display_title:'Cloudflare backup',created_at:new Date(now-age*60000).toISOString()});
async function check(state,manual,native,expiry) {
  const writes=[];
  const result=await tick(now,'dummy',async (url,opts)=>{
    assert.equal(opts.redirect,'error');
    assert.equal(opts.headers.Authorization,'Bearer dummy');
    assert(url.startsWith('https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/capture-health.yml'));
    if(opts.method!=='GET') {
      writes.push([url.split('/').pop(),opts.body && JSON.parse(opts.body)]);
      return new Response(null,{status:204});
    }
    return Response.json(url.includes('/runs?') ? {workflow_runs:[url.endsWith('schedule')? native : manual].filter(Boolean)} : {state},
      {headers:expiry?{'github-authentication-token-expiration':expiry}:{}});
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
const [result,writes]=await check('disabled_inactivity',run(130),run(1),'2027-01-01T00:00:00Z');
assert.equal(result,'dispatched');
assert.deepEqual(writes,[['enable',undefined],['dispatches',{ref:'master',inputs:{cloudflare:'true',credential_warning:'true'}}]]);
assert.equal((await check('active'))[1][0][1].inputs.credential_warning,'false');
await assert.rejects(tick(now,'dummy',async()=>new Response('private',{status:403})),/returned 403/);
console.log('Cloudflare scheduling, pause, outage, renewal and duplicate checks passed');
