const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const docs = path.resolve(__dirname,'../../docs');
const web = vm.createContext({});
for (const script of ['trading-sessions','forward-bands'])
  vm.runInContext(fs.readFileSync(path.join(docs,'scripts',script+'.js'),'utf8'),web);
const forward = vm.runInContext('ForwardBands',web);
const captured = Date.parse('2026-12-10T10:15:00+05:30');
const stamp = (offset=0) => new Date(captured+offset).toISOString();
const source = 'Upstox /v2/market-quote/quotes';
function quote(k, cBid, pBid, offset=0) {
  return {k, cBid,cAsk:cBid+2,pBid,pAsk:pBid+2,cQuoteAt:stamp(offset),pQuoteAt:stamp(offset),
    cBookSource:source,pBookSource:source,cBidQty:100,cAskQty:100,pBidQty:100,pAskQty:100};
}
function row(symbol='NIFTY') {
  return {symbol,expiry:'2026-12-15',snapshotId:stamp(),lotSize:50,catalogueDay:'2026-12-10',
    forwardRateReceipt:{source:'https://www.rbi.org.in/',sha256:'f'.repeat(64),checked_at:stamp(-86400000),
      model_rate:.06,yield_percent:100*Math.expm1(.06*91/365)*365/91},
    chain:[quote(100,20,10),quote(110,15,15)],
    futureBook:{expiry:'2026-12-15',fQuoteAt:stamp(),fBid:109,fAsk:111,fBidQty:50,fAskQty:50}};
}
const years = (Date.parse('2026-12-15T15:30:00+05:30')-captured)/(365*86400000);
for (const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']) {
  const r = forward.inspect(row(symbol));
  assert.equal(r.bands[0].lower,100+8*Math.exp(.06*years));
  assert.equal(r.bands[0].upper,100+12*Math.exp(.06*years));
  assert.equal(r.common[0],r.bands[0].lower);
  assert.equal(r.common[1],r.bands[1].upper);
  assert.equal(r.bands[0].future,'Overlaps');
}
let data = row();
data.chain[1] = quote(110,35,15);
let result = forward.inspect(data);
assert.equal(result.conflicts,1);
assert.equal(result.bands[0].conflictingStrike,110);
assert.equal(result.common,null);
assert.equal(result.bands[1].future,'Disjoint');
assert.match(forward.summary(result),/Quote-quality flag/);
data.chain[1] = quote(110,35,15,-5001);
result = forward.inspect(data);
assert.equal(result.conflicts,0,'A disjoint book outside the synchronization budget is incomparable');
assert.equal(result.comparisons,0);
assert.equal(result.common,null);
assert.equal(result.bands[1].future,'Asynchronous');
data.chain[1].cQuoteAt = stamp(-9999);
data.chain[1].pQuoteAt = stamp(-5000);
data.chain[0].cQuoteAt = data.chain[0].pQuoteAt = stamp(-5000);
result = forward.inspect(data);
assert.equal(result.conflicts,1,'All four times fit a 5-second window');
assert.equal(result.bands[1].future,'Asynchronous','Compare against both option timestamps');
for (const [change,reason] of [
  [{cBookSource:null},'Missing timestamped full quote'],
  [{pQuoteAt:null},'Missing timestamped full quote'],
  [{pQuoteAt:stamp(1)},'Stale or future-dated quote'],
  [{pQuoteAt:stamp(-120001)},'Stale or future-dated quote'],
  [{pQuoteAt:stamp(-5001)},'Call and put more than 5 s apart'],
  [{pAsk:10},'Missing, locked or crossed book'],
  [{pAsk:9},'Missing, locked or crossed book'],
  [{pBidQty:49},'Less than one lot or missing size'],
  [{cAskQty:null},'Less than one lot or missing size'],
]) {
  data = row();
  Object.assign(data.chain[0],change);
  result = forward.inspect(data);
  assert.equal(result.paired,1);
  assert.equal(result.excluded[reason],1);
}
data = row();
data.chain[0].cQuoteAt = data.chain[0].pQuoteAt = stamp(-120000);
assert.equal(forward.inspect(data).paired,2);
for (const change of [{checked_at:stamp(1)},{checked_at:stamp(-7*86400000-1)},{checked_at:stamp(-86400000).slice(0,-1)},
  {sha256:null},{source:null},{model_rate:null},{model_rate:.065},{yield_percent:null},{yield_percent:0}]) {
  data = row();
  Object.assign(data.forwardRateReceipt,change);
  result = forward.inspect(data);
  assert.equal(result.bands.length,0);
  assert.equal(result.paired,2);
  assert.match(forward.summary(result),/RBI rate/);
}
data = row();
data.expiry = '2026-12-09';
assert.match(forward.summary(forward.inspect(data)),/expiry cutoff/);
data = row('SENSEX');
data.expiry = '2026-12-10';
data.exchangeWindow = null;
assert.equal(forward.inspect(data).bands.length,0,'An explicitly closed BFO venue has no expiry clock');
data.exchangeWindow = {start:Date.parse('2026-12-10T09:30:00+05:30'),end:Date.parse('2026-12-10T12:30:00+05:30')};
assert.equal(forward.inspect(data).bands[0].lower,100+8*Math.exp(.06*(data.exchangeWindow.end-captured)/(365*86400000)));
for (const change of [{lotSize:null},{lotSize:0},{catalogueDay:'2026-12-09'}]) {
  result = forward.inspect(Object.assign(row(),change));
  assert.equal(result.bands.length,0);
  assert.match(forward.summary(result),/contract lot/);
}
for (const change of [{expiry:'2026-12-29'},{fAskQty:49},{fQuoteAt:stamp(1)},{fQuoteAt:stamp(-120001)}]) {
  data = row();
  Object.assign(data.futureBook,change);
  result = forward.inspect(data);
  assert.equal(result.bands[0].future,null);
  assert.ok(result.common);
}
for (const key of ['catalogueOnly','eod']) {
  result = forward.inspect(Object.assign(row(),{[key]:true}));
  assert.equal(result.bands.length,0);
}
const elements = {};
const doc = {getElementById(id) { return elements[id] ||= {}; }};
data = row();
forward.render(doc,data);
assert.match(elements.forwardBandSummary.textContent,/Common forward interval/);
assert.match(elements.forwardBandRows.innerHTML,/Overlaps 1 strike/);
assert.equal(elements.forwardBandTable.hidden,false);
forward.render(doc,null);
assert.equal(elements.forwardBandRows.innerHTML,'');
assert.equal(elements.forwardBandTable.hidden,true);
console.log('Forward bands passed: prices, point-in-time inputs, one-lot depth, synchronized comparisons and missing coverage.');
