const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname, '../../docs', file), 'utf8');
const context = vm.createContext({});
const html = read('index.html');
for (const name of ['liveTimestamp','liveBookValid']) {
  const start = html.indexOf('      function ' + name + '(');
  vm.runInContext(html.slice(start, html.indexOf('\n      }', start) + 8), context);
}
const model = vm.runInContext(read('scripts/expiry-straddle.js') + '\nExpiryStraddle', context);
const reference = Date.parse('2026-12-08T09:22:45+05:30');
const iso = ms => new Date(ms).toISOString();
const api = {time:context.liveTimestamp, valid:context.liveBookValid, open:() => true,
  start:() => Date.parse('2026-12-08T09:15:00+05:30'), end:() => Date.parse('2026-12-08T15:30:00+05:30')};
const node = { k:25950, cBid:54.95, cAsk:55.15, pBid:69, pAsk:69.2,
  cBidQty:1600, pBidQty:1430, cAskQty:455, pAskQty:1100, cQuoteAt:iso(reference-1000),
  pQuoteAt:iso(reference-2000), cBookSource:'Upstox /v2/market-quote/quotes',
  pBookSource:'Upstox /v2/market-quote/quotes' };
const row = {symbol:'NIFTY', expiry:'2026-12-08', snapshotId:iso(reference), chain:[node]};
const pair = model.book(row,25950,reference,api);
const near = (a,b) => assert(Number.isFinite(a) && Math.abs(a-b) < 1e-8, a + ' differs from ' + b);
assert(pair.fresh);
near(pair.bid,123.95); near(pair.ask,124.35); near(pair.spread,.4); near(pair.mid,124.15);
assert.equal(pair.bidQty,1430); assert.equal(pair.askQty,455);
near(model.exitPnl(pair,'long',120,65),256.75);
near(model.exitPnl(pair,'short',120,65),-282.75);
assert.equal(model.exitPnl(pair,'short',120,undefined),null);
assert.equal(model.exitPnl(pair,'long',0,65),null);
const shallow = {...pair,bidQty:64};
assert.equal(model.exitPnl(shallow,'long',120,65),null);
near(model.exitPnl(shallow,'short',120,65),-282.75);
for (const [change,when] of [
  [{pBookSource:undefined},reference], [{cQuoteAt:null},reference], [{cBid:0},reference],
  [{cAsk:node.cBid},reference], [{cQuoteAt:iso(reference+1)},reference],
  [{pQuoteAt:iso(reference-6001)},reference], [{pQuoteAt:iso(reference-120001)},reference],
  [{pAskQty:0},reference], [{},reference-1]
]) {
  const rejected = model.book({...row,chain:[{...node,...change}]},25950,when,api);
  assert.equal(rejected.mid,undefined);
  assert.equal(model.exitPnl(rejected,'long',120,65),null);
}
assert.equal(model.book(row,25900,reference,api).mid,undefined);
for (const when of [reference+119000, api.end()]) {
  const stale = model.book(row,25950,when,api);
  assert.equal(stale.fresh,false);
  near(stale.mid,124.15);
  assert.equal(model.exitPnl(stale,'short',120,65),null);
}
assert.equal(model.book(row,25950,reference,{...api,open:() => false}).mid,undefined);
near(model.payoff(25950,'long',120,65,25950),-7800);
near(model.payoff(25950,'short',120,65,25950),7800);
near(model.payoff(25950,'short',120,65,26200),-8450);
for (const settlement of [25830,26070]) near(model.payoff(25950,'long',120,65,settlement),0);
assert.equal(model.payoff(25950,'short',120,65,NaN),null);
const point = {markAt:iso(reference-60000),source:'paired_book_mid',rollAtm:25950,rollStrad:125,anchorK:25900,anchorStrad:130};
const series = model.history({...row,dualIntraday:[point,
  {...point,markAt:iso(reference),rollAtm:26000,rollStrad:101,anchorStrad:129},
  {...point,markAt:iso(reference+1000)}, {...point,markAt:iso(reference-86400000)},
  {...point,markAt:iso(reference-70000),source:'ltp'}]},25950,new Map([[reference,null]]),api);
assert.deepEqual(Array.from(series.fixed, p => p.y),[125,null]);
assert.deepEqual(Array.from(series.rolling, p => p.y),[125,101]);
assert.equal(series.rolling[1].changed,true);
console.log('Expiry straddle book, liquidation sides, settlement payoff and strike isolation passed.');
