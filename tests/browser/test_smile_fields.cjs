// Exercise the same table adapter used by the dashboard, without a live feed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {smileSnapshot} = vm.runInNewContext(fs.readFileSync(
  path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8') + ';ExpiryChain');
const at = Date.parse('2026-12-18T15:29:59+05:30');
const node = {k:100, uCallIv:12, cOi:0, cLtp:4, cTradeAt:at-1000, cSmileIssue:'Outside book',
  uCallDelta:.45, brokerCallTheta:-2, brokerCallGamma:0, riskCallTheta:-50,
  uPutIv:null, modelPutIv:15, brokerPutTheta:-3, uPutDelta:-.55, riskPutGamma:.12};
const view = patch => smileSnapshot({atm:100, snapshotId:at, chain:[{...node,...patch}]}).rows[0];
const row = view({});
assert.deepEqual([...row.call],[12,4,0,-2,.45,0]);
assert.deepEqual([...row.put],[null,null,null,-3,-.55,null]);
assert.equal(row.callFlag,'Outside book');
assert.equal(row.callNote,'Outside book');
assert.equal(row.callTrade,'Last trade 15:29:58 IST');
for (const issue of ['Missing leg','Duplicate leg']) {
  const bad = view({cSmileIssue:issue});
  assert.deepEqual([...bad.call],Array(6).fill(null));
  assert.deepEqual([...bad.put],[...row.put]);
}
for (const t of [null,at+1,at-120001,'bad',Number.MAX_SAFE_INTEGER]) {
  const stale = view({cTradeAt:t});
  assert.deepEqual([...stale.call],[12,null,0,-2,.45,0]);
  assert.equal(stale.callTrade,undefined);
}
assert.deepEqual([...view({uCallIv:null,cSmileIssue:'No trade'}).call],[null,null,0,-2,.45,0]);
assert.deepEqual([...view({uPutDelta:0,brokerPutGamma:0,brokerPutTheta:0}).put],Array(6).fill(null));
assert.equal(view({pClose:11,closePutIv:12}).put[1],null);
assert.equal(smileSnapshot({atm:101,chain:[node]}),null);

for (const delta of [1,-1,0]) {
  const fields={uCallIv:0,uCallDelta:delta,brokerCallTheta:0,brokerCallGamma:0};
  assert.deepEqual([...view(fields).call.slice(3)],[null,null,null]);
  assert.deepEqual([...view({...fields,uCallIv:14}).call.slice(3)],[0,delta,0]);
  assert.equal(fields.uCallDelta,delta);
}
