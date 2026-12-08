// Read only compact expiry IV observations from the already verified Drive files.
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');
const vm = require('node:vm');
const {capture} = vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../docs/scripts/expiry-chain.js'),'utf8')+';ExpiryChain');
const [day,group] = process.argv.slice(2);
const symbols = group === 'primary' ? ['NIFTY','BANKNIFTY'] : ['SENSEX','FINNIFTY','MIDCPNIFTY'];
const files = JSON.parse(fs.readFileSync(0,'utf8'));
const result = {};
for (const file of files) {
  const report = JSON.parse(zlib.gunzipSync(fs.readFileSync(file),{maxOutputLength:40000000}));
  const at = Date.parse(report.retrieved_at);
  if (report.provider !== 'Upstox' || report.mode !== 'snapshot' || report.day !== day ||
      !Number.isFinite(at) || at > Date.now() || new Date(at+19800000).toISOString().slice(0,10)!==day ||
      (group==='secondary') !== (report.feed==='index-pilot') ||
      !['partial','complete'].includes(report.status) || !Array.isArray(report.records)) throw Error('Invalid archive identity');
  const indices=report.catalogue?.indices || {};
  const listed=symbols.filter(s=>indices[s]?.option_expiries?.includes(day));
  const points={};
  for (const symbol of listed) {
    const recs=report.records.filter(r=>r.label===symbol+'|'+day);
    if (recs.length!==1 || (group==='primary' && report.status!=='complete')) continue;
    const snap=capture(recs[0],symbol,day,report.retrieved_at);
    if (snap) points[symbol]=[snap.at,snap.atm,snap.iv];
  }
  const verifiedCatalogue=report.status==='complete' && symbols.every(s=>Array.isArray(indices[s]?.option_expiries) && indices[s].option_expiries.length);
  result[path.basename(file)]={outsideExpiry:verifiedCatalogue && listed.length===0,points};
}
process.stdout.write(JSON.stringify(result));
