// Reconcile the dated example to a separate Python calculation
// on real captured NIFTY quotes, using the published broker timestamps and rate.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const docs = path.resolve(__dirname, '../../docs');
const example = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/nifty-option-move-2026-12-08.json')));
const html = fs.readFileSync(path.join(docs, 'index.html'), 'utf8');
const web = vm.createContext({});
for (const script of ['trading-sessions','forward-bands','option-move']) {
  vm.runInContext(fs.readFileSync(path.join(docs, script==='trading-sessions'?'scripts':'../scripts/research', script+'.js'), 'utf8'), web);
}
vm.runInContext(html.slice(html.indexOf('      var B76_INV_SQRT_2PI'), html.indexOf('      function black76IvDec')), web);
const move = vm.runInContext('OptionMove', web);
const rows = example.captures.map(sample => {
  const f = sample.future;
  return {symbol:example.symbol, expiry:example.expiry, catalogueDay:example.day, sessionDate:example.day,
    greeksAt:sample.chain_at, snapshotId:sample.capture, lotSize:sample.lot,
    futureBook:{expiry:example.expiry, key:f.key, fQuoteAt:f.at, fBid:f.bid, fAsk:f.ask, fAskQty:f.ask_qty, fBidQty:f.bid_qty},
    chain:sample.strikes.map(pair => {
      const node = {k:pair.strike};
      for (const [side,prefix,ivField] of [['call','c','uCallIv'],['put','p','uPutIv']]) {
        const q = pair[side];
        node[ivField] = q.iv;
        node[prefix+'Iv'] = 50; // The enriched desk IV can use a different source.
        for (const [field,source] of Object.entries({Key:'key',QuoteAt:'at',Bid:'bid',Ask:'ask',BidQty:'bid_qty',AskQty:'ask_qty',BookSource:'source'}))
          node[prefix+field] = q[source];
      }
      return node;
    })};
});
for (const ref of example.comparisons) {
  const current = {...rows[[1,5,15].indexOf(ref.minutes)+1]};
  current.movePrior = move.earlier(current, rows[0]);
  assert(current.movePrior);
  const actual = move.compare(current, ref.strike, ref.side==='CE'?'c':'p', [example.rate_receipt],web.black76Greeks);
  assert.equal(actual.reason, undefined);
  for (const [key,expected] of Object.entries({actual:ref.observed,exact:ref.full_reprice_change,
    delta:ref.delta,gamma:ref.gamma,vega:ref.vega,theta:ref.theta,residual:ref.residual})) {
    assert(Math.abs(actual[key]-expected)<1e-6, ref.minutes+'m '+ref.strike+' '+ref.side+' '+key);
  }
}
const base = {...rows[1], movePrior:move.earlier(rows[1],rows[0])};
const run=(r, rates=[example.rate_receipt])=>move.compare(r,26050,'c',rates,web.black76Greeks);
for (const mutate of [
  r=>r.futureBook=null, r=>r.futureBook.expiry='2027-01-25', r=>r.movePrior.futureBook.key+='0',
  r=>r.chain.find(n=>n.k===26050).cKey+='0', r=>r.chain.find(n=>n.k===26050).cBidQty=1,
  r=>r.greeksAt=rows[0].greeksAt, r=>r.chain.find(n=>n.k===26050).uCallIv=null,
  r=>r.futureBook.fQuoteAt=new Date(Date.parse(r.snapshotId)+1).toISOString(),
  r=>r.catalogueDay='2026-12-07', r=>r.movePrior=null,
  r=>r.chain.find(n=>n.k===26050).cBookSource=null
]) {
  const invalid=structuredClone(base);
  mutate(invalid);
  assert(run(invalid).reason);
}
assert(run(base,[{...example.rate_receipt,checked_at:base.snapshotId}]).reason);
assert.equal(move.earlier({...rows[1],sessionDate:'2026-12-09'},rows[0]),null);
assert.equal(move.earlier({...rows[1],snapshotId:'2026-12-08T08:02:00Z'},rows[0]),null);
assert.equal(move.earlier(rows[0],rows[1]),null);
assert.equal(move.earlier(base,base),base.movePrior);
console.log('Option-move attribution matches 18 recorded NIFTY comparisons and rejects ineligible quotes and rates.');
