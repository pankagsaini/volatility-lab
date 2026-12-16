const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {refreshPricing} = require('../../scripts/retain_pricing.cjs');
const temp = fs.mkdtempSync(path.join(os.tmpdir(),'vl-pricing-'));
const pricing = path.join(temp,'receipts.json');
const read = () => JSON.parse(fs.readFileSync(pricing));
try {
  const prior = {checked_at:'2020-03-19T01:00:00Z',sha256:'f'.repeat(64),source:'https://www.rbi.org.in/',
    yield_percent:5,model_rate:Math.log1p(.05*91/365)*365/91};
  fs.writeFileSync(pricing, JSON.stringify([{rate:prior}]));
  refreshPricing(pricing);
  const first = read();
  assert(first.some(row=>row.rate && row.rate.checked_at!==prior.checked_at));
  assert.deepEqual(first.filter(b=>b.rate?.checked_at===prior.checked_at).map(b=>b.rate),[prior]);
  refreshPricing(pricing);
  assert.deepEqual(read(),first);
  const invalid = [...first, {rate:{...prior,yield_percent:6}}];
  fs.writeFileSync(pricing, JSON.stringify(invalid));
  assert.throws(()=>refreshPricing(pricing),/Conflicting pricing receipts/);
  assert.deepEqual(read(),invalid);
} finally { fs.rmSync(temp,{recursive:true,force:true}); }
