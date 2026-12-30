// Deterministic two-sided books, delta wings and gap handling. No live calls.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const at = Date.parse('2026-12-18T10:00:10+05:30');
const clock = class extends Date { static now(){return at+3600000;} };
const {reading,plot,forwardMark,smileView,fixed,pricingStamp} = vm.runInNewContext(fs.readFileSync(
  path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+'; DeskSurface',{Date:clock});
const row = {symbol:'TEST',spot:10000,atm:10000,expiry:'2026-12-22',kind:'Weekly',
  sessionDate:'2026-12-18',rate:.06,tCal:4/365,lotSize:10,ivCapturedAt:at,
  snapshotId:at,spotQuoteAt:at-500,atmEvidence:true,brokerAtmIv:16,chain:[]};
for (let i=0;i<11;i++) {
  const k=9750+i*50, diff=(10055-k)*Math.exp(-row.rate*row.tCal);
  const call=270+diff/2,put=270-diff/2;
  row.chain.push({k, cKey:'c'+i,pKey:'p'+i,cBid:call-.1,cAsk:call+.1,pBid:put-.1,pAsk:put+.1,
    cBookSource:'Upstox /v2/market-quote/quotes',pBookSource:'Upstox /v2/market-quote/quotes',
    cBidQty:10,cAskQty:10,pBidQty:10,pAskQty:10,cQuoteAt:at-100,pQuoteAt:at-200,
    cStatsAt:at-300,pStatsAt:at-350,uCallIv:i===6?12:15,uPutIv:i===6?14:17});
}
for(const [i,delta,iv] of [[0,-.10,23],[2,-.21,20],[3,-.29,18]])
  Object.assign(row.chain[i],{uPutDelta:delta,uPutIv:iv});
for(const [i,delta,iv] of [[7,.28,15],[8,.22,13],[10,.10,16]])
  Object.assign(row.chain[i],{uCallDelta:delta,uCallIv:iv});
const before=JSON.stringify(row);
const v=reading(row);
assert.equal(v.source,'Parity');
assert.equal(v.forward.pairs,7);
assert.equal(forwardMark(row).value,v.forward.value);
assert(Math.abs(v.forward.value-10055)<1e-8);
assert.equal(v.strike,10050);
// A different expiry can finish last without ageing this index's books.
// A late tick, future-dated receipt or mixed snapshot still fails closed.
{
  const later={...row,snapshotId:at+6500,pricingReceiptAt:at+400};
  assert.equal(pricingStamp(later),at+400);
  assert.equal(forwardMark(later).value,v.forward.value);
  assert.equal(forwardMark({...later,pricingReceiptAt:undefined}),null);
  for(const receipt of [at+4501,at-1,at+6501,at-122000,NaN])
    assert.equal(forwardMark({...later,pricingReceiptAt:receipt}),null);
  assert.equal(forwardMark({...later,chain:later.chain.map(n=>({...n,snapshotId:at}))}),null);
  assert.equal(fixed((15.63+15.64)/2),'15.64');
  assert.equal(fixed(-15.635),'-15.64');
  assert.equal(fixed(15.634999),'15.63');
  assert.equal(fixed(-.001),'0.00');
}
// Six quotes agree on a strike. A seventh disjoint range must still block the price.
{
  const mixed=structuredClone(row);
  const n=mixed.chain[5];
  n.cBid+=.46;n.cAsk+=.46;
  assert.equal(reading(mixed).forwardReason,'Conflicting parity quotes');
  assert.equal(forwardMark(mixed),null);
  assert.equal(reading(mixed).strike,row.atm);
  for (const leg of mixed.chain) leg.pBookSource=null;
  assert.equal(reading(mixed).forwardReason,'No valid call/put books');
  n.pBookSource=n.cBookSource;
  assert.equal(reading(mixed).forward.estimated,true);
  n.cAskQty=10.5;
  assert.equal(reading(mixed).forward,null);
  n.cAskQty=10;n.snapshotId=at-100;
  assert.equal(reading(mixed).forward,null);
}
for(const p of ['open','15','30','60','close','median']){
  const spot=smileView(row,p);
  assert.equal(spot.source,'Spot');
  assert.equal(spot.strike,10000);
  assert.equal(spot.marks[2].iv,reading(row,true).marks[2].iv);
  assert.equal(smileView({...row,atmEvidence:false},p).marks[2],null);
}
assert.equal(JSON.stringify(row),before);
assert.deepEqual(Array.from(v.marks,m=>m.iv),[23,19,13,14,16]);
assert.equal(v.rr,5);
assert.equal(v.bf,3.5);
assert(v.interpolated && !v.indicative);
assert.equal(JSON.stringify(row),before,'Must not rewrite recorded spot ATM or either leg');
const variant=fn=>{const copy=structuredClone(row);fn(copy);return reading(copy);};
for(const fn of [r=>r.rate=null,r=>r.tCal=NaN,r=>r.spotQuoteAt=at+1,r=>r.spotQuoteAt=at-5001,
  r=>r.chain.forEach(n=>n.cAskQty=9),r=>r.chain.forEach(n=>n.cBid=n.cAsk),
  r=>r.chain.forEach(n=>n.pQuoteAt=at-8000),r=>{r.chain[5].pAsk+=2;r.chain[5].pBid+=2;},
  r=>r.chain.forEach(n=>{n.pAsk+=30;n.pBid+=30;})]) {
  const fallback=variant(fn);
  assert.equal(fallback.source,'Spot');
  assert.equal(fallback.strike,10000);
  assert.equal(fallback.marks[2].iv,16);
}
const monthly={...row,kind:'Monthly',futureBook:{key:'f',expiry:row.expiry,fQuoteAt:at/1000,
  fBid:10099,fAsk:10101,fBidQty:10,fAskQty:10}};
assert.equal(reading(monthly).source,'Future');
assert.equal(reading(monthly).strike,10100);
// A regular NIFTY grid with an omitted 25,700 must not promote 25,650
// for the audit's 25,681.55 futures midpoint. Use the actual price band.
{
  const sample={...monthly,spot:25526,atm:25550,expiry:'2027-01-25',
    futureBook:{...monthly.futureBook,expiry:'2027-01-25',fBid:25680.1,fAsk:25683},
    chain:monthly.chain.map(n=>({...n,k:n.k+15550}))};
  const without=k=>({...sample,chain:sample.chain.filter(n=>n.k!==k)});
  assert.equal(reading(sample).strike,25700);
  const missing=reading(without(25700));
  assert(missing.gridGap);
  assert.equal(missing.forward,null);
  assert.equal(missing.strike,25550);
  assert.equal(missing.marks[2].iv,16);
  assert.equal(forwardMark(without(25700)).value,25681.55);
  // A removed strike below the forward also creates a hole, but a
  // distant gap has no bearing on the verified local interval.
  assert(reading(without(25650)).gridGap);
  assert.equal(reading(without(25450)).strike,25700);
  // Losing alternate strikes looks like a valid wider segment. Exercise
  // both directions and retain the verified spot pair on every rejection.
  const extended={...sample,chain:Array.from({length:25},(_,i)=>({
    ...sample.chain[(i+8)%11],k:25150+50*i,cKey:'c'+i,pKey:'p'+i
  }))};
  for(const missing of [[25700,25800],[25600,25700],[25700,25800,25900],
    [25500,25600,25700,25800,25900],[25650,25750],[25650,25700,25800,25850]]) {
    const gap=reading({...extended,chain:extended.chain.filter(n=>!missing.includes(n.k))});
    assert(gap.gridGap, 'Unexpected forward with missing strikes '+missing);
    assert.equal(gap.forward,null);
    assert.equal(gap.strike,25550);
    assert.equal(gap.marks[2].iv,16);
  }
  assert(variant(r=>r.chain.splice(6,1)).gridGap,'Parity must apply the same check');
  const sparseWeekly=variant(r=>{ r.chain=r.chain.filter(n=>n.k!==10050 && n.k!==10150); });
  assert(sparseWeekly.gridGap);
  assert.equal(sparseWeekly.forward,null);
  assert.equal(sparseWeekly.strike,10000);
  assert.equal(sparseWeekly.marks[2].iv,16);
  const check=(strikes,fBid,fAsk)=>reading({...monthly,
    chain:strikes.map((k,i)=>({...monthly.chain[i],k})).reverse(),
    futureBook:{...monthly.futureBook,fBid,fAsk}});
  const irregular=[9900,9950,10000,10100,10200,10300];
  assert.equal(check(irregular,10051,10053).strike,10100,'Supported wider segment');
  assert.equal(check(irregular,10048,10049.95).strike,10000);
  assert.equal(check([9900,9950,10000,10100,10200],10051,10053).forward,null,'Unconfirmed wider edge');
  assert.equal(check([9800,9900,10000,10050,10100],9946,9948).forward,null,'Unconfirmed lower edge');
  assert.equal(check([9700,9800,9900,10000,10050,10100],9946,9948).strike,9900);
  assert.equal(check([9900,10000,10100],10051,10053).strike,10100,'Uniform 100-point grid');
  assert.equal(check([9900,9925,9950,10000,10100,10200,10300,10350],10051,10053).forward,null,'Multi-tier hole');
  assert.equal(check(irregular,10050,10051).forward,null,'Touch lower midpoint');
  assert.equal(check(irregular,10049,10050).forward,null,'Touch upper midpoint');
  assert.equal(check(irregular,10049,10051).forward,null,'Span midpoint');
  assert.equal(check([10000,10100],10090,10092).forward,null,'Sparse pair');
  assert.equal(check([9900,9950,10000,10100,10150],10090,10092).forward,null);
  assert.equal(check([9900,9950,10000,10100,10150],10099,10101).forward,null,'Straddle hole');
}
for(const change of [{expiry:'2026-12-29'},{fBidQty:9},{fQuoteAt:at-5001},{fBid:10074,fAsk:10076}])
  assert.equal(reading({...monthly,futureBook:{...monthly.futureBook,...change}}).source,'Spot');
assert.equal(reading({...row,futureBook:monthly.futureBook}).source,'Parity');
assert.equal(variant(r=>r.chain[6].uPutIv=null).bf,null);
assert.equal(variant(r=>r.chain[6].uPutIv=null).rr,5);
assert(variant(r=>r.chain[2].pSmileIssue='Old trade').indicative);
for(const change of [r=>r.chain[2].pSmileIssue='Duplicate leg',r=>r.chain[2].uPutIv=0,
  r=>r.chain[3].uPutDelta=-.35,r=>r.chain[4].uPutDelta=-.25,r=>r.chain[3].uPutDelta=-.24,
  r=>r.chain[2].uPutDelta=NaN, r=>r.chain.splice(3,1),r=>r.catalogueOnly=true,r=>r.eod=true]) {
  const w=variant(change);
  assert.equal(w.rr,null);
  assert.equal(w.bf,null);
}
const stream={...row,streamQuality:{usableFuture:true}};
assert.equal(reading(stream).rr,5);
assert.equal(reading({...stream,chain:stream.chain.map(n=>({...n,pStatsAt:at-3001}))}).marks[0],null);
assert.equal(reading({...stream,chain:stream.chain.map(n=>({...n,cStatsAt:at-3001}))}).bf,null);
const opts={plugins:{legend:{},tooltip:{callbacks:{}}},scales:{x:{ticks:{}}}};
const graph=plot({...row,ivCapturedAt:at+23*60000},'TEST',v,opts);
assert.deepEqual([...graph.data.labels],['10Δ put','25Δ put','ATM','25Δ call','10Δ call']);
assert.equal(graph.data.datasets.length,1,'An undated intraday mean cannot replace a close');
assert(graph.data.datasets.every(d=>!d.spanGaps));
console.log('Passed forward and spot ATM, synchronized books, paired IV, RR/BF, five deltas and clean missing history.');

// A verified forward remains visible separately from the like-for-like close.
const display = vm.runInNewContext(fs.readFileSync(
  path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+'; DeskSurface.display',
  {Date:clock,TradingSessions:{session:d=>d===row.sessionDate?{endMins:945}:null}});
{
  const marked=(fn,now=at+500,origin=monthly)=>{
    const sample=structuredClone(origin);
    fn(sample);
    return display(sample,now);
  };
  assert(marked(()=>{}).aligned);
  assert(marked(r=>r.ivCapturedAt=at-5000).aligned);
  assert(marked(r=>r.chain[7].pQuoteAt=at-5000).aligned);
  for (const fn of [r=>r.ivCapturedAt=at-5001,r=>r.greeksAt=at-5001,r=>r.ivCapturedAt=at+1,
                    r=>r.futureBook.fQuoteAt=at-5001,r=>r.spotQuoteAt=at-5001,r=>r.ivCapturedAt=null]){
    const result=marked(fn);
    assert.equal(result.verifiedForward,null);
    assert.equal(result.raw,16);
  }
  for (const fn of [r=>r.chain[7].pQuoteAt=at-5001,r=>r.chain[5].cQuoteAt=at-5001,
                    r=>r.chain[7].pQuoteAt=at+1,r=>r.chain[7].cQuoteAt=null,
                    r=>r.atmEvidence=false,r=>r.chain[5].uCallIv=null,r=>r.chain[7].uPutIv=0,
                    r=>r.chain.splice(7,1),r=>r.greeksAt=at-5001]) assert(!marked(fn).aligned);
  const flagged=marked(r=>{r.chain[7].pSmileIssue='Outside book';r.chain[5].cWide=true;});
  assert(flagged.centerFlag && flagged.otherFlag && flagged.aligned);
  assert.equal(flagged.raw,16);
  assert.equal(flagged.otherIv,16);
  assert(!marked(()=>{},at-1).aligned);
  for (const [origin,change] of [[monthly,r=>r.futureBook.fQuoteAt=at-5000],
                                 [row,r=>r.chain[3].pQuoteAt=at-5000]]) {
    assert(marked(change,at+54999,origin).aligned);
    assert(!marked(change,at+55000,origin).aligned);
  }
}
const closeMs=Date.parse(row.sessionDate+'T15:45:00+05:30');
const asClose=(dt,now=closeMs+100000,change=()=>{})=>{
  const atClose=closeMs+dt;
  const sample=structuredClone(row);
  Object.assign(sample,{snapshotId:atClose,ivCapturedAt:atClose,spotQuoteAt:atClose-400});
  for(const n of sample.chain)Object.assign(n,{cQuoteAt:atClose-300,pQuoteAt:atClose-300});
  change(sample);
  return display(sample,now);
};
{
  const flagged=asClose(0,closeMs,r=>{
    r.chain[6].pSmileIssue='Outside book';
    r.chain[6].pQuoteAt=null;
  });
  assert(flagged.otherFlag && !flagged.centerFlag && !flagged.aligned);
  assert.equal(flagged.otherIv,13);
  assert.equal(flagged.raw,16);
  const gap=asClose(0,closeMs,r=>r.chain.splice(6,1));
  assert(gap.gridGap && !gap.aligned);
  assert.equal(gap.verifiedForward,null);
  assert.equal(gap.raw,16);
}
assert.equal(asClose(-162,closeMs-1).strike,10050);
for(const dt of [-60000,-162,0,35048,60000]){
  const mark=asClose(dt);
  assert(mark.window.eligible);
  assert.equal(mark.strike,10000);assert.equal(mark.raw,16);
  assert.equal(mark.otherStrike,10050);assert.equal(mark.otherIv,13);
  assert.equal(mark.verifiedForward.source,'Parity');
  assert.equal(mark.pcr,null);assert.equal(mark.rr,5);
  assert.equal(mark.bf,.5);
}
for(const dt of [-327053,-60001,60001]){
  const mark=asClose(dt);
  assert(mark.stale);assert.equal(mark.raw,16);
  assert(mark.marks.every(v=>v===null));
  assert.equal(mark.rr,null);assert.equal(mark.bf,null);assert.equal(mark.pcr,null);
}
const openInterest=Array.from({length:45},(_,j)=>({k:8900+j*50,cOi:2,pOi:j<2||j>42?1000000:3}));
// A strike can be unambiguous even without an executable common price.
// The entire envelope, not just its median or a majority, must agree.
function conflicting(r,shift=.65) {
  const copy=structuredClone(r);
  copy.chain[5].cBid+=shift;
  copy.chain[5].cAsk+=shift;
  return copy;
}
for (const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']) {
  const sample=conflicting({...row,symbol});
  const header=display(sample,at+500);
  assert.equal(header.optionsAtm.strike,10050);
  assert.equal(header.optionsAtm.pairs,7);
  assert.equal(header.optionsAtm.iv,13);
  assert(header.optionsAtm.consensus && header.optionsAtm.estimated);
  assert(Math.abs(header.optionsAtm.level-10055)<1e-8);
  assert.equal(header.spotAtm.strike,10000);
  assert.equal(header.spotAtm.iv,16);
  assert.equal(header.raw,16);
  for(const key of ['verifiedForward','estimatedForward','forward'])assert.equal(header[key],null);
  assert.equal(forwardMark(sample),null);
  assert.equal(header.strike,10000);
  const contract=structuredClone({...monthly,symbol});
  Object.assign(contract.chain[7],{uCallIv:11,uPutIv:13});
  const future=display(contract,at+500);
  assert.equal(future.optionsAtm.source,'Future');
  assert.equal(future.optionsAtm.strike,10100);
  assert.equal(future.optionsAtm.iv,12);
  assert.equal(future.spotAtm.iv,16);
  assert.equal(display({...sample,kind:'Monthly'},at+500).optionsAtm,null);
}
{
  const ambiguous=display(conflicting(row,20),at+500);
  assert.equal(ambiguous.optionsAtm,null);
  assert.equal(ambiguous.optionsReason,'Ambiguous ATM strike');
  assert.equal(display(conflicting(row,52),at+500).optionsAtm,null);
  const sample=conflicting(row);
  sample.chain[3].pQuoteAt=at-5000;
  assert(display(sample,at+54999).optionsAtm);
  const expired=display(sample,at+55000);
  assert.equal(expired.optionsAtm,null);
  assert.equal(expired.optionsReason,'Stale capture');
  assert.equal(expired.validUntil,Infinity);
  assert(expired.aligned,'The indicative price cannot change the independent spot clock');
  assert.equal(display(sample,at-1).optionsAtm,null);
  for(const fault of [{rate:null},{ivCapturedAt:at-5001},{catalogueDay:'2026-12-17'},
    {listedStrikes:[10000,10050,10060,10100]},{atm:null},{eod:true},{catalogueOnly:true}])
    assert.equal(display({...sample,...fault},at+500).optionsAtm,null);
  for(const iv of [0,null,NaN]){
    sample.chain[6].uPutIv=iv;
    const s=display(sample,at+200);
    assert.equal(s.optionsAtm.strike,10050);
    assert.equal(s.optionsAtm.iv,null);
    assert.equal(s.spotAtm.iv,16);
  }
  sample.chain[6].uPutIv=14;
  sample.chain[5].uCallIv=0;
  const s=display(sample,at+200);
  assert.equal(s.spotAtm.iv,null);
  assert.equal(s.optionsAtm.iv,13);
  assert.equal(s.raw,null);
}
// Select each side from one chain, even if parity is ambiguous or a
// monthly future is illiquid. Identical underlying, expiry and receipt.
function buyerFixture(symbol='NIFTY') {
  const sample=Object.assign(conflicting(row,20),{symbol,chainSpot:10005,cashSpot:10004,
    catalogueDay:row.sessionDate,greeksAt:at,listedStrikes:row.chain.map(n=>n.k)});
  for(const node of sample.chain) {
    node.uCallDelta=null;node.uPutDelta=null;
  }
  Object.assign(sample.chain[4],{uCallDelta:.5599,uPutDelta:-.55});
  Object.assign(sample.chain[5],{uCallDelta:.501,uPutDelta:-.55});
  Object.assign(sample.chain[6],{uCallDelta:.55,uPutDelta:-.5053});
  sample.chain[7].uPutDelta=-.5639;
  return sample;
}
for(const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']){
  const sample=buyerFixture(symbol), saved=JSON.stringify(sample);
  const v=display(sample,at+500);
  assert.equal(v.buyer.call.strike,10000);
  assert.equal(v.buyer.put.strike,10050);
  assert.equal(v.buyer.put.delta,-.5053);
  assert.equal(v.referenceAtm.strike,10050);
  assert(v.referenceAtm.rounded);
  assert.equal(v.optionsAtm,null);
  assert.equal(v.forward,null);
  assert.equal(forwardMark(sample),null);
  assert.equal(v.raw,16);
  assert.equal(v.buyer.delayed,false);
  assert.equal(display(sample,at+60000).buyer.delayed,true);
  assert.equal(display(sample,at+60000).buyer.put.strike,10050);
  assert.equal(display(sample,at-1).buyer,null);
  assert.equal(JSON.stringify(sample),saved);
  const noFuture=display({...sample,kind:'Monthly'},at+500);
  assert.equal(noFuture.optionsAtm,null);
  assert.equal(noFuture.buyer.call.strike,10000);
  assert.equal(noFuture.buyer.put.strike,10050);
}
{
  const sample=buyerFixture(), check=()=>display(sample,at+1000).buyer;
  // A farther strike can be closer to 50 delta. Never rely on chain order,
  // rounded text, or proximity to spot in place of the primary ranking.
  const exact=buyerFixture();
  exact.chain[4].uCallDelta=.50;
  exact.chain[7].uPutDelta=-.50;
  exact.chain[5].uCallDelta=.50001;
  exact.chain[6].uPutDelta=-.50001;
  exact.chain.reverse();
  const chosen=display(exact,at+500).buyer;
  assert.equal(chosen.call.strike,9950);
  assert.equal(chosen.put.strike,10100);
  assert.equal(chosen.call.delta,.50);
  assert.equal(chosen.put.delta,-.50);
  const guarded=buyerFixture();
  guarded.chain[6].uCallDelta=.50;
  guarded.chain[5].uPutDelta=-.50;
  guarded.chain[4].uCallDelta=-.50;
  guarded.chain[7].uPutDelta=.50;
  assert.equal(display(guarded,at+500).buyer.call.delta,.501);
  assert.equal(display(guarded,at+500).buyer.put.delta,-.5053);
  for(const change of [{chainSpot:null},{greeksAt:at-1000},{catalogueDay:'2026-12-17'},
      {snapshotId:at-1},{atm:null},{catalogueOnly:true},{expiry:'2026-12-17'}])
    assert.equal(display({...sample,...change},at+1000).buyer,null);
  sample.chain[4].uCallIv=0;sample.chain[7].uPutIv=0;
  sample.chain[5].uCallDelta=.50;sample.chain[6].uPutDelta=-.60;
  assert.equal(check().call.strike,10000);
  assert.equal(check().put.strike,10050);
  sample.cashSpot=9999;
  assert.equal(check().call,null,'Reject an OTM call even if the cash and chain spot straddle it');
  sample.cashSpot=sample.chainSpot=10000;
  assert.equal(check().call.strike,10000,'The exact ATM is eligible');
  sample.chain[5].uPutDelta=null;
  sample.chain[5].uCallDelta=.49999;sample.chain[6].uPutDelta=-.60001;
  assert.equal(check().call,null);
  assert.equal(check().put,null);
  sample.chain[5].uCallDelta=.54;sample.chain[6].uPutDelta=-.52;
  sample.chain[5].cKey=null;sample.chain[6].snapshotId=at-1;
  assert.equal(check().call,null);
  assert.equal(check().put,null);
  sample.chain[5].cKey='c5';sample.chain[6].snapshotId=at;
  sample.listedStrikes=sample.listedStrikes.filter(k=>k!==10050);
  assert.equal(check().put,null);
  assert.equal(check().call.strike,10000,'No requirement for the opposite leg');
  sample.chain[4].uCallIv=15;sample.chain[4].uCallDelta=.54;
  assert.equal(check().call.strike,10000,'Equal distances prefer the strike nearer spot');
}
// Exercise the actual strip with the same verified book before/after close.
// The header shows actual levels paired with ATM IV and clears stale forward references.
{
  const html=fs.readFileSync(path.join(__dirname,'../../docs/index.html'),'utf8');
  const program=html.slice(html.indexOf('      function missingAtmIv('),html.indexOf('      function chartNumber('));
  const el={},getElementById=k=>el[k]??={style:{}};
  let surface, activeRow=row;
  const render=vm.runInNewContext(program+';renderTopKpiStrip',{
    document:{getElementById},currentRow:()=>activeRow,activeSymbol:row.symbol,liveTimestamp:t=>typeof t==='number'?t:Date.parse(t),DeskSurface:{fixed,display:()=>surface},
    displayedClosingRisk:()=>({h10:10,h30:12}),enrichItemWithBlack76(){},
    observedSpread:(iv,h)=>iv==null?null:iv-h,
    formatLiveNumber:(n,d,u='')=>n==null?'—':n.toFixed(d)+u,formatIv:n=>n==null?'—':n.toFixed(2)+'%'
  });
  const example=buyerFixture();
  surface=display(example,at+500);
  render();
  assert.equal(el.buyerCall.textContent,'10,000');
  assert.equal(el.buyerCallDelta.textContent,'+0.5010');
  assert.equal(el.buyerPut.textContent,'10,050');
  assert.equal(el.buyerPutDelta.textContent,'−0.5053');
  assert.equal(el.buyerTime.textContent,'10:00:10 IST');
  assert.equal(el.buyerTime.hidden,true);
  assert.match(el.buyerTime.title,/Closest to .Δ. 0\.50/);
  assert.equal(el.optionsQuality.textContent,'Indicative');
  assert.equal(el.vrpBasis.textContent,'Spot');
  assert.match(el.kpiForwardPrice.title,/range spans two strikes/);
  surface=display(example,at+60001);
  render();
  assert.equal(el.buyerTime.textContent,'Last 10:00:10 IST');
  assert.equal(el.buyerTime.hidden,false);
  assert.equal(el.optionsQuality.textContent,'Last');
  example.chain[4].uCallDelta=example.chain[5].uCallDelta=.6001;
  surface=display(example,at+500);
  render();
  assert.equal(el.buyerCall.textContent,'No match');
  assert.equal(el.buyerCallDelta.textContent,'');
  assert.equal(el.buyerPut.textContent,'10,050');
  surface=asClose(-162,closeMs-1);
  render();
  assert.equal(el.kpiForwardPrice.textContent,'10,055.00');
  assert.equal(el.kpiForwardIv.textContent,'13.00%');
  assert.equal(el.kpiSpotPrice.textContent,'10,000.00');
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  assert.equal(el.buyerCall.textContent,'—');
  assert.equal(el.buyerPutDelta.textContent,'');
  assert.equal(el.vrpBasis.textContent,'Options');
  assert.equal(el.kpiVrpSpread.textContent,'+1.00 pp');
  assert.equal(el.kpiForwardLabel.textContent,'Synthetic future');
  assert.match(el.kpiForwardIv.title,/nearest synthetic future/);
  assert.match(el.kpiAtmIv.title,/nearest spot/);
  activeRow={...row,chainSpot:10012.45,spot:10023.78};
  render();
  assert.equal(el.kpiSpotPrice.textContent,'10,012.45');
  assert.equal(el.kpiSpot,undefined,'Only one spot price belongs in the header');
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  activeRow=row;
  surface=display(conflicting(row),at+500);
  render();
  assert.equal(el.optionsQuality.textContent,'Indicative');
  assert.match(el.kpiForwardPrice.title,/7 pairs agree on strike only/);
  assert.equal(el.kpiForwardIv.textContent,'13.00%');
  assert.equal(el.vrpBasis.textContent,'Spot');
  assert.equal(el.kpiVrpSpread.textContent,'+4.00 pp');
  surface=display(conflicting(row,20),at+500);
  render();
  assert.equal(el.kpiForwardPrice.textContent,'—');
  assert.equal(el.kpiForwardIv.textContent,'');
  assert.equal(el.optionsQuality.textContent,'');
  assert.match(el.kpiForwardPrice.title,/Ambiguous/);
  assert.equal(el.kpiForwardLabel.textContent,'');
  surface=asClose(0);
  render();
  assert.equal(el.kpiForwardPrice.textContent,'10,055.00');
  assert.equal(el.kpiForwardIv.textContent,'13.00%');
  assert.equal(el.kpiSpotPrice.textContent,'10,000.00');
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  assert.equal(el.kpiVrpSpread.textContent,'+4.00 pp');
  assert.equal(el.spotQuality.textContent,'');
  assert.equal(el.kpiHvGarch.textContent,'12.00%');
  assert.equal(el.kpiHv10.textContent,'HV10 10.00%');
  surface=asClose(0,closeMs,r=>r.chain[6].cSmileIssue='Outside book');
  render();
  assert.equal(el.kpiForwardIv.textContent,'13.00%');
  assert.equal(el.optionsQuality.textContent,'Indicative');
  assert.match(el.kpiForwardIv.title,/Indicative/);
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  surface=asClose(0,closeMs,r=>r.chain.splice(6,1));
  render();
  assert.equal(el.kpiForwardIv.textContent,'');
  assert.equal(el.kpiForwardIv.title,'');
  assert.equal(el.kpiForwardPrice.textContent,'—');
  assert.match(el.kpiForwardPrice.title,/Strike gap/);
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  surface=asClose(-162,closeMs-1,r=>r.chain[5].pWide=true);
  render();
  assert.equal(el.optionsQuality.textContent,'');
  assert.equal(el.spotQuality.textContent,'Indicative');
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  assert.equal(el.kpiForwardIv.textContent,'13.00%');
  surface=display({...monthly,futureBook:{...monthly.futureBook,fBid:9999,fAsk:10001}},at+500);
  render();
  assert.equal(el.kpiForwardLabel.textContent,'Future');
  assert.match(el.kpiForwardPrice.title,/bid\/ask midpoint/);
  assert.equal(el.kpiForwardPrice.textContent,el.kpiSpotPrice.textContent);
  surface=display({...monthly,futureBook:{...monthly.futureBook,fBid:10002.2,fAsk:10002.4}},at+500);
  surface={...surface,indicative:true,interpolated:true,pcr:.94,oiCount:82};
  render();
  assert.equal(el.kpiForwardPrice.textContent,'10,002.30');
  assert.equal(el.kpiForwardLabel.textContent,'Future');
  assert.equal(el.kpiForwardIv.textContent,'16.00%');
  assert.equal(el.kpiAtmIv.textContent,'16.00%');
  assert.equal(el.spotQuality.textContent,'');
  assert.equal(el.kpiSkewSub.textContent,'PCR 0.94 · Indicative');
  assert.match(el.kpiSkewDetail.textContent,/Interpolated at 25Δ.*±20 strikes/);
  surface={...surface,oiCount:79,pcr:null};
  render();
  assert.match(el.kpiSkewSub.textContent,/PCR — .*OI 79\/82/);
  surface=asClose(60001);
  render();
  assert.equal(el.kpiForwardPrice.textContent,'—');
  assert.equal(el.kpiForwardIv.textContent,'');
  assert.equal(el.kpiVrpSpread.textContent,'—');
  assert.equal(el.spotQuality.textContent,'Last');
  surface=display(row,at+500);
  surface={...surface,spotAtm:{...surface.spotAtm,iv:null},optionsAtm:{...surface.optionsAtm,iv:null}};
  render();
  assert.equal(el.kpiSpotPrice.textContent,'10,000.00');
  assert.equal(el.kpiForwardPrice.textContent,'10,055.00');
  assert.equal(el.kpiAtmIv.textContent,'—');
  assert.equal(el.kpiForwardIv.textContent,'—');
  assert.equal(el.spotQuality.textContent,'IV unavailable');
  assert.equal(el.optionsQuality.textContent,'IV unavailable');
  activeRow=structuredClone(row);
  Object.assign(activeRow.chain[5],{uCallIv:0,cNoTradeReported:true});
  Object.assign(activeRow.chain[6],{uPutIv:0,pNoTradeReported:true});
  render();
  assert.equal(el.spotQuality.textContent,'No CE trade');
  assert.equal(el.optionsQuality.textContent,'No PE trade');
  assert.equal(el.kpiAtmIv.textContent,'—');
  assert.equal(el.kpiForwardIv.textContent,'—');
  assert.match(el.kpiForwardIv.title,/zero IV, last price and volume/);
  Object.assign(activeRow.chain[5],{uPutIv:0,pNoTradeReported:true});
  render();
  assert.equal(el.spotQuality.textContent,'No trades');
  surface={...surface,expiredCapture:true};
  render();
  assert.equal(el.spotQuality.textContent,'Last');
  activeRow=row;
  surface=display(row,at+500);
  render();
  assert.equal(el.spotQuality.textContent,'');
  assert.equal(el.optionsQuality.textContent,'');
  assert.doesNotMatch(el.kpiAtmIv.title,/No trade/);
  surface=display({...row,rate:null},at+500);
  render();
  assert.equal(el.kpiSpotPrice.textContent,'10,000.00');
  assert.equal(el.kpiForwardPrice.textContent,'—');
  assert.equal(el.kpiForwardPrice.title,'Rate or expiry time missing');
  assert.equal(JSON.stringify(row),before);
}
const ratio=chain=>display({...row,chain},at+500).pcr;
assert.equal(ratio(openInterest),1.5);
assert.equal(ratio(openInterest.slice(2,43)),1.5);
for(const problem of [{pOi:null},{pOi:-1},{k:9001},{k:9050},{cOi:NaN}])
  assert.equal(ratio(openInterest.map((n,i)=>i===2?{...n,...problem}:n)),null);
assert.equal(ratio(openInterest.slice(1,42)),null);
assert.equal(ratio(openInterest.map(n=>({...n,cOi:0}))),null);
assert.equal(ratio(openInterest.map(n=>({...n,pOi:0}))),0);
assert.equal(JSON.stringify(row),before);
assert.equal(display({...row,chain:openInterest},at+500).oiCount,82);
assert.equal(display({...row,chain:openInterest.map((n,i)=>i===5?{...n,pOi:null}:n)},at+500).oiCount,81);

// Opening on a closed session must not require a previous browser visit.
{
  const days=['2026-12-18','2026-12-17','2026-12-16'];
  const sessions={session:()=>({endMins:945}),previous:d=>days[days.indexOf(d)+1]};
  const api=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+
    ';DeskSurface',{Date:class extends Date { static now(){return closeMs+90000;} },TradingSessions:sessions});
  const r={...row,ivCapturedAt:closeMs},view=asClose(0),prior=closeMs-86400000;
  const old={broker:'Test',at:prior,values:[11,12,13,null,15]};
  const key=d=>[r.symbol,r.expiry,d].join('|');
  const history=new Map([[key(days[1]),old]]);
  const graph=api.plot(r,r.symbol,view,opts,history,'Test');
  assert.equal(graph.data.datasets[0].label,'Current IV');
  assert.equal(graph.data.datasets.length,1);
  // Exercise chart label separation, including a deliberately absent wing.
  graph.data.datasets.push({label:'Reference',data:old.values});
  const drawn=[];
  const chart={chartArea:{width:270,top:10,bottom:200},data:graph.data,
    ctx:{save(){},restore(){},strokeText(){},fillText(...args){drawn.push(args);}},
    isDatasetVisible:()=>true,getDatasetMeta:()=>({data:api.labels.map((_,i)=>({x:i*54+27,y:100}))})};
  api.drawValues(chart);
  assert.equal(drawn.length,view.marks.filter(Boolean).length+4);
  assert.equal(drawn.filter(([v])=>v.endsWith('%')).length,drawn.length);
  assert.deepEqual(drawn.filter(([,x])=>x===135).map(a=>a[2]),[84,116]);
  const lines=[];
  api.drawAnchor({chartArea:{width:250,left:50,right:300,top:10,bottom:200},
    scales:{x:{getPixelForValue:i=>[75,125,175,225,275][i]}},
    ctx:{save(){},restore(){},setLineDash(){},beginPath(){},stroke(){},
      moveTo:(...p)=>lines.push(p),lineTo:(...p)=>lines.push(p)}});
  assert.deepEqual(lines,[[175,10],[175,200]]);
  const actual=graph.data.datasets[0].data;
  graph.data.datasets[1].data=[11,12,actual[2],null,15];
  drawn.length=0;
  api.drawValues(chart);
  assert.equal(drawn.filter(([,x])=>x===135).length,1,'Shared ATM anchor labelled once');
  graph.data.datasets[1].data=old.values;
  chart.isDatasetVisible=i=>i===1;
  drawn.length=0;
  api.drawValues(chart);
  assert.deepEqual(drawn.map(a=>a[0]),['11.00%','12.00%','13.00%','15.00%']);
  console.log('Displayed separated IV labels with gaps and no prior-close substitution.');
}

{
  const {extract,retain}=require('../../scripts/retain_smiles.cjs');
  const at='2026-12-17T10:15:35Z';
  const expiry='2026-12-22';
  const record={label:'NIFTY|'+expiry,chain_retrieved_at:at,data:[{
    expiry,underlying_key:'NSE_INDEX|Nifty 50',strike_price:25000,underlying_spot_price:25000,
    call_options:{instrument_key:'NSE_FO|1',option_greeks:{iv:13}},put_options:{instrument_key:'NSE_FO|2',option_greeks:{iv:15}}}]};
  const sample={provider:'Upstox',status:'complete',mode:'snapshot',day:'2026-12-17',retrieved_at:at,records:[record]};
  const listing={day:sample.day,ids:{'NSE_FO|1':['NIFTY',expiry,25000,'CE'],'NSE_FO|2':['NIFTY',expiry,25000,'PE']}};
  const rows=extract(sample,listing);
  assert.equal(rows.length,1);
  assert.deepEqual([...rows[0].values],[null,null,14,null,null]);
  assert.deepEqual(retain([...rows,...rows]),rows);
  assert.equal(extract({...sample,provider:'Other'},listing).length,0);
  assert.equal(extract({...sample,day:'2026-12-18'},listing).length,0);
  assert.equal(extract({...sample,records:[{...record,label:'SENSEX|'+expiry}]},listing).length,0);
  record.data[0].put_options.option_greeks.iv=0;
  assert.equal(extract(sample,listing).length,0);
}

// The first eligible close has no prior checkpoint to defend it. A unique
// token swap is as consequential as a duplicated contract across expiries.
{
  const {extract,retain}=require('../../scripts/retain_smiles.cjs');
  const day='2026-12-24',expiry='2026-12-29',at=day+'T10:15:35Z';
  const listing={day,ids:{}};
  const data=[25250,25300,25350,25400].map((k,i)=>{
    const leg=(side,iv,delta)=>{
      const key='NSE_FO|'+k+(side==='CE'?1:2);
      listing.ids[key]=['NIFTY',expiry,k,side];
      return {instrument_key:key,option_greeks:{iv,delta}};
    };
    return {expiry,underlying_key:'NSE_INDEX|Nifty 50',strike_price:k,underlying_spot_price:25280.4,
      call_options:leg('CE',[8.85,9.08,9.13,10][i],[.6,.5,.4,.1][i]),
      put_options:leg('PE',[9,9.10,9.3,9.5][i],[-.25,-.5,-.6,-.8][i])};
  });
  const sample={provider:'Upstox',status:'complete',mode:'snapshot',day,retrieved_at:at,
    records:[{label:'NIFTY|'+expiry,chain_retrieved_at:at,retrieved_at:at,data}]};
  const [good]=extract(sample,listing);
  assert.equal(good.values[2],9.09);
  assert.equal(extract(sample,{...listing,day:'2026-12-26'}).length,0);
  const thin=structuredClone(sample);
  thin.records[0].data=data.filter(n=>n.strike_price%100===50);
  assert.equal(extract(thin,listing).length,0);
  const coarse={day,ids:Object.fromEntries(Object.entries(listing.ids).filter(([,x])=>x[2]%100===50))};
  assert.equal(extract(thin,coarse)[0].values[2],8.925);
  const duplicate=structuredClone(sample);
  duplicate.records.push({label:'NIFTY|2027-01-05',data:[{call_options:data[1].call_options}]});
  assert.equal(extract(duplicate,listing)[0].values[2],null);
  [data[1].call_options,data[2].call_options]=[data[2].call_options,data[1].call_options];
  const [swap]=extract(sample,listing);
  assert.deepEqual([...swap.values],[null,9,null,null,10]);
  assert.equal(retain([good,swap])[0].values[2],9.09);
}

// Round-trip spot observations through the actual writer, including
// interpolated deltas, a wide leg, an old trade and an absent wing.
{
  const {extract,retain}=require('../../scripts/retain_smiles.cjs');
  const day='2026-12-17', at=day+'T10:15:35Z', expiry='2026-12-22';
  const listing={day,ids:{}};
  const leg=(strike,type,iv,delta,patch={})=>{
    const instrument_key='NSE_FO|'+(100+Object.keys(listing.ids).length);
    listing.ids[instrument_key]=['NIFTY',expiry,strike,type];
    return {instrument_key,option_greeks:{iv,delta},market_data:{ltp:100,bid_price:99,ask_price:101,
      bid_qty:20,ask_qty:20,quote_timestamp:at,volume:10,...patch}};
  };
  const data=[-2,-1,0,1,2].map(i=>{
    const k=25000+i*50;
    return {underlying_key:'NSE_INDEX|Nifty 50',underlying_spot_price:25000,expiry,strike_price:k,
      call_options:leg(k,'CE',14+i,i===1?.25:.5,i===1?{last_trade_time:day+'T10:10:00Z'}:{}),
      put_options:leg(k,'PE',14-i,i===-2?-.2:i===-1?-.3:-.5,i===-1?{ask_price:112}:{})};
  });
  delete data[4].call_options;
  const snapshot={provider:'Upstox',status:'complete',mode:'snapshot',day,retrieved_at:at,
    records:[{label:'NIFTY|'+expiry,chain_retrieved_at:at,retrieved_at:at,data}]};
  const [saved]=JSON.parse(JSON.stringify(extract(snapshot,listing)));
  assert.deepEqual(saved.values,[null,15.5,14,15,null]);
  const q=(indicative,interpolated=false)=>({indicative,interpolated});
  assert.deepEqual(saved.quality,[null,q(true,true),q(false),q(true),null]);
  const {quality,...legacy}=saved;
  for (const rows of [[legacy,saved],[saved,legacy],[saved,saved]]) assert.deepEqual(retain(rows),[saved]);
  assert.deepEqual(retain([legacy]),[legacy]);
  assert.deepEqual(retain([{...saved,quality:[null,q(false)]}]),[legacy]);
  assert.deepEqual(retain([saved,{...legacy,kind:'Weekly',values:[null,15.5,null,15,null]}]),[saved]);
  assert.deepEqual(retain([saved,{...legacy,at:day+'T10:15:36Z'}]),[{...legacy,at:day+'T10:15:36Z'}]);
  delete data[2].put_options;
  const [gap]=extract(snapshot,listing);
  assert.equal(gap.values[2],null);
  assert.equal(gap.quality[2],null);
}

// Every observation is a distinct prior session, matched on listed
// calendar DTE and contract family. The real chart path gets the same test.
{
  const table={};
  const api=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+
    ';DeskSurface',{Date:class extends Date{static now(){return closeMs+60000;}},
      document:{getElementById:id=>table[id]??={}},
      TradingSessions:{session:()=>({endMins:945}),previous:d=>new Date(Date.parse(d)-86400000).toISOString().slice(0,10)}});
  const iso=t=>new Date(t).toISOString().slice(0,10), D=86400000;
  const r={...row,ivCapturedAt:closeMs},view=asClose(0), broker='Upstox';
  const sample=(i,dte=4)=>{
    const t=closeMs-i*D,ref=20+(i%3);
    return {symbol:r.symbol,broker,kind:r.kind,day:iso(t),expiry:iso(t+dte*D),at:t,
      values:[ref+i,ref+1,ref,ref-1,i<10?ref+2:null]};
  };
  const mapOf=rows=>new Map(rows.map(a=>[[a.symbol,a.expiry,a.day].join('|'),a]));
  const observations=Array.from({length:26},(_,i)=>sample(i+1));
  const medianOf=(items,patch={},quote=view)=>api.typical({...r,...patch},r.symbol,quote,mapOf(items),broker);
  const nine=observations.slice(0,9);
  assert.equal(medianOf(nine),null);
  const ten=medianOf(observations.slice(0,10));
  assert.match(ten.caption,/25Δ 10 closes .* 10 unknown/);
  const qualified=observations.slice(0,10).map((x,i)=>i>=8?x:{...x,
    quality:x.values.map((v,j)=>v===null?null:{indicative:i===0 && j===2,interpolated:i===1 && j===1})});
  const flagged=medianOf(qualified);
  assert.deepEqual([...flagged.metrics],[...ten.metrics]);
  assert.match(flagged.caption,/ATM 10 closes · 1 indicative \/ 0 interpolated \/ 2 unknown/);
  assert.match(flagged.caption,/25Δ 10 closes .*1 indicative \/ 1 interpolated \/ 2 unknown/);
  assert.deepEqual([...ten.counts],[9,10,0,10,9]);
  assert.deepEqual([...ten.mean],[null,17,16,15,null]);
  const adjusted=api.plot(r,r.symbol,view,{plugins:{legend:{},tooltip:{callbacks:{}}},scales:{x:{ticks:{}}}},
    mapOf(observations),broker,null,'median').baseline;
  assert.equal(adjusted.adjusted,true);
  assert.equal(adjusted.mean[2],view.marks[2].iv);
  assert.deepEqual([...adjusted.metrics],[21,2,0,null,null]);
  const full=medianOf(observations.slice().reverse());
  assert.deepEqual([...full.counts],[9,20,0,20,9]);
  assert.deepEqual([...full.mean],[null,17,16,15,null]);
  const outliers=observations.map(x=>({...x,values:[...x.values.slice(0,4),x.values[2]+2]}));
  outliers[19].values[0]=1000;
  assert.equal(medianOf(outliers).mean[0],26.5);
  assert.deepEqual([...medianOf(outliers).counts],[20,20,0,20,20]);
  for(const extra of [sample(0),sample(-1),sample(10,2),sample(10,6),
      {...sample(10),symbol:'OTHER'},{...sample(10),kind:'Monthly'},{...sample(10),broker:'Nubra'},
      {...sample(10),values:[1,1,null,1,1]},{...sample(10),at:sample(10).at-60001},
      {...sample(10),day:'invalid'},{...sample(10),expiry:'2026-11-31'}]){
    assert.equal(medianOf([...nine,extra]),null);
  }
  for (const patch of [{eod:true},{catalogueOnly:true},{kind:'Listed'},{expiry:r.sessionDate},
                      {expiry:'2026-12-19'},{expiry:'2026-12-20'}])assert.equal(medianOf(observations,patch),null);
  assert.equal(medianOf(observations,{}, {...view,stale:true}),null);
  assert.equal(medianOf(observations,{}, {...view,marks:[{},null,null,null,{}]}),null);
  const many=observations.flatMap((x,i)=>[x,{...sample(i+1,5),values:[50,50,50,50,50]}]);
  assert.equal(medianOf(many.slice(0,18)),null);
  assert.deepEqual([...medianOf(many).mean],[...full.mean]);
  for(const [target,min,max] of [[1,1,1],[2,2,2],[3,3,4],[7,6,8],[8,6,10],[21,19,23],
    [22,19,25],[45,42,48],[46,41,51],[80,75,85]]){
    const monthly={expiry:iso(closeMs+target*D),kind:'Monthly'};
    for(const dte of [min-1,min,max,max+1]){
      const items=observations.map((_,i)=>({...sample(i+1,dte),kind:'Monthly'}));
      assert.equal(!!medianOf(items,monthly),dte>=min&&dte<=max);
    }
  }
  const fallback={...sample(1,5),values:[50,45,41,42,45]};
  const short=api.plot(r,r.symbol,view,opts,mapOf([fallback,...nine]),broker);
  assert.equal(short.data.datasets.length,1);
  assert.deepEqual([...short.progress],[9,9,0,9,9]);
  const sparse=api.plot(r,r.symbol,view,opts,mapOf(nine.map((x,i)=>({...x,
    values:[i<1?15:null,16,17,i<2?18:null,null]}))),broker);
  assert.deepEqual([...sparse.progress],[0,2,0,2,0]);
  assert.equal(sparse.data.datasets.length,1);
  const waiting=api.plot(r,r.symbol,view,opts,new Map(),broker);
  assert.equal(waiting.progress,null);
  assert.match(waiting.caption,/Waiting/);
  const complete=api.plot(r,r.symbol,view,opts,mapOf(observations.map(x=>({...x,values:[15,16,17,18,19]}))),broker);
  assert.equal(complete.progress,null);
  assert.equal(complete.data.datasets.length,2);
  assert.match(short.caption,/9\/10 paired/);
  const native=items=>mapOf(items.map(a=>({...a,broker:'Nubra'})));
  const desk=items=>api.plot(r,r.symbol,view,opts,native(items),'Nubra',mapOf(observations));
  const thin=nine.map(row=>({...row,values:[null,15,16,17,null]}));
  const tie=api.plot(r,r.symbol,view,opts,native(thin),'Nubra',mapOf(nine));
  assert.deepEqual([...tie.progress],[9,9,0,9,9]);
  assert.match(tie.caption,/Upstox median pending/);
  const early=desk(nine);
  assert.equal(early.baseline.label,'Upstox paired median');
  assert.equal(early.data.datasets[1].label,'Typical shape');
  assert.match(early.baseline.shortNote,/20 paired closes · .* DTE/);
  assert(!early.baseline.shortNote.includes('unknown'));
  assert.match(early.baseline.caption,/unknown/);
  assert.deepEqual([...early.progress],[9,20,0,20,9]);
  assert.deepEqual([...early.data.datasets[1].data],[null,17,16,15,null]);
  const own=desk(observations.slice(0,10));
  assert.equal(own.baseline.label,'Nubra paired median');
  assert.deepEqual([...own.data.datasets[1].data],[null,17,16,15,null]);
  assert.deepEqual([...own.data.datasets[0].data],[...early.data.datasets[0].data]);
  assert.equal(api.plot(r,r.symbol,view,opts,native(nine),'Nubra',mapOf(nine)).data.datasets.length,1);
  assert.equal(api.plot(r,r.symbol,{...view,stale:true},opts,native(nine),'Nubra',mapOf(observations)).baseline,null);
  const chart=api.plot(r,r.symbol,view,opts,mapOf([fallback,...observations]),broker);
  assert.match(chart.data.datasets[1].label,/Typical shape/);
  assert.deepEqual([...chart.data.datasets[1].data],[null,17,16,15,null]);
  assert.equal(chart.data.datasets[0].data[2],chart.data.datasets[1].data[2]);
  assert.equal(chart.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:1}),'Derived from 20 paired closes');
  assert.equal(chart.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:2}),'Current ATM anchor');
  const disjoint=observations.slice(0,20).map((x,i)=>({...x,
    values:i<10?[23,21,20,null,null]:[null,null,20,19,18]}));
  const split=api.plot(r,r.symbol,view,opts,mapOf(disjoint),broker);
  assert.equal(split.baseline,null,'Ten of each wing on different days are zero pairs');
  assert.deepEqual([...split.progress],[0,0,0,0,0]);
  assert.equal(split.data.datasets.length,1);
  // Independent wing medians of 20 and 20 would give BF 0. The median
  // of daily BF is 1, reversing the difference from this actual BF of 0.5.
  const divergent=observations.slice(0,12).map((x,i)=>{
    const [put,call]=[[23,19],[20,23],[19,20]][i%3];
    return {...x,values:[call,put,20,call,put]};
  });
  const reference=api.plot(r,r.symbol,view,opts,mapOf(divergent),broker);
  assert.deepEqual([...reference.baseline.metrics],[20,-1,1,1,1]);
  assert.deepEqual([...reference.data.datasets[1].data],[17.5,16.5,16,17.5,16.5]);
  assert.deepEqual([...api.skewMetrics(reference.data.datasets[1].data)].slice(1),
    [...reference.baseline.metrics].slice(1));
  assert.equal(view.bf-reference.baseline.metrics[2],-.5);
  api.showChanges(view,reference.baseline,true,broker);
  assert.match(table.skewRows.innerHTML,/25Δ BF<\/th><td>\+0.50<\/td><td>\+1.00<\/td><td class="sk-down">-0.50<\/td>/);
  assert.match(table.skewNote.textContent,/spot ATM IV.*Paired skew and BF/);
  assert.match(reference.caption,/paired skew and BF medians.*Spot ATM.*25Δ 12 closes.*10Δ 12 closes/);
  assert.equal(medianOf(divergent,{},v),null,'Spot history cannot benchmark a forward ATM');
  const mixed=divergent.map((x,i)=>({...x,values:i<3?[null,...x.values.slice(1)]:x.values}));
  const partial=medianOf(mixed);
  assert.deepEqual([...partial.counts],[9,12,0,12,9]);
  assert.deepEqual([...partial.mean],[null,16.5,16,17.5,null]);
  assert.deepEqual([...partial.metrics],[20,-1,1,null,null]);
  console.log('Matched observations, strict prior dates, median, maturity bands, isolation and fallback passed.');
}

{
  const {retain}=require('../../scripts/retain_smiles.cjs');
  const snap=JSON.parse(fs.readFileSync(path.join(__dirname,'../../docs/smile-history.json'),'utf8'));
  assert(snap.every(x=>x.broker==='Upstox' && ['Weekly','Monthly'].includes(x.kind)));
  assert.deepEqual(retain([...snap,...snap]),snap);
  assert.equal(new Set(snap.map(r=>r.day)).size,36);
  const real=vm.runInNewContext(['trading-sessions','desk-surface'].map(f=>
    fs.readFileSync(path.join(__dirname,'../../docs/scripts/'+f+'.js'),'utf8')).join('\n')+'\n;DeskSurface');
  const selected=snap.find(r=>r.day==='2026-12-18' && r.symbol==='NIFTY' && r.expiry==='2026-12-22');
  const reference=real.typical({...selected,sessionDate:selected.day,ivCapturedAt:selected.at},selected.symbol,
    {marks:selected.values.map(iv=>({iv}))},new Map(snap.map(x=>[[x.symbol,x.expiry,x.day].join('|'),x])),'Upstox');
  assert.deepEqual([...reference.counts],[13,13,0,13,13]);
  assert.equal(reference.mean[2],selected.values[2]);
  assert(snap.some(x=>x.symbol==='NIFTY' && x.expiry==='2026-12-22' && x.kind==='Weekly'));
  assert(snap.some(x=>x.symbol==='NIFTY' && x.expiry==='2026-12-29' && x.kind==='Monthly'));
}

// A delayed or failed public history request cannot overwrite another
// session or add requests on every chart redraw.
(async()=>{
  const calls=[], replies=[];
  let time=0, renders=0;
  const source=fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8');
  const api=vm.runInNewContext(source+';DeskSurface',{
    Date:class extends Date{static now(){return time;}},AbortSignal,
    window:{fetch:(url,options)=>new Promise(resolve=>{calls.push(options);replies.push(resolve);})}});
  const h=api.upstoxHistory();
  const load=d=>h.load(d,'smile-history.json',()=>renders++);
  const a=load('2026-12-17');
  await load('2026-12-17');
  assert.equal(calls.length,1);
  const b=load('2026-12-18');
  replies[1]({ok:false,status:429});
  await b;
  await load('2026-12-18');
  assert.equal(calls.length,2);
  const close={symbol:'NIFTY',expiry:'2026-12-22',day:'2026-12-16',broker:'Upstox'};
  const reply=data=>({ok:true,json:async()=>data});
  time=60001;
  const retry=load('2026-12-18');
  replies[2](reply([close,{...close,broker:'Nubra'}]));
  await retry;
  replies[0](reply([{...close,day:'2026-12-15'}]));
  await a;
  time+=999999;
  await load('2026-12-18');
  assert.equal(calls.length,3);
  assert(calls.every(o=>o.credentials==='omit' && o.redirect==='error'));
  assert.deepEqual([...h.rows.values()],[close]);
  assert.equal(renders,1);
  const duplicate=load('2026-12-21');
  replies[3](reply([close,close]));
  await duplicate;
  assert.deepEqual([...h.rows.values()],[close]);
  assert.equal(renders,1);
})().catch(e=>{console.error(e);process.exitCode=1;});

// Empty browser, no replayed ticks. Both desks should read the same exact
// Upstox minute, including a missing wing. The actual curve stays untouched.
(async()=>{
  const html=fs.readFileSync(path.join(__dirname,'../../docs/index.html'),'utf8');
  assert.match(html,/id="skewReference"/);
  assert.doesNotMatch(html,/skewAbsolute|skewMode|Absolute IV|DeskSurface\.remember/);
  const symbol='NIFTY',day='2026-12-18',expiry='2026-12-22';
  const sessions={sourced:()=>true,session:()=>({startMins:555,endMins:945}),previous:()=> '2026-12-17'};
  let hits=0,redraws=0;
  const current=at+30*60000;
  const r={symbol,sessionDate:day,expiry,ivCapturedAt:current,kind:'Weekly'};
  const slot=n=>Math.floor((at+n*60000)/60000)*60000;
  const block=n=>[symbol,slot(n),[[expiry,slot(n)+13000,25500,true,[23,19,13,14,null]]]];
  const file={schema:1,day,broker:'Upstox',blocks:[-45,-30,0,15].map(block)};
  const api=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+
    ';DeskSurface',{TradingSessions:sessions,Date:clock,AbortSignal,window:{fetch:async(url,opts)=>{
      assert(url.endsWith('/skew-minute-data/'+day+'.json'));
      assert.equal(opts.credentials,'omit');hits++;
      return {ok:true,text:async()=>JSON.stringify(file)};
    }}});
  const view={marks:[27,24,19,16,21].map(iv=>({iv}))};
  const ref=(period,quote=r,history=null)=>api.timeComparison(quote,symbol,view,history,period);
  assert(!ref('30').mean);
  await Promise.all([1,2,3].map(()=>api.loadMinutes(day,()=>redraws++)));
  assert.equal(hits,1);assert.equal(redraws,1);
  for(const [p,n] of [['open',-45],['60',-30],['30',0],['15',15]]) {
    const result=ref(p);
    assert.equal(result.at,slot(n)+13000);
    assert.match(result.caption,/Upstox/);
    assert.match(result.caption,/History to 10:15 IST \(15m behind\)/);
    assert.match(result.caption,/Spot ATM/);
    assert.match(result.quoteNote,/^Ref · .* IST · Spot ATM.*History to 10:15 IST \(15m behind\)/);
    assert.deepEqual([...result.mean],[29,25,19,20,null]);
    assert.deepEqual([...result.metrics],[13,5,3.5,null,null]);
  }
  assert(!ref('15',{...r,expiry:'2026-12-29'}).mean);
  assert.doesNotMatch(ref('15',{...r,expiry:'2026-12-29'}).caption,/History to/);
  assert.match(ref('15',{...r,ivCapturedAt:current+60000}).caption,/16m behind/);
  assert(!ref('15',{...r,ivCapturedAt:current+60000}).mean);
  assert(!ref('open',{...r,sessionDate:'2026-12-19',ivCapturedAt:current+86400000}).mean);
  assert.match(ref('30',{...r,ivCapturedAt:current+60000}).caption,/10:01 IST/);
  for(const bad of [
    {...file,broker:'Nubra'}, {...file,day:'2026-12-17'},
    {...file,blocks:[block(0),block(0)]}, {...file,blocks:[block(65)]},
    {...file,blocks:[['DUMMY',slot(0),[]]]},
    ...[[expiry,slot(0),100,true,[12,13,0,14,15]],[expiry,slot(0),100,false,[12,0,15,13,null]],
      [expiry,slot(5),100,true,[12,13,14,15,16]]].map(point=>({...file,blocks:[[symbol,slot(0),[point]]]}))
  ])assert.throws(()=>api.parseMinutes(bad,day));
  const close={broker:'Upstox',symbol,day:'2026-12-17',expiry,
    at:Date.parse('2026-12-17T15:44:55+05:30'),values:[20,null,17,15,16]};
  const closes=new Map([[[symbol,expiry,close.day].join('|'),close]]);
  assert.deepEqual([...ref('close',r,closes).metrics],[17,null,null,4,1]);
  const native=new Map([[[symbol,expiry,close.day].join('|'),{...close,broker:'Nubra',values:[40,41,42,43,44]}]]);
  const chart=period=>api.plot(r,symbol,view,{plugins:{legend:{},tooltip:{callbacks:{}}},scales:{x:{ticks:{}}}},
    native,'Nubra',closes,period);
  for(const period of ['30','close']){
    assert.match(chart(period).data.datasets[1].label,/Upstox/);
    assert.deepEqual([...chart(period).data.datasets[0].data],[27,24,19,16,21]);
  }
  assert.equal(chart('close').baseline.raw[2],17);
  assert.match(chart('close').caption,/Missing 25Δ P/);
  assert.match(chart('close').referenceNote,/Spot ATM.*Quality unknown.*Missing 25Δ P/);
  assert.doesNotMatch(chart('close').referenceNote,/Indicative/);
  close.quality=close.values.map((v,i)=>v===null?null:{indicative:i===3,interpolated:i===3});
  const marked=chart('close');
  assert.match(marked.referenceNote,/Interpolated · Indicative/);
  assert.match(marked.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:3}),/Interpolated · Indicative/);
  assert.doesNotMatch(marked.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:2}),/Indicative/);
  close.quality[2].indicative='false';
  assert.match(chart('close').referenceNote,/Quality unknown/);
  assert.doesNotMatch(chart('close').referenceNote,/ATM-adjusted/);
  assert.equal(chart('close').baseline.mean[1],null);
  close.at-=60000;
  assert(!chart('close').baseline);
  assert.equal(JSON.stringify(row),before);
  console.log('Upstox archive passed for timed references, missing wings, identity and native quote isolation.');
})().catch(e=>{console.error(e);process.exitCode=1;});
