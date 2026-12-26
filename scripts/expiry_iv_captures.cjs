// Read only compact expiry IV observations from the already verified Drive files.
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');
const vm = require('node:vm');
const calendar = vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../docs/scripts/trading-sessions.js'),'utf8')+';TradingSessions');
const [day,group] = process.argv.slice(2);
const symbols = group === 'primary' ? ['NIFTY','BANKNIFTY'] : ['SENSEX','FINNIFTY','MIDCPNIFTY'];
const {files,directory} = JSON.parse(fs.readFileSync(0,'utf8'));
// Legacy sessions predate independent retention. Never substitute a later listing.
if (!Array.isArray(files) || (directory ? directory.day!==day || !directory.ids : day>='2026-12-28'))
  throw Error('Missing or mismatched expiry listing');
const library = fs.readFileSync(path.join(__dirname,'../docs/scripts/expiry-chain.js'),'utf8');
const slot = 'const contractReference = null;';
if (library.split(slot).length!==2) throw Error('Ambiguous contract reference slot');
const {capture,basisQuote,legCounts} = vm.runInNewContext(
  library.replace(slot,'const contractReference = directory;')+';ExpiryChain',{directory});
const expiries = directory && new Set(Object.values(directory.ids).filter(r=>r[1]===day).map(r=>r[0]));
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
  const points={}, basis={}, windows={}, identities={};
  const counts=legCounts(report.records.flatMap(r=>Array.isArray(r.data)?r.data:[]));
  for (const symbol of listed) {
    if (expiries && !expiries.has(symbol)) throw Error('Missing expiring contract directory');
    const exchanges = report.exchange_session?.exchanges;
    const midnight = Date.parse(day+'T00:00:00+05:30'), dated = report.nfo_window;
    const observed = exchanges ? exchanges[symbol==='SENSEX' ? 'BFO' : 'NFO'] || null :
      dated?.day===day && group==='primary' ? {start:midnight+dated.startMins*60000,end:midnight+dated.endMins*60000} : undefined;
    if (observed && !exchanges && dated?.windows !== undefined) {
      if (!Array.isArray(dated.windows)) continue;
      observed.windows = dated.windows.map(period=>({start:midnight+period.startMins*60000,end:midnight+period.endMins*60000}));
    }
    const session = calendar.expirySession(day,symbol,observed);
    if (!session || at<session.start || at>=session.segmentEnd+60000) continue;
    windows[symbol]={start:session.start,end:session.segmentEnd};
    const inside = t => {
      const mins = (t-midnight)/60000;
      return t>=session.start && t<session.end &&
        (!session.hours.windows || session.hours.windows.some(h=>h.startMins<=mins && mins<h.endMins)) &&
        !(mins>=session.hours.breakStart && mins<session.hours.breakEnd);
    };
    const quote = basisQuote(report,symbol,day);
    if (quote && inside(at) && inside(quote[1]) && (quote[4]===null || inside(quote[4]))) basis[symbol]=quote;
    const recs=report.records.filter(r=>r.label===symbol+'|'+day);
    if (recs.length!==1 || (group==='primary' && report.status!=='complete')) continue;
    const snap=capture(recs[0],symbol,day,report.retrieved_at,false,counts);
    if (snap && inside(at) && inside(snap.at)) {
      points[symbol]=[snap.at,snap.atm,snap.iv];
      if (snap.iv===null) {
        const row=recs[0].data.find(r=>r.strike_price===snap.atm);
        identities[symbol]=[snap.atm,row?.call_options?.instrument_key,row?.put_options?.instrument_key];
      }
    }
  }
  const verifiedCatalogue=report.status==='complete' && symbols.every(s=>Array.isArray(indices[s]?.option_expiries) && indices[s].option_expiries.length);
  result[path.basename(file)]={outsideExpiry:verifiedCatalogue && listed.length===0,points,basis,windows,identities};
}
process.stdout.write(JSON.stringify(result));
