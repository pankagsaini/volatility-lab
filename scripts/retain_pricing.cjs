// Preserve dated input observations for closing IV and Greeks across Pages builds.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const {isDeepStrictEqual} = require('node:util');
const root = path.resolve(__dirname, '..');
const symbols = new Set(['NIFTY', 'BANKNIFTY', 'SENSEX', 'FINNIFTY', 'MIDCPNIFTY']);
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));

function pricingReceipts(previous = []) {
  const site = path.join(root, 'docs');
  const research = read(path.join(site, 'index-research.json'));
  const closing = read(path.join(site, 'eod-chains.json'));
  const bundles = [...previous, {
    rate: read(path.join(root, 'volatility_lab/data/risk_free_rate.json')),
    dividends: read(path.join(root, 'volatility_lab/data/dividend_yields.json'))
  }, read(path.join(site, 'pricing-inputs.json')), {
    dividends: Object.fromEntries(Object.entries(research.indices).map(([sym, row]) => [sym, row.dividend]))
  }, ...(closing.rate_observations || []).map(rate => ({rate}))];
  const checks = new Map();
  function retain(row, symbol) {
    if (!row || !Number.isFinite(Date.parse(row.checked_at)) || !/^[a-f0-9]{64}$/.test(row.sha256)) return;
    const fields = ['checked_at', 'source', 'sha256', 'yield_percent', ...(symbol ? ['model_yield', 'as_of'] : ['model_rate'])];
    const receipt = Object.fromEntries(fields.map(field => [field, row[field]]));
    if (!checks.has(row.checked_at)) checks.set(row.checked_at, {dividends:{}});
    const bundle = checks.get(row.checked_at), target = symbol ? bundle.dividends : bundle, key = symbol || 'rate';
    assert(!target[key] || isDeepStrictEqual(target[key], receipt), 'Conflicting pricing receipts at ' + row.checked_at);
    target[key] = receipt;
  }
  for (const bundle of bundles) {
    retain(bundle.rate);
    for (const sym of symbols) retain(bundle.dividends?.[sym], sym);
  }
  return [...checks].sort(([a], [b]) => Date.parse(a)-Date.parse(b) || a.localeCompare(b)).map(([, bundle]) => bundle);
}

function refreshPricing(checkpoint) {
  const prior = fs.existsSync(checkpoint) ? read(checkpoint) : [];
  const receipts = pricingReceipts(prior);
  fs.mkdirSync(path.dirname(checkpoint), {recursive:true});
  const temporary = checkpoint + '.' + crypto.randomUUID() + '.tmp';
  try {
    fs.writeFileSync(temporary, JSON.stringify(receipts));
    fs.renameSync(temporary, checkpoint);
  } finally { fs.rmSync(temporary, {force:true}); }
}

if (require.main === module) refreshPricing(process.argv[2]);
module.exports = {refreshPricing};
